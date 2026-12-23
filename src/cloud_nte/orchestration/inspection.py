"""One isolated developer session under the existing WebUI controller lock."""

import asyncio
import contextlib
import multiprocessing as mp
import os
import runpy
import secrets
import sys
import time
from dataclasses import dataclass

from sqlalchemy import or_, select

from cloud_nte.core.config import bundle_root
from cloud_nte.core.models import Account, Run
from cloud_nte.core.process_guard import ProcessGuard, isolated_worker


class ConsoleConflict(ValueError):
    """An account or the developer console is already reserved."""


class HostedSession:
    """Only a spawned worker can receive this channel. It is never a CLI option."""

    def __init__(self, spec, events):
        self.spec = spec
        self.events = events
        self.origin = spec["origin"]
        self.viewer = None
        self.finishing = False

    def attached(self, viewer):
        self.viewer = viewer
        self.events.send(
            ("attached", viewer.server.server_port, viewer.control_prefix, viewer.prefix)
        )

    def budget(self, seconds):
        self.events.send(("budget", None if seconds is None else time.time() + seconds))

    def ready(self):
        self.events.send(("ready",))


def inspection_worker(spec, events, cancel):
    from cloud_nte.runtime.browser import TaskError

    hosted = HostedSession(spec, events)
    scripts = bundle_root() / "scripts"

    async def run():
        sys.path.insert(0, str(scripts))
        entry = runpy.run_path(str(scripts / "inspect_game_ui.py"))
        args = entry["parse_args"](
            [
                "--data-dir",
                spec["data_dir"],
                "--account-id",
                spec["account_id"],
                *(["--seconds", str(spec["seconds"])] if spec["seconds"] is not None else []),
                "--control-url-only",
            ]
        )
        if cancel.is_set():
            return
        work = asyncio.create_task(entry["inspect"](args, hosted=hosted))
        while not work.done():
            viewer = hosted.viewer
            if not hosted.finishing and (
                cancel.is_set() or (viewer and not viewer.closed and viewer.control.quit_requested)
            ):
                events.send(("closing",))
                if viewer and not viewer.closed:
                    await viewer.control.stop()
                # Before the command loop starts, quit cannot be consumed by the
                # loop. Cancel the pending login/queue and let its finally run.
                if not hosted.finishing and (not viewer or not viewer.closed):
                    work.cancel()
                break
            await asyncio.wait({work}, timeout=0.2)
        with contextlib.suppress(asyncio.CancelledError):
            await work

    try:
        # The standalone command prints URLs, UID-bearing events and observations.
        # Do not put them in the management service's stdout or Docker logs.
        with open(os.devnull, "w") as silent, contextlib.redirect_stdout(silent):
            asyncio.run(run())
    except TaskError as exc:
        if not cancel.is_set():
            events.send(("error", exc.code, exc.status == "waiting_login"))
    except (Exception, SystemExit):
        if not cancel.is_set():
            events.send(("error", "startup_failed", False))
    finally:
        events.close()


@dataclass
class Reservation:
    id: str
    account_id: str
    uid: str
    started_at: float
    expires_at: float | None
    phase: str = "starting"
    port: int = 0
    control: str = ""
    readonly: str = ""
    stop_at: float = 0

    def matches(self, account):
        return account.id == self.account_id or bool(self.uid and self.uid == account.expected_uid)


