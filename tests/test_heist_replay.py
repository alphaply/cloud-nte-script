import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call

import cv2
import numpy as np
import pytest

from cloud_nte.browser import TaskError
from cloud_nte.game import heist
from cloud_nte.game.combat_capture import TILES
from cloud_nte.game.combat_hud import reference_frame
from cloud_nte.game.heist_routes import browser, vision, vision_gallery, vision_lift
from cloud_nte.game.heist_routes.browser import BrowserHeist
from cloud_nte.game.heist_routes.HeistPathB import HeistPathB
from cloud_nte.plans import ModuleInstance, module_config
from cloud_nte.routine import HEIST_TEST_TEAM, HeistConfig, RoutineConfig
from scripts.audit_heist_routes import browser_digest

FIXTURES = Path(__file__).with_name("fixtures")
CASES = json.loads((FIXTURES / "heist_route_traces.json").read_text(encoding="utf-8"))["scenarios"]


@pytest.mark.parametrize("case", CASES, ids=lambda case: "-".join(
    str(case[key]) for key in ("route", "method", "exit", "combat")))
async def test_browser_uses_the_pinned_input_recording(case):
    result = await browser_digest(case["route"], case["method"], case["exit"], combat=case["combat"])
    assert result == {key: case[key] for key in ("sha256", "operations", "recorded_seconds")}


@pytest.mark.parametrize(("scene", "button"), [
    ("intro_skip_pink", True),
    ("intro_skip_neutral", True),
    ("intro_three_controls", False),
])
def test_intro_skip_uses_the_last_fast_forward_button(scene, button):
    tile = cv2.imread(str(FIXTURES / "heist_lg1" / f"{scene}.png"))
    if scene == "intro_skip_pink":
        assert vision.match(tile, "skip_dialog", .80) is None
    point = vision.intro_skip_button(tile)
    if button:
        assert point == pytest.approx((.967, .059), abs=.002)
    else:
        assert point is None


@pytest.mark.parametrize(("modal_states", "click_icon", "confirm"), [
    ([False, True], True, True),
    ([False, False], True, False),
    ([True], False, True),
])
async def test_intro_skip_verifies_confirmation_separately(modal_states, click_icon, confirm):
    tile = cv2.imread(str(FIXTURES / "heist_lg1" / "intro_skip_pink.png"))
    playback = SimpleNamespace(tiles=AsyncMock(return_value=SimpleNamespace(tile=lambda key: tile)))
    game = SimpleNamespace(find=AsyncMock(side_effect=modal_states), tap=AsyncMock(),
                           click_text=AsyncMock(), ctx=SimpleNamespace(log=Mock()))
    assert await heist.skip_intro(game, playback)
    assert game.tap.await_count == int(click_icon)
    assert game.click_text.await_count == int(confirm)
    if confirm:
        assert game.click_text.await_args.args[0] == "确认"


def test_browser_config_accepts_slots_and_migrates_saved_role_names():
    assert heist.resolve_roles(HeistConfig()) == {
        "route": "B", "method": "shift", "avoider": 1, "runner": 3, "fighters": [2, 4],
    }
    saved = HeistConfig.model_validate({"route": "auto", "avoider": "残虹", "avoider_slot": None,
                                       "runner_slot": None, "fighters": ["早雾"], "fighter_slots": None})
    assert heist.resolve_roles(saved, ["残虹", "早雾", "薄荷"]) == {
        "route": "C", "method": "g", "avoider": 1, "runner": 3, "fighters": [2],
    }
    assert heist.resolve_roles(HeistConfig(avoider_slot=None))["avoider"] is None
    assert HEIST_TEST_TEAM["fighter_slots"] == [2, 4]


def test_saved_plan_follows_named_runner_and_empty_avoider_in_different_party():
    params = {"heist": {"route": "auto", "runner": "薄荷", "avoider": "", "fighters": ["早雾"]}}
    config = module_config(RoutineConfig(), ModuleInstance(kind="heist", params=params)).heist
    assert heist.resolve_roles(config, ["薄荷", "浔", "翳", "早雾"]) == {
        "route": "B", "method": "shift", "avoider": None, "runner": 1, "fighters": [4],
    }
    params["heist"].update(HEIST_TEST_TEAM)
    config = module_config(RoutineConfig(), ModuleInstance(kind="heist", params=params)).heist
    assert heist.resolve_roles(config, ["翳", "早雾", "薄荷", "浔"]) == {
        "route": "B", "method": "shift", "avoider": 1, "runner": 3, "fighters": [2, 4],
    }


@pytest.mark.parametrize("route,method,error", [
    ("C", "shift", "heist_route_avoidance"),
    ("B", "g", "heist_route_avoidance"),
    ("C", "g", "heist_cankou_required"),
])
def test_route_and_avoidance_pairs_are_checked_before_entry(route, method, error):
    with pytest.raises(TaskError) as raised:
        heist.resolve_roles(HeistConfig(route=route, avoid_method=method), ["翳", "浔", "薄荷", "早雾"])
    assert raised.value.code == error


def fake_route(roles=None):
    game = SimpleNamespace(browser=SimpleNamespace(page=Mock(), input=Mock()),
                           ctx=SimpleNamespace(log=Mock()))
    return BrowserHeist(game, roles or heist.resolve_roles(HeistConfig()))


