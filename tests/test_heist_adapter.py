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
    monkeypatch.setattr(heist_adapter, "time", SimpleNamespace(monotonic=lambda: clock.now, perf_counter=lambda: clock.now))
    route.finish_sleep = lambda seconds: setattr(clock, "now", clock.now+seconds+1e-9)
    original_sleep = asyncio.sleep

    async def sleep(seconds):
        clock.now += seconds
        route.last_seen = clock.now
        await original_sleep(0)

    monkeypatch.setattr(heist_adapter.asyncio, "sleep", sleep)
    route.last_seen = route.lease = clock.now
    route.controls.hold.side_effect = lambda _, seconds: None
    return clock


async def test_b_second_lift_holds_left_shift_and_preserves_approach_duration(route, virtual_time):
    route.roles.update(route="B", method="skia", avoider=1)
    route.floor, route.segment, route.active_slot = 1, "LG1 WP5 Buster 开始避战路线", 1
    events = []
    route.controls.key_down.side_effect = lambda key: events.append(("down", key, virtual_time.now))
    route.controls.key_up.side_effect = lambda key: events.append(("up", key, virtual_time.now))
    await route.perform_avoidance_action()
    assert [(event, key) for event, key, _ in events] == [
        ("down", "w"), ("down", "ShiftLeft"), ("up", "ShiftLeft"), ("up", "w")]
    assert events[2][2] - events[1][2] == pytest.approx(1.5)
    elapsed = virtual_time.now
    await route.finish_second_lift_approach(6.)
    assert virtual_time.now-elapsed == pytest.approx(5.5)
    route.read_checkpoint.assert_not_awaited()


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
    route.controls.hold.assert_awaited_once_with("f", .02)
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


def test_door_label_rejects_paper_loot_despite_shared_interaction_rim():
    scene = np.zeros((1080, 1920, 3), np.uint8)
    fixtures = Path(__file__).parent / "fixtures"
    scene[550:630, 1120:1470] = cv2.imread(str(fixtures / "heist_force_open_prompt.png"))
    vision = HeistVision()
    assert vision.force_open(scene)
    scene[:] = 0
    scene[552:637, 1135:1450] = cv2.imread(str(fixtures / "heist_loot_prompt.png"))
    assert vision.match(scene, "interactable", .78)
    assert not vision.force_open(scene)


def test_cleared_lobby_lift_reads_the_white_fan_only_after_combat():
    samples = cv2.imread(str(Path(__file__).parent / "fixtures/heist_lobby_lift_red_white.jpg"))
    scene = np.zeros((288, 512, 3), np.uint8)
    scene[:140, 90:422] = samples[:140]
    assert HeistVision.cleared_lift_center(scene) is None
    scene[:140, 90:422] = samples[140:]
    assert HeistVision.cleared_lift_center(scene) == pytest.approx(.4, abs=.01)


async def test_cleared_lobby_lift_opens_boards_and_releases_forward(route):
    route.vision.cleared_lift_center = Mock(return_value=.40)
    route.vision.interaction_label = Mock(return_value=True)
    route.game.frame = AsyncMock(return_value=SimpleNamespace(pixels=None))
    route.enter_lobby_elevator_if_ready = AsyncMock(side_effect=[False, True])
    route.wait_until = AsyncMock(return_value=True)
    route.wait_ocr = AsyncMock(return_value=True)
    route.send_key = AsyncMock()
    route.sleep = AsyncMock()
    route.send_key_down = AsyncMock()
    route.send_key_up = AsyncMock()
    assert await route.board_cleared_lobby_lift()
    assert [c.args[0] for c in route.send_key.await_args_list] == ["a", "f"]
    assert [c.args[0] for c in route.send_key_down.await_args_list] == ["w", "w"]
    assert route.send_key_up.await_args_list == route.send_key_down.await_args_list


async def test_lobby_lock_ignores_loot_and_keeps_walking_to_actual_door(route, virtual_time):
    route.held = {"w"}
    route.find_interac = AsyncMock(side_effect=[True, True, False, False])
    route.vision.force_open = Mock(side_effect=[False, True])
    route.is_lock_pick_active = AsyncMock(return_value=False)
    route.lock_pick_finished = AsyncMock(return_value=True)
    assert await route.wait_and_interact(direction="w", is_lock=True)
    assert route.vision.force_open.call_count == 2
    route.controls.key_up.assert_awaited_once_with("w")


