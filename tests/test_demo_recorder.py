import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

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