async def test_camera_check_from_sound_uses_the_control_icon_and_reads_only():
    def hit(text, x, y):
        return SimpleNamespace(text=text, x=x, y=y, score=.99)

    game = SimpleNamespace(phone=AsyncMock(), tap=AsyncMock(), ensure_map=AsyncMock(),
                           wait_text=AsyncMock(side_effect=[hit("声音", .08, .06), hit("控制", .08, .06)]),
                           texts=AsyncMock(return_value=[hit("移动镜头修正", .12, .60), hit("禁用", .79, .60),
                                                        hit("按下锁定镜头回正", .14, .78), hit("启用", .79, .78)]))
    assert await heist.verify_camera(game, True) == heist.CAMERA
    assert game.tap.await_args_list == [call(.809, .875), call(.422, .06)]
    assert game.wait_text.await_args_list[0].args[1] == (0, 0, .20, .12)
    game.ensure_map.assert_awaited_once()


@pytest.mark.parametrize("control_clicked", [False, True])
async def test_camera_check_always_recovers_world_on_unrecognized_settings(control_clicked):
    error = TaskError("game_page_not_recognized", "没有识别页签")
    responses = [SimpleNamespace(text="声音"), error] if control_clicked else [error]
    game = SimpleNamespace(phone=AsyncMock(), tap=AsyncMock(), wait_text=AsyncMock(side_effect=responses),
                           texts=AsyncMock(), ensure_map=AsyncMock())
    with pytest.raises(TaskError, match="没有识别页签"):
        await heist.verify_camera(game, True)
    game.texts.assert_not_awaited()
    game.ensure_map.assert_awaited_once()


async def test_entry_party_health_checks_each_member_and_only_recovers_below_threshold(monkeypatch):
    from cloud_nte.game import city

    playback = fake_route()
    roles = {"runner": 3, "party_size": 4}
    health = AsyncMock(side_effect=[1, .40, .72, 1, .18, .85, 1, 1, .95])
    monkeypatch.setattr(heist, "entry_slot_health", health)
    tower = AsyncMock()
    monkeypatch.setattr(city, "teleport_owner_tower", tower)
    assert not await heist.prepare_entry_health(playback.game, playback, roles)
    tower.assert_not_awaited()
    assert await heist.prepare_entry_health(playback.game, playback, roles)
    tower.assert_awaited_once_with(playback.game)
    assert [call.args[2] for call in health.await_args_list] == [1, 2, 4, 3, 1, 2, 4, 3, 1]
    assert list(playback.recent)[-2]["ratios"][1] == .18
    assert list(playback.recent)[-1]["ratios"][1] == .95


async def test_bank_leisure_spawn_walks_directly_to_npc_before_opening_another_map(monkeypatch):
    from cloud_nte.game import fountain

    playback = fake_route()
    game = playback.game
    game.wait_text = AsyncMock()
    game.click_text = AsyncMock()
    game.wait_map = AsyncMock()
    game.frame = AsyncMock(return_value=SimpleNamespace(pixels=object()))
    playback.switch_to_runner = AsyncMock()
    playback.send_key = AsyncMock()
    playback.sleep = AsyncMock()
    monkeypatch.setattr(heist, "open_leisure", AsyncMock())
    monkeypatch.setattr(heist.vision, "at_bank_front_steps", lambda _: True)
    recenter = AsyncMock()
    monkeypatch.setattr(fountain, "recenter", recenter)
    open_map = AsyncMock()
    monkeypatch.setattr(heist, "open_map", open_map)
    await heist.entrance_from_teleport(game, playback)
    recenter.assert_awaited_once_with(game)
    playback.switch_to_runner.assert_awaited_once_with(check_switched=True)
    assert playback.send_key.await_args_list == [call("w", down_time=10.2), call("d", down_time=1.2)]
    open_map.assert_not_awaited()


async def test_entry_health_does_not_accept_obscured_midbar_as_healthy(monkeypatch):
    playback = fake_route()
    playback.game.vision = Mock()
    playback.active_slot = AsyncMock(return_value=2)
    playback.tiles = AsyncMock()
    playback.sleep = AsyncMock()
    reading = SimpleNamespace(active_slot=2, ratio=.5, hp=None)
    reader = AsyncMock(return_value=reading)
    monkeypatch.setattr(heist.vision_health, "read_health", reader)
    with pytest.raises(TaskError) as raised:
        await heist.entry_slot_health(playback.game, playback, 2)
    assert raised.value.code == "heist_health_unreadable"
    assert [call.kwargs["exact"] for call in reader.await_args_list] == [False, True, True, True]


async def test_entry_health_closes_revive_dialog_without_using_item():
    playback = fake_route()
    playback.active_slot = AsyncMock(return_value=1)
    playback.wait_until = AsyncMock(return_value=False)
    playback.revive_dialog = AsyncMock(return_value=True)
    playback.game.press = AsyncMock()
    playback.game.wait_map = AsyncMock()
    assert await heist.entry_slot_health(playback.game, playback, 2) == 0
    playback.game.press.assert_awaited_once_with("Escape")


@pytest.mark.parametrize("recovered", [False, True])
async def test_entry_repeats_npc_approach_only_after_tower_travel(monkeypatch, recovered):
    from contextlib import nullcontext

    playback = fake_route()
    game = playback.game
    monkeypatch.setattr(heist, "BrowserHeist", Mock(return_value=nullcontext(playback)))
    monkeypatch.setattr(heist, "prepare_entry_health", AsyncMock(return_value=recovered))
    approach = AsyncMock()
    enter = AsyncMock(side_effect=TaskError("reached_entry", "本测试在入场处停止"))
    monkeypatch.setattr(heist, "entrance_from_teleport", approach)
    monkeypatch.setattr(heist, "enter_round", enter)
    with pytest.raises(TaskError) as raised:
        await heist.replay_round(game, playback.roles, at_npc=False)
    assert raised.value.code == "reached_entry"
    assert approach.await_count == int(recovered)
    enter.assert_awaited_once_with(game, playback, at_npc=recovered)

