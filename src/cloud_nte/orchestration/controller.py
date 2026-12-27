import asyncio
import logging
import math
import multiprocessing as mp
import os
import queue
import time
from copy import deepcopy
from datetime import datetime
from zoneinfo import ZoneInfo

import psutil
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from pydantic import ValidationError
from sqlalchemy import delete, select
from sqlalchemy import event as db_event

from cloud_nte.core.models import (
    Account,
    AccountRedeemCodeState,
    RemoteRedeemCode,
    Run,
    RunEvent,
    Schedule,
)
from cloud_nte.core.process_guard import ProcessGuard, isolated_worker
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
from cloud_nte.orchestration.worker import worker_main
from cloud_nte.taygedo.service import Service as TaygedoService
from cloud_nte.web.cloud_queue import QUEUE_EVENT
from cloud_nte.web.redeem import code_state, pending_redeem_codes

ACTIVE = ("queued", "running")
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


class Controller:
    def __init__(self, settings, sessions, target=worker_main):
        self.settings, self.sessions, self.target = settings, sessions, target
        self.scheduler = AsyncIOScheduler(timezone=settings.timezone)
        self.taygedo = TaygedoService(sessions, settings.data_dir)
        self.workers = {}
        self.tick_lock = asyncio.Lock()
        self.inspection = InspectionManager(self)
        self.maintenance_lock = asyncio.Lock()
        self.last_cleanup = 0.0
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
        self.recover()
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
            if not explicit_timeout:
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
            if event["type"] in {"automation_state", "redeem_outcome"}:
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
                    details = event["details"]
                    self.event(
                        db, run.id, "领奖待核对" if details["pending"] else "实际领奖回执已核对",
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
            else:
                message = (event.get("message") or "").strip()
                details = event.get("details") or {}
                if save_logs and (message or details):
                    self.event(db, run.id, message, event.get("level", "info"), details)

    async def tick(self):
        async with self.tick_lock:
            now = time.time()
            if now - self.last_cleanup >= 3600:
                await self.cleanup_expired()
                self.last_cleanup = now
            with self.sessions.begin() as db:
                self.schedules_due(db, now)
                for active in list(self.workers.values()):
                    run = db.get(Run, active["run_id"])
                    self.drain_events(db, run, active)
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
                                "code": "worker_exit", "message": "执行进程退出，资源已回收",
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
                    self._start_worker(db, run, account, now)

    def _close_worker(self, active):
        active["guard"].close()
        active["process"].join(timeout=0)
        for channel in (active["events"], active["commands"], *active.get("preview_channels", ())):
            channel.close()
            channel.cancel_join_thread()
        self.workers.pop(active["run_id"], None)
        self.metric_states.pop(active["run_id"], None)

    def _start_worker(self, db, run, account, now):
        now = time.time()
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
        context = mp.get_context("spawn")
        events, commands, cancel = context.Queue(64), context.Queue(64), context.Event()
        preview_channels = (context.Queue(1), context.Queue(1))
        spec = {
            "preview_channels": preview_channels,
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
        from cloud_nte.core.models import AccountAutomation, BagelDay, CloudReceipt
        from cloud_nte.planning.routine import RoutineConfig
        from cloud_nte.web.account_activity import activity_summary, game_day, witch_claims
        from cloud_nte.web.system_settings import read_vision_llm

        if "diagnostics" not in (run.config_snapshot or {}):
            run.config_snapshot = {
                **(run.config_snapshot or {}),
                "diagnostics": read_preferences(db).model_dump(),
            }
        spec["diagnostics"] = run.config_snapshot["diagnostics"]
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
        gate = context.Event()
        process = context.Process(
            target=isolated_worker,
            args=(self.target, os.getpid(), gate, spec, events, commands, cancel),
        )
        try:
            process.start()
            guard = ProcessGuard(process.pid)
            gate.set()
        except Exception:
            self.kill_tree(process)
            if process.pid:
                process.join(timeout=2)
            for channel in (events, commands, *preview_channels):
                channel.close()
                channel.cancel_join_thread()
            self.finish(db, run, {"status": "failed", "message": "无法启动执行进程"})
            return
        run.status, run.started_at = "running", now
        self.metrics = {}
        self.workers[run.id] = {
            "run_id": run.id,
            "account_id": account.id,
            "task_id": run.task_id,
            "expected_uid": account.expected_uid,
            "metrics": {},
            "process": process,
            "guard": guard,
            "gate": gate,  # Keep the named semaphore alive until spawn has loaded it.
            "events": events,
            "commands": commands,
            "preview_channels": preview_channels,
            "cancel": cancel,
            "stop_at": None,
            "deadline": now + run.params.get("timeout_seconds", 600) + 15,
        }
        self.event(db, run.id, "执行进程已启动")

    def send_control(self, run_id: str, command: dict) -> bool:
        active = self.workers.get(run_id)
        if active is None:
            return False
        try:
            active["commands"].put_nowait(command)
            return True
        except queue.Full:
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
        if self.scheduler.running:
            self.scheduler.shutdown(wait=False)
        await self.inspection.shutdown()
        async with self.maintenance_lock:
            pass
        async with self.tick_lock:
            workers = list(self.workers.values())
            for active in workers:
                active["cancel"].set()
            async def finish_worker(active):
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
