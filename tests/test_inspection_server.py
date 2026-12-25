import asyncio
import base64
import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from websockets.asyncio.client import connect
from websockets.exceptions import InvalidStatus

from cloud_nte.cli import console
from cloud_nte.game.inspection.control import ControlArbiter, ControlState, InspectionControl
from cloud_nte.game.inspection.viewer import InspectionViewer
from scripts.inspect_game_ui import parse_args


def browser():
    page = Mock(mouse=AsyncMock())
    page.locator.return_value.first.bounding_box = AsyncMock(
        return_value={"x": 0, "y": 0, "width": 1920, "height": 1080}
    )
    io = AsyncMock()
    io.held = set()
    return SimpleNamespace(page=page, input=io)


def channel(url, path="ws", **kwargs):
    return connect(url.replace("http:", "ws:") + path, proxy=None, **kwargs)


async def read(ws, kind):
    async with asyncio.timeout(3):
        while True:
            msg = json.loads(await ws.recv())
            if msg["type"] == kind:
                return msg


async def call(ws, kind, **kwargs):
    await ws.send(json.dumps(dict(type=kind, rid=42, **kwargs)))
    answer = await read(ws, "reply")
    assert answer["rid"] == 42
    return answer


async def test_frames_ws_keepalive_is_opt_in_and_stops_even_if_frozen_dom_responds(tmp_path):
    game = browser()
    samples = iter([base64.b64encode(b"static-jpeg").decode()])
    game.page.evaluate = AsyncMock(side_effect=lambda _: next(samples, ""))
    async with InspectionViewer(game, tmp_path, control=True, open_window=False) as viewer:
        async with (
            channel(viewer.console_url, "frames?keepalive=1") as frames,
            channel(viewer.readonly_url, "frames?keepalive=1") as watcher,
            channel(viewer.console_url, "frames") as legacy,
        ):
            for ws in (frames, watcher, legacy):
                assert await asyncio.wait_for(ws.recv(), 2) == b"static-jpeg"
            for ws in (frames, watcher):
                assert json.loads(await asyncio.wait_for(ws.recv(), 2)) == {
                    "type": "keepalive",
                    "static": True,
                }
            assert viewer.video_alive
            viewer.frame = (viewer.frame[0], time.monotonic() - 5)
            assert not viewer.video_alive
            # Re-opening a modern stream must not deliver the cached JPEG as live.
            async with channel(viewer.console_url, "frames?keepalive=1") as reopened:
                for ws in (legacy, reopened):
                    with pytest.raises(TimeoutError):
                        await asyncio.wait_for(ws.recv(), 0.15)
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(frames.recv(), 1.2)
            assert game.page.evaluate.await_count > 10 and not viewer.video_alive


@pytest.mark.parametrize("failure", [None, RuntimeError("page crashed"), "invalid-base64"])
async def test_capture_failure_does_not_refresh_alive_time_or_replace_last_frame(tmp_path, failure):
    game = browser()
    failed = asyncio.Event()

    async def sample(_):
        failed.set()
        if isinstance(failure, Exception):
            raise failure
        return failure

    game.page.evaluate = sample
    async with InspectionViewer(game, tmp_path, open_window=False) as viewer:
        viewer.last_video_alive = viewer.last_request = time.monotonic()
        viewer.frame = (b"good", viewer.last_request)
        assert viewer.video_alive
        await asyncio.wait_for(failed.wait(), 1)
        assert not viewer.video_alive and viewer.capture_count == 0
        assert viewer.frame[0] == b"good"


async def test_draft_failure_is_reported_without_reusing_previous_bundle(tmp_path, monkeypatch):
    async with InspectionViewer(browser(), tmp_path, control=True, open_window=False) as viewer:
        ctl = viewer.control
        ctl.ready = True
        ctl.last_demo = {"status": "saved", "bundle_dir": "old"}
        lease = await ctl.dispatch({"type": "take"})
        await ctl.dispatch({"type": "demo_begin", "id": lease, "capture_frames": True})
        monkeypatch.setattr(ctl.demo, "finish", AsyncMock(side_effect=OSError("full")))
        await ctl.dispatch({"type": "emergency"})
        state = ctl.status()
        assert not state["active"] and not state["recording"] and "last_demo" not in state
        assert "自动保存草稿失败" in state["demo_error"]
        assert "demo_error" not in viewer.server._state(True)