async def test_shift_branch_selects_lowest_configured_battle_slot():
    route = fake_route(heist.resolve_roles(HeistConfig(fighter_slots=[4, 2])))
    route._begin_character_switch = AsyncMock(return_value="2")
    await HeistPathB(route).switch_to_fighter(check_switched=True, mode=1)
    route._begin_character_switch.assert_awaited_once_with("fighter", ["2"], True)


async def test_cloud_lobby_resolves_sakiri_within_fighters_without_changing_shift_slot():
    playback = fake_route({**heist.resolve_roles(HeistConfig()), "sakiri_slot": 4})
    playback._begin_character_switch = AsyncMock()
    playback.segment = "早雾、大厅前往LG1"
    route = heist.CloudHeistPathB(playback)
    await route.switch_to_fighter(check_switched=True, mode=1)
    playback._begin_character_switch.assert_awaited_with("fighter", ["4"], True)
    await route.switch_to_avoider(check_switched=True)
    playback._begin_character_switch.assert_awaited_with("avoider", ["1"], True)


async def test_low_fighter_yields_to_healthy_partner_but_both_low_stay_on_field(monkeypatch):
    from cloud_nte.game.heist_routes import vision_health

    route = fake_route()
    route.fighter_on_field = "2"
    route.game.vision = Mock()
    route.tiles = AsyncMock()
    reading = vision_health.PartyHealth(2, 4074, 21220, 4074/21220, False, (True,) * 4)
    monkeypatch.setattr(vision_health, "read_health", AsyncMock(return_value=reading))
    await route.observe_fighter_health()
    assert route.fighter_needs_relief()
    route.send_key = AsyncMock()
    route.sleep = AsyncMock()
    route.active_slot = AsyncMock(side_effect=[2, 4, 4, 4])
    assert await HeistPathB(route).switch_to_fighter(check_switched=True, mode=1) == "4"
    route.send_key.assert_awaited_once_with("4")
    route.resting_fighters.add("4")
    route.fighter_health["4"] = .10
    assert not route.fighter_needs_relief()
    assert await HeistPathB(route).switch_to_fighter(check_switched=True, mode=1) == "4"
    route.send_key.assert_awaited_once()

    # From the runner, select the survivor with more HP left. A later numeric
    # reading above the threshold puts that fighter back in the healthy pool.
    route.fighter_on_field = None
    route.active_slot = AsyncMock(return_value=2)
    assert await route._begin_character_switch("fighter", ["4"], True) == "2"
    recovered = vision_health.PartyHealth(2, 10000, 21220, 10000/21220, False, (True,) * 4)
    monkeypatch.setattr(vision_health, "read_health", AsyncMock(return_value=recovered))
    await route.observe_fighter_health()
    assert route.resting_fighters == {"4"}


async def test_confirmed_revive_menus_skip_downed_fighters_and_cancel_without_consuming_items():
    route = fake_route()
    route.fighter_health = {"2": 0, "4": .18}
    route.resting_fighters = {"2", "4"}
    route.fighter_on_field = "2"
    assert route.fighter_needs_relief()
    route.wait_until = AsyncMock(return_value=True)
    route.send_key = AsyncMock()
    route.sleep = AsyncMock()
    route.active_slot = AsyncMock(side_effect=[1, 4, 4])
    assert await route.recover_switch("fighter", ["2"]) == "4"
    assert not route.fighter_needs_relief()
    assert route._dead_fighter_keys == {"2"}
    with pytest.raises(TaskError) as raised:
        await route.recover_switch("fighter", ["4"])
    assert raised.value.code == "heist_fighters_depleted"
    assert route.send_key.await_args_list == [call("esc"), call("4"), call("esc")]


async def test_wait_sends_pre_action_before_reading_the_next_frame():
    route = fake_route()
    order = []

    async def press():
        order.append("F")

    async def observe():
        order.append("frame")
        return True

    assert await route.wait_until(observe, pre_action=press)
    assert order == ["F", "frame"]


@pytest.mark.parametrize("name", ["heist_safe_unlocking.png", "heist_safe_unlocking_glare.png"])
def test_cloud_lock_caption_survives_video_scaling(name):
    pixels = cv2.imread(str(FIXTURES / name))
    x, y, w, h = vision.REGIONS["lock"]
    assert vision.lock_active(pixels[y:y + h, x:x + w])
    assert not vision.lock_active(np.zeros((h, w, 3), dtype=np.uint8))


def test_reception_recovery_needs_both_observed_landmarks():
    scene = np.zeros((540, 960), dtype=np.uint8)
    seal, chair = vision.reception_patterns()
    scene[156:156 + seal.shape[0], 451:451 + seal.shape[1]] = seal
    assert not vision.at_reception_desk(cv2.cvtColor(scene, cv2.COLOR_GRAY2BGR))
    scene[290:290 + chair.shape[0], 365:365 + chair.shape[1]] = chair
    assert vision.at_reception_desk(cv2.cvtColor(scene, cv2.COLOR_GRAY2BGR))


def test_entry_jamb_and_reception_desk_need_different_corrections():
    strip = cv2.imread(str(FIXTURES / "heist_lg1/reception_jamb_and_desk.webp"))
    jamb, desk = np.vsplit(strip, 2)
    assert vision.at_first_door_right_jamb(jamb)
    assert not vision.at_reception_desk(jamb)
    assert not vision.at_first_door_right_jamb(desk)


async def test_return_alcove_waits_for_a_late_sweep_to_leave(monkeypatch):
    now = 0.

    async def next_frame():
        light = "near" if 17.8 <= now < 22.1 else "clear"
        return SimpleNamespace(captured_at=now, tile=lambda name: light)

    async def sleep(seconds):
        nonlocal now
        now += seconds

    monkeypatch.setattr(browser, "Timer", lambda t: SimpleNamespace(expired=lambda: now >= t))
    monkeypatch.setattr(vision_gallery, "side_patrol_light", lambda light: light)
    route = SimpleNamespace(tiles=next_frame, sleep=sleep, event=Mock(), game=SimpleNamespace(ctx=Mock()))
    await BrowserHeist.wait_gallery_crossing(route, "回程壁龛")
    assert 22.35 <= now < 23
    route.event.assert_called_with("gallery_crossing", position="回程壁龛", saw_pass=True)


