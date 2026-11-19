import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call

import cv2
import numpy as np
import pytest

from cloud_nte.game.heist import CloudHeistPathB
from cloud_nte.game.heist_routes import browser, vision, vision_lift
from cloud_nte.game.heist_routes.base import AbortException
from cloud_nte.game.heist_routes.browser import BrowserHeist, LobbyLiftBoarded


def test_gate_frame_disappears_after_passing_the_blue_panels():
    images = cv2.imread(str(Path(__file__).parent / "fixtures/heist_lg1/second_gate_passage.webp"))
    outside, inside = np.vsplit(images, 2)
    frame = np.zeros((270, 480, 3), np.uint8)
    frame[:152] = outside
    assert vision.framed_security_gate_center(frame) == pytest.approx(.615, abs=.015)
    frame[:152] = inside
    assert vision.framed_security_gate_center(frame) is None


async def test_lobby_turn_waits_until_the_burrow_has_passed_the_gate(monkeypatch):
    actions = Mock()
    route = SimpleNamespace(game=SimpleNamespace(ctx=Mock(), frame=AsyncMock()), event=Mock())
    for name in ("send_key", "send_key_down", "send_key_up", "sleep"):
        operation = AsyncMock()
        actions.attach_mock(operation, name)
        setattr(route, name, operation)
    monkeypatch.setattr(vision, "framed_security_gate_center", Mock(side_effect=[.615, None]))
    await CloudHeistPathB(route).turn_to_lobby_stairs()
    assert [event.args for event in actions.mock_calls if event.args and isinstance(event.args[0], str)] == [
        ("d",), ("w",), ("lshift",), ("w",), ("a",)]
    assert route.send_key.await_args == call("a", down_time=3.8)


@pytest.mark.parametrize("index", range(6))
def test_lobby_guard_health_bars_in_recorded_combat(index):
    fixtures = Path(__file__).parent / "fixtures/heist_lg1"
    bars = cv2.imread(str(fixtures / "lift_guard_bars.webp"))
    frame = np.zeros((540, 960, 3), dtype=np.uint8)
    # Three different guards, a bright skill overlay, a skull over the empty
    # track, and the last seven red pixels just before the enemy disappears.
    frame[170:220, 400:496] = bars[index * 50:(index + 1) * 50]
    assert vision_lift.lobby_guard_bar(frame)
    frame[490:] = frame[170:220]
    frame[170:220] = 0
    assert not vision_lift.lobby_guard_bar(frame)


def test_lobby_guard_gauge_rejects_ultimate_and_carpet_after_clear():
    scenes = cv2.imread(str(Path(__file__).parent / "fixtures/heist_lg1/lift_guard_skill_and_carpet.webp"))
    assert not vision_lift.lobby_guard_bar(scenes[:540])
    assert not vision_lift.lobby_guard_bar(scenes[540:])


async def test_sakiri_holds_e_and_finishes_stationary_combat_before_boarding():
    actions = Mock()
    route = SimpleNamespace(roles={"sakiri_slot": 4}, fighter_on_field="4",
                            game=SimpleNamespace(ctx=Mock()))
    for name in ("send_key", "clear_lobby_lift_guard", "open_and_board_lobby_lift"):
        operation = AsyncMock()
        actions.attach_mock(operation, name)
        setattr(route, name, operation)
    await CloudHeistPathB(route).lobby_lift_guard_action()
    assert actions.mock_calls == [call.send_key("e", down_time=.85),
                                  call.clear_lobby_lift_guard(), call.open_and_board_lobby_lift()]


async def test_stationary_jump_attack_presses_space_before_click():
    actions = Mock()
    route = SimpleNamespace()
    for name in ("send_key", "click", "sleep"):
        operation = AsyncMock()
        actions.attach_mock(operation, name)
        setattr(route, name, operation)
    await BrowserHeist.jump_attack(route)
    assert actions.mock_calls == [call.send_key("space", down_time=.06),
                                  call.click(down_time=.10), call.sleep(.40)]


def guard_route():
    game = SimpleNamespace(ctx=Mock(), last_video=None, browser=SimpleNamespace(page=Mock(), input=Mock()))
    route = BrowserHeist(game, {"route": "B", "fighters": [2, 4]})
    route.fighter_on_field = "4"
    return route


def test_lift_camera_cone_tracks_the_turn_after_a_hit():
    tiles = cv2.imread(str(Path(__file__).parent / "fixtures/heist_lg1/lift_camera_cones.webp"))
    frame = np.zeros((540, 960, 3), np.uint8)
    for tile, expected in zip(np.vsplit(tiles, 3), [0, 114, 0]):
        frame[31:107, 40:116] = tile
        assert vision_lift.lobby_camera_view(frame)[1] == pytest.approx(expected, abs=4)