async def test_sakiri_interrupted_second_lock_casts_control_once_then_stops_on_failed_retry(
        route, monkeypatch):
    from cloud_nte.game.heist_routes.HeistPathB import HeistPathB

    operations = []
    route.roles.update(method="skia", utility=4)
    route.active_slot = 4
    route.clear_current_combat = AsyncMock(return_value=False)
    route.vision.lobby_destination = Mock(return_value=False)
    monkeypatch.setattr(HeistPathB, "switch_to_fighter", AsyncMock(return_value=4))
    for name in ("sleep", "switch_to_runner", "switch_to_avoider",
                 "send_key_down", "send_key_up", "send_key", "click"):
        async def record(*args, _name=name, **kwargs):
            operations.append((_name, args, kwargs))
        monkeypatch.setattr(route, name, record)
    route.wait_until = AsyncMock(return_value=True)
    # Door 1 opens. Door 2 remains blocked, the recovery branch sees it,
    # and its one controlled retry also remains blocked.
    route.find_interac = AsyncMock(side_effect=[False, True, True, True])
    with pytest.raises(TaskError) as caught:
        await HeistPathB(route).goto_lg1_skip_Sakiri()
    assert caught.value.code == "heist_unlock_unconfirmed"
    assert route.interaction_index == 3
    assert operations.count(("send_key", ("e",), {"down_time": 2.4})) == 1
    assert not any(name == "click" for name, _, _ in operations)
    route.controls.release.assert_awaited_once()


async def test_loot_excludes_lock_time_but_keeps_minimum_walk_and_hold(route, virtual_time):
    route.vision.match = Mock(side_effect=[True] + [False] * 30)
    route.is_lock_pick_active = AsyncMock(return_value=False)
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


def test_cloud_safe_unlocking_is_active_despite_missed_native_glyph():
    fixtures = Path(__file__).parent / "fixtures"
    vision = HeistVision()
    assert vision.lock_active(cv2.imread(str(fixtures / "heist_safe_unlocking.png")))
    assert vision.lock_active(cv2.imread(str(fixtures / "heist_safe_unlocking_glare.png")))
    assert not vision.lock_active(np.zeros((1080, 1920, 3), np.uint8))


async def test_safe_already_unlocking_pauses_movement_even_without_f_prompt(route, virtual_time):
    route.vision.match = Mock(return_value=False)
    route.is_lock_pick_active = AsyncMock(side_effect=lambda: virtual_time.now < 101)
    async def finish(*args, **kwargs):
        await route.sleep(4)
        return True
    route.wait_until = finish
    await route.loot_safes_while_walking(direction="s", time_out=.5)
    assert virtual_time.now >= 105
    assert [call.args for call in route.controls.key_down.await_args_list] == [("s",), ("s",)]
    assert not route.held


async def test_ocr_checkpoint_does_not_silently_change_route_movement(route, virtual_time):
    route.held = {"w", "d"}
    route.game.texts.return_value = [SimpleNamespace(text="LG1", score=.99)]
    assert await route.wait_ocr(.04, .23, .17, .28, re.compile("LG1"))
    assert route.held == {"w", "d"}
    route.controls.key_up.assert_not_awaited()


async def test_nonblocking_switch_keeps_route_timing_and_checks_two_new_frames(
        route, virtual_time, monkeypatch):
    pixels = np.zeros((507, 830, 3), dtype=np.uint8)
    route.game.frame = AsyncMock(side_effect=AssertionError("route must not take page screenshots"))
    route.frames.capture = AsyncMock(return_value=SimpleNamespace(pixels=pixels,
        captured_at=virtual_time.now, source="video_tiles"))
    route.frames.last_data = b"video-frame"
    monkeypatch.setattr(heist_adapter, "portrait_state", lambda frame: (3, (True,)*4, ()))
    assert await route.switch_to_runner(check_switched=False) == 3
    assert virtual_time.now == pytest.approx(100.02)
    assert route.switch_pending is not None
    await route.observe()
    assert route.switch_pending is not None
    await route.observe()
    assert route.switch_pending is None
    route.game.frame.assert_not_awaited()
    assert route.game.current.pixels.shape == (1080, 1920, 3)