def test_vault_minimap_separates_rear_cases_from_the_gallery_in_another_run():
    tiles = cv2.imread(str(FIXTURES / "heist_lg1/vault_minimaps.webp"))
    frame = np.zeros((540, 960, 3), np.uint8)
    for tile, expected in zip(np.vsplit(tiles, 5), [(87, 54), (77, 54), (74, 242), None, (99, 87)]):
        frame[32:107, 41:116] = tile
        position = vision_gallery.vault_minimap_position(frame)
        if expected is None:
            assert position is None
        else:
            assert position == pytest.approx(expected, abs=2)


def test_office_lift_tracks_the_strong_pick_caption_while_the_tool_rotates():
    tiles = cv2.imread(str(FIXTURES / "heist_lg1/office_lift_strong_pick.webp"))
    assert [vision.lock_active(tile) for tile in np.vsplit(tiles, 4)] == [False, True, True, False]


def test_archive_crossing_waits_for_the_wall_and_the_floor_to_clear():
    tiles = cv2.imread(str(FIXTURES / "heist_lg1/archive_scanner.webp"))
    states = [vision_gallery.archive_patrol_light(tile) for tile in np.vsplit(tiles, 5)]
    assert states == ["near", "clear", "unknown", "unknown", "near"]


def test_return_alcove_detects_the_patrol_reflected_on_the_dark_wall():
    tiles = cv2.imread(str(FIXTURES / "heist_lg1/alcove_patrol_shadow.png"))
    states = [vision_gallery.side_patrol_light(tile) for tile in np.vsplit(tiles, 7)]
    assert states == ["clear", "near", "near", "clear", "unknown", "near", "clear"]


def test_register_recognizes_the_approaching_sweep_before_mint_jumps():
    tiles = cv2.imread(str(FIXTURES / "heist_lg1/register_scanner.png"))
    assert [vision_gallery.register_patrol_light(tile) for tile in np.vsplit(tiles, 7)] == [
        "clear", "near", "near", "near", "clear", "clear", "clear"]


def test_first_exit_railing_is_confirmed_only_after_passing_both_knights():
    tiles = cv2.imread(str(FIXTURES / "heist_lg1/first_exit_rails.webp"))
    frame = np.zeros((270, 480, 3), np.uint8)
    for tile, expected in zip(np.vsplit(tiles, 6), (False, False, False, False, True, True)):
        frame[130:254, 70:440] = tile
        assert vision_gallery.first_exit_railing(frame) == expected


async def test_first_exit_burrow_restores_the_runner_after_clearing_the_knight():
    task = fake_route({"method": "shift", "avoider": 1, "fighters": [2, 4], "runner": 3, "route": "B"})
    task.wait_until = AsyncMock(return_value=True)
    task.sleep, task.send_key_down, task.send_key_up = AsyncMock(), AsyncMock(), AsyncMock()
    route = heist.CloudHeistPathB(task)
    route.switch_to_avoider, route.switch_to_runner = AsyncMock(), AsyncMock()
    await route.pass_first_exit_knights()
    assert task.send_key_down.await_args_list == [call("s"), call("lshift"), call("f")]
    assert task.send_key_up.await_args_list == [call("f"), call("lshift"), call("s")]
    route.switch_to_avoider.assert_awaited_once_with(check_switched=True)
    route.switch_to_runner.assert_awaited_once_with(check_switched=True)
    task.wait_until.assert_awaited_once()


@pytest.mark.parametrize("interrupted", [False, True])
async def test_office_lift_presses_f_while_w_is_still_held(interrupted):
    task = fake_route()
    actions = Mock()
    for name in ("send_key", "send_key_up", "send_key_down", "clear_current_combat", "unlock_office_lift"):
        operation = AsyncMock()
        setattr(task, name, operation)
        actions.attach_mock(operation, name)
    task.wait_until = AsyncMock(side_effect=["locked", "board"] if interrupted else ["board"])
    task.align_office_lift_lock = AsyncMock(return_value=True)
    task.office_lift_destination = AsyncMock(return_value=False)
    task.sleep = AsyncMock()
    assert await task.board_office_lift()
    expected = [call.send_key_up("w"), call.clear_current_combat(office_lift=True),
                call.unlock_office_lift(), call.send_key_down("w")] if interrupted else []
    assert actions.mock_calls == [*expected, call.send_key("f", down_time=.06), call.send_key_up("w")]


def test_office_lift_requires_the_actual_lg2_destination():
    tiles = cv2.imread(str(FIXTURES / "heist_lg1/office_lg2_prompt.webp"))
    assert [heist.vision_lift.office_lg2_prompt(t) for t in np.vsplit(tiles, 6)] == [
        False, False, False, False, True, True]


async def test_vault_safe_recovery_walks_the_aisle_before_approaching_the_back_case(monkeypatch):
    task = fake_route()
    task.segment = "LG2 WP3镭射房"
    task.game.frame = AsyncMock()
    task.wait_for_safe_loot = AsyncMock(side_effect=[False, True])
    task.wait_until = AsyncMock(return_value=False)
    task.send_key, task.send_key_up, task.send_key_down = AsyncMock(), AsyncMock(), AsyncMock()
    positions = [(91, 140), (91, 155), (76, 155), (76, 123), (66, 123)]
    monkeypatch.setattr(vision_gallery, "vault_minimap_position", Mock(side_effect=positions))
    route = heist.CloudHeistPathB(task)
    route.jump_to_rear_vault_safe = AsyncMock()
    assert await route.wait_for_safe_loot(raise_timeout=True)
    assert [action.args[0] for action in task.send_key.await_args_list] == ["w", "d", "s", "d"]
    route.jump_to_rear_vault_safe.assert_awaited_once_with()
    task.send_key_up.assert_awaited_once_with("f")
    task.send_key_down.assert_awaited_once_with("f")
    task.wait_for_safe_loot.assert_awaited_with(time_out=10, raise_timeout=True)


