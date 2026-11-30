import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from cloud_nte.game.inspection.control import InspectionControl
from cloud_nte.game.modules.overworld_v2 import recording
from cloud_nte.game.modules.overworld_v2.routes import INNER_FORK
from cloud_nte.runtime.browser import TaskError


def setup_game(tmp_path):
    browser = SimpleNamespace(profile=tmp_path / "profiles" / "test-account",
                              page=SimpleNamespace(mouse=Mock()), input=AsyncMock())
    browser.input.held = set()
    return SimpleNamespace(browser=browser, ctx=SimpleNamespace(log=Mock()), capture_evidence=AsyncMock())


async def test_record_drive_and_replay_overlapping_inputs(tmp_path, monkeypatch):
    game = setup_game(tmp_path)
    pose = [*INNER_FORK, 350.]
    monkeypatch.setattr(recording, "parked_pose", AsyncMock(return_value=pose))
    ctl = InspectionControl(game.browser)
    ctl.active = True
    ctl.recorder = recording.CampRecorder(game)

    async def send(kind, **fields):
        return await ctl.dispatch(dict(type=kind, id=ctl.generation, **fields))

    await send("record_begin")
    await send("key_down", key="KeyW")
    await send("key_down", key="KeyA")
    await send("point", x=.2, y=.3)
    await send("move", dx=11, dy=-3)
    await asyncio.sleep(.01)
    await send("key_up", key="KeyA")
    await send("key_up", key="KeyW")
    await send("record_save")
    path = recording.route_path(game.browser)
    events = json.loads(path.read_text())["events"]
    assert [e["type"] for e in events] == ["key_down", "key_down", "move", "key_up", "key_up"]
    assert events[0]["ms"] == 0 and events[-1]["ms"] >= 9
    original = path.read_bytes()
    await send("record_begin")
    await send("key_down", key="KeyS")
    await send("return")
    assert not ctl.recording and path.read_bytes() == original
    game.browser.input.reset_mock()
    assert (await recording.replay(game, path))["events"] == 5
    assert [c[0] for c in game.browser.input.mock_calls] == [
        "key_down", "key_down", "move_relative", "key_up", "key_up", "release"]


@pytest.mark.parametrize("failure", ["heading", "endpoint", "delay", "cancel", "unpaired"])
async def test_replay_releases_on_failure(tmp_path, monkeypatch, failure):
    game = setup_game(tmp_path)
    start = [*INNER_FORK, 0]
    events = [{"type": "key_down", "key": "KeyW", "ms": 0},
              {"type": "key_up", "key": "KeyW", "ms": 10}]
    route = dict(version=1, start=start, end=start, duration_ms=10,
                 events=events[:1] if failure == "unpaired" else events)
    path = tmp_path / "test.json"
    path.write_text(json.dumps(route))
    pose = [*INNER_FORK, 180] if failure == "heading" else start
    end = [0, 0, 0] if failure == "endpoint" else start
    monkeypatch.setattr(recording, "parked_pose", AsyncMock(side_effect=[pose, end]))
    if failure == "delay":
        async def stall(_):
            await asyncio.sleep(.5)
        game.browser.input.key_down.side_effect = stall
    if failure == "cancel":
        game.browser.input.key_down.side_effect = asyncio.CancelledError
    with pytest.raises(asyncio.CancelledError if failure == "cancel" else TaskError):
        await recording.replay(game, path)
    game.browser.input.release.assert_awaited()
    if failure in {"heading", "unpaired"}:
        game.browser.input.key_down.assert_not_awaited()
    if failure == "delay":
        game.browser.input.key_up.assert_not_awaited()

async def test_full_patrol_selects_account_recording_after_gate(tmp_path, monkeypatch):
    from cloud_nte.game.modules.overworld_v2 import workflow

    game = setup_game(tmp_path)
    pose = [*INNER_FORK, 0]
    path = recording.route_path(game.browser)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(dict(version=1, start=pose, end=pose, duration_ms=10, events=[
        dict(type="key_down", key="KeyW", ms=0), dict(type="key_up", key="KeyW", ms=10)])))
    gate = {"gate": INNER_FORK, "heading": 0, "stopped": True}
    arrival = AsyncMock(return_value=gate)
    monkeypatch.setattr(workflow, "drive_to_camp_gate", arrival)
    monkeypatch.setattr(recording, "parked_pose", AsyncMock(return_value=pose))
    current = {}
    result = await workflow.stage_drive_to_gate_and_patrol(
        game, workflow.OverworldV2Defaults(), just_boarded=True, current_round=current)
    arrival.assert_awaited_once_with(game, just_boarded=True)
    assert result["mode"] == "recording" and current["position"] == list(INNER_FORK)