async def test_console_legacy_http_frame_stream_and_readonly_isolation(tmp_path):
    game = browser()
    async with InspectionViewer(game, tmp_path, control=True, open_window=False) as viewer:
        viewer.control.ready = True
        viewer.frame = (b"first", time.monotonic())
        meta = json.loads((tmp_path / "viewer.json").read_text())
        assert meta["console_url"] == meta["control_url"] == viewer.console_url
        assert meta["readonly_url"] == meta["url"] == viewer.readonly_url
        assert meta["read_only"] is True and meta["control_window"] is False
        assert "/ro/" in viewer.url and "/c/" in viewer.control_url
        async with httpx.AsyncClient(trust_env=False) as client:
            api = viewer.console_url + "api"
            reply = (await client.post(api, json={"type": "status"})).json()
            assert reply["ok"] and not reply["result"]["active"]
            assert reply["result"]["state"] == "WATCH_IDLE"
            assert (
                await client.post(
                    api, json={"type": "take"}, headers={"Origin": "https://example.org"}
                )
            ).status_code == 403
            assert (await client.get(viewer.console_url.replace("/c/", "/ro/"))).status_code == 404
            assert (await client.get(viewer.readonly_url.replace("/ro/", "/c/"))).status_code == 404
            for url in (viewer.console_url, viewer.url):
                result = await client.get(url + "frame.jpg?after=5")
                assert result.content == b"first" and result.headers["X-Frame-Id"] == "0"
                async with channel(url, "frames") as frames:
                    assert await asyncio.wait_for(frames.recv(), 2) == b"first"
            async with channel(viewer.url) as watcher:
                hello = await read(watcher, "hello")
                assert hello["readonly"] and viewer.control_prefix not in str(hello)
                for kind in (
                    "take",
                    "return",
                    "request_take",
                    "schedule",
                    "key_down",
                    "record_begin",
                    "demo_begin",
                    "agent_start",
                    "agent_config",
                    "agent_profiles_list",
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
                    "agent_approval",
                    "agent_steer",
                    "save_preset",
                    "roi_ocr",
                    "export_fixture",
                    "emergency",
                    "quit",
                ):
                    assert (
                        await client.post(viewer.url + "api", json={"type": kind})
                    ).status_code == 501
                    assert not (await call(watcher, kind, id=0, key="KeyW", client_id="http"))["ok"]
                assert (await call(watcher, "status"))["result"] == {
                    "state": "WATCH_IDLE",
                    "readonly": True,
                }
                viewer.log("来自诊断台")
                assert (await read(watcher, "logs"))["events"][0]["message"] == "来自诊断台"
                viewer.control.set_overlay([{"box": [0.1, 0.2, 0.3, 0.4]}])
                assert (await read(watcher, "overlay"))["shapes"] == viewer.control.overlay
        game.input.release.assert_not_awaited()
        assert not game.input.mock_calls
        with pytest.raises(InvalidStatus):
            async with channel(viewer.console_url, origin="https://example.org"):
                pytest.fail("跨站请求不得获得连接")


async def test_model_picker_is_independent_of_startup_parking_and_running_goal(tmp_path):
    out = tmp_path / "game-inspection"
    out.mkdir()
    async with InspectionViewer(browser(), out, control=True, open_window=False) as viewer:
        ctl = viewer.control
        async with channel(viewer.console_url) as ws:
            await read(ws, "hello")
            profile = dict(name="一", base_url="http://localhost:1234/v1", model="first")
            first = (await call(ws, "agent_profile_save", profile=profile))["result"]["selected"]
            profile.update(name="二", model="second")
            second = (await call(ws, "agent_profile_save", profile=profile))["result"]["selected"]
            ctl.ready = True
            parked = ctl.start_step(asyncio.sleep(20), "检查停留画面", checking_idle=True)
            try:
                assert (await call(ws, "agent_profile_select", id=first))["ok"]
                assert ctl.agent_provider.model == "first" and not parked.done()
                assert (await call(ws, "agent_chat", text="看一眼当前现场", mode="auto_play"))["ok"]
                goal = ctl.agent_request
                assert (await call(ws, "agent_profile_select", id=second))["ok"]
                assert ctl.agent_provider.model == "second" and ctl.agent_request is goal
                assert not (await call(ws, "agent_profile_select", id=""))["ok"]
                assert not (await call(ws, "agent_profile_delete", id=second))["ok"]
                assert ctl.agent_provider.model == "second"
            finally:
                parked.cancel()
                await asyncio.gather(parked, return_exceptions=True)
                ctl.complete(parked)