async def test_short_post_safe_strafe_returns_to_the_recorded_side_door_approach():
    task = fake_route()
    task.send_key, task.send_key_up, task.send_key_down, task.sleep = (AsyncMock() for _ in range(4))
    route = heist.CloudHeistPathB(task)
    route.vault_position = AsyncMock(side_effect=[(63, 54), (63, 72), (103, 72)])
    await route.cross_rear_safe_aisle()
    assert [op.args[0] for op in task.send_key.await_args_list] == ["w", "a"]
    assert task.send_key_down.await_args_list == [call("a"), call("f")]
    assert task.send_key_up.await_args_list == [call("a"), call("f")]


@pytest.mark.parametrize(("step", "position", "waypoints"), [
    ("round_front_vault_case", (83, 159), ((1, 150, 2), (0, 87, 2))),
    ("round_front_vault_case", (87, 150), None),
    ("reach_vault_jump_lane", (65, 144), ((0, 76, 3), (1, 123, 2), (0, 66, 3))),
    ("reach_vault_jump_lane", (67, 123), None),
])
async def test_vault_checks_the_front_case_before_starting_the_rear_jumps(step, position, waypoints):
    task = fake_route()
    task.send_key_up, task.send_key_down, task.sleep = AsyncMock(), AsyncMock(), AsyncMock()
    route = heist.CloudHeistPathB(task)
    route.vault_position, route.follow_vault_aisle = AsyncMock(return_value=position), AsyncMock()
    await getattr(route, step)()
    if waypoints:
        route.follow_vault_aisle.assert_awaited_once_with(position, waypoints)
        assert task.send_key_down.await_args == call("f")
    else:
        route.follow_vault_aisle.assert_not_awaited()


def test_knight_forward_lane_clears_while_two_drones_scan_opposite_sides():
    frames = cv2.imread(str(FIXTURES / "heist_lg1/knight_twin_scanners.png"))
    assert [vision_gallery.knight_patrol_light(t) for t in np.vsplit(frames, 7)] == [
        "near", "near", "clear", "clear", "near", "near", "clear"]


def test_gallery_alignment_requires_the_niche_and_the_staircase_in_the_recorded_lane():
    frames = cv2.imread(str(FIXTURES / "heist_lg1/gallery_run_alignment.webp"))
    far, close, to_the_right, first_stairs, second_stairs, side_corridor = np.vsplit(frames, 6)
    for frame, center in ((far, .51), (close, .42), (to_the_right, .79)):
        assert vision_gallery.alcove_center(frame) == pytest.approx(center, abs=.035)
    assert [bool(vision_gallery.at_central_gallery_stairs(frame))
            for frame in (first_stairs, second_stairs, side_corridor)] == [True, True, False]


def test_open_doorway_inside_the_first_office_is_distinct_from_the_atrium():
    frames = cv2.imread(str(FIXTURES / "heist_lg1/first_office_passage.webp"))
    jamb, farther_right, doorway, hall = np.vsplit(frames, 4)
    assert vision_lift.first_office_passage(jamb) == ("door", pytest.approx(.31, abs=.045))
    assert vision_lift.first_office_passage(farther_right) == ("door", pytest.approx(.21, abs=.045))
    assert vision_lift.first_office_passage(doorway) == ("unknown", None)
    assert vision_lift.first_office_passage(hall) == ("hall", None)


def test_first_lobby_turn_tracks_the_gate_emblem_and_rejects_the_teller_windows():
    frames = cv2.imread(str(FIXTURES / "heist_lg1/first_gate_turn.webp"))
    centered, turning, missed, teller, before_turn = np.vsplit(frames, 5)
    assert vision_lift.first_gate_pose(centered)[0] == pytest.approx(.49, abs=.02)
    assert vision_lift.first_gate_pose(turning)[0] == pytest.approx(.57, abs=.02)
    assert vision_lift.first_gate_pose(before_turn)[0] == pytest.approx(.84, abs=.02)
    assert vision_lift.first_gate_pose(missed) is None
    assert vision_lift.first_gate_pose(teller) is None


def test_gallery_forward_step_enters_the_niche_before_returning_to_the_counter():
    frames = cv2.imread(str(FIXTURES / "heist_lg1/inside_gallery_niche.webp"))
    assert [bool(vision_gallery.outside_gallery_alcove(im)) for im in np.vsplit(frames, 4)] == [
        False, False, True, True]


def test_second_gate_is_to_the_left_of_the_plant_at_the_end_of_the_desk_aisle():
    pixels = cv2.imread(str(FIXTURES / "heist_lg1/security_gate_plant_close.webp"))
    assert vision.security_gate_offset(pixels) < -.85


def test_knight_scanner_appears_ahead_only_on_the_two_exposed_walks():
    tiles = cv2.imread(str(FIXTURES / "heist_lg1/knight_patrol.webp"))
    assert [vision_gallery.knight_patrol_light(tile) for tile in np.vsplit(tiles, 5)] == [
        "clear", "clear", "clear", "near", "near"]


