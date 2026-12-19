import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from cloud_nte.game.inspection.control import InspectionControl
from cloud_nte.game.modules.overworld_v2 import recording
from cloud_nte.game.modules.overworld_v2.parking import DOORSTEP, ENTRANCE_STOP
from cloud_nte.game.modules.overworld_v2.routes import INNER_FORK
from cloud_nte.runtime.browser import TaskError


def setup_game(tmp_path):
    browser = SimpleNamespace(profile=tmp_path / "profiles" / "test-account",
                              page=SimpleNamespace(mouse=Mock()), input=AsyncMock())
    browser.input.held = set()
    return SimpleNamespace(browser=browser, ctx=SimpleNamespace(log=Mock()), capture_evidence=AsyncMock())


async def test_parked_pose_requires_fresh_zero_after_map_fade(monkeypatch):
    game = SimpleNamespace(frame=AsyncMock())
    monkeypatch.setattr(recording, "reference", lambda frame: frame)
    monkeypatch.setattr(recording.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(recording, "vehicle_map_fix", AsyncMock(return_value=(DOORSTEP.point, 0.)))
    meter = Mock(side_effect=[True, *([False] * 5), True])
    monkeypatch.setattr(recording, "stopped_police_meter", meter)
    assert await recording.parked_pose(game) == [*DOORSTEP.point, 0.]
    meter.side_effect = [True, *([False] * 8)]
    with pytest.raises(ValueError, match="零速"):
        await recording.parked_pose(game)


async def test_record_drive_and_replay_overlapping_inputs(tmp_path, monkeypatch):
    from cloud_nte.game.inspection import control

    now = 100.
    recording_clock = SimpleNamespace(monotonic=lambda: now)
    monkeypatch.setattr(control, "time", recording_clock)
    monkeypatch.setattr(recording, "time", recording_clock)
    game = setup_game(tmp_path)
    pose = [*ENTRANCE_STOP, 358.]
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
    now += .010
    await send("key_up", key="KeyA")
    await send("key_up", key="KeyW")
    await send("record_save")
    path = recording.route_path(game.browser)
    saved = json.loads(path.read_text())
    assert saved["version"] == 2 and saved["start"] == pose
    events = saved["events"]
    assert [e["type"] for e in events] == ["key_down", "key_down", "move", "key_up", "key_up"]
    assert events[0]["ms"] == 0 and events[-1]["ms"] == saved["duration_ms"] == 10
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

@pytest.mark.parametrize(("version", "point"), [(1, INNER_FORK), (2, ENTRANCE_STOP)])
async def test_full_patrol_selects_account_recording_after_gate(tmp_path, monkeypatch, version, point):
    from cloud_nte.game.modules.overworld_v2 import workflow

    game = setup_game(tmp_path)
    pose = [*point, 0]
    path = recording.route_path(game.browser)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(dict(version=version, start=pose, end=pose, duration_ms=10, events=[
        dict(type="key_down", key="KeyW", ms=0), dict(type="key_up", key="KeyW", ms=10)])))
    gate = {"gate": point, "heading": 0, "stopped": True}
    arrival = AsyncMock(return_value=gate)
    monkeypatch.setattr(workflow, "drive_to_camp_gate", arrival)
    monkeypatch.setattr(recording, "parked_pose", AsyncMock(return_value=pose))
    current = {}
    result = await workflow.stage_drive_to_gate_and_patrol(
        game, workflow.OverworldV2Defaults(), just_boarded=True, current_round=current)
    arrival.assert_awaited_once_with(game, just_boarded=True, **({"crossing_only": True} if version == 2 else {}))
    assert result["mode"] == "recording" and current["position"] == list(point)

async def test_begin_requires_actual_northbound_entrance_not_old_fork(tmp_path, monkeypatch):
    game = setup_game(tmp_path)
    pose = AsyncMock(side_effect=[[*INNER_FORK, 0.], [*ENTRANCE_STOP, 355.], [*ENTRANCE_STOP, 354.]])
    monkeypatch.setattr(recording, "parked_pose", pose)
    recorder = recording.CampRecorder(game)
    with pytest.raises(ValueError):
        await recorder.begin()
    await recorder.begin()
    assert recorder.start == [*ENTRANCE_STOP, 355.]
    with pytest.raises(ValueError):
        await recorder.begin()


