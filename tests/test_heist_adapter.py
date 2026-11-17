import asyncio
import json
import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import cv2
import numpy as np
import pytest

from cloud_nte.browser import TaskError
from cloud_nte.game import heist_adapter
from cloud_nte.game.heist_adapter import BrowserRoute, HeistVision
from scripts.audit_heist_routes import browser_digest

TRACES = json.loads((Path(__file__).parent / "fixtures/heist_route_traces.json").read_text())


@pytest.mark.parametrize("scenario", TRACES["scenarios"],
                         ids=lambda s: f"{s['route']}-{s['method']}-exit{s['exit']}")
async def test_complete_browser_route_matches_pinned_upstream_operations(scenario):
    actual = await browser_digest(scenario["route"], scenario["method"], scenario["exit"])
    assert actual == {key: scenario[key] for key in ("sha256", "operations", "recorded_seconds")}


@pytest.fixture
def route():
    game = SimpleNamespace(browser=SimpleNamespace(input=AsyncMock(), page=AsyncMock()),
                           ctx=SimpleNamespace(log=Mock()), texts=AsyncMock(), checkpoint=AsyncMock())
    adapter = BrowserRoute(game, {"fighters": [1, 4], "runner": 3, "avoider": 2,
                                  "method": "hotori", "utility": None})
    adapter.last_seen = heist_adapter.time.monotonic()
    adapter.active_slot = 2
    adapter.read_checkpoint = AsyncMock()
    return adapter


@pytest.fixture
def virtual_time(route, monkeypatch):
    clock = SimpleNamespace(now=100.0)
    monkeypatch.setattr(heist_adapter, "time", SimpleNamespace(monotonic=lambda: clock.now))
    original_sleep = asyncio.sleep

    async def sleep(seconds):
        clock.now += seconds
        route.last_seen = clock.now
        await original_sleep(0)

    monkeypatch.setattr(heist_adapter.asyncio, "sleep", sleep)
    route.last_seen = route.lease = clock.now
    route.controls.hold.side_effect = lambda _, seconds: None
    return clock


async def test_key_interval_throttles_without_extending_recorded_motion(route, virtual_time):
    assert await route.send_key("space", down_time=.06, interval=.25)
    after_first = virtual_time.now
    assert not await route.send_key("space", down_time=.06, interval=.25)
    assert virtual_time.now == after_first
    await route.sleep(.2)
    assert await route.send_key("space", down_time=.06, interval=.25)
    assert route.controls.key_down.await_count == 2
    assert virtual_time.now == pytest.approx(100.32)


async def test_door_retries_until_consumed_without_releasing_unrelated_direction(route, virtual_time):
    route.held = {"w", "d"}
    route.find_interac = AsyncMock(side_effect=[True, True, False])
    assert await route.wait_and_interact(direction="w")
    route.controls.key_up.assert_awaited_once_with("w")
    route.controls.hold.assert_awaited_once_with("f", .06)
    assert route.held == {"d"}
    assert virtual_time.now >= 100.7


async def test_missing_optional_door_returns_to_the_route_branch(route, virtual_time):
    route.find_interac = AsyncMock(return_value=False)
    assert not await route.wait_and_interact(time_out=.1, raise_timeout=False)
    route.controls.hold.assert_not_awaited()
    with pytest.raises(TaskError, match="交互点"):
        await route.wait_and_interact(time_out=.1, raise_timeout=True)


async def test_required_missing_interaction_stops_without_post_wait_or_followup(route, virtual_time):
    route.held = {"w", "d", "Shift"}
    route.mouse_held = {"left"}
    route.pick = True
    route.find_interac = AsyncMock(return_value=False)
    began = virtual_time.now
    with pytest.raises(TaskError) as caught:
        await route.wait_and_interact(direction="w", is_lock=True, time_out=.1, key_up_sleep=5)
        pytest.fail("Required checkpoint returned and would continue moving")
    assert caught.value.code == "heist_door_missing"
    assert virtual_time.now-began < .3  # No 5-second settling delay before stopping.
    route.controls.release.assert_awaited_once()
    assert not route.pick and not route.held and not route.mouse_held
    assert route.interaction["prompt_seen"] is False
    assert route.interaction["held_at_failure"] == ["Shift", "d", "w"]
    with pytest.raises(TaskError):
        await route.send_key_down("a")
    route.controls.key_down.assert_not_awaited()


