"""Desktop-only control pipe. No remote route can shut down the host or access native APIs."""

import asyncio
import contextlib
import json
import os
import queue
import socket
import sys
import threading
import time
from pathlib import Path

import httpx
import psutil
import uvicorn
from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse
from launcher import IMPORT, UPDATE, emit
from migration import activate, stage
from sqlalchemy import select
from updates import shell_update

from cloud_nte import __version__
from cloud_nte.core.config import Settings
from cloud_nte.core.models import Run
from cloud_nte.updater.apply import run_pending_self_check
from cloud_nte.updater.models import UpdateApplyResponse
from cloud_nte.updater.service import UpdaterService
from cloud_nte.web.api import create_app
from cloud_nte.web.updater_routes import update_busy_reason


def listen(settings):
    # Bind first and give uvicorn that same socket. Never attach to an existing service.
    host = "127.0.0.1"
    if settings.host == "0.0.0.0":
        if not (settings.auth_password or settings.auth_token):
            raise ValueError("局域网访问需要显式配置管理密码或令牌")
        settings.auth_enabled = True
        host = settings.host
    settings.host = host
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if os.name == "nt":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((host, settings.port))
        except OSError:
            sock.bind((host, 0))
        settings.port = sock.getsockname()[1]
        sock.listen(128)
        sock.setblocking(False)
        return sock
    except BaseException:
        sock.close()
        raise


def read_controls(commands):
    # A raw pipe read avoids holding a buffered stdin lock at interpreter shutdown.
    pending = b""
    try:
        while chunk := os.read(sys.stdin.fileno(), 1024):
            lines = (pending + chunk).split(b"\n")
            pending = lines.pop()[:131072]
            for line in lines:
                commands.put(line.strip().decode("utf-8", "replace"))
    except OSError:
        pass
    commands.put("parent-gone")


def stop_owned(processes):
    for proc in processes:
        with contextlib.suppress(psutil.Error):
            proc.terminate()
    _, survivors = psutil.wait_procs(processes, timeout=3)
    for proc in survivors:
        with contextlib.suppress(psutil.Error):
            proc.kill()
    psutil.wait_procs(survivors, timeout=2)