async def test_ignored_character_switch_retries_before_any_revive(route, virtual_time, monkeypatch):
    route.frames.capture = AsyncMock(return_value=SimpleNamespace(
        pixels=np.zeros((507, 830, 3), dtype=np.uint8),
        captured_at=virtual_time.now, source="video_tiles"))
    route.recover_switch = AsyncMock()
    monkeypatch.setattr(heist_adapter, "portrait_state", lambda frame:
                        (3 if route.controls.hold.await_count else 2, (), ()))
    await route.switch_to_runner()
    await route.observe()
    assert route.controls.hold.await_count == 0
    await route.sleep(.5)
    await route.observe()
    route.controls.hold.assert_awaited_once_with("3", .06)
    await route.observe()
    await route.observe()
    assert route.switch_pending is None and route.active_slot == 3
    route.recover_switch.assert_not_awaited()


async def test_switch_retries_are_bounded_by_ten_seconds(route, virtual_time, monkeypatch):
    route.frames.capture = AsyncMock(return_value=SimpleNamespace(
        pixels=np.zeros((507, 830, 3), dtype=np.uint8),
        captured_at=virtual_time.now, source="video_tiles"))
    monkeypatch.setattr(heist_adapter, "portrait_state", lambda frame: (2, (), ()))
    route.recover_switch = AsyncMock()
    await route.switch_to_runner()
    for _ in range(8):
        await route.sleep(.5)
        await route.observe()
    route.recover_switch.assert_not_awaited()
    assert route.controls.hold.await_count >= 4
    for _ in range(12):
        await route.sleep(.5)
        await route.observe()
    await route.await_recovery()
    route.recover_switch.assert_awaited_once_with(3)
    assert route.switch_pending is None


async def test_cloud_camera_waits_for_cursor_and_settles_before_movement(route, virtual_time):
    route.game.browser.page.locator = Mock(return_value=SimpleNamespace(
        bounding_box=AsyncMock(return_value={"x": 0, "y": 0, "width": 1920, "height": 1080})))
    pulses = []
    route.game.browser.page.mouse.down.side_effect = lambda **_: pulses.append(virtual_time.now)
    route.scene_checkpoint = AsyncMock()
    await route.click(.5, .5, key="middle", down_time=.15)
    route.game.browser.page.mouse.move.assert_awaited_once_with(960, 540)
    assert pulses == pytest.approx([100.15, 100.6, 101.05])
    assert virtual_time.now == pytest.approx(102.2)
    assert not route.mouse_held
    route.controls.key_down.assert_not_awaited()
    assert [call.args[0] for call in route.scene_checkpoint.await_args_list] == [
        "before_camera_reset", "after_camera_reset"]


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
    assert route.floor == 0
    route.controls.key_down.assert_not_awaited()


async def test_first_elevator_rejects_a_generic_door_prompt(route, virtual_time):
    route.roles.update(method="skia", utility=4)
    route.segment = "早雾、大厅前往LG1"
    route.vision.lobby_destination = Mock(return_value=False)
    route.find_interac = AsyncMock(return_value=True)
    route.wait_ocr = AsyncMock(return_value=False)
    with pytest.raises(TaskError, match="电梯交互"):
        await route.wait_and_interact(direction="w")
    route.controls.key_down.assert_not_awaited()
    route.controls.hold.assert_not_awaited()
    assert route.interaction["expected"] == "elevator_to_LG1"


async def test_lobby_unlock_keeps_w_and_sakiri_even_with_cached_health(route, virtual_time):
    route.roles.update(method="skia", utility=4)
    route.active_slot, route.segment = 4, "早雾、大厅前往LG1"
    route.held = {"w", "d"}
    route.game.ctx.heist_health = {1: {"hp": 30000}, 4: {"hp": 1000}}
    states = []
    async def wait(*_, **__):
        states.append((set(route.held), route.active_slot))
        return True
    route.wait_until = AsyncMock(side_effect=wait)
    route.find_interac = AsyncMock(return_value=False)
    route._begin_character_switch = AsyncMock()
    assert await route.wait_and_interact(direction="d", is_lock=True)
    assert states == [({"w", "d"}, 4), ({"w"}, 4), ({"w"}, 4), ({"w"}, 4)]
    assert route.held == {"w"} and route.active_slot == 4
    route.controls.release.assert_not_awaited()
    route.controls.key_up.assert_awaited_once_with("d")
    route.game.texts.assert_not_awaited()
    route._begin_character_switch.assert_not_awaited()


