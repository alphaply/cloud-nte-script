import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from cloud_nte.game.common.visual import load_template
from cloud_nte.game.inspection.control import ControlArbiter
from cloud_nte.game.inspection.demo_recorder import DemoRecorder, replay_demo


def test_export_sequence_python_and_skill(tmp_path):
    demo = DemoRecorder(tmp_path, clock=lambda: 0)
    demo.append(dict(type="key_down", key="KeyW"), 0)
    demo.append(dict(type="key_up", key="KeyW"), 0.625)
    demo.append(dict(type="down", button="left", x=0.3, y=0.7), 0.65)
    demo.append(dict(type="up", button="left", x=0.3, y=0.7), 0.7)
    demo.append(dict(type="move", dx=5, dy=1), 0.71)
    demo.append(dict(type="move", dx=-1, dy=4), 0.72)
    demo.append(dict(type="wheel", dx=1, dy=2), 0.8)
    demo.append(dict(type="down", button="right", x=0.2, y=0.1), 0.9)
    demo.append(dict(type="point", x=0.3, y=0.2), 1.0)
    demo.append(dict(type="up", button="right", x=0.4, y=0.5), 1.2)
    demo.append(dict(type="checkpoint", label="开门"), 1.3)
    result = demo.export("新活动")
    sequence = result["sequence"]
    assert sequence["type"] == "sequence"
    assert [e["type"] for e in sequence["steps"]] == [
        "hold",
        "click",
        "relative",
        "wheel",
        "drag",
        "checkpoint",
    ]
    hold, click, delta, wheel, drag, mark = sequence["steps"]
    assert hold["seconds"] == 0.625 and click["x"] == 0.3 and click["y"] == 0.7
    assert delta["dx"] == 4 and delta["dy"] == 5 and wheel["dy"] == 2
    assert drag["start"] == (0.2, 0.1) and drag["end"] == (0.4, 0.5) and mark["label"] == "开门"
    assert "await io.hold('KeyW', 0.625)" in result["python"]
    compile(result["python"], "demo", "exec")
    path = Path(result["macro"])
    assert path == tmp_path / "agent-skills/macros/新活动.json"
    skill = json.loads(path.read_text())
    assert skill["version"] == 1 and skill["steps"][0] == hold
    ControlArbiter(None).schedule({"steps": [skill]})
    with pytest.raises(ValueError):
        demo.export("../outside")


async def test_chords_replay_in_order_and_release_on_failure(tmp_path):
    demo = DemoRecorder(tmp_path, clock=lambda: 0)
    for kind, key in [
        ("key_down", "ShiftLeft"),
        ("key_down", "KeyW"),
        ("key_up", "ShiftLeft"),
        ("key_up", "KeyW"),
    ]:
        demo.append({"type": kind, "key": key})
    demo.checkpoint("入口")
    io = AsyncMock()
    game = SimpleNamespace(
        browser=SimpleNamespace(input=io), ctx=Mock(), capture_evidence=AsyncMock()
    )
    await replay_demo(game, demo.sequence()["steps"])
    assert [c[0] for c in io.mock_calls] == ["key_down", "key_down", "key_up", "key_up", "release"]
    game.capture_evidence.assert_awaited_once()
    io.key_up.side_effect = ValueError("中断")
    with pytest.raises(ValueError):
        await replay_demo(game, demo.sequence()["steps"])
    assert io.release.await_count == 2


async def test_demo_only_records_delivered_events_and_excludes_camp(tmp_path):
    page = Mock(mouse=AsyncMock())
    page.locator.return_value.first.bounding_box = AsyncMock(
        return_value={"width": 960, "height": 540}
    )
    browser = SimpleNamespace(page=page, input=AsyncMock())
    browser.input.held = set()
    ctl = ControlArbiter(browser)
    ctl.data_dir = tmp_path
    ctl.ready = True
    ctl.recorder = AsyncMock()
    lease = await ctl.dispatch({"type": "take"})

    async def send(kind, **fields):
        return await ctl.dispatch(dict(type=kind, id=lease, **fields))

    await send("demo_begin")
    assert ctl.state == "RECORDING"
    with pytest.raises(ValueError):
        await send("record_begin")
    await send("key_down", key="KeyW")
    await send("key_up", key="KeyW")
    await send("checkpoint")
    result = await send("demo_save", name="door")
    assert ctl.state == "HUMAN_CONTROL" and len(result["sequence"]["steps"]) == 2
    await send("demo_begin")
    await send("return")
    assert ctl.demo is None and not ctl.active
    ctl.recorder.begin.assert_not_awaited()