async def test_agent_ws_private_profiles_chat_deltas_and_explicit_probe(tmp_path, monkeypatch):
    from cloud_nte.game.agent import providers
    from cloud_nte.game.inspection.server import AGENT_WS

    probe = AsyncMock(return_value={"ok": True})
    monkeypatch.setattr(providers, "probe_provider", probe)
    key = "private-agent-test-key"
    profile = dict(
        name="本机测试", base_url="https://example.invalid/v1", model="test", api_key=key
    )
    output = tmp_path / "game-inspection"
    output.mkdir()
    async with InspectionViewer(browser(), output, control=True, open_window=False) as viewer:
        ctl = viewer.control
        ctl.ready = True
        async with httpx.AsyncClient(trust_env=False) as client:
            for kind in AGENT_WS:
                reply = await client.post(viewer.console_url + "api", json={"type": kind})
                assert reply.status_code == 400
        async with channel(viewer.console_url) as ws:
            await read(ws, "hello")
            assert not (await call(ws, "agent_profiles_list"))["result"]["profiles"]
            invalid = await call(ws, "agent_profile_save", profile=dict(profile, timeout=key))
            assert not invalid["ok"] and key not in str(invalid)
            saved = await call(ws, "agent_profile_save", profile=profile)
            assert saved["ok"] and key not in str(saved) + str(ctl.status()) + str(viewer.events)
            pid = saved["result"]["selected"]
            assert saved["result"]["profiles"][0]["has_api_key"]
            assert key not in (tmp_path / "agent_profiles.json").read_text()
            await call(ws, "agent_profile_select", id="")
            assert ctl.agent_provider is None
            assert (await call(ws, "agent_profile_select", id=pid))["ok"]
            probe.assert_not_called()
            assert (await call(ws, "agent_profile_probe", id=pid))["ok"]
            probe.assert_awaited_once()
            tools = (await call(ws, "agent_tools_list"))["result"]
            assert {"scroll", "drag", "scroll_to_text"} <= {item["name"] for item in tools}
            assert not (await call(ws, "agent_chat", text="x", use_som="false"))["ok"]
            assert not (await call(ws, "agent_chat", text="x", mode="invalid"))["ok"]
            assert not (await call(ws, "agent_chat", text=key))["ok"]
            assert (
                await call(
                    ws, "agent_chat", text="私有目标", mode="step", max_steps=2, use_som=False
                )
            )["ok"]
            assert ctl.status()["agent_use_som"] is False
            assert ctl.agent_request.max_steps == 2 and ctl.agent_request.mode == "step"
            assert not (await call(ws, "agent_profile_delete", id=pid))["ok"]
            assert not (await call(ws, "agent_clear"))["ok"]
            async with channel(viewer.console_url) as peer, channel(viewer.url) as watcher:
                hello = await read(peer, "hello")
                assert key not in str(hello)
                batch = await read(peer, "agent_messages")
                assert [m["text"] for m in batch["messages"]] == ["私有目标"]
                entry = ctl.agent_session.append("assistant", "reply", "私有回复")
                ctl.agent_session.thumbnails[entry["id"]] = "/9j/AA=="
                delta = await read(peer, "agent_messages")
                assert delta["messages"][0]["thumbnail"] == "/9j/AA=="
                assert "thumbnail" not in entry
                assert [m["text"] for m in delta["messages"]] == ["私有回复"]
                await watcher.send(json.dumps({"type": "status"}))
                async with asyncio.timeout(2):
                    while True:
                        item = json.loads(await watcher.recv())
                        assert (
                            item["type"] != "agent_messages"
                            and "私有" not in str(item)
                            and "/9j/" not in str(item)
                            and key not in str(item)
                        )
                        if item["type"] == "reply":
                            break
                assert (await call(ws, "emergency"))["result"] and ctl.paused_agent
                ctl.returned = False
                assert (await call(ws, "agent_resume", text="已回到地图"))["ok"]
                assert ctl.agent_request.goal == "私有目标"
                assert (await call(ws, "agent_stop"))["ok"]
                assert (await call(ws, "agent_clear"))["ok"]
                async with asyncio.timeout(2):
                    while not (await read(peer, "agent_messages"))["reset"]:
                        pass
                assert not ctl.agent_session.messages
                assert (await call(ws, "agent_profile_delete", id=pid))["ok"]
                assert not ctl.agent_provider and not viewer.profile_store.public()