class DesktopSession:
    def __init__(self, runtime, app, server):
        self.runtime = runtime
        self.app = app
        self.server = server
        self.commands = queue.SimpleQueue()
        self.writes = asyncio.Lock()
        self.intent = None
        self.import_source = None
        self.checking = None
        self.draining = False
        self.children = []
        self.last_status = ""
        self.pending = os.getenv("CLOUD_NTE_DESKTOP_PENDING")
        self.force_quit = False
        # The native shell always owns the original data root. An imported database
        # may be in data-<uuid> instead. Never copy the marker into an import slot.
        home = os.getenv("CLOUD_NTE_DESKTOP_IMPORT_HOME")
        root = Path(home) / "data" if home else app.state.settings.data_dir
        self.force_marker = root / ".force-quit"
        self.start_scheduler = (
            self.pending or self.force_marker.is_file()
        ) and app.state.settings.scheduler_enabled
        if self.start_scheduler:
            # Complete recovery and import checks before allowing any dispatch.
            app.state.settings.scheduler_enabled = False
        self.updater = UpdaterService(runtime.app, app.state.settings.data_dir)
        if not runtime.dev:
            app.state.desktop_runtime = getattr(runtime, "work", None)
        app.state.updater_service = self.updater
        app.state.request_desktop_update = self.queue_update
        app.middleware("http")(self.guard)

    async def guard(self, request: Request, call_next):
        if request.method in ("GET", "HEAD", "OPTIONS"):
            return await call_next(request)
        async with self.writes:
            if self.draining or self.pending or self.force_quit:
                return JSONResponse({"detail": "正在退出或升级，暂不接受新任务"}, status_code=503)
            return await call_next(request)

    def busy(self):
        return bool(self.app.state.controller.taygedo.active or update_busy_reason(self.app))

    def queue_update(self, updater):
        if self.runtime.dev or updater.mode != "zip":
            raise HTTPException(409, "开发模式请在源码仓库中手动更新")
        self.commands.put("apply")
        return UpdateApplyResponse(
            ok=True,
            action="queued",
            mode="zip",
            previous_version=__version__,
            message="已安排轻量更新。任务和诊断台空闲后，桌面应用会自动重启本地服务。",
        )

    async def check(self):
        try:
            status, shell = await asyncio.gather(
                asyncio.to_thread(self.updater.check_for_update), asyncio.to_thread(shell_update)
            )
            if shell:
                emit("shell", message=shell)
            if status.last_check_error:
                emit("problem", message="更新源暂时不可用，已保留当前版本。")
            elif status.has_update and status.can_apply and not self.runtime.dev:
                emit(
                    "available",
                    message=f"发现新版本 v{status.latest_version}。任务完成后安装轻量更新并重启本地服务？",
                )
            elif status.has_update:
                emit(
                    "problem",
                    message=f"发现 v{status.latest_version}，开发模式请在源码目录中更新。",
                )
            else:
                emit("info", message=f"当前已是最新版本 v{status.current_version}。")
        except Exception:
            emit("problem", message="检查更新失败，请稍后重试。")

    def command(self, action):
        if action.startswith("import ") and self.intent is None:
            try:
                self.import_source = Path(json.loads(action[7:]))
            except (ValueError, TypeError):
                emit("problem", message="导入目录无效，请重新选择。")
        elif action == "check" and not self.intent:
            if not self.checking or self.checking.done():
                self.checking = asyncio.create_task(self.check())
        elif action == "apply" and not self.runtime.dev and not self.intent:
            self.intent = UPDATE
        elif action == "quit-now":
            self.intent = 0
            self.force_quit = True
        elif action == "quit" and self.busy():
            emit(
                "confirm_quit", message="仍有任务、排队记录或诊断会话。请选择等到空闲后退出，或中断任务并退出。"
            )
        elif action in {"quit", "quit-idle", "parent-gone"}:
            self.intent = 0
            if action == "parent-gone":
                self.drain()

    def drain(self):
        self.draining = True
        controller = self.app.state.controller
        controller.stopping = True
        scheduler = controller.scheduler
        if scheduler.running:
            scheduler.pause()
        self.children = psutil.Process().children(recursive=True)
        if self.intent == IMPORT:
            emit("importing", percent=82, message="正在用副本重新启动服务")
        elif self.intent == UPDATE:
            emit("updating", message="正在准备轻量更新")
        elif self.force_quit:
            emit("closing", message="正在中断任务并关闭执行进程")
        else:
            emit("closing", message="正在等待服务安全退出")
        self.server.should_exit = True

    def cancel_queue(self):
        controller = self.app.state.controller
        with self.app.state.sessions.begin() as db:
            for run in db.scalars(select(Run).where(Run.status == "queued")):
                controller.cancel(db, run)
                controller.event(db, run.id, "桌面端强制退出，排队任务已取消", "warning")
        # A hard kill before this commit leaves a one-shot marker for the next boot.
        self.force_marker.unlink(missing_ok=True)

    async def import_data(self, source):
        home = os.getenv("CLOUD_NTE_DESKTOP_IMPORT_HOME")
        if not home:
            emit("problem", message="请先取消 CLOUD_NTE_DATA_DIR 覆写，再导入本地数据。")
            return
        controller = self.app.state.controller
        async with self.writes, controller.tick_lock, controller.maintenance_lock:
            if self.busy():
                emit("problem", message="有任务、诊断或签到正在进行，请空闲后再导入。")
                return
            controller.taygedo.maintenance = True
            emit("importing", message="正在核对旧目录并创建安全副本")
            try:
                await asyncio.to_thread(
                    stage,
                    source,
                    Path(home),
                    self.runtime.work,
                    self.runtime.assets,
                )
            except Exception as exc:
                controller.taygedo.maintenance = False
                message = (
                    str(exc)
                    if type(exc) is ValueError
                    else "无法创建副本，请检查旧目录、权限和磁盘空间。"
                )
                self.ready()
                emit("problem", message=message)
                return
            self.intent = IMPORT
            self.drain()

    async def tick(self):
        while not self.commands.empty():
            self.command(self.commands.get_nowait())
        if self.draining:
            return
        if self.force_quit:
            controller = self.app.state.controller
            async with self.writes, controller.tick_lock:
                self.server.config.timeout_graceful_shutdown = 1
                self.drain()
                self.cancel_queue()
                for worker in controller.workers.values():
                    if "cancel" in worker:
                        worker["cancel"].set()
            return
        if self.import_source and self.intent is None:
            source, self.import_source = self.import_source, None
            await self.import_data(source)
            return
        busy = self.busy()
        if self.intent is not None and not busy:
            # Re-check while both scheduled starts and mutating HTTP calls are fenced.
            async with self.writes, self.app.state.controller.tick_lock:
                if not self.busy():
                    self.drain()
                    return
            busy = True
        if self.intent is not None:
            status = "waiting_update" if self.intent == UPDATE else "waiting_quit"
        elif self.checking and not self.checking.done():
            status = "checking"
        else:
            status = "busy" if busy else "idle"
        if status != self.last_status:
            self.last_status = status
            emit(status)

    def ready(self, *, imported=False):
        if imported:
            # Keep success in the tray. A modal acknowledgement blocks Windows WM_CLOSE.
            self.last_status = "idle"
        emit(
            "ready",
            port=self.app.state.settings.port,
            imported=imported,
            message=f"已导入本地副本 · v{__version__}"
            if imported
            else f"服务已就绪 · v{__version__}",
            pid=os.getpid(),
        )

    async def supervise(self, task):
        deadline = time.monotonic() + 75
        while not self.server.started:
            if task.done() or time.monotonic() >= deadline:
                raise RuntimeError("本地服务未在规定时间内就绪")
            await asyncio.sleep(0.1)
        settings = self.app.state.settings
        async with httpx.AsyncClient(trust_env=False, timeout=5) as client:
            url = f"http://127.0.0.1:{settings.port}"
            response = await client.get(url + "/api/v1/health")
            response.raise_for_status()
            expected = {"status": "ok", "version": __version__, "build_sha": settings.build_sha}
            if response.json() != expected or (await client.get(url + "/")).status_code != 200:
                raise RuntimeError("本地服务或 WebUI 自检失败")
        if not self.runtime.dev:
            # Only mark an update good after the real port, database and UI are ready.
            result = run_pending_self_check(
                self.runtime.app, self.updater.state_path, self_check_fn=lambda _: (True, "ok")
            )
            if result.rolled_back:
                raise RuntimeError("上次启动未完成，已回滚")
        if self.force_marker.is_file():
            self.cancel_queue()
        if self.pending:
            if self.pending != settings.data_dir.name:
                raise ValueError("待导入的目录已变化。")
            activate(Path(os.environ["CLOUD_NTE_DESKTOP_IMPORT_HOME"]), settings.data_dir)
        if self.start_scheduler:
            settings.scheduler_enabled = True
            self.app.state.controller.start()
        imported = bool(self.pending)
        self.pending = None
        self.ready(imported=imported)
        while not task.done() and not self.draining:
            await self.tick()
            await asyncio.sleep(0.55)

    async def run(self, sock):
        threading.Thread(target=read_controls, args=(self.commands,), daemon=True).start()
        task = asyncio.create_task(self.server.serve(sockets=[sock]))
        try:
            await self.supervise(task)
        finally:
            self.server.should_exit = True
            try:
                await task
            finally:
                if self.checking:
                    self.checking.cancel()
                stop_owned([*self.children, *psutil.Process().children(recursive=True)])
        if self.intent is None:
            raise RuntimeError("本地服务意外停止")
        return self.intent


def serve(runtime):
    settings = Settings()
    with listen(settings) as sock:
        app = create_app(settings)
        server = uvicorn.Server(
            uvicorn.Config(
                app,
                host=settings.host,
                port=settings.port,
                workers=1,
                access_log=False,
                ws_max_size=1024 * 1024,
                ws_max_queue=16,
                timeout_graceful_shutdown=15,
            )
        )
        return asyncio.run(DesktopSession(runtime, app, server).run(sock))
