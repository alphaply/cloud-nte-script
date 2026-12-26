"""Desktop-only control pipe. No remote route can shut down the host or access native APIs."""

import asyncio
import contextlib
import os
import queue
import socket
import sys
import threading
import time

import httpx
import psutil
import uvicorn
from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse
from launcher import UPDATE, emit
from updates import shell_update

from cloud_nte import __version__
from cloud_nte.core.config import Settings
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
            pending = lines.pop()[:80]
            for line in lines:
                commands.put(line.strip().decode("ascii", "ignore"))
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
        self.checking = None
        self.draining = False
        self.children = []
        self.last_status = ""
        self.updater = UpdaterService(runtime.app, app.state.settings.data_dir)
        app.state.updater_service = self.updater
        app.state.request_desktop_update = self.queue_update
        app.middleware("http")(self.guard)

    async def guard(self, request: Request, call_next):
        if request.method in ("GET", "HEAD", "OPTIONS"):
            return await call_next(request)
        async with self.writes:
            if self.draining:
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
        if action == "check" and not self.intent:
            if not self.checking or self.checking.done():
                self.checking = asyncio.create_task(self.check())
        elif action == "apply" and not self.runtime.dev and not self.intent:
            self.intent = UPDATE
        elif action == "quit" and self.busy():
            emit(
                "confirm_quit", message="任务或诊断台正在运行。要等当前队列和诊断台结束后再退出吗？"
            )
        elif action in {"quit", "quit-idle", "parent-gone"}:
            self.intent = 0
            if action == "parent-gone":
                self.drain()

    def drain(self):
        self.draining = True
        scheduler = self.app.state.controller.scheduler
        if scheduler.running:
            scheduler.pause()
        self.children = psutil.Process().children(recursive=True)
        emit(
            "updating" if self.intent == UPDATE else "closing",
            message="正在等待服务安全退出" if self.intent == 0 else "正在准备轻量更新",
        )
        self.server.should_exit = True

    async def tick(self):
        while not self.commands.empty():
            self.command(self.commands.get_nowait())
        if self.draining:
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
        emit("ready", port=settings.port, message=f"服务已就绪 · v{__version__}", pid=os.getpid())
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