class InspectionManager:
    def __init__(self, controller):
        self.controller = controller
        self.target = inspection_worker
        self.active: Reservation | None = None
        self.failure = None
        self._monitor = self._cancel = None
        self.closing = False

    def owns(self, account):
        return bool(self.active and account and self.active.matches(account))

    def status(self, *, include_link=True):
        session = self.active
        if not session:
            return self.failure or {"phase": "idle"}
        info = dict(
            phase=session.phase,
            account_id=session.account_id,
            id=session.id,
            started_at=session.started_at,
            expires_at=session.expires_at,
        )
        if include_link and session.port and session.phase not in {"stopping", "failed"}:
            info["console_url"] = session.control
        return info

    async def start(self, account_id, minutes, origin):
        ctl = self.controller
        # Tick starts workers under tick_lock. Cleanup and standalone inspection
        # files may only be touched by one process at a time.
        async with ctl.tick_lock, ctl.maintenance_lock:
            if self.closing or self.active:
                raise ConsoleConflict("诊断台已在使用中，请打开已有页面或先结束诊断")
            with ctl.sessions() as db:
                account = db.get(Account, account_id)
                if account is None or not account.enabled:
                    raise ValueError("请先在工作台启用该账号")
                if account.auth_status != "ready" or not account.expected_uid:
                    raise ConsoleConflict("请先在工作台登录并绑定游戏账号")
                busy = db.scalar(
                    select(Run.id)
                    .join(Account)
                    .where(
                        Run.status.in_(("queued", "running")),
                        or_(Account.id == account.id, Account.expected_uid == account.expected_uid),
                    )
                    .limit(1)
                )
                if busy or any(
                    w.get("account_id") == account.id
                    or w.get("expected_uid") == account.expected_uid
                    for w in ctl.workers.values()
                ):
                    raise ConsoleConflict("该账号或相同 UID 正在排队或运行任务，请等待完成")
                now = time.time()
                seconds = None if minutes is None else minutes * 60
                session = Reservation(
                    secrets.token_hex(12),
                    account.id,
                    account.expected_uid,
                    now,
                    None if seconds is None else now + seconds,
                )
            settings = ctl.settings
            spec = dict(
                account_id=account_id,
                data_dir=str(settings.data_dir.resolve()),
                runtime_dir=str(settings.runtime_dir.resolve()),
                seconds=seconds,
                ocr_profile=settings.ocr_profile,
                title_timeout_seconds=settings.title_timeout_seconds,
                world_load_timeout_seconds=settings.world_load_timeout_seconds,
                origin=origin,
            )
            ctx = mp.get_context("spawn")
            gate, cancel = ctx.Event(), ctx.Event()
            events, sender = ctx.Pipe(duplex=False)
            process = ctx.Process(
                target=isolated_worker,
                name="CloudNTE-Console",
                args=(self.target, os.getpid(), gate, spec, sender, cancel),
            )
            self.active, self._cancel, self.failure = session, cancel, None
            guard = None
            try:
                process.start()
                guard = ProcessGuard(process.pid)
                gate.set()
                self._monitor = asyncio.create_task(
                    self._watch(session, process, guard, events, gate)
                )
            except Exception:
                if process.pid:
                    ctl.kill_tree(process)
                    process.join(timeout=2)
                if guard:
                    guard.close()
                events.close()
                self.active = None
                raise ValueError("无法启动独立诊断进程，请检查运行环境") from None
            finally:
                sender.close()
            return self.status()

    def stop(self, session_id):
        current = self.active
        if not current or current.id != session_id:
            raise ConsoleConflict("这次诊断已结束，请刷新后核对当前会话")
        if not current.stop_at:
            current.stop_at = time.monotonic()
            current.phase = "stopping"
            self._cancel.set()
        return self.status()

    def _event(self, session, event):
        kind, *fields = event
        if session.stop_at:
            return
        if kind == "attached":
            session.port, session.control, session.readonly = fields
            session.phase = "connecting"
        elif kind == "budget":
            session.expires_at = fields[0]
        elif kind == "ready":
            session.phase = "ready"
        elif kind == "closing":
            session.phase = "stopping"
            session.stop_at = time.monotonic()
        elif kind == "error":
            code, login = fields
            message = {
                "insufficient_time": "云游戏可用时长不足，请先核对余额",
                "account_in_use": "账号在其他设备使用，诊断已停止",
                "provider_notice": "云游戏出现服务提示，请核对账号与节点",
                "inspection_pause_unconfirmed": "未能确认手机菜单，诊断已结束，请核对游戏画面",
                "inspection_pause_lost": "等待期间手机菜单已关闭，诊断已结束",
                "inspection_pause_unsafe": "仍在战斗，无法确认安全停留位置",
                "startup_failed": "诊断启动失败，请检查浏览器、识别资源和诊断组件",
            }.get(code, "诊断中断，请核对云游戏连接、可用时长及账号状态")
            if login:
                message = "登录已失效或账号不匹配，请回工作台重新登录"
                with self.controller.sessions.begin() as db:
                    account = db.get(Account, session.account_id)
                    if account and account.expected_uid == session.uid:
                        account.auth_status = "required"
            self.failure = dict(phase="failed", account_id=session.account_id, message=message)
            session.phase = "stopping"

    async def _watch(self, session, process, guard, events, gate):
        # Keep the named semaphore alive until spawn has unpickled the worker.
        try:
            while True:
                alive = process.is_alive()
                with contextlib.suppress(EOFError):
                    while events.poll():
                        self._event(session, events.recv())
                if not alive:
                    break
                if session.stop_at and time.monotonic() - session.stop_at > 20:
                    self.controller.kill_tree(process)
                await asyncio.sleep(0.15)
            if process.exitcode and not session.stop_at and not self.failure:
                self.failure = dict(
                    phase="failed",
                    account_id=session.account_id,
                    message="诊断进程意外退出，已释放账号",
                )
        finally:
            events.close()
            guard.close()
            await asyncio.to_thread(process.join, 2)
            if not process.is_alive():
                process.close()
            self.active = None
            self._cancel = None

    async def shutdown(self):
        self.closing = True
        if self.active:
            self.stop(self.active.id)
        if self._monitor:
            await self._monitor