async def test_imported_hotori_path_stops_at_third_door_and_keeps_source_location(route, monkeypatch):
    from cloud_nte.game.heist_routes.HeistPathB import HeistPathB

    operations = []
    for name in ("sleep", "switch_to_avoider", "send_key_down", "send_key_up", "send_key", "click"):
        async def record(*args, _name=name, **kwargs):
            operations.append((_name, args, kwargs))
        monkeypatch.setattr(route, name, record)
    # Two doors open, consume their prompts and finish unlocking; door 3 is absent.
    route.wait_until = AsyncMock(side_effect=[True]*8+[False])
    route.find_interac = AsyncMock(return_value=False)
    route.frames.close = AsyncMock()
    with pytest.raises(TaskError) as caught:
        try:
            await HeistPathB(route).goto_lg1_skip_Hotori()
        except TaskError as error:
            await route.__aexit__(type(error), error, error.__traceback__)
            raise
    details = caught.value.details["route"]
    assert details["checkpoint"]["index"] == 3
    assert details["checkpoint"]["timeout_seconds"] == 7.64
    assert details["location"]["function"] == "goto_lg1_skip_Hotori"
    assert details["location"]["file"] == "HeistPathB.py"
    assert details["segment"] == "浔、大厅前往LG1"
    assert operations[-1] == ("send_key_down", ("w",), {})
    assert route.wait_until.await_count == 9  # Never attempt the fourth interaction.


async def test_required_unlock_cannot_return_false_and_continue(route, virtual_time):
    route.wait_until = AsyncMock(return_value=True)
    route.find_interac = AsyncMock(return_value=True)
    with pytest.raises(TaskError) as caught:
        await route.wait_and_interact(is_lock=True)
    assert caught.value.code == "heist_unlock_unconfirmed"
    route.controls.release.assert_awaited_once()


async def test_loot_excludes_lock_time_but_keeps_minimum_walk_and_hold(route, virtual_time):
    route.vision.match = Mock(side_effect=[True] + [False] * 30)
    route.pixels = None
    async def lock_wait(*args, **kwargs):
        await route.sleep(1)
        return True
    route.wait_until = lock_wait
    await route.loot_safes_while_walking(direction="w", min_walk_time=.74, time_out=1.24,
                                        hold=True, send_pick=True)
    assert 103.74 <= virtual_time.now < 103.86
    assert route.held == {"w"}
    assert route.pick
    assert route.controls.key_down.await_count == 2
    route.controls.key_up.assert_awaited_once_with("w")


async def test_ocr_checkpoint_does_not_silently_change_route_movement(route, virtual_time):
    route.held = {"w", "d"}
    route.game.texts.return_value = [SimpleNamespace(text="LG1", score=.99)]
    assert await route.wait_ocr(.04, .23, .17, .28, re.compile("LG1"))
    assert route.held == {"w", "d"}
    route.controls.key_up.assert_not_awaited()


async def test_nonblocking_switch_keeps_route_timing_and_checks_two_new_frames(
        route, virtual_time, monkeypatch):
    pixels = np.zeros((480, 830, 3), dtype=np.uint8)
    route.game.frame = AsyncMock(side_effect=AssertionError("route must not take page screenshots"))
    route.frames.capture = AsyncMock(return_value=SimpleNamespace(pixels=pixels,
        captured_at=virtual_time.now, source="video_tiles"))
    route.frames.last_data = b"video-frame"
    monkeypatch.setattr(heist_adapter, "portrait_state", lambda frame: (3, (True,)*4, ()))
    assert await route.switch_to_runner(check_switched=False) == 3
    assert virtual_time.now == pytest.approx(100.06)
    assert route.switch_pending is not None
    await route.observe()
    assert route.switch_pending is not None
    await route.observe()
    assert route.switch_pending is None
    route.game.frame.assert_not_awaited()
    assert route.game.current.pixels.shape == (1080, 1920, 3)