async def test_only_control_ws_can_read_memory_and_change_local_playbooks(tmp_path):
    output = tmp_path / "game-inspection"
    output.mkdir()
    async with InspectionViewer(browser(), output, control=True, open_window=False) as viewer:
        ctl = viewer.control
        ctl.ready = True
        agent = ctl.agent_session
        key = "opaque-saved-value"
        viewer.profile_store.save(
            dict(name="本机", base_url="http://localhost:8123", model="mock", api_key=key)
        )
        book = dict(name="manual", title="私有路线", description="在车站观察", notes=["看路标"])
        async with channel(viewer.console_url) as ws, channel(viewer.readonly_url) as watcher:
            await read(ws, "hello")
            await read(watcher, "hello")
            assert (await call(ws, "agent_ledger"))["result"]["turns"] == 0
            for patch in (dict(notes=[key]), dict(name="../unsafe"), dict(code="bad")):
                invalid = await call(ws, "agent_playbook_save", playbook=book | patch)
                assert not invalid["ok"] and key not in str(invalid)
            saved = await call(ws, "agent_playbook_save", playbook=book)
            assert saved["ok"] and saved["result"]["title"] == "私有路线"
            assert not (await call(watcher, "agent_playbook_delete", name="manual"))["ok"]
            assert not (await call(ws, "agent_playbook_distill", name="station", title="车站"))[
                "ok"
            ]
            agent.append("user", "goal", "私有目标：到车站")
            agent.append("user", "steer", "先走左侧")
            agent.append("assistant", "summary", key)
            agent.append(
                "tool",
                "tool_result",
                "已按 m",
                tool_name="press_key",
                tool_level="L0",
                tool_args={"key": "m"},
                tool_result={"ok": True, "data": {}},
            )
            ledger = (await call(ws, "agent_ledger"))["result"]
            assert ledger["completed_count"] == 1 and ledger["human_notes"] == ["先走左侧"]
            result = await call(
                ws, "agent_playbook_distill", name="station", title="车站", linked_demo="demo"
            )
            assert result["ok"] and "先走左侧" in str(result["result"]["notes"])
            assert key not in (tmp_path / "agent-skills" / "station.json").read_text()
            assert (await call(ws, "agent_clear"))["ok"]
            assert not (await call(ws, "agent_ledger"))["result"]["goal"]
            books = (await call(ws, "agent_playbooks_list"))["result"]
            assert {b["name"] for b in books} == {"station", "manual"}
            assert (await call(ws, "agent_playbook_delete", name="manual"))["ok"]
            assert not (tmp_path / "agent-skills" / "manual.json").exists()
            for kind in ("agent_ledger", "agent_playbooks_list"):
                response = await call(watcher, kind)
                assert not response["ok"] and "私有" not in str(response)