async def test_lobby_remaining_lock_prompt_returns_to_original_combat_branch(route, virtual_time):
    route.roles.update(method="skia", utility=4)
    route.active_slot, route.segment = 4, "早雾、大厅前往LG1"
    route.held = {"w", "d"}
    route.wait_until = AsyncMock(return_value=True)
    route.find_interac = AsyncMock(return_value=True)
    assert not await route.wait_and_interact(direction="d", is_lock=True)
    assert route.interaction["stage"] == "upstream_recovery_pending"
    assert route.held == {"w"} and route.failure is None


async def test_lobby_allows_the_routes_explicit_combat_fallback(route, monkeypatch):
    from cloud_nte.game import heist_combat
    clear = AsyncMock(return_value=True)
    monkeypatch.setattr(heist_combat, "clear_door_combat", clear)
    assert await route.clear_current_combat()
    clear.assert_awaited_once_with(route)


@pytest.mark.parametrize("at_jamb", [True, False])
async def test_sakiri_steps_through_the_open_security_door_before_switching(route, at_jamb):
    pixels = np.zeros((540, 960, 3), np.uint8)
    if at_jamb:
        template = route.vision.lobby_security_jamb
        height, width = template.shape
        pixels[41:41+height, 224:224+width] = template[:, :, None]
    route.game.frame = AsyncMock(return_value=SimpleNamespace(pixels=pixels))
    route.send_key = AsyncMock()
    assert await route.cross_lobby_security_door() == .32
    assert [call.args[0] for call in route.send_key.await_args_list] == (["w", "a", "w"] if at_jamb else ["w"])


async def test_second_elevator_opens_and_boards_without_combat(route, virtual_time, monkeypatch):
    from cloud_nte.game import heist_combat

    combat = AsyncMock()
    monkeypatch.setattr(heist_combat, "clear_door_combat", combat)
    route.floor, route.segment = 1, "LG1 WP5 Buster 开始避战路线"
    route.active_slot = route.roles["runner"]
    route.wait_ocr = AsyncMock(return_value=True)
    state = "locked"

    def press(key, seconds):
        nonlocal state
        assert key == "f"
        state = {"locked": "open", "open": "boarded"}[state]

    route.controls.hold.side_effect = press
    route.vision.force_open = Mock(side_effect=lambda _: state == "locked")
    route.find_interac = AsyncMock(side_effect=lambda: state != "boarded")
    route.is_lock_pick_active = AsyncMock(return_value=True)
    route.lock_pick_finished = AsyncMock(return_value=True)
    route._begin_character_switch = AsyncMock()
    assert await route.wait_and_interact(is_lock=True)
    assert state == "open"  # A new destination appears as the lock prompt disappears.
    route.held = {"w"}
    assert await route.wait_and_interact(direction="w")
    assert state == "boarded" and route.floor == 1
    assert [call.args for call in route.controls.hold.await_args_list] == [("f", .02), ("f", .1)]
    route.controls.key_up.assert_awaited_once_with("w")
    combat.assert_not_awaited()
    route._begin_character_switch.assert_not_awaited()