async def test_slow_screenshot_fallback_is_rejected_before_timed_motion(route):
    route.frames.capture = AsyncMock(return_value=SimpleNamespace(source="screenshot"))
    with pytest.raises(TaskError, match="视频帧读取不可用"):
        await route.observe()
    route.controls.key_down.assert_not_awaited()


async def test_quick_pick_waits_then_alternates_scroll_without_renewing_route_lease(route, virtual_time):
    wheels, picked_at = [], []
    route.controls.hold.side_effect = lambda *_: picked_at.append(virtual_time.now)
    async def wheel(_, dy):
        wheels.append(dy)
        if len(wheels) == 6:
            raise asyncio.CancelledError
    route.game.browser.page.mouse.wheel.side_effect = wheel
    await route.send_key_down("f")
    lease = route.lease
    with pytest.raises(asyncio.CancelledError):
        await route.quick_pick()
    assert picked_at[0] >= 100.3
    assert wheels == [120, 120, 120, -120, -120, -120]
    assert route.lease == lease  # Background input cannot keep an abandoned route alive.


async def test_quick_pick_and_explicit_f_cannot_overlap(route):
    entered, release = asyncio.Event(), asyncio.Event()
    in_f, maximum = 0, 0
    async def hold(*_):
        nonlocal in_f, maximum
        in_f += 1
        maximum = max(maximum, in_f)
        entered.set()
        try:
            await release.wait()
        finally:
            in_f -= 1
    route.controls.hold.side_effect = hold
    route.pick = True
    picker = asyncio.create_task(route.quick_pick())
    await asyncio.wait_for(entered.wait(), 1)
    explicit = asyncio.create_task(route.send_key("f"))
    await asyncio.sleep(.01)
    route.pick = False
    release.set()
    await explicit
    picker.cancel()
    await asyncio.gather(picker, return_exceptions=True)
    assert maximum == 1


async def test_watchdog_releases_input_on_capture_failure(route):
    route.held = {"w", "Shift"}
    route.interaction_watch = True
    route.read_checkpoint = AsyncMock(side_effect=TaskError("video_stalled", "stalled"))
    await route.watch()
    route.controls.release.assert_awaited_once()
    with pytest.raises(TaskError, match="stalled"):
        route.check()


async def test_fixed_movement_and_pickup_have_no_background_recognition(route):
    route.last_seen = 0  # No frame is needed until the next explicit checkpoint.
    route.vision.match = Mock()
    watching = asyncio.create_task(route.watch())
    try:
        await route.send_key_down("w")
        await route.send_key_down("f")
        await route.sleep(.3)
        await route.send_key("Shift", down_time=.05)
        await route.send_key_up("f")
        await route.send_key_up("w")
    finally:
        watching.cancel()
        await asyncio.gather(watching, return_exceptions=True)
    route.read_checkpoint.assert_not_awaited()
    route.game.texts.assert_not_awaited()
    route.vision.match.assert_not_called()
    assert route.failure is None


async def test_input_watchdog_does_not_need_a_frame_to_release_abandoned_keys(route):
    route.held = {"w"}
    route.lease = heist_adapter.time.monotonic()-2
    await route.watch()
    assert route.failure.code == "heist_input_lease_expired"
    route.controls.release.assert_awaited_once()
    route.read_checkpoint.assert_not_awaited()


async def test_explicit_interaction_window_stops_reading_when_found(route):
    route.interaction_watch = True
    route.vision.match = Mock(return_value=True)
    watching = asyncio.create_task(route.watch())
    try:
        await asyncio.sleep(.3)
    finally:
        watching.cancel()
        await asyncio.gather(watching, return_exceptions=True)
    route.read_checkpoint.assert_awaited_once_with(refresh_lease=False)
    assert route.interaction_found and not route.interaction_watch


async def test_cancellation_joins_background_tasks_and_releases_all_input(route):
    route.observe = AsyncMock()
    with pytest.raises(asyncio.CancelledError):
        async with route:
            await route.send_key_down("w")
            await route.send_key_down("f")
            raise asyncio.CancelledError
    assert route.monitor.done() and route.picker.done()
    assert not route.pick and not route.held
    route.controls.release.assert_awaited()