def _solid_frame(color=(80, 160, 240), width=320, height=180):
    import numpy as np

    frame = np.empty((height, width, 3), dtype=np.uint8)
    frame[:, :] = color
    return frame


def _encode_jpeg(pixels):
    import cv2

    ok, encoded = cv2.imencode(".jpg", pixels)
    assert ok
    return encoded.tobytes()


def _control_with_frames(tmp_path, frame_fn):
    page = Mock(mouse=AsyncMock())
    page.locator.return_value.first.bounding_box = AsyncMock(
        return_value={"x": 0, "y": 0, "width": 1920, "height": 1080}
    )
    browser = SimpleNamespace(page=page, input=AsyncMock())
    browser.input.held = set()
    ctl = ControlArbiter(browser)
    ctl.data_dir = tmp_path
    ctl.ready = True
    ctl.capture_frame = frame_fn
    return ctl


async def test_frame_bundle_drag_mid_right_rotate_checkpoint_and_sanitization(tmp_path):
    calls = 0

    async def fake_capture():
        nonlocal calls
        calls += 1
        return _encode_jpeg(_solid_frame(color=(40 + calls * 10, 120, 220), width=640, height=360))

    ctl = _control_with_frames(tmp_path, fake_capture)
    lease = await ctl.dispatch({"type": "take"})

    async def send(kind, **fields):
        return await ctl.dispatch(dict(type=kind, id=lease, **fields))

    started = await send(
        "demo_begin", name="chess_run", capture_frames=True, sanitize=True, after_delay_ms=50
    )
    assert started["capture_frames"] is True and started["bundle_dir"]
    assert ctl.status()["demo_info"]["bundle_dir"] == started["bundle_dir"]

    # Drag with 20 high-frequency point events + mid-drag right-click rotation.
    await send("down", button="left", x=0.2, y=0.8)
    for i in range(1, 21):
        await send("point", x=0.2 + i * 0.015, y=0.8 - i * 0.015)
    assert calls == 1  # High-frequency point events must never capture frames.

    await send("down", button="right", x=0.5, y=0.5)
    await send("up", button="right", x=0.5, y=0.5)
    await asyncio.sleep(0.08)  # Let mid-drag right-click delayed frame settle.
    assert calls == 2

    await send("point", x=0.6, y=0.4)
    await send("up", button="left", x=0.6, y=0.4)
    await asyncio.sleep(0.08)  # Let drag after_frame settle.
    assert calls == 3

    cp = await send("checkpoint", label="摆放完成")
    assert cp["frame"] and cp["label"] == "摆放完成"
    assert calls == 4

    result = await send("demo_save", name="chess_run")
    bundle = result["bundle"]
    bundle_dir = Path(bundle["bundle_dir"])
    assert bundle["status"] == "saved"
    assert bundle["frames_saved"] == 4
    assert bundle["dropped_frames"] == 0
    assert bundle["video_size"] == {"width": 640, "height": 360}
    assert Path(result["macro"]).is_file()
    assert (bundle_dir / "macro.json").is_file()

    manifest = json.loads((bundle_dir / "manifest.json").read_text("utf-8"))
    assert manifest["status"] == "saved"
    assert manifest["sanitize"] is True
    assert manifest["masked"] == ["bottom_uid", "chat"]
    assert manifest["frames_saved"] == 4
    assert manifest["video_size"] == {"width": 640, "height": 360}

    rows = [
        json.loads(line)
        for line in (bundle_dir / "events.jsonl").read_text("utf-8").splitlines()
        if line.strip()
    ]
    assert [r["type"] for r in rows] == ["mid_button", "drag", "checkpoint"]
    mid, drag, mark = rows
    assert mid["button"] == "right" and mid["parent_seq"] == drag["seq"]
    assert drag["before_frame"] and drag["after_frame"] and mid["after_frame"]
    assert mark["frame"] and mark["label"] == "摆放完成"

    for rel in (drag["before_frame"], mid["after_frame"], drag["after_frame"], mark["frame"]):
        img_path = bundle_dir / rel
        assert img_path.is_file()
        img = load_template(img_path)
        assert img is not None and img.shape == (360, 640, 3)
        # Bottom UID band (y >= 95%) and bottom-left chat (y >= 79%, x < 23%) are masked to 0.
        assert int(img[350:, :].max()) == 0
        assert int(img[300:, :140].max()) == 0
        # Active playfield retains original non-zero color.
        assert int(img[100, 320].max()) > 100