@pytest.mark.parametrize(("states", "expected"), [(["clear", "unlocked", "unlocked"], True),
                                                  (["clear", "guard"], False)])
async def test_grounded_lift_check_still_needs_the_door_to_unlock(monkeypatch, states, expected):
    route = guard_route()
    route.lobby_fight_heading = 0.
    frames = iter(enumerate(states, 1))

    async def frame(*, fresh):
        route.game.last_video, state = next(frames)
        return SimpleNamespace(pixels=state)

    route.sleep = AsyncMock()
    route.game.frame = frame
    monkeypatch.setattr(vision_lift, "lobby_camera_view", lambda _: (None, 0.))
    monkeypatch.setattr(vision_lift, "lobby_guard_and_lift", lambda state: (state, .54))
    assert await route.inspect_lobby_lift_at_rest() is expected


async def test_guard_clear_needs_fresh_consecutive_frames_with_visible_hud(monkeypatch):
    route = guard_route()
    states = iter([(1, "guard"), (2, "clear"), (3, "clear"), (4, "clear"), (5, "clear"),
                   (6, "locked"), (7, "unlocked"), (7, "unlocked"), (8, None), (9, "clear"),
                   (10, "unlocked"), (11, "clear"), (12, "unlocked")])
    now = 0

    async def frame(*, fresh):
        nonlocal now
        now += 1
        video, state = next(states)
        route.game.last_video = (video, video)
        return SimpleNamespace(pixels=state)

    monkeypatch.setattr(browser, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(vision_lift, "lobby_camera_view", lambda _: (None, 0.))
    monkeypatch.setattr(vision_lift, "lobby_guard_and_lift", lambda p: (p, .53 if p == "unlocked" else None))
    route.sleep = AsyncMock()
    route.game.frame = frame
    assert await route.observe_lobby_guard() == 1
    assert now == 13
    assert route.last_unlocked_lift == (13, .53)


async def test_guard_keeps_attacking_while_capture_is_blocked_and_propagates_failure():
    route = guard_route()
    capturing, seven_attacks, release_capture = asyncio.Event(), asyncio.Event(), asyncio.Event()
    attacks = 0

    async def stuck_frame(*, fresh):
        assert fresh
        capturing.set()
        await release_capture.wait()
        raise RuntimeError("capture failed")

    async def attack():
        nonlocal attacks
        await asyncio.sleep(0)
        if capturing.is_set():
            attacks += 1
            if attacks == 7:
                seven_attacks.set()

    route.game.frame = stuck_frame
    route.jump_attack = attack
    combat = asyncio.create_task(route.clear_lobby_lift_guard())
    try:
        await asyncio.wait_for(seven_attacks.wait(), timeout=1)
        assert not combat.done()
        assert not route.recent
        release_capture.set()
        with pytest.raises(RuntimeError, match="capture failed"):
            await asyncio.wait_for(combat, timeout=1)
        assert not route.recent
    finally:
        combat.cancel()
        await asyncio.gather(combat, return_exceptions=True)


@pytest.mark.parametrize("interrupt", ["space", "left"])
async def test_cancelling_guard_releases_the_in_flight_attack_and_observer(interrupt):
    route = guard_route()
    pressed, observer_stopped = asyncio.Event(), asyncio.Event()
    route.inputs.key_down = AsyncMock()
    route.inputs.key_up = AsyncMock()
    route.page.mouse.down = AsyncMock()
    route.page.mouse.up = AsyncMock()

    async def hold(seconds):
        if seconds == (.06 if interrupt == "space" else .10):
            pressed.set()
            await asyncio.Future()
        await asyncio.sleep(0)

    async def observe():
        try:
            await asyncio.Future()
        finally:
            observer_stopped.set()

    route.sleep = hold
    route.observe_lobby_guard = observe
    combat = asyncio.create_task(route.clear_lobby_lift_guard())
    await asyncio.wait_for(pressed.wait(), timeout=1)
    combat.cancel()
    with pytest.raises(asyncio.CancelledError):
        await combat
    assert observer_stopped.is_set()
    route.inputs.key_up.assert_awaited_once_with("Space")
    if interrupt == "left":
        route.page.mouse.up.assert_awaited_once_with(button="left")


async def test_guard_restarts_observation_after_switching_out_injured_fighter():
    route = guard_route()
    ended = []
    attacks = []

    async def observe():
        slot = route.fighter_on_field
        try:
            if slot == "4":
                await asyncio.Future()
            return 3
        finally:
            ended.append(slot)

    async def attack():
        attacks.append(route.fighter_on_field)
        await asyncio.sleep(0)
        route.resting_fighters.add("4")

    async def switch(*_, **__):
        assert ended == ["4"]
        route.fighter_on_field = "2"
        return "2"

    route.observe_lobby_guard = observe
    route.jump_attack = attack
    route._begin_character_switch = switch
    await route.clear_lobby_lift_guard()
    assert attacks == ["4", "2"]
    assert ended == ["4", "2"]
    assert route.recent[-1]["guard_frames"] == 3


def test_elevator_lamp_changes_color_at_the_same_location():
    samples = cv2.imread(str(Path(__file__).parent / "fixtures/heist_lobby_lift_red_white.jpg"))
    scene = np.zeros((288, 512, 3), np.uint8)
    scene[:140, 90:422] = samples[:140]
    assert vision_lift.elevator_lamp(scene, red=True) is not None
    assert vision_lift.elevator_lamp(scene, red=False) is None
    scene[:140, 90:422] = samples[140:]
    assert vision_lift.elevator_lamp(scene, red=False) == pytest.approx(.4, abs=.01)


def test_lobby_lamp_spokes_distinguish_the_closed_door_from_red_combat_effects():
    samples = cv2.imread(str(Path(__file__).parent / "fixtures/heist_lg1/lobby_jump_lamps.webp"))
    scene = np.zeros((288, 512, 3), np.uint8)
    for tile, expected in zip(np.vsplit(samples, 3), ["red", "white", None]):
        scene[:165, 24:488] = tile
        assert bool(list(vision_lift.framed_lift_fans(scene))) == (expected == "white")
        assert bool(list(vision_lift.framed_lift_fans(scene, red=True))) == (expected == "red")


def test_office_stair_safe_floor_distinguishes_the_atrium_from_the_inner_jamb():
    samples = cv2.imread(str(Path(__file__).parent / "fixtures/heist_lg1/office_stair_side_door.webp"))
    assert [vision_lift.still_inside_office_stair_door(frame)
            for frame in np.vsplit(samples, 2)] == [False, True]


def test_open_lobby_cabin_requires_the_visible_floor_below_the_white_fan():
    strip = cv2.imread(str(Path(__file__).parent / "fixtures/heist_lobby_cabin_states.jpg"))
    red_closed, white_closed, opening, open_from_distance = np.vsplit(strip, 4)
    assert vision_lift.lobby_guard_and_lift(red_closed) == ("locked", None)
    assert vision_lift.lobby_guard_and_lift(white_closed)[0] == "unlocked"
    assert vision_lift.open_cabin_center(red_closed) is None
    assert vision_lift.elevator_lamp(white_closed, red=False) is not None
    assert vision_lift.open_cabin_center(white_closed) is None
    assert vision_lift.open_cabin_center(opening) == pytest.approx(.28, abs=.015)
    assert vision_lift.open_cabin_center(open_from_distance) == pytest.approx(.30, abs=.015)


async def test_interrupted_elevator_lock_rechecks_the_door_after_combat():
    frame = SimpleNamespace(pixels=np.zeros((288, 512, 3), np.uint8))
    route = SimpleNamespace(lobby_lift_prompt=AsyncMock(), game=SimpleNamespace(ctx=Mock(), frame=AsyncMock(return_value=frame)),
                            send_key=AsyncMock(), send_key_up=AsyncMock(), send_key_down=AsyncMock(),
                            sleep=AsyncMock(), event=Mock(), clear_lobby_lift_guard=AsyncMock(),
                            enter_visible_lobby_car=AsyncMock(return_value=False),
                            locate_lobby_lift=AsyncMock(return_value="open"), board_lobby_lift=AsyncMock(),
                            is_lock_pick_active=AsyncMock(), lock_pick_finished=AsyncMock(),
                            fighter_needs_relief=Mock(return_value=False))
    # Arrived at lock, animation appeared and ended, then "force open" returned.
    route.wait_until = AsyncMock(side_effect=["lock", True, True, "lock", True])
    route.open_lobby_cabin = BrowserHeist.open_lobby_cabin.__get__(route)
    await BrowserHeist.approach_lobby_lift_lock(route, 7.64, .7)
    assert route.send_key_up.await_args_list == [call("d"), call("w")]
    route.clear_lobby_lift_guard.assert_awaited_once()
    route.locate_lobby_lift.assert_awaited_once()
    assert route.send_key.await_args_list[:2] == [call("f", down_time=.10), call("f", down_time=.10)]
    route.send_key_down.assert_awaited_once_with("w")
    route.board_lobby_lift.assert_awaited_once()


@pytest.mark.parametrize("fan_center", [.46, None])
async def test_lobby_approach_reaches_the_right_call_panel_without_turning(monkeypatch, fan_center):
    route = SimpleNamespace(
        lobby_lift_prompt=AsyncMock(return_value=None), last_unlocked_lift=None,
        game=SimpleNamespace(frame=AsyncMock(return_value=SimpleNamespace(pixels=None))),
        enter_visible_lobby_car=AsyncMock(return_value=False), wait_until=AsyncMock(side_effect=[False, "open"]),
        send_key_down=AsyncMock(), send_key_up=AsyncMock(), click=AsyncMock(),
    )
    monkeypatch.setattr(vision_lift, "elevator_lamp", lambda _, red: fan_center)
    assert await BrowserHeist.locate_lobby_lift(route) == "open"
    assert route.send_key_down.await_args_list == route.send_key_up.await_args_list == [call("w"), call("d")]
    route.click.assert_not_awaited()


async def test_open_car_left_of_fighter_is_boarded_before_another_attack(monkeypatch):
    scene = np.zeros((288, 512, 3), np.uint8)
    route = SimpleNamespace(
        game=SimpleNamespace(ctx=Mock(), frame=AsyncMock(return_value=SimpleNamespace(pixels=scene))),
        event=Mock(), send_key=AsyncMock(), send_key_down=AsyncMock(), sleep=AsyncMock(),
        lobby_lift_prompt=AsyncMock(return_value=None), board_lobby_lift=AsyncMock(side_effect=LobbyLiftBoarded),
    )
    monkeypatch.setattr(vision_lift, "open_cabin_center", Mock(side_effect=[.27, .27, .51]))
    with pytest.raises(LobbyLiftBoarded):
        await BrowserHeist.enter_visible_lobby_car(route)
    assert route.send_key.await_args.args == ("a",)
    route.send_key_down.assert_awaited_once_with("w")
    route.board_lobby_lift.assert_awaited_once()


async def test_skill_flash_on_closed_door_preserves_open_interaction():
    scene = cv2.imread(str(Path(__file__).parent / "fixtures/heist_lg1/lift_guard_clear_flash.jpg"))
    assert vision_lift.open_cabin_center(scene) is not None
    route = SimpleNamespace(send_key=AsyncMock(), send_key_down=AsyncMock())
    assert not await BrowserHeist.enter_visible_lobby_car(route, scene)
    route.send_key.assert_not_awaited()
    route.send_key_down.assert_not_awaited()


async def test_a_single_apparent_open_cabin_never_starts_moving(monkeypatch):
    scene = np.zeros((288, 512, 3), np.uint8)
    route = SimpleNamespace(game=SimpleNamespace(frame=AsyncMock(return_value=SimpleNamespace(pixels=scene))),
                            sleep=AsyncMock(), send_key=AsyncMock(), send_key_down=AsyncMock())
    monkeypatch.setattr(vision_lift, "open_cabin_center", Mock(side_effect=[.45, None]))
    assert not await BrowserHeist.enter_visible_lobby_car(route, scene)
    route.game.frame.assert_awaited_once_with(fresh=True)
    route.send_key.assert_not_awaited()
    route.send_key_down.assert_not_awaited()


async def test_missing_lg1_destination_stops_without_using_generic_interaction():
    frame = SimpleNamespace(pixels=np.zeros((288, 512, 3), np.uint8))
    route = SimpleNamespace(lobby_lift_prompt=AsyncMock(), wait_until=AsyncMock(return_value=False),
                            game=SimpleNamespace(ctx=Mock(), frame=AsyncMock(return_value=frame)),
                            send_key=AsyncMock(), send_key_up=AsyncMock(), send_key_down=AsyncMock())
    with pytest.raises(AbortException, match="前往 LG1"):
        await BrowserHeist.board_lobby_lift(route, 3.65)
    assert route.send_key_up.await_args_list == [call("w"), call("w")]
    assert [op.args[0] for op in route.send_key.await_args_list] == ["s", "d"]


@pytest.mark.parametrize("initial_open", [False, True])
async def test_boarding_uses_open_and_lg1_only_while_each_option_is_visible(initial_open):
    async def observe_until(predicate, **_):
        for _ in range(3):
            if await predicate():
                return True
        return False

    states = (["open"] if initial_open else []) + ["board", "board", None]
    route = SimpleNamespace(lobby_lift_prompt=AsyncMock(side_effect=states),
                            wait_until=observe_until, send_key=AsyncMock(), send_key_up=AsyncMock(),
                            game=SimpleNamespace(ctx=Mock()), event=Mock())
    with pytest.raises(LobbyLiftBoarded):
        await BrowserHeist.board_lobby_lift(route, 3.65)
    open_calls = [call("f", down_time=.10, interval=.8)] if initial_open else []
    assert route.send_key.await_args_list == open_calls + [call("f", down_time=.10),
                                                            call("f", down_time=.10, interval=.8)]