def test_generic_interaction_matches_the_real_force_open_glyph_without_chat_symbol():
    # Minimal UI-only crop of the actual missed door; no UID or character.
    crop = cv2.imread(str(Path(__file__).parent / "fixtures/heist_force_open.png"))
    pixels = np.zeros((1080, 1920, 3), dtype=np.uint8)
    pixels[560:618, 1103:1295] = crop
    vision = HeistVision()
    assert vision.match(pixels, "interactable", .78)
    assert not vision.match(np.zeros_like(pixels), "interactable", .78)
    assert not vision.match(np.full_like(pixels, (125, 75, 210)), "interactable", .78)


@pytest.mark.parametrize("name", ["confirm_btn_1", "confirm_btn_2"])
@pytest.mark.parametrize("width", [1920, 2560])
def test_confirmation_is_found_only_inside_the_known_dialog_region(name, width):
    vision = HeistVision()
    pixels = np.full((width*9//16, width, 3), 150, dtype=np.uint8)
    template = cv2.resize(vision.templates[name], None, fx=width/2560, fy=width/2560)
    h, w = template.shape[:2]
    x, y = round(width*.65), round(pixels.shape[0]*.62)
    pixels[y:y+h, x:x+w] = template
    center = vision.confirm_center(pixels, (.6465, .6125, .7047, .7049))
    assert center == pytest.approx(((x+w/2)/width, (y+h/2)/pixels.shape[0]), abs=.002)
    assert vision.confirm_center(pixels, (.5359, .8139, .5852, .9062)) is None
    assert vision.confirm_center(np.zeros_like(pixels), (.6465, .6125, .7047, .7049)) is None


def test_cloud_rendered_confirmation_edge_survives_dark_color_compression():
    # Only the button edge is retained; no account name, UID or game character.
    edge = cv2.imread(str(Path(__file__).parent / "fixtures/heist_confirm_edge.png"))
    pixels = np.zeros((1080, 1920, 3), dtype=np.uint8)
    pixels[650:790, 1220:1390] = edge
    assert HeistVision().confirm_center(pixels, (.6465, .6125, .7047, .7049)) == pytest.approx(
        (.67734, .65972), abs=.002)


async def test_party_hud_without_expected_floor_cannot_start_next_route_segment(route, virtual_time):
    route.active_slot = 3
    route.wait_ocr = AsyncMock(return_value=False)
    with pytest.raises(TaskError, match="LG1"):
        await route.wait_team_ui_settle()
    route.controls.key_down.assert_not_awaited()


async def test_developer_stop_waits_for_restoration_before_reporting_stopped(tmp_path, monkeypatch):
    from cloud_nte.game import inspection_actions

    entered, cleaned = asyncio.Event(), asyncio.Event()
    async def action(*_):
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            await asyncio.sleep(.02)
            cleaned.set()
    monkeypatch.setattr(inspection_actions, "_heist_probe", action)
    game = SimpleNamespace(ctx=SimpleNamespace(artifact_dir=tmp_path))
    task = asyncio.create_task(inspection_actions.heist_probe(game, {}))
    await entered.wait()
    (tmp_path / "stop-action").touch()
    with pytest.raises(TaskError, match="已停止粉爪"):
        await asyncio.wait_for(task, 2)
    assert cleaned.is_set() and not (tmp_path / "stop-action").exists()


async def test_extraction_confirms_once_and_requires_return_to_world(monkeypatch):
    from cloud_nte.game import heist

    game = SimpleNamespace(browser=SimpleNamespace(input=AsyncMock()), wait_text=AsyncMock(),
                           capture_evidence=AsyncMock(), texts=AsyncMock(return_value=[]),
                           wait_map=AsyncMock())
    confirm = AsyncMock()
    monkeypatch.setattr(heist, "confirm_heist_dialog", confirm)
    monkeypatch.setattr(heist, "inside", AsyncMock(return_value=False))
    assert await heist.extract(game) == {}
    confirm.assert_awaited_once_with(game, heist.EXTRACT_CONFIRM)
    game.wait_map.assert_awaited_once()
    monkeypatch.setattr(heist, "inside", AsyncMock(return_value=True))
    with pytest.raises(TaskError, match="不计入成功"):
        await heist.extract(game)