@pytest.mark.parametrize("release_order", [("right", "middle", "left"), ("left", "right", "middle")])
async def test_overlapping_mouse_releases_keep_every_trace_and_parent(tmp_path, release_order):
    ctl = _control_with_frames(tmp_path, AsyncMock(return_value=_solid_frame()))
    lease = await ctl.dispatch({"type": "take"})
    await ctl.dispatch(dict(type="demo_begin", id=lease, name="chord", capture_frames=True))
    for kind, buttons in [("down", ("left", "right", "middle")), ("up", release_order)]:
        for button in buttons:
            await ctl.dispatch(dict(type=kind, id=lease, button=button, x=0.25, y=0.4))
    result = await ctl.dispatch(dict(type="demo_save", id=lease, name="chord"))
    rows = [json.loads(line) for line in Path(result["bundle"]["events_file"]).read_text().splitlines()]
    assert [row["button"] for row in rows] == list(release_order)
    drag = next(row for row in rows if row["type"] == "drag")
    assert drag["button"] == "left"
    children = [row for row in rows if row["type"] == "mid_button"]
    assert sorted(row["seq"] for row in children) == drag["mid_actions"]
    assert all(row["parent_seq"] == drag["seq"] and row["after_frame"] for row in children)


async def test_finish_during_delayed_capture_keeps_the_inflight_event(tmp_path):
    started = asyncio.Event()

    async def slow_capture():
        if not started.is_set() and demo.events:
            started.set()
            await asyncio.Event().wait()
        return _solid_frame()

    demo = DemoRecorder(tmp_path, capture_frames=True, capture_frame=slow_capture, after_delay_ms=50)
    demo.start()
    demo.append({"type": "key_down", "key": "KeyW"})
    demo.append({"type": "key_up", "key": "KeyW"})
    await asyncio.wait_for(started.wait(), 2)
    result = await demo.finish(status="draft")
    assert result["bundle"]["trace_count"] == 1
    row = json.loads(demo.events_path.read_text())
    assert row["key"] == "KeyW" and (demo.bundle_dir / row["after_frame"]).exists()


async def test_frame_bundle_unsanitized_keeps_bottom_regions(tmp_path):
    async def fake_capture():
        return _solid_frame(color=(90, 140, 210), width=320, height=180)

    ctl = _control_with_frames(tmp_path, fake_capture)
    lease = await ctl.dispatch({"type": "take"})
    await ctl.dispatch(
        dict(type="demo_begin", id=lease, name="raw", capture_frames=True, sanitize=False, after_delay_ms=50)
    )
    await ctl.dispatch(dict(type="checkpoint", id=lease, label="原图"))
    result = await ctl.dispatch(dict(type="demo_save", id=lease, name="raw"))
    bundle_dir = Path(result["bundle"]["bundle_dir"])
    manifest = json.loads((bundle_dir / "manifest.json").read_text("utf-8"))
    assert manifest["sanitize"] is False and manifest["masked"] == []
    rows = [json.loads(line) for line in (bundle_dir / "events.jsonl").read_text("utf-8").splitlines()]
    img = load_template(bundle_dir / rows[0]["frame"])
    assert tuple(int(c) for c in img[175, 10]) == (90, 140, 210)


