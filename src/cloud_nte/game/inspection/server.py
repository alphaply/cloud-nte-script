"""Capability-scoped HTTP and WebSocket routes on the game's asyncio loop."""

import asyncio
import json
import os
import secrets
import socket
import time
from contextlib import nullcontext
from html import escape
from pathlib import Path
from urllib.parse import quote, urlsplit

import uvicorn
from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

from cloud_nte import __version__

from . import presets, studio_tools

STATIC = Path(__file__).with_name("static")
MAX_MESSAGE = 1024 * 1024
AGENT_WS = {
    "agent_profiles_list",
    "agent_profile_models",
    "agent_profile_save",
    "agent_profile_delete",
    "agent_profile_select",
    "agent_profile_probe",
    "agent_chat",
    "agent_resume",
    "agent_clear",
    "agent_tools_list",
    "agent_ledger",
    "agent_playbooks_list",
    "agent_playbook_save",
    "agent_playbook_delete",
    "agent_playbook_distill",
}
HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
}


class _EmbeddedServer(uvicorn.Server):
    # Ctrl+C belongs to the script that owns the cloud session and its cleanup.
    def capture_signals(self):
        return nullcontext()


class InspectionServer:
    def __init__(self, viewer):
        self.viewer = viewer
        self.listeners = set()
        self.tool_lock = asyncio.Lock()
        self.app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
        self.dev = (
            "" if viewer.web_origin else os.getenv("CLOUD_NTE_STUDIO_DEV_URL", "").rstrip("/")
        )
        if self.dev:
            url = urlsplit(self.dev)
            if url.scheme not in ("http", "https") or url.hostname not in (
                "127.0.0.1",
                "localhost",
                "::1",
            ):
                raise ValueError("开发服务器仅支持本机地址")
        self._routes(viewer.prefix, readonly=True)
        if viewer.control:
            viewer.control.notify = self.notify
            viewer.control.data_dir = viewer.output.parent
            viewer.control.agent_session.profile_store = viewer.profile_store
            self._routes(viewer.control_prefix, readonly=False)

    def start(self):
        variable = "CLOUD_NTE_CONTROL_PORT" if self.viewer.control else "CLOUD_NTE_VIEWER_PORT"
        port = 0 if self.viewer.web_origin else int(os.environ.get(variable, "0"))
        # Prebind for synchronous callers (notably the standalone road survey).
        self.sock = socket.create_server(("0.0.0.0" if port else "127.0.0.1", port))
        self.sock.setblocking(False)
        self.server_port = self.sock.getsockname()[1]
        config = uvicorn.Config(
            self.app,
            log_config=None,
            access_log=False,
            log_level="warning",
            lifespan="off",
            ws_max_size=MAX_MESSAGE,
            ws_max_queue=16,
            ws_per_message_deflate=False,
            timeout_graceful_shutdown=2,
        )
        self.server = _EmbeddedServer(config)
        self.task = asyncio.create_task(
            self.server.serve(sockets=[self.sock]), name="inspection-gateway"
        )
        self.watchdog = asyncio.create_task(self._watchdog())
        return f"http://127.0.0.1:{self.server_port}"

    async def _watchdog(self):
        while not self.viewer.closed:
            await asyncio.sleep(0.5)
            if self.viewer.control and self.viewer.control.active:
                await self.viewer.control.expire()

    async def close(self):
        self.notify()
        self.watchdog.cancel()
        await asyncio.gather(self.watchdog, return_exceptions=True)
        self.server.should_exit = True
        try:
            await self.task
        finally:
            self.sock.close()

    def notify(self):
        for event in self.listeners:
            event.set()

    def _origin_ok(self, request):
        origin = request.headers.get("origin")
        if not origin:
            return True  # Local CLI clients have no Origin.
        url = urlsplit(origin)
        dev = urlsplit(self.dev)
        return url.scheme in ("http", "https") and (
            url.netloc == request.headers.get("host")
            or (bool(self.dev) and (url.scheme, url.netloc) == (dev.scheme, dev.netloc))
        )

    def _routes(self, base, *, readonly):
        app, viewer = self.app, self.viewer
        script = "watch.js" if readonly else "control.js"

        @app.get(base)
        async def index(request: Request):
            if self.dev:
                entry = self.dev if self.dev.endswith(".html") else self.dev + "/console.html"
                return RedirectResponse(
                    entry + "#base=" + quote(str(request.url.replace(query="")), safe=""),
                    headers=HEADERS,
                )
            html = (STATIC / "console.html").read_text("utf-8")
            html = html.replace("</title>", f" v{escape(__version__)}</title>", 1)
            return HTMLResponse(html.replace("./control.js", script), headers=HEADERS)

        @app.get(base + script)
        async def bundle():
            return FileResponse(
                STATIC / "control.js", media_type="application/javascript", headers=HEADERS
            )

        app.mount(base + "assets", StaticFiles(directory=STATIC / "assets", check_dir=False))

        @app.get(base + "events.json")
        async def logs():
            return JSONResponse(list(viewer.events), headers=HEADERS)

        @app.get(base + "offer.json")
        async def offer():
            return JSONResponse(viewer.offer, headers=HEADERS)

        @app.get(base + "frame.jpg")
        async def frame(request: Request):
            query = request.url.query
            if query and not (
                query.startswith("after=")
                and query[6:].isascii()
                and query[6:].isdigit()
                and len(query) < 25
            ):
                return Response(status_code=400)
            viewer.last_request = time.monotonic()
            if query and not await viewer.wait_frame(int(query[6:])):
                return Response(status_code=204, headers=HEADERS)
            if not viewer.frame:
                return Response(status_code=503, headers=HEADERS)
            data, stamp = viewer.frame
            return Response(
                data,
                media_type="image/jpeg",
                headers={
                    **HEADERS,
                    "X-Frame-Id": str(viewer.capture_count),
                    "X-Frame-Age": str(time.monotonic() - stamp),
                },
            )

        @app.websocket(base + "frames")
        async def frames(ws: WebSocket):
            if not self._origin_ok(ws):
                return await ws.close(code=1008)
            await ws.accept()
            # A standalone road survey uses start_server() without entering the viewer.
            if viewer.task is None and not viewer.closed:
                viewer.task = asyncio.create_task(viewer.capture(), name="inspection-preview")
            sequence = -1
            # Existing consumers decode every message as JPEG. Only the console
            # opts in to text heartbeats for repeated or sparse frames.
            keepalive = ws.url.query == "keepalive=1"
            previous = None
            sent_at = 0.0
            # Wake even on a stalled video when the peer closes or sends a command.
            peer = asyncio.create_task(ws.receive())
            try:
                while not viewer.closed and not peer.done():
                    viewer.last_request = time.monotonic()
                    fresh = await viewer.wait_frame(sequence, timeout=0.5 if keepalive else 1)
                    if viewer.closed or peer.done():
                        break
                    if fresh:
                        sequence = viewer.capture_count
                    if not keepalive:
                        if fresh:
                            await ws.send_bytes(viewer.frame[0])
                        continue
                    if not viewer.video_alive:
                        previous = None
                        continue
                    data = viewer.frame[0]
                    if data != previous:
                        await ws.send_bytes(data)
                        previous = data
                    elif time.monotonic() - sent_at >= 0.5:
                        await ws.send_text('{"type":"keepalive","static":true}')
                    else:
                        continue
                    sent_at = time.monotonic()
                if peer.done() and peer.result()["type"] == "websocket.receive":
                    await ws.close(code=1008)
            except (WebSocketDisconnect, OSError):
                pass
            finally:
                peer.cancel()
                await asyncio.gather(peer, return_exceptions=True)

        @app.websocket(base + "ws")
        async def channel(ws: WebSocket):
            if not self._origin_ok(ws):
                return await ws.close(code=1008)
            await self._channel(ws, readonly)

        if readonly:
            # Preserve the original 501 response. No read-only POST path dispatches.
            @app.post(base)
            @app.post(base + "api")
            async def denied():
                return Response(status_code=501)

            return

        @app.post(base + "api")
        async def api(request: Request):
            if not self._origin_ok(request):
                return Response(status_code=403)
            body = bytearray()
            async for chunk in request.stream():
                if len(body) + len(chunk) > MAX_MESSAGE:
                    return Response(status_code=413)
                body.extend(chunk)
            event = self._decode(body)
            # Legacy scripts without an id retain one lease. Named API clients cannot
            # collide with each other or impersonate a server-issued WS connection.
            client = event.get("client_id", "legacy")
            if not isinstance(client, str) or not 1 <= len(client) <= 64:
                return JSONResponse({"ok": False, "error": "client_id 无效"}, status_code=400)
            result = await self._request(event, "http:" + client, False)
            if "rid" not in event:
                result.pop("rid")
            return JSONResponse(result, status_code=200 if result["ok"] else 400, headers=HEADERS)

    def _state(self, readonly):
        ctl = self.viewer.control
        if readonly:
            return {"state": ctl.state if ctl else "WATCH_IDLE", "readonly": True}
        state = {**ctl.status(), "source": self.viewer.source}
        if self.viewer.deadline is not None:
            state["remaining_seconds"] = max(0, int(self.viewer.deadline - time.monotonic()))
        return state

    async def _channel(self, ws, readonly):
        await ws.accept()
        client = secrets.token_hex(6)
        hello = dict(type="hello", client_id=client, readonly=readonly, state=self._state(readonly))
        if not readonly:
            hello["readonly_url"] = self.viewer.readonly_url
            if self.viewer.web_origin:
                hello["hosted"] = True
        await ws.send_json(hello)
        changed = asyncio.Event()
        self.listeners.add(changed)
        changed.set()

        async def publish():
            cursor = agent_cursor = agent_epoch = 0
            last_state = last_overlay = None
            while not self.viewer.closed:
                await changed.wait()
                changed.clear()
                state = self._state(readonly)
                if state != last_state:
                    await ws.send_json({"type": "state", "state": state})
                    last_state = state
                logs = [e for e in self.viewer.events if e["id"] > cursor]
                if logs:
                    await ws.send_json({"type": "logs", "events": logs})
                    cursor = logs[-1]["id"]
                ctl = self.viewer.control
                if not readonly:
                    agent = ctl.agent_session
                    if agent_cursor != agent.revision or agent_epoch != agent.epoch:
                        messages = [
                            dict(m, thumbnail=agent.thumbnails[m["id"]])
                            if m["id"] in agent.thumbnails else m
                            for m in agent.messages if m["revision"] > agent_cursor
                        ]
                        reset = agent_epoch != agent.epoch
                        agent_cursor, agent_epoch = agent.revision, agent.epoch
                        await ws.send_json(
                            {
                                "type": "agent_messages",
                                "messages": messages,
                                "reset": reset,
                                "first_id": agent.messages[0]["id"] if agent.messages else 0,
                                "goal": agent.ledger.goal,
                            }
                        )
                overlay = {
                    "type": "overlay",
                    "offer": self.viewer.offer,
                    "shapes": ctl.overlay if ctl else [],
                }
                if overlay != last_overlay:
                    await ws.send_json(overlay)
                    last_overlay = overlay

        async def reply(event):
            response = await self._request(event, client, readonly)
            await ws.send_json({"type": "reply", **response})

        # Never queue F8, handback or a heartbeat behind a full-frame OCR or compilation.
        # Keep all state-changing commands, especially key down/up pairs, in wire order.
        analysis = discovery = source_check = None
        sender = asyncio.create_task(publish())
        try:
            while not self.viewer.closed:
                message = await ws.receive()
                if message["type"] == "websocket.disconnect":
                    break
                event = self._decode(message.get("text"))
                if not readonly and event.get("type") == "agent_profile_models":
                    if discovery and not discovery.done():
                        await ws.send_json(
                            {
                                "type": "reply",
                                "rid": event.get("rid"),
                                "ok": False,
                                "error": "正在读取模型列表，请稍后刷新",
                            }
                        )
                    else:
                        discovery = asyncio.create_task(reply(event))
                elif not readonly and event.get("type") in (
                    "roi_ocr",
                    "capture_template",
                    "export_fixture",
                    "reload_status",
                    "agent_profile_probe",
                ):
                    # The console checks sources on connect. This reads files only,
                    # so it must not reject the first OCR or model probe.
                    checking_source = event["type"] == "reload_status"
                    pending = source_check if checking_source else analysis
                    if pending and not pending.done():
                        await ws.send_json(
                            {
                                "type": "reply",
                                "rid": event.get("rid"),
                                "ok": False,
                                "error": "正在检查源码" if checking_source else "上一项分析尚未结束",
                            }
                        )
                    elif checking_source:
                        source_check = asyncio.create_task(reply(event))
                    else:
                        analysis = asyncio.create_task(reply(event))
                else:
                    await reply(event)
        except (WebSocketDisconnect, OSError):
            pass
        finally:
            self.listeners.discard(changed)
            tasks = [task for task in (sender, analysis, discovery, source_check) if task]
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            if not readonly:
                await self.viewer.control.disconnect(client)

    @staticmethod
    def _decode(raw):
        try:
            event = json.loads(raw)
            return event if isinstance(event, dict) else {}
        except (ValueError, TypeError, RecursionError):
            return {}

    async def _request(self, event, client, readonly):
        rid = None
        try:
            if not isinstance(event, dict) or not isinstance(event.get("type"), str):
                raise ValueError("需要含 type 的请求对象")
            rid = event.get("rid")
            if readonly:
                if event["type"] != "status":
                    raise ValueError("只读链接禁止操作")
                result = self._state(True)
            else:
                result = await self._dispatch({**event, "client_id": client})
            return {"ok": True, "rid": rid, "result": result}
        except Exception as exc:
            return {"ok": False, "rid": rid, "error": str(exc) or "无效请求"}

    def _playbook(self, event):
        ctl, kind = self.viewer.control, event["type"]
        agent = ctl.agent_session
        store = agent.playbooks
        if kind == "agent_playbooks_list":
            return agent.sanitize([book.model_dump() for book in store.list()])
        ctl.require_idle()
        fields = [event.get(k) for k in ("playbook", "name", "title", "linked_demo")]
        if agent.sanitize(fields) != fields:
            raise ValueError("请勿在经验中填写敏感内容")
        if kind == "agent_playbook_save":
            return store.save(event["playbook"]).model_dump()
        if kind == "agent_playbook_delete":
            store.delete(event["name"])
            return True
        if kind != "agent_playbook_distill" or ctl.paused_agent or not agent.ledger.goal:
            raise ValueError("请先完成当前目标")
        return store.distill_from_session(
            event["name"],
            event["title"],
            agent.ledger.goal,
            agent.messages,
            linked_demo=event.get("linked_demo"),
        ).model_dump()

    async def _dispatch(self, event):
        viewer, kind = self.viewer, event["type"]
        ctl = viewer.control
        if kind in AGENT_WS:
            if event["client_id"].startswith("http:"):
                raise ValueError("请使用诊断台控制连接")
            if kind.startswith("agent_profile"):
                from cloud_nte.game.agent.model import AgentError

                try:
                    return await viewer.agent_profiles(event)
                except AgentError:
                    raise
                except Exception:
                    raise ValueError("模型档案操作失败，请检查配置") from None
            if kind == "agent_tools_list":
                return ctl.agent_session.registry.describe()
            if kind == "agent_ledger":
                agent = ctl.agent_session
                return {**agent.ledger.summary(), "usage": agent.usage}
            if kind.startswith("agent_playbook"):
                try:
                    return self._playbook(event)
                except Exception:
                    # Never echo validation input, credentials or local paths to sockets.
                    raise ValueError("经验操作失败，请检查名称、内容、容量及本轮成功回执") from None
        if kind == "presets":
            return presets.load_presets(viewer.output)
        if kind == "paused_workflow":
            if ctl.paused_step is None:
                raise ValueError("当前没有中断的编排")
            return {"steps": ctl.steps, "index": ctl.paused_step}
        if kind == "save_preset":
            return presets.save_preset(
                viewer.output, event["name"], ctl.validate_steps(event["steps"])
            )
        if kind == "agent_config":
            ctl.require_idle()
            viewer.configure_agent(event["source"])
            self.notify()
            return ctl.status().get("agent")
        if kind == "reload_status":
            viewer.source = await asyncio.to_thread(studio_tools.reload_status)
            self.notify()
            return viewer.source
        if kind in ("roi_ocr", "capture_template", "export_fixture"):
            if not viewer.game or not ctl.ready or ctl.returned:
                raise ValueError("请等待游戏画面就绪")
            if self.tool_lock.locked():
                raise ValueError("上一项视觉分析尚未结束")
            async with self.tool_lock:
                if kind == "roi_ocr":
                    return await studio_tools.roi_ocr(viewer.game, event["region"])
                if kind == "capture_template":
                    return await studio_tools.capture_template_and_match(
                        viewer.game, event["region"], event["name"], match=event.get("match", True)
                    )
                return await studio_tools.export_sanitized_fixture(
                    viewer.game, event["topic"], with_ocr=event.get("with_ocr", True)
                )
        return await ctl.dispatch(event)