async def test_replay_repositions_to_the_saved_actual_pose_before_input(tmp_path, monkeypatch):
    game = setup_game(tmp_path)
    x, y = ENTRANCE_STOP
    start = [x+.006, y, 4.]
    origin = [x-.006, y, 357.]
    pose = AsyncMock(side_effect=[origin, start])
    monkeypatch.setattr(recording, "parked_pose", pose)
    align = AsyncMock(return_value=(start[:2], start[2], []))
    monkeypatch.setattr(recording, "align_parking", align)
    route = dict(version=2, start=start, end=start, duration_ms=10, events=[
        dict(type="key_down", key="KeyW", ms=0), dict(type="key_up", key="KeyW", ms=10)])
    result = await recording.replay(game, recording.route_path(game.browser), route=route, align_start=True)
    target = align.await_args.kwargs["parking_target"]
    assert target.point == tuple(start[:2]) and target.heading == 4.
    assert not target.accepts(start[:2], 6.)
    assert result["events"] == 2


def test_demo_converts_actual_key_holds_and_relative_turns_on_the_frame_clock(tmp_path):
    start = [*DOORSTEP.point, 4.]
    (tmp_path / "start.json").write_text(json.dumps({"start": start}))
    samples = [
        (100, "keydown", {"key": "Escape"}), (110, "keyup", {"key": "Escape"}),
        (180, "mousemove", {"dx": 80, "dy": 60, "relative": False}),
        (250, "keydown", {"key": "KeyW"}), (260, "keydown", {"key": "KeyW"}),
        (300, "keydown", {"key": "KeyD"}), (310, "mousemove", {"dx": -7, "dy": 2, "relative": True}),
        (320, "mousemove", {"dx": 400, "dy": 200, "relative": False}),
        (400, "keyup", {"key": "KeyD"}), (900, "keyup", {"key": "KeyW"}),
    ]
    (tmp_path / "timeline.jsonl").write_text("\n".join(json.dumps({"at": t, "type": k, **fields}) for t, k, fields in samples))
    route = recording.reference_route(tmp_path, [.5, .8, 180.])
    assert route["version"] == 3 and route["duration_ms"] == 650.
    assert [e["ms"] for e in route["events"]] == [0., 50., 60., 150., 650.]
    assert route["events"][2] == {"type": "move", "dx": -7, "dy": 2, "ms": 60.}


async def test_doorstep_demo_replays_without_driving_to_the_old_inner_stop(tmp_path, monkeypatch):
    from cloud_nte.game.modules.overworld_v2 import workflow

    game = setup_game(tmp_path)
    pose = [*DOORSTEP.point, 358.]
    route = {"version": 3, "start": pose, "end": pose, "duration_ms": 10, "events": [
        {"type": "key_down", "key": "KeyW", "ms": 0}, {"type": "key_up", "key": "KeyW", "ms": 10}]}
    path = recording.route_path(game.browser)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(route))
    launch = {"point": (.27, 1.58), "heading": 258.}
    gate = {"gate": DOORSTEP.point, "heading": 358., "stopped": True}
    approach = AsyncMock(return_value=gate)
    inner = AsyncMock()
    monkeypatch.setattr(workflow, "drive_to_doorstep", approach)
    monkeypatch.setattr(workflow, "drive_to_camp_gate", inner)
    monkeypatch.setattr(recording, "parked_pose", AsyncMock(return_value=pose))
    result = await workflow.stage_drive_to_gate_and_patrol(game, workflow.OverworldV2Defaults(), just_boarded=True, doorstep_launch=launch)
    assert result["gate"] == gate and result["events"] == 2
    approach.assert_awaited_once_with(game, launch)
    inner.assert_not_awaited()