async def test_knight_walk_excludes_the_stopped_time_from_forward_movement(monkeypatch):
    now = 0.
    walking = True
    distance = 0.

    async def sleep(seconds):
        nonlocal now, distance
        now += seconds
        if walking:
            distance += seconds

    async def tiles():
        return SimpleNamespace(tile=lambda name: "near" if 1.5 <= now < 4 else "clear")

    async def up(key):
        nonlocal walking
        if key == "w":
            walking = False

    async def down(key):
        nonlocal walking
        if key == "w":
            walking = True

    clock = SimpleNamespace(monotonic=lambda: now, perf_counter=lambda: now)
    monkeypatch.setattr(heist, "time", clock)
    monkeypatch.setattr(browser, "time", clock)
    monkeypatch.setattr(vision_gallery, "knight_patrol_light", lambda state: state)
    route = fake_route()
    route.tiles, route.sleep = tiles, sleep
    route.send_key_down, route.send_key_up = AsyncMock(side_effect=down), AsyncMock(side_effect=up)
    await heist.CloudHeistPathB(route).walk_past_gallery_knight()
    assert walking and distance == pytest.approx(7.46)
    assert route.send_key_up.await_args_list == [call("w"), call("f")]
    assert route.send_key_down.await_args_list == [call("f"), call("w")]


async def test_vault_walk_centers_on_the_aisle_then_reaches_the_transverse_gallery(monkeypatch):
    route = SimpleNamespace(game=SimpleNamespace(ctx=Mock(), frame=AsyncMock()), event=Mock(), roles={"method": "attack"},
                            sleep=AsyncMock(), send_key=AsyncMock(), send_key_down=AsyncMock(),
                            send_key_up=AsyncMock())
    positions = [(90, 54), (76, 54), (76, 160), (75, 241)]
    monkeypatch.setattr(vision_gallery, "vault_minimap_position", Mock(side_effect=positions))
    await heist.CloudHeistPathB(route).leave_laser_room()
    assert route.send_key.await_args.args == ("d",)
    route.send_key_down.assert_awaited_once_with("w")
    route.send_key_up.assert_awaited_once_with("w")
    route.event.assert_called_with("vault_gallery_junction", position=(75, 241))


async def test_vault_burrow_holds_forward_and_shift_until_past_the_beams(monkeypatch):
    task = fake_route()
    task.game.frame = AsyncMock()
    task.sleep, task.send_key_down, task.send_key_up = AsyncMock(), AsyncMock(), AsyncMock()
    route = heist.CloudHeistPathB(task)
    route.switch_to_avoider, route.switch_to_runner = AsyncMock(), AsyncMock()
    monkeypatch.setattr(vision_gallery, "vault_minimap_position", Mock(side_effect=[(77, 97), (76, 165)]))
    assert await route.burrow_through_vault_lasers() == (76, 165)
    assert task.send_key_down.await_args_list == [call("w"), call("lshift"), call("f")]
    assert task.send_key_up.await_args_list == [call("f"), call("lshift"), call("w")]
    route.switch_to_avoider.assert_awaited_once_with(check_switched=True)
    route.switch_to_runner.assert_awaited_once_with(check_switched=True)


def test_central_carpet_locates_the_recorded_waiting_position_across_different_approaches():
    bands = cv2.imread(str(FIXTURES / "heist_lg1/gallery_stair_carpet.webp"))
    frame = np.zeros((540, 960, 3), np.uint8)
    for band, expected in zip(np.vsplit(bands, 4), (1.27, 1.02, .63, .47)):
        frame[344:366] = band
        assert vision_gallery.central_carpet_right_edge(frame) == pytest.approx(expected, abs=.025)


async def test_burrow_ending_at_the_reception_desk_skips_the_left_turn(monkeypatch):
    route = fake_route()
    route.game.frame = AsyncMock(return_value=SimpleNamespace(pixels=None))
    monkeypatch.setattr(vision, "at_reception_desk", lambda pixels: True)
    for method in ("send_key", "send_key_down", "send_key_up", "sleep"):
        setattr(route, method, AsyncMock())
    route.clear_reception_desk = AsyncMock(return_value=True)
    await heist.CloudHeistPathB(route).cross_reception_aisle()
    assert [op.args[0] for op in route.send_key.await_args_list] == ["d"]
    assert [op.args[0] for op in route.send_key_up.await_args_list] == ["lshift", "w"]
    route.clear_reception_desk.assert_awaited_once_with(route.force_open_prompt, key_up_sleep=.12)


def test_lobby_lock_caption_on_lattice_door():
    tile = cv2.imread(str(FIXTURES / "heist_lg1" / "lobby_lock_in_progress.png"))
    assert vision.lock_active(tile)


def test_first_gate_distinguishes_prompt_animation_and_open_corridor():
    frames = FIXTURES / "heist_lg1"
    lock_states = np.vsplit(cv2.imread(str(frames / "lobby_first_lock_states.jpg")), 3)
    gate_states = np.vsplit(cv2.imread(str(frames / "lobby_first_gate_states.jpg")), 3)
    assert [vision.lock_active(tile) for tile in lock_states] == [False, True, False]
    assert [vision.lobby_entry_open(frame) for frame in gate_states] == [False, False, True]


@pytest.mark.parametrize("fixture,x,y", [
    ("heist_force_open_prompt.png", 79, 27),
    ("heist_lg1/lift_force_open_prompt.png", 99, 87),
    ("heist_lg1/office_double_safe.png", 99, 88),
    ("heist_lg1/office_double_safe_previous.png", 99, 87),
])
def test_force_open_caption_identifies_the_interaction_at_its_own_row(fixture, x, y):
    frame = cv2.imread(str(FIXTURES / fixture))
    assert vision.match(frame, "interactable", .74)
    h, w = vision.force_open_pattern().shape
    label = frame[y:y+h, x:x+w].copy()
    frame[y:y+h, x:x+w] = 0
    frame[0:h, -w:] = label
    assert not vision.match(frame, "interactable", .74)