@pytest.mark.parametrize("visual_match", [True, False])
async def test_open_lobby_elevator_is_boarded_without_combat(route, virtual_time, visual_match):
    route.floor, route.segment = 0, "早雾、大厅前往LG1"
    route.roles["method"] = "skia"
    route.active_slot = 4
    route.interaction = {"index": 3, "stage": "confirmed"}
    route.last_actions["f"] = virtual_time.now  # An opening press must not suppress boarding.
    boarded = False

    def press(key, seconds):
        nonlocal boarded
        assert (key, seconds) == ("f", .1)
        assert route.active_slot == 4
        boarded = True

    route.controls.hold.side_effect = press
    route.vision.lobby_destination = Mock(side_effect=lambda _: visual_match and not boarded)
    route.find_interac = AsyncMock(side_effect=lambda: not boarded)
    route.wait_ocr = AsyncMock(return_value=True)
    assert await route.enter_lobby_elevator_if_ready()
    route.controls.hold.assert_awaited_once_with("f", .1)
    assert route.interaction["stage"] == "confirmed" and route.floor == 0
    route.controls.key_down.assert_not_awaited()
    assert route.wait_ocr.await_count == (0 if visual_match else 1)


@pytest.mark.parametrize("side,key", [("left","d"), ("right","a")])
async def test_wp3_correction_is_limited_to_the_observed_jamb_once(route, virtual_time, side, key):
    route.floor, route.segment = 1, "LG1 WP3"
    scene = np.zeros((1080, 1920, 3), dtype=np.uint8)
    if side == "left":
        template = cv2.imread(str(Path(heist_adapter.__file__).parent / "assets/heist_wp3_left_jamb.png"))
        height, width = template.shape[:2]
        scene[130:130+height, 995:995+width] = template
    else:
        scene = cv2.imread(str(Path(__file__).parent / "fixtures/heist_lg1/wp3_right_jamb.jpg"))
    after = SimpleNamespace(pixels=np.zeros_like(scene))
    route.game.frame = AsyncMock(side_effect=[SimpleNamespace(pixels=scene), after, after])
    async def walk(key, **_):
        if key == "w":
            route.interaction_found = True
    route.send_key = AsyncMock(side_effect=walk)
    assert await route.correct_wp3_door_jamb()
    assert [call.args[0] for call in route.send_key.await_args_list] == [key, "w"]
    assert not await route.correct_wp3_door_jamb()
    assert route.send_key.await_count == 2
    route.wp3_jamb_corrected = False
    assert not await route.correct_wp3_door_jamb()
    assert route.send_key.await_count == 2


async def test_wp3_does_not_continue_into_wp4_if_the_jamb_correction_did_not_move_the_runner(route):
    route.floor, route.segment = 1, "LG1 WP3"
    scene = cv2.imread(str(Path(__file__).parent / "fixtures/heist_lg1/wp3_right_jamb.jpg"))
    route.game.frame = AsyncMock(return_value=SimpleNamespace(pixels=scene))
    route.send_key = AsyncMock()
    with pytest.raises(TaskError) as caught:
        await route.correct_wp3_door_jamb()
    assert caught.value.code == "heist_wp3_doorway_blocked"
    assert [call.args[0] for call in route.send_key.await_args_list] == ["a", "w"]


@pytest.mark.parametrize("positions, corrected, passes", [
    (["office"], False, True),
    (["doorway", "office"], True, True),
    (["doorway", None], True, True),
    (["doorway", "doorway"], True, False),
    ([None], False, True),
])
async def test_corridor_exit_only_corrects_the_confirmed_doorway(route, positions, corrected, passes):
    route.vision.lg1_laser_exit_position = Mock(side_effect=positions)
    route.game.frame = AsyncMock(return_value=SimpleNamespace(pixels=None))
    route.send_key = AsyncMock()
    if passes:
        await route.confirm_lg1_laser_exit()
    else:
        with pytest.raises(TaskError) as caught:
            await route.confirm_lg1_laser_exit()
        assert caught.value.code == "heist_laser_exit_unconfirmed"
    if corrected:
        route.send_key.assert_awaited_once_with("w", down_time=1.8)
    else:
        route.send_key.assert_not_awaited()
    assert route.game.frame.await_count == (2 if corrected else 1)


def test_corridor_exit_accepts_the_closer_gold_doorway_after_a_laser_hit():
    scene = cv2.imread(str(Path(__file__).parent / "fixtures/heist_lg1/corridor2_exit_doorway_near.jpg"))
    assert HeistVision().lg1_laser_exit_position(scene) == "doorway"


