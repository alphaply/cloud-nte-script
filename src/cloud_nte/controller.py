import asyncio
import math
import multiprocessing as mp
import os
import queue
import re
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import psutil
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from pydantic import ValidationError
from sqlalchemy import delete, select

from cloud_nte.cloud_queue import QUEUE_EVENT
from cloud_nte.models import Account, Run, RunEvent, Schedule
from cloud_nte.process_guard import ProcessGuard, isolated_worker
from cloud_nte.progress import recover_progress
from cloud_nte.tasks import TASKS, validate_task
from cloud_nte.worker import worker_main

ACTIVE = ("queued", "running")
TERMINAL = {"succeeded", "skipped", "failed", "cancelled", "interrupted", "waiting_login"}


class BusyError(ValueError):
    def __init__(self, run_id: str):
        self.run_id = run_id
        super().__init__("该账号已有排队或运行中的任务")


def next_occurrence(cron: str, timezone: str, now: float) -> float:
    zone = ZoneInfo(timezone)
    trigger = CronTrigger.from_crontab(cron, timezone=zone)
    stamp = trigger.get_next_fire_time(None, datetime.fromtimestamp(now + 0.001, zone))
    return stamp.timestamp()


class Controller:
    def __init__(self, settings, sessions, target=worker_main):
        self.settings, self.sessions, self.target = settings, sessions, target
        self.scheduler = AsyncIOScheduler(timezone=settings.timezone)
        self.active = None
        self.tick_lock = asyncio.Lock()
        self.latest_frame = None
        self.frame_sequence = 0
        self.metrics = {}
        self.metric_run_id = None
        self.metric_summary = {}
        self.metric_log_at = None
        self.control_owner: str | None = None
        self.last_cleanup = 0.0

    def event(self, db, run_id, message, level="info", details=None):
        db.add(RunEvent(run_id=run_id, message=message, level=level, details=details or {}))

    def record_metrics(self, db, run_id, details):
        if self.metric_run_id != run_id:
            self.metric_run_id = run_id
            self.metric_summary = {"sample_count": 0, "latest": {}, "summary": {}}
            self.metric_log_at = None
        snapshot = self.metric_summary
        snapshot["sample_count"] += 1
        snapshot["observed_at"] = time.time()
        snapshot["latest"].update(details)
        self.metrics.update(details)
        for key in ("tree_cpu_percent", "tree_rss_mb", "screenshot_ms", "ocr_ms"):
            value = details.get(key)
            if type(value) not in (int, float) or not math.isfinite(value):
                continue
            item = snapshot["summary"].setdefault(key, {"count": 0, "mean": 0, "max": value})
            item["count"] += 1
            item["mean"] += (value - item["mean"]) / item["count"]
            item["max"] = max(item["max"], value)
        self.persist_metrics(db, run_id)

    def persist_metrics(self, db, run_id, *, force=False):
        if self.metric_run_id != run_id or not self.metric_summary:
            return
        now = time.monotonic()
        if not force and self.metric_log_at is not None and now - self.metric_log_at < 10:
            return
        # Store a snapshot, not a reference to the dictionary updated by the next frame.
        from copy import deepcopy

        self.event(
            db, run_id, "运行诊断摘要", "debug", {"runtime_metrics": deepcopy(self.metric_summary)}
        )
        self.metric_log_at = now

    def recover(self):
        with self.sessions.begin() as db:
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
        self.scheduler.start()

    def enqueue(self, db, account_id, task_id, params, source="manual", dedupe_key=None):
        account = db.get(Account, account_id)
        if not account:
            raise ValueError("账号不存在")
        if not account.enabled:
            raise ValueError("账号已停用")
        params = validate_task(task_id, params)
        existing = db.scalar(
            select(Run).where(Run.account_id == account_id, Run.status.in_(ACTIVE))
        )
        if existing:
            raise BusyError(existing.id)
        if dedupe_key and (existing := db.scalar(select(Run).where(Run.dedupe_key == dedupe_key))):
            return existing
        run = Run(
            account_id=account_id,
            task_id=task_id,
            params=params,
            source=source,
            dedupe_key=dedupe_key,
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
        self.event(db, run.id, "已请求取消任务")

    def schedules_due(self, db, now):
        for schedule in db.scalars(
            select(Schedule).where(Schedule.enabled.is_(True), Schedule.next_run_at <= now)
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
                )
            except ValueError:
                pass  # Disabled or already busy: next occurrence remains scheduled.

    def finish(self, db, run, result):
        status = result.get("status", "failed")
        if status not in TERMINAL:
            status = "failed"
        if run.cancel_requested:
            status = "cancelled"
        self.persist_metrics(db, run.id, force=True)
        run.status, run.result, run.finished_at = (
            status,
            recover_progress(db, run.id, result),
            time.time(),
        )
        account = db.get(Account, run.account_id)
        if status == "waiting_login":
            account.auth_status = "required"
        elif status == "succeeded":
            if run.task_id == "login" and result.get("identity"):
                account.expected_uid = account.expected_uid or result["identity"]
            account.auth_status = "ready"
        self.event(
            db,
            run.id,
            result.get("message", "任务结束"),
            "error" if status == "failed" else "info",
            {"status": status},
        )

    def drain_events(self, db, run, active):
        # This also runs during shutdown: receipts can arrive after the last
        # scheduler tick while the worker is releasing browser resources.
        for _ in range(100):
            try:
                event = active["events"].get_nowait()
            except queue.Empty:
                break
            if event["type"] == "frame":
                self.latest_frame = event
                self.frame_sequence += 1
            elif event["type"] == "metric":
                self.record_metrics(db, run.id, event["details"])
            elif event["type"] == "task_phase":
                self.metrics["task_phase"] = {"message": event["message"], **event["details"]}
                self.event(db, run.id, event["message"], details={"task_phase": event["details"]})
            elif event["type"] == "cloud_queue":
                self.metrics["cloud_queue"] = event["details"]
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
                from cloud_nte.schemas import ResourceObservation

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
                self.event(db, run.id, label, details={event["type"]: event["details"]})
            elif event["type"] == "combat_event":
                self.event(db, run.id, event["message"], details={"combat_event": event["details"]})
            elif event["type"] in {"target_skipped", "plan_fallback"}:
                label = (
                    "目标不可用，已跳过"
                    if event["type"] == "target_skipped"
                    else "已切换配置的备用计划"
                )
                self.event(db, run.id, label, details={event["type"]: event["details"]})
            elif event["type"] == "result":
                active["result"] = event["result"]
            else:
                self.event(db, run.id, event.get("message", ""), event.get("level", "info"))

    async def tick(self):
        async with self.tick_lock:
            now = time.time()
            with self.sessions.begin() as db:
                self.schedules_due(db, now)
                if now - self.last_cleanup > 3600:
                    cutoff = now - self.settings.log_retention_days * 86400
                    terminal_runs = select(Run.id).where(Run.status.not_in(ACTIVE))
                    db.execute(
                        delete(RunEvent).where(
                            RunEvent.created_at < cutoff,
                            RunEvent.run_id.in_(terminal_runs),
                            RunEvent.details["step"].as_string().is_(None),
                            RunEvent.details["account_observation"].as_string().is_(None),
                        )
                    )
                    self.last_cleanup = now
                    for artifact in (self.settings.data_dir / "artifacts").glob("*.png"):
                        if (
                            re.fullmatch(
                                r"[0-9a-f]{32}(?:_[a-z0-9_]{1,60})?\.png",
                                artifact.name,
                            )
                            and not artifact.is_symlink()
                            and artifact.stat().st_mtime < cutoff
                        ):
                            artifact.unlink(missing_ok=True)
                if self.active:
                    active = self.active
                    run = db.get(Run, active["run_id"])
                    # Queue feeder can lag process exit. Drain once more on next tick.
                    self.drain_events(db, run, active)
                    if run.cancel_requested or now > active["deadline"]:
                        active["cancel"].set()
                        active["stop_at"] = active["stop_at"] or now
                    if active["stop_at"] and now - active["stop_at"] > 10:
                        self.kill_tree(active["process"])
                    if not active["process"].is_alive():
                        active["exited_at"] = active.get("exited_at") or now
                        if now - active["exited_at"] >= 0.5:
                            result = active.get("result") or {
                                "status": "cancelled" if run.cancel_requested else "failed",
                                "code": "worker_exit",
                                "message": "执行进程退出，资源已回收",
                            }
                            self.finish(db, run, result)
                            active["guard"].close()
                            active["process"].join(timeout=0)
                            for channel in (active["events"], active["commands"]):
                                channel.close()
                                channel.cancel_join_thread()
                            self.active = self.latest_frame = None
                            self.control_owner = None
                    return
                run = db.scalar(select(Run).where(Run.status == "queued").order_by(Run.created_at))
                if not run:
                    return
                account = db.get(Account, run.account_id)
                if not account.enabled:
                    self.finish(db, run, {"status": "skipped", "message": "账号已停用"})
                    return
                if run.task_id != "login" and account.auth_status == "required":
                    self.finish(db, run, {"status": "waiting_login", "message": "账号需要重新登录"})
                    return
                context = mp.get_context("spawn")
                events, commands, cancel = context.Queue(64), context.Queue(64), context.Event()
                spec = {
                    "run_id": run.id,
                    "artifacts": str(self.settings.data_dir / "artifacts"),
                    "task_id": run.task_id,
                    "params": run.params,
                    "expected_uid": account.expected_uid,
                    "login_phone": account.login_phone,
                    "routine_config": account.routine_config or {},
                    "chrome": str(self.settings.chrome_path),
                    "profile": str(self.settings.data_dir / "profiles" / account.id),
                    "headless": not run.params.get("headed", False)
                    if run.task_id == "login"
                    else self.settings.headless,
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
                    for channel in (events, commands):
                        channel.close()
                        channel.cancel_join_thread()
                    self.finish(db, run, {"status": "failed", "message": "无法启动执行进程"})
                    return
                run.status, run.started_at = "running", now
                self.metrics = {}
                self.active = {
                    "run_id": run.id,
                    "process": process,
                    "guard": guard,
                    "gate": gate,  # Keep the named semaphore alive until spawn has loaded it.
                    "events": events,
                    "commands": commands,
                    "cancel": cancel,
                    "stop_at": None,
                    "deadline": now + run.params.get("timeout_seconds", 600) + 15,
                }
                self.event(db, run.id, "执行进程已启动")

    def send_control(self, run_id: str, command: dict) -> bool:
        if not self.active or self.active["run_id"] != run_id:
            return False
        try:
            self.active["commands"].put_nowait(command)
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
        async with self.tick_lock:
            if self.active:
                active = self.active
                active["cancel"].set()
                await asyncio.to_thread(active["process"].join, 8)
                self.kill_tree(active["process"])
                active["guard"].close()
                with self.sessions.begin() as db:
                    run = db.get(Run, active["run_id"])
                    self.drain_events(db, run, active)
                    self.finish(
                        db,
                        run,
                        {
                            **active.get("result", {}),
                            "status": "interrupted",
                            "message": "服务正在关闭，任务已中断",
                        },
                    )
                for channel in (active["events"], active["commands"]):
                    channel.close()
                    channel.cancel_join_thread()
                self.active = None