def test_security_gate_offset_tracks_the_door_behind_the_counter():
    frames = FIXTURES / "heist_lg1"
    stuck = cv2.imread(str(frames / "security_gate_left.jpg"))
    centered = cv2.imread(str(frames / "security_gate_center.jpg"))
    first = cv2.imread(str(frames / "lobby_first_gate.jpg"))
    assert -.88 < vision.security_gate_offset(stuck) < -.73
    assert abs(vision.security_gate_offset(centered)) < .08
    shifted = cv2.warpAffine(centered, np.float32([[1, 0, 100], [0, 1, 0]]), (640, 360))
    assert .30 < vision.security_gate_offset(shifted) < .40
    assert vision.security_gate_offset(first) is None


def test_second_gate_distinguishes_an_interrupted_pick_from_the_open_passage():
    strip = cv2.imread(str(FIXTURES / "heist_lg1" / "second_gate_grille_states.jpg"))
    assert [vision.security_passage_open(frame) for frame in np.vsplit(strip, 4)] == [
        False, False, True, True]


def test_second_gate_reads_the_blue_panels_beside_the_stunned_umbrella_guard():
    strip = cv2.imread(str(FIXTURES / "heist_lg1/second_gate_umbrella.webp"))
    for sample, expected in zip(np.vsplit(strip, 2), (False, True)):
        scene = np.zeros((270, 480, 3), np.uint8)
        scene[:167, 135:345] = sample
        assert vision.security_passage_open(scene) == expected


@pytest.mark.parametrize("required_picks", [1, 2])
async def test_second_gate_controls_guard_and_retries_after_interruption(monkeypatch, required_picks):
    route = fake_route()
    route.roles["sakiri_slot"] = 4
    route.fighter_on_field = "4"
    route.game.frame = AsyncMock(return_value=SimpleNamespace(pixels=None))
    route.send_key = AsyncMock()
    route.sleep = AsyncMock()

    def picks():
        return sum(op.args[0] == "f" for op in route.send_key.await_args_list)

    route.force_open_prompt = AsyncMock(side_effect=lambda: picks() < required_picks)
    route.is_lock_pick_active = AsyncMock(return_value=True)
    route.lock_pick_finished = AsyncMock(return_value=True)
    grille = Mock(side_effect=lambda _: picks() >= required_picks)
    monkeypatch.setattr(vision, "security_passage_open", grille)

    async def observe(predicate, *, settle_time=0, **_):
        seen = await predicate()
        return await predicate() if seen and settle_time else seen

    route.wait_until = observe
    assert await route.unlock_security_gate()
    assert [op.args[0] for op in route.send_key.await_args_list] == ["e", *(["f"] * required_picks)]
    grille.assert_not_called()
    assert route.door2_just_opened
    assert await heist.CloudHeistPathB(route).find_interac() is False
    assert not route.door2_just_opened


@pytest.mark.parametrize(("offsets", "prompts", "expected"), [
    ([-.753], [True], ["up:w", "tap:s", "tap:a", "down:w"]),
    ([-.753, .25], [False, True], ["up:w", "tap:s", "tap:a", "down:w",
                                    "up:w", "tap:s", "tap:d", "down:w"]),
    ([-.06], [], []),
    ([None], [], []),
])
async def test_second_gate_clears_pillar_without_diagonal_movement(monkeypatch, offsets, prompts, expected):
    route = fake_route()
    route.game.frame = AsyncMock(return_value=SimpleNamespace(pixels=None))
    route.force_open_prompt = AsyncMock(return_value=False)
    route.wait_until = AsyncMock(side_effect=prompts)
    monkeypatch.setattr(vision, "security_gate_offset", Mock(side_effect=offsets))
    inputs = Mock()
    for name in ("down", "up", "tap"):
        handler = AsyncMock()
        inputs.attach_mock(handler, name)
        setattr(route, {"up": "send_key_up", "down": "send_key_down", "tap": "send_key"}[name], handler)
    assert await route.align_security_gate() == bool(expected)
    assert [f"{name}:{keys[0]}" for name, keys, _ in inputs.mock_calls] == expected


async def test_second_gate_releases_forward_if_the_observation_fails(monkeypatch):
    route = fake_route()
    route.game.frame = AsyncMock(return_value=SimpleNamespace(pixels=None))
    route.force_open_prompt = AsyncMock(return_value=False)
    route.send_key, route.send_key_up, route.send_key_down = AsyncMock(), AsyncMock(), AsyncMock()
    route.wait_until = AsyncMock(side_effect=RuntimeError("capture interrupted"))
    monkeypatch.setattr(vision, "security_gate_offset", Mock(return_value=-.753))
    with pytest.raises(RuntimeError, match="capture interrupted"):
        await route.align_security_gate()
    assert route.send_key_up.await_count == 2
    route.send_key_up.assert_awaited_with("w")


def test_reception_computer_and_distant_arch():
    frame = cv2.imread(str(FIXTURES / "heist_lg1" / "lobby_reception_computer.jpg"))
    assert vision.at_reception_desk(frame)
    frame[40:130, 230:435] = 0
    assert not vision.at_reception_desk(frame)


@pytest.mark.parametrize(("name", "seal"), [
    ("lobby_desk_side_chair.png", (405, 15, 555, 172)),
    ("lobby_desk_front_chair.png", (235, 65, 415, 183)),
])
def test_reception_aisle_requires_chair_and_seal(name, seal):
    frame = cv2.imread(str(FIXTURES / "heist_lg1" / name))
    assert vision.at_reception_desk(frame)
    x, y, right, bottom = seal
    frame[y:bottom, x:right] = 0
    assert not vision.at_reception_desk(frame)