def test_gallery_lighting_does_not_switch_away_from_the_active_mint(route):
    scene = cv2.imread(str(Path(__file__).parent / "fixtures/heist_lg1/gallery_mint_red_portraits.jpg"))
    route.roles["runner"] = 2
    assert heist_adapter.portrait_state(scene)[0] == 4
    assert route.read_active_slot(scene) == 2
    scene[932:997, 1634:1720] = 0
    assert route.read_active_slot(scene) == 4


def test_lobby_recognizes_the_desk_where_sakiri_can_get_stuck():
    scene = cv2.imread(str(Path(__file__).parent / "fixtures/heist_lg1/lobby_sakiri_desk.jpg"))
    vision = HeistVision()
    assert vision.at_lobby_desk(scene)
    scene[150:] = 0
    assert not vision.at_lobby_desk(scene)


def test_lobby_reception_aisle_is_identified_with_the_desk_occluded():
    scene = cv2.imread(str(Path(__file__).parent / "fixtures/heist_lg1/lobby_reception_aisle.jpg"))
    vision = HeistVision()
    assert vision.at_reception_aisle(scene)
    scene[:] = 0
    assert not vision.at_reception_aisle(scene)


@pytest.mark.parametrize("still_short", [False, True])
async def test_second_laser_retries_the_first_crossing_at_most_once(route, monkeypatch, still_short):
    from cloud_nte.game import heist_laser

    short = TaskError("heist_corridor_1_short", "仍在首门前")
    wait = AsyncMock(side_effect=[short, .80, short if still_short else None])
    monkeypatch.setattr(heist_laser, "wait_for_laser_window", wait)
    route.corridor_2_stop_buffer = .20
    route.send_key = AsyncMock()
    if still_short:
        with pytest.raises(TaskError, match="仍在首门前"):
            await route.wait_for_laser_window("corridor_2", retry_first_hold=2.01)
    else:
        await route.wait_for_laser_window("corridor_2", retry_first_hold=2.01)
    assert [call.args[1] for call in wait.await_args_list] == ["corridor_2", "corridor_1", "corridor_2"]
    route.send_key.assert_awaited_once_with("w", down_time=pytest.approx(2.61))


@pytest.mark.parametrize("desk,arch", [
    (("desk_keyboard", 260, 230), ("desk_arch", 310, 68)),
    (("desk_monitor", 217, 198), ("desk_center_arch", 290, 111)),
    (("desk_chair", 216, 217), ("desk_overhead", 283, 32)),
])
def test_lobby_desk_requires_both_a_desk_feature_and_the_arch(desk, arch):
    vision = HeistVision()
    scene = np.zeros((360, 640, 3), np.uint8)
    for name, x, y in (desk, arch):
        assert not vision.at_lobby_desk(scene)
        template = getattr(vision, name)
        h, w = template.shape
        scene[y:y+h, x:x+w] = cv2.cvtColor(template, cv2.COLOR_GRAY2BGR)
    assert vision.at_lobby_desk(scene)


@pytest.mark.parametrize("at_desk,at_aisle,cash_seen,door_found", [
    (False, False, False, False), (True, False, False, False), (True, False, False, True),
    (False, True, False, False), (False, True, False, True),
    (False, False, True, False), (False, False, True, True),
])
async def test_lobby_desk_detour_still_requires_force_open(route, virtual_time, at_desk, at_aisle, cash_seen, door_found):
    route.roles["method"] = "skia"
    route.segment = "早雾、大厅前往LG1"
    route.held, route.interaction_index = {"w"}, 1
    route.game.frame = AsyncMock(return_value=SimpleNamespace(pixels=object()))
    route.vision.at_lobby_desk = Mock(return_value=at_desk)
    route.vision.at_reception_aisle = Mock(return_value=at_aisle)
    route.game.find = AsyncMock(return_value=cash_seen)
    route.find_force_open = AsyncMock(return_value=door_found)
    async def poll(predicate, **_):
        return await predicate() if predicate == route.find_force_open else False
    route.wait_until = AsyncMock(side_effect=poll)
    route.consume_interaction = AsyncMock(return_value=True)
    if door_found:
        assert await route.wait_and_interact(direction="w", is_lock=True)
        route.consume_interaction.assert_awaited_once()
    else:
        with pytest.raises(TaskError, match="未到达预期交互点"):
            await route.wait_and_interact(direction="w", is_lock=True)
        route.consume_interaction.assert_not_awaited()
    detour = at_desk or at_aisle or cash_seen
    assert route.find_force_open.await_count == int(detour)
    assert [c.args[0] for c in route.controls.key_down.await_args_list] == (
        ["d", "w", "a", "w"] if detour else [])