async def test_real_websocket_lease_spoof_rejection_and_disconnect(tmp_path):
    game = browser()
    async with InspectionViewer(game, tmp_path, control=True, open_window=False) as viewer:
        ctl = viewer.control
        ctl.ready = True
        async with channel(viewer.console_url) as other:
            peer = (await read(other, "hello"))["client_id"]
            async with channel(viewer.console_url) as ws:
                first = (await read(ws, "hello"))["client_id"]
                assert first != peer
                for kind in ("down", "point", "key_down", "wheel", "move"):
                    assert not (await call(ws, kind, id=0))["result"]
                assert not game.input.mock_calls and not game.page.mouse.mock_calls
                lease = (await call(ws, "take"))["result"]
                assert lease and ctl.owner == first and ctl.state == "HUMAN_CONTROL"
                assert not (await call(other, "take"))["result"]
                assert (await call(other, "request_take"))["result"] and ctl.take_request == peer
                for kind in ("key_down", "return", "demo_begin"):
                    assert not (await call(other, kind, key="KeyW", id=lease, client_id=first))[
                        "result"
                    ]
                game.input.key_down.assert_not_awaited()
                async with httpx.AsyncClient(trust_env=False) as client:
                    data = {"type": "key_down", "id": lease, "key": "KeyW", "client_id": first}
                    assert not (await client.post(viewer.control_url + "api", json=data)).json()[
                        "result"
                    ]
                assert (await call(ws, "key_down", id=lease, key="KeyW"))["result"]
                game.input.key_down.assert_awaited_once_with("KeyW")
            async with asyncio.timeout(3):
                while not ctl.returned:
                    await asyncio.sleep(0.01)
            assert game.input.release.await_count == 2 and not ctl.active and ctl.owner is None
            ctl.returned = False
            next_id = (await call(other, "take"))["result"]
            assert next_id != lease
            assert not (await call(other, "key_down", id=lease, key="KeyA"))["result"]
            assert (await call(other, "return", id=next_id))["result"]
            assert not ctl.active and ctl.state == "WATCH_IDLE"


async def test_initial_source_check_does_not_reject_ocr_or_profile_probe(tmp_path, monkeypatch):
    import threading

    from cloud_nte.game.inspection import studio_tools

    loop = asyncio.get_running_loop()
    started = asyncio.Event()
    finish = threading.Event()

    def slow_check():
        loop.call_soon_threadsafe(started.set)
        assert finish.wait(5)
        return {"ok": True}

    monkeypatch.setattr(studio_tools, "reload_status", slow_check)
    async with InspectionViewer(browser(), tmp_path, control=True, open_window=False) as viewer:
        viewer.control.ready = True
        viewer.game = SimpleNamespace(current=None, texts=AsyncMock(return_value=[]))
        viewer.agent_profiles = AsyncMock(return_value={"message": "模拟连通成功"})
        async with channel(viewer.console_url) as ws:
            await read(ws, "hello")
            await ws.send(json.dumps({"type": "reload_status", "rid": 1}))
            try:
                await asyncio.wait_for(started.wait(), 2)
                assert not (await call(ws, "reload_status"))["ok"]
                assert (await call(ws, "roi_ocr", region=[0, 0, 1, 1]))["ok"]
                assert (await call(ws, "agent_profile_probe", id="offline"))["ok"]
            finally:
                finish.set()
            reply = await read(ws, "reply")
            assert reply["rid"] == 1 and reply["ok"]


async def test_visual_analysis_never_blocks_takeover_or_emergency(tmp_path):
    started = asyncio.Event()
    finish = asyncio.Event()

    async def slow_ocr(*args, **kwargs):
        started.set()
        await finish.wait()
        return []

    async with InspectionViewer(browser(), tmp_path, control=True, open_window=False) as viewer:
        viewer.game = SimpleNamespace(current=None, texts=slow_ocr)
        viewer.control.ready = True
        async with channel(viewer.console_url) as ws:
            await read(ws, "hello")
            await ws.send(json.dumps({"type": "roi_ocr", "region": [0, 0, 1, 1], "rid": 1}))
            await asyncio.wait_for(started.wait(), 2)
            lease = (await call(ws, "take"))["result"]
            assert lease and viewer.control.active
            assert (await call(ws, "emergency"))["result"]
            assert not viewer.control.active
            finish.set()
            assert (await read(ws, "reply"))["rid"] == 1