async def test_confirmed_reception_walks_around_right_end_once_and_stops_at_lock():
    route = fake_route()
    route.roles["sakiri_slot"] = 4
    route._begin_character_switch = AsyncMock(return_value="4")
    route.send_key, route.send_key_down, route.send_key_up = AsyncMock(), AsyncMock(), AsyncMock()
    route.wait_until = AsyncMock(return_value=True)
    route.align_security_gate = AsyncMock()
    assert await route.clear_reception_desk(route.force_open_prompt, .12)
    assert not await route.clear_reception_desk(route.force_open_prompt, .12)
    route._begin_character_switch.assert_awaited_once_with("fighter", ["4"], check_switched=True)
    assert route.send_key.await_args_list == [
        call("e", down_time=2.60, after_sleep=.12), call("d", down_time=1.15)]
    route.send_key_down.assert_awaited_once_with("w")
    route.send_key_up.assert_awaited_once_with("w", after_sleep=.12)
    route.wait_until.assert_awaited_once_with(route.force_open_prompt, time_out=5.5)
    route.align_security_gate.assert_not_awaited()


async def test_lobby_route_stops_if_door_prompt_disappears_without_unlocking():
    from cloud_nte.game.heist_routes.base import AbortException

    route = fake_route()
    route.lobby_locks = 1
    route.wait_until = AsyncMock(return_value=False)
    with pytest.raises(AbortException, match="未确认开始撬锁"):
        await route.unlock_lobby_door()
    assert route.wait_until.await_count == 2


async def test_uncertain_extraction_cannot_submit_again():
    ready = SimpleNamespace(x=.6, y=.70)
    game = SimpleNamespace(wait_text=AsyncMock(side_effect=[ready, ready, TaskError("missing", "no receipt")]),
                           tap=AsyncMock())
    with pytest.raises(TaskError) as raised:
        await heist.extract(game)
    assert raised.value.code == "heist_extract_unconfirmed"
    game.tap.assert_awaited_once_with(.6, .7, settle=.2)


async def test_extraction_saves_the_final_counter_from_the_receipt(monkeypatch):
    def hits(*texts):
        return [SimpleNamespace(text=text, score=.98) for text in texts]

    game = SimpleNamespace(wait_text=AsyncMock(return_value=SimpleNamespace(x=.6, y=.7)),
                           tap=AsyncMock(), texts=AsyncMock(side_effect=[
                               hits("局收益", "2"), hits("本局收益×81,744"), hits("本局收益×136,275"),
                               hits("本局收益×136,275"), hits("x439"), hits("×54,510")]),
                           capture_evidence=AsyncMock(return_value="receipt.png"), wait_map=AsyncMock())
    monkeypatch.setattr(heist.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(heist, "inside", AsyncMock(return_value=False))
    result = await heist.extract(game)
    assert (result["heist_cash"], result["heist_coins"], result["heist_loot_value"]) == (136275, 439, 54510)
    assert result["settlement_evidence"] == "receipt.png"
    game.tap.assert_awaited_once()


def test_exit_preview_fits_capture_tile_at_recorded_position():
    preview = vision.templates()["heist_exit_panel"]
    frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    # Left edge and top of the preview in the confirmed browser extraction frame.
    frame[254:254 + preview.shape[0], 385:385 + preview.shape[1]] = preview
    assert vision.on_screen(frame, "heist_exit_panel")


async def test_office_hud_visible_with_dim_health_text():
    frame = reference_frame(cv2.imread(str(FIXTURES / "heist_lg1" / "corridor1_short_after_run.jpg")))
    regions = {**TILES, **vision.REGIONS}

    def crop(name):
        x, y, w, h = regions[name][:4]
        return frame[y:y + h, x:x + w]

    assert not vision.match(crop("team"), "health_bar_slash", .72)
    route = fake_route()
    route.tiles = AsyncMock(return_value=SimpleNamespace(tile=crop))
    assert await route.team_visible()
    route.tiles.assert_awaited_once()


async def test_exit_preview_waits_for_panel_after_hud_has_closed():
    route = fake_route()
    route.sleep = AsyncMock()
    route.wait_until = AsyncMock(side_effect=["prompt", "preview", True])
    route.send_key = AsyncMock()
    assert await route.try_open_exit()
    route.send_key.assert_awaited_once_with("f", down_time=.06)
    restored = route.wait_until.await_args_list[-1].args[0]
    route.extract_panel = AsyncMock(side_effect=[True, True, False, False])
    route.team_visible = AsyncMock(side_effect=[False, True])
    assert [await restored() for _ in range(4)] == [False, False, False, True]
    assert route.send_key.await_args_list == [call("f", down_time=.06),
                                              call("esc", down_time=.08, interval=1.5),
                                              call("esc", down_time=.08, interval=1.5)]


async def test_second_gate_reapproaches_when_displaced_from_prompt(monkeypatch):
    route = fake_route()
    route.roles["sakiri_slot"] = 4
    route.fighter_on_field = "4"
    route.game.frame = AsyncMock(return_value=SimpleNamespace(pixels=None))
    route.send_key = AsyncMock()
    route.send_key_down = AsyncMock()
    route.send_key_up = AsyncMock()
    route.sleep = AsyncMock()
    route.align_security_gate = AsyncMock(return_value=True)
    route.force_open_prompt = AsyncMock(side_effect=[False, True, False])
    route.is_lock_pick_active = AsyncMock(return_value=False)
    route.wait_until = AsyncMock(side_effect=[False, True, True, True])
    assert await route.unlock_security_gate()
    route.align_security_gate.assert_awaited_once()
    route.send_key_down.assert_awaited_once_with("w")
    route.send_key_up.assert_awaited_once_with("w", after_sleep=.10)
    assert [op.args[0] for op in route.send_key.await_args_list] == ["e", "f"]