async def test_missed_optional_prompt_does_not_abort_a_living_route(route, virtual_time):
    route.interaction_watch, route.interaction_found = True, False
    route.segment = "LG1 WP4 bUSTER"
    assert not await route.stop_interaction_watch()
    assert route.failure is None
    route.controls.release.assert_not_awaited()


async def test_missed_safe_is_skipped_even_when_upstream_requested_an_abort(route, virtual_time):
    route.vision.match = Mock(return_value=False)
    route.is_lock_pick_active = AsyncMock(return_value=False)
    assert not await route.wait_for_safe_loot(time_out=.2, raise_timeout=True)
    assert route.failure is None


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

    button = SimpleNamespace(x=.604, y=.701)
    game = SimpleNamespace(browser=SimpleNamespace(input=AsyncMock()), wait_text=AsyncMock(return_value=button),
                           capture_evidence=AsyncMock(return_value=None), texts=AsyncMock(return_value=[]),
                           tap=AsyncMock(), wait_map=AsyncMock())
    monkeypatch.setattr(heist, "inside", AsyncMock(return_value=False))
    monkeypatch.setattr(heist.time, "time_ns", lambda: 75_000_000_000)
    assert await heist.extract(game) == {"settled_at": 75.0}
    game.tap.assert_awaited_once_with(button.x, button.y)
    assert [call.args[0] for call in game.wait_text.await_args_list] == [
        "安全撤离", "确认撤离", ["本局用时", "本局藏品价值"]]
    game.capture_evidence.assert_any_await("heist_settlement_75000000000", fresh=False)
    game.wait_map.assert_awaited_once()
    monkeypatch.setattr(heist, "inside", AsyncMock(return_value=True))
    with pytest.raises(TaskError, match="不计入成功"):
        await heist.extract(game)


async def test_extraction_reads_payout_from_the_receipt(monkeypatch):
    from cloud_nte.game import heist

    button = SimpleNamespace(x=.604, y=.701)
    game = SimpleNamespace(browser=SimpleNamespace(input=AsyncMock()), wait_text=AsyncMock(return_value=button),
                           capture_evidence=AsyncMock(return_value="receipt.png"),
                           tap=AsyncMock(), wait_map=AsyncMock())
    monkeypatch.setattr(heist.time, "time_ns", lambda: 75_000_000_000)
    rows = [("本局收益×139,500", .978), ("x415", .927), ("x55,800", .972)]
    async def receipt_row(region):
        game.capture_evidence.assert_awaited_with("heist_settlement_75000000000", fresh=False)
        index = list(heist.SETTLEMENT_AMOUNTS.values()).index(region)
        value, score = rows[index]
        return [SimpleNamespace(text=value, score=score)]
    game.texts = AsyncMock(side_effect=receipt_row)
    monkeypatch.setattr(heist, "inside", AsyncMock(return_value=False))
    assert await heist.extract(game) == {
        "heist_cash": 139500, "heist_coins": 415, "heist_loot_value": 55800,
        "settled_at": 75., "settlement_evidence": "receipt.png",
    }
    game.tap.assert_awaited_once_with(button.x, button.y)


async def test_settlement_omits_ambiguous_low_confidence_and_malformed_amounts():
    from cloud_nte.game import heist

    def hit(text, score=1):
        return SimpleNamespace(text=text, score=score)
    game = SimpleNamespace(texts=AsyncMock(side_effect=[[hit("x23"), hit("x79")],
                                                        [hit("x415", .72)], [hit("55,80")]]))
    assert await heist.settlement_rewards(game) == {}


async def test_preview_escape_keeps_playwright_key_case_through_press_and_release(route):
    await route.send_key("Escape", down_time=0)
    route.controls.key_down.assert_awaited_once_with("Escape")
    route.controls.key_up.assert_awaited_once_with("Escape")
