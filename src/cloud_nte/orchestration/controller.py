import asyncio
import logging
import math
import multiprocessing as mp
import os
import queue
import sys
import threading
import time
from concurrent.futures import Future
from copy import deepcopy
from datetime import datetime
from zoneinfo import ZoneInfo

import psutil
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from pydantic import ValidationError
from sqlalchemy import delete, select, update
from sqlalchemy import event as db_event

from cloud_nte.core.models import (
    Account,
    AccountRedeemCodeState,
    RemoteRedeemCode,
    Run,
    RunEvent,
    Schedule,
)
from cloud_nte.core.process_guard import ProcessGuard, isolate_desktop_input, isolated_worker
from cloud_nte.core.remote_catalog import code_expired
from cloud_nte.core.schemas import CloudBalanceView
from cloud_nte.orchestration.inspection import ConsoleConflict, InspectionManager
from cloud_nte.orchestration.inspection_cache import InspectionCache
from cloud_nte.orchestration.notifications import (
    dispatch_notifications,
    enqueue_notifications,
    recover_deliveries,
)
from cloud_nte.orchestration.preferences import DAY, clean_diagnostics, read_preferences
from cloud_nte.orchestration.progress import recover_progress
from cloud_nte.orchestration.recording_cleanup import expire_inspection_recordings
from cloud_nte.orchestration.tasks import TASKS, validate_task
from cloud_nte.orchestration.worker_entry import error_label, run_worker
from cloud_nte.taygedo.service import Service as TaygedoService
from cloud_nte.web.cloud_queue import QUEUE_EVENT
from cloud_nte.web.redeem import code_state, pending_redeem_codes

ACTIVE = ("queued", "running")
SPAWN_TIMEOUT = 30
IMPORT_TIMEOUT = 60
BROWSER_TIMEOUT = 45
TERMINAL = {
    "succeeded",
    "partial",
    "skipped",
    "failed",
    "cancelled",
    "interrupted",
    "waiting_login",
}


class BusyError(ValueError):
    def __init__(self, run_id: str):
        self.run_id = run_id
        super().__init__("该账号已有排队或运行中的任务")


def next_occurrence(cron: str, timezone: str, now: float) -> float:
    zone = ZoneInfo(timezone)
    trigger = CronTrigger.from_crontab(cron, timezone=zone)
    stamp = trigger.get_next_fire_time(None, datetime.fromtimestamp(now + 0.001, zone))
    return stamp.timestamp()


def _json_safe(value):
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, os.PathLike):
        return os.fspath(value)
    if hasattr(value, "item") and callable(value.item):
        try:
            return _json_safe(value.item())
        except Exception:
            pass
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    return value


def _close_channels(channels):
    for channel in channels:
        channel.close()
        channel.cancel_join_thread()


class WorkerLaunch(Future):
    """The scheduler owns the gate, the launcher owns any partial startup resources."""

    stage = "创建进程通信通道"

    def run(self, target, spec):
        try:
            worker = _spawn_worker(target, spec, self)
        except Exception as exc:
            self.set_exception(exc)
            return
        self.set_result(worker)
        if sys.platform == "linux" and isinstance(worker["process"].sentinel, int):
            # PR_SET_PDEATHSIG follows the thread that spawned the process. Keep
            # it alive until the worker exits, even during slow initialization.
            from multiprocessing.connection import wait

            wait([worker["process"].sentinel])


def _spawn_worker(target, spec, launch):
    """Never create Windows pipes, start a process or pickle a run on the ASGI loop."""
    context = mp.get_context("spawn")
    channels = []
    process = guard = None
    try:
        for size in (64, 64, 1, 1):
            channels.append(context.Queue(size))
        events, commands, requests, replies = channels
        preview = (requests, replies)
        cancel, gate = context.Event(), context.Event()
        launch.stage = "启动子进程"
        process = context.Process(
            target=isolated_worker,
            args=(run_worker, os.getpid(), gate, target, events, commands, cancel, preview),
        )
        process.start()
        launch.stage = "绑定执行进程保护"
        guard = ProcessGuard(process.pid)
        launch.stage = "发送任务配置"
        commands.put_nowait(spec)
        return {
            "process": process, "guard": guard, "gate": gate, "cancel": cancel,
            "events": events, "commands": commands, "preview_channels": preview,
        }
    except BaseException:
        if guard:
            guard.close()
        if process is not None and process.pid:
            if process.is_alive():
                process.kill()
            process.join(timeout=1)
        _close_channels(channels)
        raise


def _dispose_worker(worker):
    worker["guard"].close()
    process = worker["process"]
    # A late spawn may not have called setsid yet. Its gate stays closed.
    if process.is_alive():
        process.kill()
    process.join(timeout=0)
    _close_channels((worker["events"], worker["commands"], *worker.get("preview_channels", ())))


def _discard_launch(future):
    if future.exception() is None:
        _dispose_worker(future.result())


