"""Owner-only session management and same-origin transport for the developer console."""

import asyncio
import json
import re
from urllib.parse import urlsplit

import httpx
from fastapi import HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse
from pydantic import Field
from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException

from cloud_nte.core.schemas import StrictModel
from cloud_nte.game.inspection.server import HEADERS, MAX_MESSAGE
from cloud_nte.orchestration.inspection import ConsoleConflict
from cloud_nte.web.sharing import account_scope, authorized


class StartInspection(StrictModel):
    account_id: str = Field(min_length=1, max_length=64)
    minutes: int | None = Field(default=None, ge=1, le=1440, strict=True)


def _same_origin(connection):
    origin = connection.headers.get("origin")
    if not origin:
        return True
    try:
        parsed = urlsplit(origin)
        return parsed.scheme in ("http", "https") and parsed.netloc == connection.headers.get(
            "host"
        )
    except ValueError:
        return False


def _target(app, connection, token, path):
    session = app.state.controller.inspection.active
    if not session or not session.port or not _same_origin(connection):
        return None
    readonly = connection.url.path.startswith("/ro/")
    prefix = session.readonly if readonly else session.control
    if prefix != f"/{'ro' if readonly else 'c'}/{token}/":
        return None
    if not readonly and (account_scope.get() or not authorized(app, connection)):
        return None
    # The port and capability are delivered by the child over a private pipe.
    # No address, headers, cookies, redirects or path components supplied by a
    # client are forwarded beyond the exact routes below.
    if connection.scope["type"] == "websocket":
        if path not in {"ws", "frames"}:
            return None
    elif connection.method == "POST":
        if readonly or path != "api":
            return None
    elif path not in {
        "",
        "events.json",
        "offer.json",
        "frame.jpg",
        "watch.js" if readonly else "control.js",
    } and not re.fullmatch(r"assets/[a-zA-Z0-9_-]+\.(?:css|js|woff2|svg)", path):
        return None
    return f"127.0.0.1:{session.port}{prefix}{path}"


def install_inspection_routes(app):
    @app.exception_handler(ConsoleConflict)
    async def conflict(_, exc):
        return JSONResponse({"detail": str(exc)}, status_code=409)

    @app.get("/api/v1/inspection")
    async def status():
        return app.state.controller.inspection.status()

    @app.post("/api/v1/inspection/profiles")
    async def profiles(request: Request):
        """Edit saved models before spending any cloud play time."""
        from cloud_nte.game.agent.model import AgentError
        from cloud_nte.game.agent.profile_actions import profile_action
        from cloud_nte.game.agent.providers import AgentProfileStore

        if account_scope.get() or not authorized(app, request) or not _same_origin(request):
            raise HTTPException(403, "请从管理页面配置模型")
        if request.headers.get("content-type", "").split(";")[0] != "application/json":
            raise HTTPException(415)
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > 32 * 1024:
                raise HTTPException(413)
            body.extend(chunk)
        ctl = app.state.controller
        if ctl.inspection.active or ctl.inspection.closing:
            raise ConsoleConflict("诊断会话已启动，请在游戏 Agent 面板切换模型")
        try:
            # Parse privately. Form validation errors must not echo API keys.
            event = json.loads(body)
            result = await profile_action(AgentProfileStore(ctl.settings.data_dir), event)
        except AgentError as exc:
            raise HTTPException(400, str(exc)) from None
        except Exception:
            raise HTTPException(400, "模型档案操作失败，请检查配置") from None
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    @app.post("/api/v1/inspection", status_code=202)
    async def start(body: StartInspection, request: Request):
        if account_scope.get() or not _same_origin(request):
            raise HTTPException(403, "请从管理页面启动诊断")
        return await app.state.controller.inspection.start(
            body.account_id, body.minutes, str(request.base_url).rstrip("/")
        )

    @app.delete("/api/v1/inspection/{session_id}", status_code=202)
    async def stop(session_id: str):
        return app.state.controller.inspection.stop(session_id)

    async def relay_http(request: Request, token: str, path: str):
        target = _target(app, request, token, path)
        if not target:
            raise HTTPException(404, "诊断会话已结束或无权访问")
        if request.url.query:
            if path != "frame.jpg" or not re.fullmatch(r"after=[0-9]{1,18}", request.url.query):
                raise HTTPException(400, "参数无效")
            target += "?" + request.url.query
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > MAX_MESSAGE:
                raise HTTPException(413)
            body.extend(chunk)
        try:
            async with httpx.AsyncClient(
                trust_env=False, timeout=30, follow_redirects=False
            ) as client:
                result = await client.request(
                    request.method, "http://" + target, content=bytes(body)
                )
        except httpx.HTTPError:
            raise HTTPException(503, "诊断进程尚未就绪或已退出") from None
        headers = {
            k: v
            for k, v in result.headers.items()
            if k.lower() in {"content-type", "x-frame-id", "x-frame-age"}
        }
        return Response(result.content, result.status_code, headers={**HEADERS, **headers})

    async def relay_ws(ws: WebSocket, token: str, path: str):
        target = _target(app, ws, token, path)
        if not target:
            return await ws.close(code=1008)
        if path == "frames" and ws.url.query == "keepalive=1":
            target += "?keepalive=1"
        readonly = ws.url.path.startswith("/ro/")

        async def from_client(upstream):
            while True:
                msg = await ws.receive()
                if msg["type"] == "websocket.disconnect":
                    return
                text = msg.get("text")
                if (
                    path == "frames"
                    or not isinstance(text, str)
                    or len(text.encode()) > MAX_MESSAGE
                    or (not readonly and not authorized(app, ws))
                ):
                    return
                await upstream.send(text)

        async def from_game(upstream):
            next_check = 0
            async for msg in upstream:
                if not readonly and asyncio.get_running_loop().time() >= next_check:
                    if not authorized(app, ws):
                        return
                    next_check = asyncio.get_running_loop().time() + 2
                if isinstance(msg, bytes):
                    await ws.send_bytes(msg)
                else:
                    await ws.send_text(msg)

        try:
            async with connect(
                "ws://" + target,
                proxy=None,
                open_timeout=5,
                close_timeout=1,
                max_size=8 * MAX_MESSAGE,
                max_queue=2,
                compression=None,
            ) as upstream:
                await ws.accept()
                tasks = [asyncio.create_task(f(upstream)) for f in (from_client, from_game)]
                try:
                    await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    for task in tasks:
                        task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
        except (OSError, WebSocketException, WebSocketDisconnect, TimeoutError):
            pass
        finally:
            try:
                await ws.close()
            except (RuntimeError, WebSocketDisconnect, OSError):
                pass

    for prefix in ("c", "ro"):
        route = "/" + prefix + "/{token}/{path:path}"
        app.add_api_route(route, relay_http, methods=["GET", "POST"], include_in_schema=False)
        app.add_api_websocket_route(route, relay_ws)