async def test_rapid_clicks_preempt_and_reuse_before_frame_as_previous_after(tmp_path):
    calls = 0

    async def fake_capture():
        nonlocal calls
        calls += 1
        return _solid_frame(color=(calls * 20, 100, 150))

    ctl = _control_with_frames(tmp_path, fake_capture)
    lease = await ctl.dispatch({"type": "take"})

    async def send(kind, **fields):
        return await ctl.dispatch(dict(type=kind, id=lease, **fields))

    await send("demo_begin", name="fast_clicks", capture_frames=True, after_delay_ms=250)
    # Click 1
    await send("down", button="left", x=0.3, y=0.3)
    await send("up", button="left", x=0.3, y=0.3)
    # Click 2 arrives immediately before click 1's 250ms after_delay timer fires.
    await asyncio.sleep(0.02)
    await send("down", button="left", x=0.6, y=0.6)
    await send("up", button="left", x=0.6, y=0.6)

    result = await send("demo_save", name="fast_clicks")
    bundle_dir = Path(result["bundle"]["bundle_dir"])
    rows = [json.loads(line) for line in (bundle_dir / "events.jsonl").read_text("utf-8").splitlines()]
    assert len(rows) == 2
    assert calls == 3  # 1st before, shared 2nd before == 1st after, 2nd after on finish
    assert result["bundle"]["frames_saved"] == 3
    assert rows[0]["after_reused"] is True
    assert rows[0]["after_frame"] == rows[1]["before_frame"]
    assert rows[1]["after_frame"] is not None
    for row in rows:
        assert (bundle_dir / row["before_frame"]).is_file()
        assert (bundle_dir / row["after_frame"]).is_file()


async def test_keyboard_chord_and_burst_throttling(tmp_path):
    calls = 0

    async def fake_capture():
        nonlocal calls
        calls += 1
        return _solid_frame(color=(50, 80, 120))

    demo = DemoRecorder(
        tmp_path,
        name="keys",
        capture_frames=True,
        after_delay_ms=50,
        key_throttle_ms=200,
        capture_frame=fake_capture,
    ).start()

    # Chord: ShiftLeft + KeyW should capture only 1 before_frame and 1 after_frame.
    for ev in (
        {"type": "key_down", "key": "ShiftLeft"},
        {"type": "key_down", "key": "KeyW"},
        {"type": "key_up", "key": "KeyW"},
        {"type": "key_up", "key": "ShiftLeft"},
    ):
        before = await demo.before_input(ev)
        demo.append(ev, before_state=before)
    assert calls == 1

    # Immediate burst tap within key_throttle_ms should not spam extra before captures.
    for key in ("KeyR", "KeyR"):
        ev_down = {"type": "key_down", "key": key}
        b = await demo.before_input(ev_down)
        demo.append(ev_down, before_state=b)
        ev_up = {"type": "key_up", "key": key}
        b2 = await demo.before_input(ev_up)
        demo.append(ev_up, before_state=b2)

    assert calls == 1  # Burst taps stayed throttled until final after_frame.
    result = await demo.finish("keys", status="saved")
    assert calls == 2  # Final after_frame captured on finish.
    rows = [
        json.loads(line)
        for line in (Path(result["bundle"]["bundle_dir"]) / "events.jsonl")
        .read_text("utf-8")
        .splitlines()
    ]
    assert rows[0]["type"] == "chord" and rows[0]["keys"] == ["ShiftLeft", "KeyW"]
    assert rows[-1]["after_frame"] is not None


async def test_frame_and_byte_limits_prevent_runaway_and_dangling_refs(tmp_path):
    async def fake_capture():
        return _solid_frame(color=(123, 45, 67), width=320, height=180)

    # 1. max_frames limit
    demo = DemoRecorder(
        tmp_path, name="cap_frames", capture_frames=True, after_delay_ms=50,
        capture_frame=fake_capture, max_frames=2,
    ).start()
    for i in range(4):
        await demo.record_checkpoint(f"cp{i}")
    saved = await demo.finish("cap_frames", status="saved")
    bdir = Path(saved["bundle"]["bundle_dir"])
    assert saved["bundle"]["frames_saved"] == 2
    assert saved["bundle"]["dropped_frames"] >= 2
    assert saved["bundle"]["limit_reached"] is True
    rows = [json.loads(line) for line in (bdir / "events.jsonl").read_text("utf-8").splitlines()]
    assert len(rows) == 4
    assert sum(1 for r in rows if r["frame"] is not None) == 2
    for r in rows:
        if r["frame"]:
            assert (bdir / r["frame"]).is_file()

    # 2. max_bytes limit (small enough that at most 1 PNG fits, 2nd PNG must be dropped cleanly)
    demo_bytes = DemoRecorder(
        tmp_path, name="cap_bytes", capture_frames=True, after_delay_ms=50,
        capture_frame=fake_capture, max_frames=10, max_bytes=1200,
    ).start()
    await demo_bytes.record_checkpoint("first")
    await demo_bytes.record_checkpoint("second")
    saved_b = await demo_bytes.finish("cap_bytes", status="saved")
    bdir_b = Path(saved_b["bundle"]["bundle_dir"])
    rows_b = [json.loads(line) for line in (bdir_b / "events.jsonl").read_text("utf-8").splitlines()]
    assert saved_b["bundle"]["limit_reached"] is True
    assert saved_b["bundle"]["frames_saved"] <= 1
    for r in rows_b:
        if r["frame"]:
            assert (bdir_b / r["frame"]).is_file()