async def test_workflow_and_agent_interrupt_context_and_approval():
    ctl = ControlArbiter(browser())
    assert InspectionControl is ControlArbiter
    ctl.ready = True
    await ctl.dispatch(
        {"type": "schedule", "steps": [{"name": "map"}, {"name": "reload"}], "index": 1}
    )
    task = ctl.start_step(asyncio.sleep(5), "reload")
    assert ctl.state == ControlState.WORKFLOW_RUNNING
    await ctl.dispatch({"type": "emergency"})
    assert task.cancelled() and ctl.paused_step == 1 and not ctl.running
    ctl.complete(task)
    ctl.returned = False
    ctl.agent_provider = Mock(public=lambda: {"model": "offline", "host": "local"})
    await ctl.dispatch({"type": "agent_start", "request": {"goal": "原地观察"}})
    assert ctl.state == "AGENT_RUNNING"
    waiting = ctl.start_step(ctl.wait_for_approval(), "approval")
    await asyncio.sleep(0)
    assert ctl.state == "AGENT_WAITING_APPROVAL"
    await ctl.dispatch({"type": "agent_steer", "text": "沿右侧道路继续"})
    assert ctl.steer_queue.get_nowait() == "沿右侧道路继续"
    await ctl.dispatch({"type": "agent_approval", "approved": False})
    assert await waiting is False
    ctl.complete(waiting)
    ctl.on_pause_agent = lambda request: {"goal": request.goal, "context": 42}
    lease = await ctl.dispatch({"type": "take"}, client_id="one")
    assert ctl.state == "HUMAN_PAUSED_AGENT" and ctl.paused_agent["context"] == 42
    await ctl.dispatch({"type": "return", "id": lease}, client_id="one")
    assert ctl.agent_request is None and not ctl.running and ctl.paused_agent["goal"] == "原地观察"
    await ctl.stop()
    assert ctl.state == "STOPPING"


async def test_explicit_stop_interrupts_an_approval_instead_of_queuing_steering():
    ctl = ControlArbiter(browser())
    ctl.ready = True
    ctl.agent_provider = Mock(public=lambda: {"model": "offline", "host": "local"})
    await ctl.dispatch({"type": "agent_start", "request": {"goal": "原地观察"}})
    waiting = ctl.start_step(ctl.wait_for_approval(), "approval")
    await asyncio.sleep(0)
    assert ctl.state == "AGENT_WAITING_APPROVAL"
    await ctl.dispatch({"type": "agent_steer", "text": "停止"})
    assert waiting.cancelled() and ctl.steer_queue.empty()
    assert not ctl.agent_request and not ctl.running


async def test_legacy_sampling_and_runtime_provider(tmp_path, monkeypatch):
    from cloud_nte.game.modules.overworld_v2.road_survey import PatrolSamplingControl

    monkeypatch.setenv("CLOUD_NTE_AGENT_BASE_URL", "http://localhost:12345")
    monkeypatch.setenv("CLOUD_NTE_AGENT_API_KEY", "private-key")
    viewer = InspectionViewer(browser(), tmp_path, control=True)
    viewer.control = PatrolSamplingControl(viewer.browser)
    viewer.start_server()
    viewer.control.ready = True
    try:
        async with httpx.AsyncClient(base_url=viewer.console_url, trust_env=False) as client:
            configured = await client.post("api", json={"type": "agent_config", "source": "env"})
            assert configured.json()["result"]["host"] == "localhost:12345"
            assert "private-key" not in configured.text
            taken = await client.post("api", json={"type": "take", "segment": "路口"})
            assert taken.json()["ok"] and viewer.control.segment == "路口"
            impostor = await client.post(
                "api", json={"type": "return", "id": taken.json()["result"], "client_id": "second"}
            )
            assert not impostor.json()["result"]
            assert (await client.post("api", json={"type": "status"})).json()["result"]["active"]
            returned = await client.post(
                "api", json={"type": "return", "id": taken.json()["result"]}
            )
            assert returned.json()["result"] and viewer.control.returned
    finally:
        await viewer.__aexit__(None, None, None)


def test_console_defaults_aliases_and_lock(tmp_path):
    from filelock import FileLock

    default = parse_args([])
    assert default.control and default.open and default.skip_basics and default.pause_on_ready
    for flag in ("--no-open", "--control-url-only"):
        args = parse_args([flag, "--agent", "env"])
        assert args.control and not args.open and args.agent == "env"
    assert not parse_args(["--view-only"]).control
    assert not parse_args(["--viewer-url-only"]).open
    with FileLock(tmp_path / ".controller.lock"), pytest.raises(SystemExit, match="正在使用"):
        console(["--data-dir", str(tmp_path), "--no-open"])