class Controller:
    def __init__(self, settings, sessions, target=None):
        self.settings, self.sessions, self.target = settings, sessions, target
        self.scheduler = AsyncIOScheduler(timezone=settings.timezone)
        self.taygedo = TaygedoService(sessions, settings.data_dir)
        self.workers = {}
        self.tick_lock = asyncio.Lock()
        self.inspection = InspectionManager(self)
        self.maintenance_lock = asyncio.Lock()
        self.last_tick = None
        self.stopping = False
        self.metrics = {}
        self.metric_run_id = None
        self.metric_summary = {}
        self.metric_log_at = None
        self.metric_states = {}

    def event(self, db, run_id, message, level="info", details=None):
        db.add(RunEvent(run_id=run_id, message=message, level=level, details=_json_safe(details or {})))

    @property
    def active(self):
        return next(iter(self.workers.values()), None)

    @active.setter
    def active(self, value):
        self.workers = {value["run_id"]: value} if value else {}

    @property
    def latest_frame(self):
        return self.active.get("latest_frame") if self.active else None

    @latest_frame.setter
    def latest_frame(self, value):
        if self.active:
            self.active["latest_frame"] = value

    def record_metrics(self, db, run_id, details):
        snapshot = self.metric_states.setdefault(run_id, {
            "sample_count": 0, "latest": {}, "summary": {}, "logged_at": None,
        })
        snapshot["sample_count"] += 1
        snapshot["observed_at"] = time.time()
        snapshot["latest"].update(details)
        self.metrics.update(details)
        if run_id in self.workers:
            self.workers[run_id].setdefault("metrics", {}).update(details)
        for key in ("tree_cpu_percent", "tree_rss_mb", "cgroup_memory_mb", "screenshot_ms", "ocr_ms"):
            value = details.get(key)
            if type(value) not in (int, float) or not math.isfinite(value):
                continue
            item = snapshot["summary"].setdefault(key, {"count": 0, "mean": 0, "max": value})
            item["count"] += 1
            item["mean"] += (value - item["mean"]) / item["count"]
            item["max"] = max(item["max"], value)
        self.persist_metrics(db, run_id)

    def persist_metrics(self, db, run_id, *, force=False):
        from copy import deepcopy

        snapshot = self.metric_states.get(run_id)
        if not snapshot or not read_preferences(db).performance_history:
            return
        now = time.monotonic()
        if not force and snapshot["logged_at"] is not None and now - snapshot["logged_at"] < 10:
            return
        self.event(db, run_id, "运行诊断摘要", "debug", {
            "runtime_metrics": deepcopy({k: v for k, v in snapshot.items() if k != "logged_at"})
        })
        snapshot["logged_at"] = now

    def recover(self):
        with self.sessions.begin() as db:
            recover_deliveries(db)
            for run in db.scalars(select(Run).where(Run.status == "running")):
                run.status = "interrupted"
                run.finished_at = time.time()
                run.result = recover_progress(
                    db,
                    run.id,
                    {
                        "code": "service_restart",
                        "message": "服务重启；请确认页面状态后重试",
                    },
                )
                self.event(db, run.id, "恢复检测：上次执行已中断，未自动重放游戏操作", "warning")
                enqueue_notifications(db, run)

    def start(self):
        isolate_desktop_input()
        self.recover()
        self.last_tick = time.monotonic()
        # File cleanup can wait on antivirus scans or locked recordings on Windows.
        # It must not gate every dispatch or prevent the event queue from draining.
        self.scheduler.add_job(
            self.cleanup_expired, "interval", hours=1, id="cleanup",
            next_run_time=datetime.now(ZoneInfo(self.settings.timezone)),
            max_instances=1, coalesce=True, misfire_grace_time=300,
        )
        self.scheduler.add_job(
            self.tick,
            "interval",
            seconds=0.5,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=10,
        )
        self.scheduler.add_job(dispatch_notifications, "interval", args=[self.sessions], seconds=2,
                               max_instances=1, coalesce=True)
        self.scheduler.add_job(self.taygedo.tick, "interval", seconds=30, id="taygedo",
                               max_instances=1, coalesce=True)
        self.scheduler.add_job(
            self.sync_catalog, "cron", hour=5, minute=15, id="remote_catalog",
            next_run_time=datetime.now(ZoneInfo(self.settings.timezone)),
            max_instances=1, coalesce=True, misfire_grace_time=300,
        )
        self.scheduler.start()

    def sync_catalog(self):
        from cloud_nte.core.remote_catalog import read_settings, sync_now

        # A synchronous job runs in AsyncIOScheduler's executor, not on the web event loop.
        try:
            with self.sessions.begin() as db:
                settings = read_settings(db)
            if not settings.auto_sync:
                return
            with self.sessions() as db:
                result = sync_now(db, self.settings.data_dir, settings)
            if result["ok"]:
                return
            reason = result["error"]
        except Exception as exc:
            # Never log raw proxy URLs or credentials.
            reason = type(exc).__name__
        logging.getLogger(__name__).warning("在线资源自动同步失败，保留本地缓存：%s", reason)

    async def cleanup_expired(self):
        async with self.maintenance_lock:
            work = asyncio.create_task(asyncio.to_thread(self._cleanup_expired))
            try:
                await asyncio.shield(work)
            except asyncio.CancelledError:
                await work
                raise

    def _cleanup_expired(self):
        now = time.time()
        with self.sessions.begin() as db:
            prefs = read_preferences(db)
            clean_diagnostics(db, self.settings.data_dir / "artifacts", now, self.settings.log_retention_days)
        if self.inspection.active:
            return
        directory = self.settings.data_dir / "game-inspection"
        InspectionCache(directory, prefs.retention_days).trim(now=now)
        for _ in expire_inspection_recordings(
            directory, now - prefs.recording_retention_days * DAY, remove=True
        ):
            pass

    def enqueue(self, db, account_id, task_id, params, source="manual", dedupe_key=None, due=None):
        account = db.get(Account, account_id)
        if not account:
            raise ValueError("账号不存在")
        if not account.enabled:
            raise ValueError("账号已停用")
        if source != "schedule" and self.inspection.owns(account):
            raise ConsoleConflict("该账号正在诊断台使用，请先结束诊断")
        explicit_timeout = "timeout_seconds" in params
        if task_id == "cloud_management":
            saved = account.cloud_params.model_dump()
            params = {**saved, **params}
        request_signature = None
        if task_id == "routine_plan" and params.get("modules") is not None and params.get("request_id"):
            import hashlib
            import json

            request_signature = hashlib.sha256(
                json.dumps(params, sort_keys=True, separators=(",", ":")).encode()
            ).hexdigest()
            dedupe_key = f"once:{account_id}:{params['request_id']}"
        params = validate_task(task_id, params)
        if task_id == "routine_plan" and (expected := params.pop("week_revision", None)):
            from cloud_nte.planning.week_plan import AccountWeek

            AccountWeek(db, account).check_revision(expected)
        from cloud_nte.core.models import RoutinePlan
        from cloud_nte.planning.advanced import (
            effective_plan,
            effective_routine,
            effective_settings,
        )
        from cloud_nte.planning.plans import PlanInput, ensure_default_plan

        if dedupe_key:
            duplicate = db.scalar(select(Run).where(Run.dedupe_key == dedupe_key))
            if duplicate:
                if request_signature and duplicate.config_snapshot.get("request_signature") != request_signature:
                    raise ValueError("本次提交标识已用于不同的编排")
                return duplicate
        advanced = effective_settings(account)
        if not explicit_timeout and task_id in {"stamina_farm", "city_vitality", "weekly_boss", "cultivation_plan"}:
            params["timeout_seconds"] = advanced.execution.default_timeout_minutes * 60
        snapshot = {
            "routine": effective_routine(account, advanced).model_dump(mode="json"),
            "diagnostics": read_preferences(db).model_dump(),
        }
        if task_id == "cloud_management":
            from cloud_nte.planning.plans import account_defaults

            snapshot["routine"]["timezone"] = account_defaults(account)[1]
        if task_id == "routine_plan" and params.get("modules") is not None:
            from cloud_nte.planning.plans import run_once_plan

            if source == "schedule":
                raise ValueError("临时编排仅供手动运行")
            timeout = params["timeout_seconds"] if explicit_timeout else advanced.execution.default_timeout_minutes * 60
            body = run_once_plan(account, params["modules"], timeout)
            params.update(modules=[m.model_dump(mode="json") for m in body.modules],
                          timeout_seconds=body.timeout_seconds)
            snapshot.update(plan=body.model_dump(mode="json"), routine=body.defaults.model_dump(mode="json"),
                            request_signature=request_signature)
        elif task_id in {"routine_plan", "daily_routine"}:
            plan = (
                db.get(RoutinePlan, params["plan_id"])
                if task_id == "routine_plan"
                else ensure_default_plan(db, account)
            )
            if plan is None or plan.account_id != account_id:
                raise ValueError("清单不存在或不属于该账号")
            if params.get("slot_id") and params["slot_id"] != plan.id:
                detached = db.get(RoutinePlan, params["slot_id"])
                if detached and detached.account_id == account_id and detached.content.get("weekday"):
                    plan = detached
                    params["plan_id"] = detached.id
            from cloud_nte.planning.week_plan import resolve_slot

            body = resolve_slot(account, plan, effective_plan(account, PlanInput.from_stored(plan.content), advanced),
                                slot_id=params.get("slot_id"), timing_id=params.get("timing_id"), due=due)
            if not body.enabled:
                raise ValueError("清单已停用")
            if source != "schedule":
                from cloud_nte.planning.plans import check_manual_plan

                check_manual_plan(body)
            snapshot.update(
                plan=body.model_dump(mode="json"), plan_id=plan.id, plan_revision=plan.revision
            )
            snapshot["routine"] = body.defaults.model_dump(mode="json")
            if not explicit_timeout or (source == "schedule" and body.inherit_timeout):
                params["timeout_seconds"] = body.timeout_seconds
        existing = db.scalar(
            select(Run).where(Run.account_id == account_id, Run.status.in_(ACTIVE))
        )
        if task_id == "cloud_management":
            cloud_active = db.scalar(select(Run).where(Run.account_id == account_id,
                Run.task_id == task_id, Run.status.in_(ACTIVE)))
            if cloud_active:
                return cloud_active
        if existing and task_id not in {"routine_plan", "daily_routine", "cloud_management"}:
            raise BusyError(existing.id)
        if dedupe_key and (existing := db.scalar(select(Run).where(Run.dedupe_key == dedupe_key))):
            return existing
        run = Run(
            account_id=account_id,
            task_id=task_id,
            params=params,
            source=source,
            dedupe_key=dedupe_key,
            config_snapshot=snapshot,
        )
        db.add(run)
        db.flush()
        self.event(db, run.id, "任务已加入队列")
        return run

    def cancel(self, db, run: Run):
        if run.status not in ACTIVE:
            return
        run.cancel_requested = True
        if run.status == "queued":
            run.status = "cancelled"
            run.finished_at = time.time()
            enqueue_notifications(db, run)
        self.event(db, run.id, "已请求取消任务")

    def delete_queued(self, db, run: Run):
        """Remove a still-queued run and its events from the database."""
        if run.status != "queued":
            raise ValueError("仅支持删除排队中的任务")
        db.execute(delete(RunEvent).where(RunEvent.run_id == run.id))
        db.delete(run)

    def schedules_due(self, db, now):
        for schedule in db.scalars(
            select(Schedule)
            .where(Schedule.enabled.is_(True), Schedule.next_run_at <= now)
            .order_by(Schedule.next_run_at, Schedule.created_at)
        ):
            if not TASKS.get(schedule.task_id, {}).get("schedulable"):
                schedule.enabled, schedule.next_run_at = False, None
                continue
            due = schedule.next_run_at
            # Coalesce missed occurrences into at most one run after restart.
            schedule.next_run_at = next_occurrence(schedule.cron, schedule.timezone, now)
            try:
                self.enqueue(
                    db,
                    schedule.account_id,
                    schedule.task_id,
                    schedule.params,
                    "schedule",
                    f"{schedule.id}:{int(due)}",
                    due=due,
                )
            except ValueError:
                pass  # Disabled or already busy: next occurrence remains scheduled.

    def finish(self, db, run, result):
        result = dict(result)
        balance = result.pop("_cloud_balance", None)
        status = result.get("status", "failed")
        if status not in TERMINAL:
            status = "failed"
        if run.cancel_requested:
            status = "cancelled"
        self.persist_metrics(db, run.id, force=True)
        run.status, run.result, run.finished_at = (
            status,
            _json_safe(recover_progress(db, run.id, result)),
            time.time(),
        )
        account = db.get(Account, run.account_id)
        if status == "waiting_login":
            account.auth_status = "required"
        elif status in {"succeeded", "partial"}:
            if run.task_id == "login" and result.get("identity"):
                account.expected_uid = account.expected_uid or result["identity"]
            account.auth_status = "ready"
        if balance is None and run.task_id == "cloud_balance" and status in {"failed", "waiting_login", "interrupted"}:
            balance = {"uid": account.expected_uid, "checked_at": run.finished_at,
                       "refresh_error": "本次未能从官网更新账户数据"}
        if isinstance(balance, dict) and account.expected_uid and balance.get("uid") == account.expected_uid:
            previous = account.cloud_balance or {}
            snapshot = {k: v for k, v in balance.items() if k != "uid"}
            if snapshot.get("refresh_error"):
                snapshot = {**previous, "checked_at": snapshot.get("checked_at"),
                            "refresh_error": snapshot["refresh_error"]}
            try:
                checked = CloudBalanceView.model_validate(snapshot)
            except ValidationError:
                pass  # A malformed optional reading must never lose the main task result.
            else:
                if checked.checked_at >= previous.get("checked_at", 0):
                    account.cloud_balance = checked.model_dump()
        event_details = {"status": status}
        if status == "failed":
            if isinstance(result.get("code"), str):
                event_details["code"] = result["code"]
            diagnosis = result.get("details")
            if isinstance(diagnosis, dict):
                for key in ("stage", "execution_phase", "browser_operation", "browser_failure",
                            "screenshot_source", "capture_attempts", "read_attempts"):
                    value = diagnosis.get(key)
                    if isinstance(value, (str, int)):
                        event_details[key] = value
            evidence = result.get("evidence") if isinstance(result.get("evidence"), dict) else {}
            terminal_shot = next(
                (
                    candidate
                    for candidate in (
                        result.get("artifact"),
                        evidence.get("game_task_failed"),
                        evidence.get("last_game_frame"),
                    )
                    if isinstance(candidate, str) and candidate
                ),
                None,
            )
            if terminal_shot:
                event_details["screenshot"] = terminal_shot
        self.event(
            db,
            run.id,
            result.get("message", "任务结束"),
            "error" if status == "failed" else "info",
            event_details,
        )

        enqueue_notifications(db, run)

    def _save_redeem(self, db, run, active, event):
        pending = event["type"] == "automation_state"
        details = event["details"]
        code = details["code"]
        status = "failed" if pending else details["status"]
        if run.params.get("only_code") is not None and code != run.params["only_code"]:
            return False
        if details["region"] != "国服" or status not in {"redeemed", "already_used", "expired", "failed"}:
            return False
        account = db.get(Account, run.account_id)
        uid = active.get("expected_uid", account.expected_uid)
        if not uid or uid != account.expected_uid or event.get("account_uid", uid) != uid:
            return False
        # Flush the run event first to serialize the read/modify/write with manual marks.
        self.event(db, run.id, "核对兑换码状态" if pending else "收到游戏兑换回执",
                   details={"redeem_pending" if pending else "redeem_outcome": details, "account_uid": uid})
        db.flush()
        now = time.time()
        state = code_state(db, run.account_id, "国服", code)
        if state and state.status not in {"unredeemed", "failed"}:
            return not pending  # A concurrent manual mark wins even over a late receipt.
        if pending:
            remote = db.get(RemoteRedeemCode, ("国服", code))
            if (run.cancel_requested or not remote or code_expired(remote, now)
                    or (state and state.status == "failed" and not run.params.get("retry_failed"))):
                return False
        if not state:
            state = AccountRedeemCodeState(account_id=run.account_id, region="国服", code=code)
            db.add(state)
        # 0017 and the v2 ledger contract name the in-game source auto_game.
        state.source = "auto_game"
        state.status = status
        state.last_attempt_at = now
        state.redeemed_at = now if status == "redeemed" else None
        state.game_feedback = "提交结果待核对，请先检查游戏邮件" if pending else details["game_feedback"]
        return True

    def drain_events(self, db, run, active):
        preferences = (run.config_snapshot or {}).get("diagnostics", {})
        save_logs = preferences.get("save_logs", True)
        # This also runs during shutdown: receipts can arrive after the last
        # scheduler tick while the worker is releasing browser resources.
        for _ in range(100):
            try:
                event = active["events"].get_nowait()
            except queue.Empty:
                break
            except (EOFError, OSError, ValueError) as exc:
                active.setdefault("result", {
                    "status": "failed", "code": "worker_ipc",
                    "message": f"执行进程通信中断（{error_label(exc)}）",
                })
                self.kill_tree(active["process"])
                break
            if event["type"] == "worker_entered":
                active["startup_phase"] = "接收任务配置"
            elif event["type"] == "worker_configured":
                active["startup_phase"] = "加载任务模块"
                self.event(db, run.id, "子进程已收到配置，正在加载任务模块")
            elif event["type"] == "task_loaded":
                active["startup_phase"] = "初始化异步运行环境"
            elif event["type"] == "browser_starting":
                active["startup_phase"] = "启动浏览器"
                active["startup_deadline"] = time.monotonic() + BROWSER_TIMEOUT
                self.event(db, run.id, "任务模块已加载，正在启动浏览器")
            elif event["type"] == "worker_ready":
                active.pop("startup_deadline", None)
                active.pop("startup_phase", None)
                self.event(db, run.id, "浏览器已就绪")
            elif event["type"] in {"automation_state", "redeem_outcome"}:
                from cloud_nte.core.models import AccountAutomation, BagelDay, CloudReceipt

                accepted = True
                if event["type"] == "redeem_outcome" or event["kind"] == "redeem_pending":
                    accepted = self._save_redeem(db, run, active, event)
                    if not event.get("id"):
                        continue
                elif event["kind"] == "cloud_receipt":
                    db.merge(CloudReceipt(account_id=run.account_id,
                        receipt_id=event["identity"], state=event["details"]["state"],
                        details=event["details"], updated_at=time.time()))
                elif event["kind"] == "bagel":
                    db.merge(BagelDay(
                        account_id=run.account_id, game_uid=active["expected_uid"],
                        game_date=event["identity"], progress=event["details"],
                    ))
                elif event["kind"] == "overworld":
                    from cloud_nte.game.modules.overworld.overworld_progress import save_period

                    # Bind the snapshot to the identity with which this worker
                    # entered the game, even if the account is later rebound.
                    save_period(db, run.account_id, active["expected_uid"], event["identity"], event["details"])
                elif event["kind"] == "overworld_v2":
                    from cloud_nte.core.models import OverworldPeriod

                    game_uid = active["expected_uid"]
                    if not game_uid:
                        raise ValueError("保存锄地 v2 进度需要已确认的游戏账号")
                    db.merge(
                        OverworldPeriod(
                            account_id=run.account_id,
                            game_uid=game_uid,
                            period=event["identity"],
                            progress=deepcopy(event["details"]),
                        )
                    )
                elif event["kind"] == "stamina_reward":
                    from cloud_nte.game.modules.stamina.reward_panel import submission_message

                    details = event["details"]
                    self.event(
                        db, run.id, submission_message(details),
                        details={"reward_submission": details, "account_uid": active["expected_uid"]},
                    )
                elif event["kind"] == "owner_reward":
                    details = event["details"]
                    body = {"owner_reward_submission": details, "account_uid": active["expected_uid"]}
                    message = "店长特供结算待核对"
                    if not details["pending"]:
                        body.update(step="city_round", status="succeeded", verified=True,
                                    details=details["receipt"], recorded_at=time.time())
                        message = f"店长特供第 {details['number']} 轮结算已确认"
                    self.event(db, run.id, message, details=body)
                elif event["kind"] in {"party_recovery", "heist_camera"}:
                    row = db.get(AccountAutomation, run.account_id)
                    if row is None:
                        row = AccountAutomation(account_id=run.account_id)
                        db.add(row)
                    if event["kind"] == "party_recovery":
                        row.recovery = event["details"]
                    else:
                        row.heist_camera = event["details"]
                else:
                    continue
                # Acknowledgement is sent only after SQLite COMMIT, never after flush.
                def acknowledge(_session, channel=active["commands"], nonce=event["id"], ok=accepted):
                    try:
                        channel.put_nowait({"type": "state_ack", "id": nonce, "accepted": ok})
                    except queue.Full:
                        pass
                db_event.listen(db, "after_commit", acknowledge, once=True)
            elif event["type"] == "heist_round":
                self.event(db, run.id, event["message"], details={"heist_round": event["details"]})
            elif event["type"] == "view_geometry":
                active["view_geometry"] = event
            elif event["type"] == "handoff_state":
                active["handoff_state"] = event
            elif event["type"] == "frame":
                active["latest_frame"] = event
                active["frame_sequence"] = active.get("frame_sequence", 0) + 1
            elif event["type"] == "metric":
                self.record_metrics(db, run.id, event["details"])
            elif event["type"] == "cleanup":
                active["cleanup_grace"] = 90
                self.event(db, run.id, "正在退出副本并恢复原队伍")
            elif event["type"] == "task_phase":
                self.metrics["task_phase"] = {"message": event["message"], **event["details"]}
                active.setdefault("metrics", {})["task_phase"] = self.metrics["task_phase"]
                if not save_logs:
                    continue
                self.event(
                    db,
                    run.id,
                    event["message"],
                    event.get("level", "info"),
                    details={"task_phase": event["details"]},
                )
            elif event["type"] == "cloud_queue":
                self.metrics["cloud_queue"] = event["details"]
                active.setdefault("metrics", {})["cloud_queue"] = event["details"]
                self.event(db, run.id, QUEUE_EVENT, details=event["details"])
            elif event["type"] == "step_result":
                self.event(
                    db,
                    run.id,
                    event["message"],
                    event.get("level", "info"),
                    {
                        **event["details"],
                        **{
                            key: event[key]
                            for key in ("recorded_at", "account_uid", "event_id")
                            if key in event
                        },
                    },
                )
            elif event["type"] == "account_observation":
                from cloud_nte.core.schemas import ResourceObservation

                try:
                    reading = ResourceObservation.model_validate(event["details"])
                    if reading.observed_at > time.time() + 5 or (
                        run.started_at and reading.observed_at < run.started_at - 5
                    ):
                        raise ValueError("Observation timestamp outside this run")
                except (ValidationError, ValueError):
                    self.event(db, run.id, "资源读数未通过校验，未更新账户状态", "warning")
                    continue
                self.event(
                    db,
                    run.id,
                    "账户资源读数",
                    details={
                        "account_observation": reading.model_dump(),
                        "account_uid": event.get("account_uid"),
                    },
                )
            elif event["type"] in {"combat_summary", "combat_recovery"}:
                label = (
                    "战斗性能与输入统计"
                    if event["type"] == "combat_summary"
                    else "传送恢复队伍已确认"
                )
                self.metrics[event["type"]] = event["details"]
                active.setdefault("metrics", {})[event["type"]] = event["details"]
                self.event(
                    db,
                    run.id,
                    label,
                    details={
                        event["type"]: event["details"],
                        **{
                            key: event[key]
                            for key in ("account_uid", "event_id", "recorded_at")
                            if key in event
                        },
                    },
                )
            elif event["type"] == "combat_event":
                if save_logs and (
                    preferences.get("verbose_logs")
                    or event["details"].get("kind") in {"switch_confirmed", "skill_confirmed", "mechanic_completed"}
                ):
                    self.event(
                        db, run.id, event["message"], details={"combat_event": event["details"]}
                    )
            elif event["type"] in {"reward_panel", "reward_simulation", "reward_submission"}:
                self.event(db, run.id, event["message"], details={event["type"]: event["details"], "account_uid": account.expected_uid if (account := db.get(Account, run.account_id)) else None})
            elif event["type"] == "cultivation_snapshot":
                self.event(
                    db,
                    run.id,
                    "培养进度已更新",
                    details={
                        "cultivation_snapshot": event["details"],
                        "account_uid": event.get("account_uid"),
                    },
                )
            elif event["type"] in {"target_skipped", "plan_fallback"}:
                label = (
                    "目标不可用，已跳过"
                    if event["type"] == "target_skipped"
                    else "已切换配置的备用计划"
                )
                self.event(db, run.id, label, details={event["type"]: event["details"]})
            elif event["type"] == "combat_input":
                continue
            elif event["type"] == "result":
                active["result"] = event["result"]
                active["result_at"] = time.monotonic()
                active.pop("startup_deadline", None)
            else:
                message = (event.get("message") or "").strip()
                details = event.get("details") or {}
                if save_logs and (message or details):
                    self.event(db, run.id, message, event.get("level", "info"), details)

    def _poll_launch(self, db, run, active):
        launch = active["launch"]
        if run.cancel_requested:
            result = {"status": "cancelled", "message": "已取消启动执行进程"}
        elif time.monotonic() >= active["startup_deadline"]:
            result = {"status": "failed", "code": "worker_start_timeout",
                      "message": f"{launch.stage}超时（{SPAWN_TIMEOUT} 秒），已停止本次任务"}
        elif not launch.done():
            return
        else:
            try:
                active.update(launch.result())
                del active["launch"]
                launch.stage = "激活执行进程"
                # Only the scheduler may release the gate. A cancelled or timed-out
                # launch must never be allowed to perform a game action later.
                active["gate"].set()
            except Exception as exc:
                result = self._start_error(exc, launch.stage)
            else:
                active["startup_phase"] = "等待 Python 子进程响应"
                active["startup_deadline"] = time.monotonic() + IMPORT_TIMEOUT
                self.event(db, run.id, "执行进程已启动，等待 Python 子进程响应")
                return
        self.finish(db, run, result)
        self._close_worker(active)

    async def tick(self):
        async with self.tick_lock:
            if self.stopping:
                return
            now = time.time()
            with self.sessions.begin() as db:
                self.schedules_due(db, now)
                for active in list(self.workers.values()):
                    run = db.get(Run, active["run_id"])
                    if run is None:
                        self._close_worker(active)
                        continue
                    if "launch" in active:
                        self._poll_launch(db, run, active)
                        continue
                    self.drain_events(db, run, active)
                    if "result_at" in active and time.monotonic() - active["result_at"] > 5:
                        # The result is sent last. A stuck child finalizer must not hold the slot.
                        self.finish(db, run, active["result"])
                        self._close_worker(active)
                        continue
                    if ("startup_deadline" in active and time.monotonic() >= active["startup_deadline"]
                            and active["process"].is_alive() and not run.cancel_requested):
                        self.finish(db, run, {
                            "status": "failed", "code": "worker_ready_timeout",
                            "details": {"stage": active["startup_phase"]},
                            "message": f"{active['startup_phase']}超时，已回收执行进程，请检查运行环境",
                        })
                        self._close_worker(active)
                        continue
                    if run.cancel_requested or now > active["deadline"]:
                        active["cancel"].set()
                        active["stop_at"] = active["stop_at"] or now
                        if run.task_id == "routine_plan" and any(
                            module.get("kind") == "auction"
                            for module in (run.params.get("modules") or [])
                        ):
                            # A paid auction may be between admission and
                            # settlement when cancellation arrives. Keep the
                            # worker alive long enough for its cooperative
                            # boundary check to close the ledger safely.
                            active["cleanup_grace"] = max(active.get("cleanup_grace", 10), 360)
                    grace = active.get("cleanup_grace", 10)
                    if active["stop_at"] and now - active["stop_at"] > grace:
                        self.kill_tree(active["process"])
                    if not active["process"].is_alive():
                        active["exited_at"] = active.get("exited_at") or now
                        if now - active["exited_at"] >= 0.5:
                            result = active.get("result") or {
                                "status": "cancelled" if run.cancel_requested else "failed",
                                "code": "worker_exit",
                                "message": f"{active.get('startup_phase', '执行任务')}时进程异常退出"
                                           f"（退出码 {active['process'].exitcode}）",
                            }
                            self.finish(db, run, result)
                            self._close_worker(active)
                from cloud_nte.web.system_settings import read_execution

                limit = read_execution(db).concurrency
                for run in db.scalars(select(Run).where(Run.status == "queued").order_by(Run.created_at)):
                    if len(self.workers) >= limit:
                        break
                    account = db.get(Account, run.account_id)
                    if self.inspection.owns(account):
                        continue
                    if any(w.get("account_id") == account.id or (
                        account.expected_uid and w.get("expected_uid") == account.expected_uid
                    ) for w in self.workers.values()):
                        continue
                    if not account.enabled:
                        self.finish(db, run, {"status": "skipped", "message": "账号已停用"})
                        continue
                    if run.task_id != "login" and account.auth_status == "required":
                        self.finish(db, run, {"status": "waiting_login", "message": "账号需要重新登录"})
                        continue
                    self._start_worker(db, run, account, time.time())
            self.last_tick = time.monotonic()

    def _close_worker(self, active):
        self.workers.pop(active["run_id"], None)
        self.metric_states.pop(active["run_id"], None)
        if "launch" in active:
            active["launch"].add_done_callback(_discard_launch)
        else:
            _dispose_worker(active)

    def _worker_spec(self, db, run, account):
        plan = (run.config_snapshot or {}).get("plan")
        pending = None
        if run.task_id == "redeem_codes" or any(
            m["kind"] == "redeem" and m.get("enabled", True) for m in (plan or {}).get("modules", [])
        ):
            pending = pending_redeem_codes(db, account.id, retry_failed=run.params.get("retry_failed", False))
            if run.task_id == "redeem_codes" and run.params.get("only_code") is not None:
                # Filter the final snapshot after queueing. If the selected code
                # disappeared, never fall back to the rest of the catalog.
                pending = [row for row in pending if row["code"] == run.params["only_code"]]
            if not pending and run.task_id == "redeem_codes":
                from cloud_nte.game.modules.daily.redeem import NO_CODES

                self.finish(db, run, {"status": "skipped", "message": NO_CODES, "verified": True})
                return
        spec = {
            "run_id": run.id,
            "artifacts": str(self.settings.data_dir / "artifacts"),
            "task_id": run.task_id,
            "params": run.params,
            "expected_uid": account.expected_uid,
            "protagonist_name": account.protagonist_name,
            "remote_catalog": str(self.settings.data_dir / "remote-catalog"),
            "login_phone": account.login_phone,
            "routine_config": (run.config_snapshot or {}).get(
                "routine", account.routine_config or {}
            ),
            "plan_config": plan,
            "pending_redeem_codes": pending,
            "chrome": str(self.settings.chrome_path),
            "runtime": str(self.settings.runtime_dir),
            "vision_settings": {
                "ocr_profile": self.settings.ocr_profile,
                "title_timeout_seconds": self.settings.title_timeout_seconds,
                "world_load_timeout_seconds": self.settings.world_load_timeout_seconds,
            },
            "profile": str(self.settings.data_dir / "profiles" / account.id),
            "headless": not run.params.get("headed", False)
            if run.task_id == "login"
            else self.settings.headless,
        }
        if "diagnostics" not in (run.config_snapshot or {}):
            run.config_snapshot = {
                **(run.config_snapshot or {}),
                "diagnostics": read_preferences(db).model_dump(),
            }
        spec["diagnostics"] = run.config_snapshot["diagnostics"]
        if run.task_id == "login":
            # Login never consumes daily game history, vision keys or reward ledgers.
            return spec
        from cloud_nte.core.models import AccountAutomation, BagelDay, CloudReceipt
        from cloud_nte.planning.routine import RoutineConfig
        from cloud_nte.web.account_activity import activity_summary, game_day, witch_claims
        from cloud_nte.web.system_settings import read_vision_llm

        if plan and any(m["kind"] in {"auction", "volleyball"} for m in plan["modules"]):
            from cloud_nte.planning.plans import PlanInput, effective_timeout_seconds

            body = PlanInput.from_stored(plan)
            configured = run.params["timeout_seconds"]
            effective = effective_timeout_seconds(
                body, configured, game_day(time.time(), body.defaults).isoweekday()
            )
            if effective > configured:
                # Keep the original request valid for editing and retrying. The worker and
                # its watchdog share this per-run limit, even above the input field's max.
                spec["effective_timeout_seconds"] = effective
                self.event(db, run.id, f"按挂机时长自动放宽，本次任务保护上限为 {effective // 60} 分钟",
                           details={"effective_timeout_seconds": effective,
                                    "configured_timeout_seconds": configured})
        spec["vision_llm"] = read_vision_llm(db)
        activity = activity_summary(db, account)
        spec["account_state"] = {r["resource"]: r for r in activity["resources"]}
        defaults = (account.week_settings or {}).get("module_defaults", {})
        spec["account_state"]["volleyball_players"] = defaults.get("volleyball", {}).get("volleyball", {}).get("players", [])
        week = activity["weeks"][0]
        spec["account_state"]["weekly_receipts"] = {
            week["week_start"]: week["totals"]["weekly_claims"]
        }
        for key, name in (("reward_submission", "pending_reward"), ("owner_reward_submission", "pending_owner_reward")):
            submission = db.scalar(select(RunEvent.details[key]).join(Run).where(
                Run.account_id == account.id,
                RunEvent.details["account_uid"].as_string() == account.expected_uid,
                RunEvent.details[key].as_string().is_not(None),
            ).order_by(RunEvent.id.desc()).limit(1))
            if submission and submission.get("pending"):
                spec["account_state"][name] = submission
        spec["account_state"]["witch_claims"] = witch_claims(
            db, account, RoutineConfig.model_validate(spec["routine_config"])
        )
        account_config = RoutineConfig.model_validate(spec["routine_config"])
        day = game_day(time.time(), account_config).isoformat()
        bagel_day = db.get(BagelDay, (account.id, account.expected_uid, day)) if account.expected_uid else None
        spec["account_state"]["bagel"] = {day: bagel_day.progress} if bagel_day else {}
        spec["account_state"]["bagel_clock"] = account_config.model_dump(include={"timezone", "refresh_hour"})

        automation = db.get(AccountAutomation, account.id)
        spec["account_state"]["party_recovery"] = automation.recovery if automation else {}
        spec["account_state"]["heist_camera"] = automation.heist_camera if automation else {}
        from cloud_nte.game.modules.overworld.overworld_progress import (
            encounter_rates,
            periods,
            read_periods,
        )

        route_defaults = (spec.get("plan_config") or {}).get("defaults") or spec["routine_config"]
        route_periods = periods(RoutineConfig.model_validate(route_defaults))
        spec["account_state"]["overworld"] = read_periods(
            db, account.id, account.expected_uid, route_periods)
        v2_periods = (
            f"v2:{route_periods[0].removeprefix('day:')}",
            f"v2:{route_periods[1].removeprefix('week:')}",
        )
        spec["account_state"]["overworld_v2"] = read_periods(
            db, account.id, account.expected_uid, v2_periods)
        spec["account_state"]["overworld_rates"] = encounter_rates(
            db, account.id, account.expected_uid, route_periods[0])
        spec["account_state"]["cloud_receipts"] = {
            row.receipt_id: {"state": row.state, **row.details}
            for row in db.scalars(select(CloudReceipt).where(CloudReceipt.account_id == account.id))
        }
        return spec

    @staticmethod
    def _start_error(exc, stage):
        return {"status": "failed", "code": "worker_start",
                "message": f"{stage}失败（{error_label(exc)}），请检查运行环境与权限"}

    def _start_worker(self, db, run, account, now):
        # DELETE can win after the scheduler read the queue. Only a successful
        # claim may create a process or write events for this run.
        claimed = db.execute(
            update(Run)
            .where(Run.id == run.id, Run.status == "queued", ~Run.cancel_requested)
            .values(status="running", started_at=now)
        )
        if claimed.rowcount != 1:
            return
        try:
            spec = self._worker_spec(db, run, account)
            if spec is None:
                return
            launch = WorkerLaunch()
            threading.Thread(target=launch.run, args=(self.target, spec),
                             name=f"spawn-{run.id[:8]}", daemon=True).start()
        except Exception as exc:
            self.finish(db, run, self._start_error(exc, "准备执行任务"))
            return
        self.metrics = {}
        active = {
            "run_id": run.id,
            "account_id": account.id,
            "task_id": run.task_id,
            "expected_uid": account.expected_uid,
            "metrics": {},
            "launch": launch,
            "startup_deadline": time.monotonic() + SPAWN_TIMEOUT,
            "stop_at": None,
            "deadline": now + spec.get("effective_timeout_seconds", run.params.get("timeout_seconds", 600)) + 15,
        }
        self.workers[run.id] = active
        # The launch gate stays closed until a subsequent tick sees the committed row.
        db_event.listen(db, "after_rollback", lambda _: self._close_worker(active), once=True)
        self.event(db, run.id, "正在启动执行进程")

    def send_control(self, run_id: str, command: dict) -> bool:
        active = self.workers.get(run_id)
        if active is None or "commands" not in active:
            return False
        try:
            active["commands"].put_nowait(command)
            return True
        except (queue.Full, OSError, EOFError, ValueError):
            return False

    @staticmethod
    def kill_tree(process):
        if not process.is_alive():
            return
        try:
            parent = psutil.Process(process.pid)
            children = parent.children(recursive=True)
            for child in reversed(children):
                try:
                    child.kill()
                except psutil.Error:
                    pass
            parent.kill()
        except psutil.Error:
            pass

    async def stop(self):
        self.stopping = True
        if self.scheduler.running:
            self.scheduler.shutdown(wait=False)
        await self.inspection.shutdown()
        async with self.maintenance_lock:
            pass
        async with self.tick_lock:
            workers = list(self.workers.values())
            for active in workers:
                if "launch" not in active:
                    active["cancel"].set()
            async def finish_worker(active):
                if "launch" in active:
                    with self.sessions.begin() as db:
                        run = db.get(Run, active["run_id"])
                        if run is not None:
                            self.finish(db, run, {
                                "status": "interrupted", "message": "服务正在关闭，已中止启动执行进程",
                            })
                    self._close_worker(active)
                    return
                # Drain business receipts while cleanup runs; do not block a full event queue.
                deadline = time.monotonic() + 8
                while active["process"].is_alive() and time.monotonic() < deadline:
                    with self.sessions.begin() as db:
                        self.drain_events(db, db.get(Run, active["run_id"]), active)
                    if active.get("cleanup_grace") == 90:
                        deadline = max(deadline, shutdown_started + 90)
                    await asyncio.sleep(0.1)
                self.kill_tree(active["process"])
                await asyncio.to_thread(active["process"].join, 0.5)
                with self.sessions.begin() as db:
                    run = db.get(Run, active["run_id"])
                    self.drain_events(db, run, active)
                    self.finish(db, run, {**active.get("result", {}), "status": "interrupted",
                                         "message": "服务正在关闭，任务已中断"})
                self._close_worker(active)
            shutdown_started = time.monotonic()
            await asyncio.gather(*(finish_worker(w) for w in workers))