async def test_unexpected_release_preserves_draft_bundle(tmp_path):
    async def fake_capture():
        return _solid_frame(color=(30, 200, 90))

    ctl = _control_with_frames(tmp_path, fake_capture)
    lease = await ctl.dispatch({"type": "take"})
    await ctl.dispatch(
        dict(type="demo_begin", id=lease, name="interrupted_run", capture_frames=True, after_delay_ms=200)
    )
    await ctl.dispatch(dict(type="down", id=lease, button="left", x=0.25, y=0.75))
    await ctl.dispatch(dict(type="point", id=lease, x=0.45, y=0.55))
    # Simulate unexpected F8 / emergency release while still holding left mouse button!
    await ctl.dispatch(dict(type="emergency", id=lease))

    assert not ctl.active and ctl.demo is None and not ctl.recording
    ctl.browser.input.release.assert_awaited()
    draft = ctl.status().get("last_demo")
    assert draft is not None and draft["status"] == "draft"
    bdir = Path(draft["bundle_dir"])
    manifest = json.loads((bdir / "manifest.json").read_text("utf-8"))
    assert manifest["status"] == "draft"
    assert manifest["frames_saved"] >= 1
    assert (bdir / "macro.json").is_file()
    rows = [json.loads(line) for line in (bdir / "events.jsonl").read_text("utf-8").splitlines()]
    assert len(rows) == 1 and rows[0]["interrupted"] is True
    assert (bdir / rows[0]["before_frame"]).is_file()


async def test_ws_end_to_end_frame_recording_status_and_draft_on_disconnect(tmp_path):
    from websockets.asyncio.client import connect

    from cloud_nte.game.inspection.viewer import InspectionViewer

    page = Mock(mouse=AsyncMock())
    page.locator.return_value.first.bounding_box = AsyncMock(
        return_value={"x": 0, "y": 0, "width": 1920, "height": 1080}
    )
    io = AsyncMock()
    io.held = set()
    browser = SimpleNamespace(page=page, input=io)
    out = tmp_path / "game-inspection"
    out.mkdir()

    async def fake_capture():
        return _solid_frame(color=(70, 130, 190))

    async with InspectionViewer(browser, out, control=True, open_window=False) as viewer:
        viewer.control.ready = True
        viewer.control.capture_frame = fake_capture
        ws_url = viewer.console_url.replace("http:", "ws:") + "ws"

        async def call(ws, kind, **kwargs):
            await ws.send(json.dumps(dict(type=kind, rid=7, **kwargs)))
            while True:
                msg = json.loads(await ws.recv())
                if msg["type"] == "reply" and msg["rid"] == 7:
                    return msg

        async with connect(ws_url, proxy=None) as ws:
            hello = json.loads(await ws.recv())
            assert hello["type"] == "hello"
            lease = (await call(ws, "take"))["result"]
            begin = await call(ws, "demo_begin", id=lease, name="ws_e2e", capture_frames=True, after_delay_ms=50)
            assert begin["ok"] and begin["result"]["capture_frames"] is True
            assert (await call(ws, "down", id=lease, button="left", x=0.4, y=0.6))["ok"]
            assert (await call(ws, "up", id=lease, button="left", x=0.4, y=0.6))["ok"]
            # Abruptly drop WebSocket without calling demo_save -> draft must be saved!
        await asyncio.sleep(0.05)
        draft = viewer.control.status().get("last_demo")
        assert draft is not None and draft["status"] == "draft"
        bdir = Path(draft["bundle_dir"])
        assert (bdir / "manifest.json").is_file()
        assert json.loads((bdir / "manifest.json").read_text("utf-8"))["status"] == "draft"
        assert (bdir / "events.jsonl").is_file()
