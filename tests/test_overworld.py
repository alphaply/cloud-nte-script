import asyncio
import math
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import cv2
import numpy as np
import pytest
from pydantic import ValidationError

from cloud_nte.core.db import make_database
from cloud_nte.core.models import Account
from cloud_nte.game.common.visual import TextHit, VisualGame, load_template
from cloud_nte.game.modules.overworld import overworld, overworld_navigation, overworld_patrol
from cloud_nte.game.modules.overworld.overworld_combat import (
    FieldObserver,
    FieldRotation,
    enemies,
    loot_heading,
    pickup_text,
)
from cloud_nte.game.modules.overworld.overworld_field import CameraSweep, climbing, field_hud
from cloud_nte.game.modules.overworld.overworld_landmarks import CENTRAL_SOUTH, GATE, STOPS, atlas
from cloud_nte.game.modules.overworld.overworld_navigation import (
    north_booth,
    phone_state,
    road_arrival,
    tracked_quest_row,
)
from cloud_nte.game.modules.overworld.overworld_patrol import (
    arrow,
    camp_position,
    on_south_approach,
    road_route,
)
from cloud_nte.game.modules.overworld.overworld_progress import (
    LootFeed,
    PatrolJournal,
    encounter_rates,
    loot_rows,
    periods,
    read_periods,
    save_period,
    target_met,
    total_drops,
)
from cloud_nte.planning.routine import OverworldConfig, RoutineConfig
from cloud_nte.runtime.browser import TaskError

FRAMES = Path(__file__).parent / "fixtures" / "overworld"


def frame(name):
    image = load_template(FRAMES / name)
    assert image is not None
    return image


def test_dismounted_field_hud_with_two_similarly_highlighted_portraits():
    from cloud_nte.game.combat.combat_hud import portrait_state

    pixels = frame("dismounted_party_hud.webp")
    assert portrait_state(pixels)[0] is None
    assert field_hud(pixels)
    pixels[1003:1030, 805:1120] = 0
    assert not field_hud(pixels)


def test_map_replay():
    north = cv2.resize(frame("north.png"), (1920, 1080))
    field = cv2.resize(frame("patrol.png"), (1920, 1080))
    assert north_booth(north) == pytest.approx((534, 482), abs=2)
    assert camp_position(north) is None
    assert north_booth(field) is None
    assert camp_position(field) == pytest.approx((.526, .885), abs=.004)


@pytest.mark.asyncio
async def test_parking_map_opens_even_when_the_footer_text_is_unreadable():
    parking = SimpleNamespace(pixels=frame("road_arrived.png"))
    opened = SimpleNamespace(pixels=frame("north.png"))
    assert not overworld_navigation.map_zoom_controls(overworld_navigation.reference(parking))
    game = SimpleNamespace(ensure_map=AsyncMock(), press=AsyncMock(),
                           frame=AsyncMock(return_value=opened), find=AsyncMock())
    await overworld_navigation.open_map(game)
    game.press.assert_awaited_once_with("m", settle=.65)
    game.find.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("pulse", [False, True])
async def test_untrack_waits_for_visible_camp_panel_before_changing_zoom(monkeypatch, pulse):
    marker = frame("untrack_camp_marker.png")
    view = np.zeros((540, 960, 3), dtype=np.uint8)
    view[160:228, 434:527] = marker
    game = SimpleNamespace(
        ctx=SimpleNamespace(ocr_profile="balanced"),
        frame=AsyncMock(return_value=SimpleNamespace(pixels=view)),
        tap=AsyncMock(), ensure_map=AsyncMock(),
    )
    panel_reads = 0
    if pulse:
        game.frame.side_effect = [SimpleNamespace(pixels=np.zeros_like(view)),
                                  SimpleNamespace(pixels=view), SimpleNamespace(pixels=view)]
        monkeypatch.setattr(overworld_navigation, "map_zoom_controls", lambda _: True)

    async def find(labels, region, *, fresh=False, contains=False):
        nonlocal panel_reads
        if labels == "废弃演训场" and region == overworld_navigation.PANEL and game.tap.await_count:
            assert fresh and contains
            panel_reads += 1
            if panel_reads >= 2:
                return TextHit(labels, .99, .846, .094, .08, .025)
        if region == overworld_navigation.BUTTON:
            assert fresh and not contains
            if labels == ["取消追踪", "追踪"]:
                return TextHit("取消追踪", .99, .86, .891, .1, .03)
            if labels == "追踪" and game.tap.await_count == 2:
                return TextHit("追踪", .99, .86, .891, .06, .03)
        return None

    game.find = AsyncMock(side_effect=find)
    game.wait_text = VisualGame.wait_text.__get__(game)
    monkeypatch.setattr(overworld_navigation, "open_map", AsyncMock())
    monkeypatch.setattr(overworld_navigation.asyncio, "sleep", AsyncMock())
    zoom_and_search = AsyncMock(side_effect=AssertionError("不应重新拖动地图"))
    monkeypatch.setattr(overworld_navigation, "find_north", zoom_and_search)

    await overworld_navigation.untrack_ground(game)

    assert [call.args for call in game.tap.await_args_list] == [(958 / 1920, 387 / 1080), (.86, .891)]
    assert panel_reads == 2
    assert game.frame.await_count == (3 if pulse else 2)
    zoom_and_search.assert_not_awaited()
    game.ensure_map.assert_awaited_once()


@pytest.mark.asyncio
async def test_untrack_reuses_an_already_open_camp_panel(monkeypatch):
    title = TextHit("废弃演训场", .99, .846, .094, .08, .025)
    button = TextHit("取消追踪", .99, .86, .891, .1, .03)
    clear = TextHit("追踪", .99, .86, .891, .06, .03)
    game = SimpleNamespace(
        frame=AsyncMock(), tap=AsyncMock(), ensure_map=AsyncMock(),
        find=AsyncMock(return_value=title), wait_text=AsyncMock(side_effect=[button, clear]),
    )
    monkeypatch.setattr(overworld_navigation, "open_map", AsyncMock())

    await overworld_navigation.untrack_ground(game)

    game.frame.assert_not_awaited()
    game.tap.assert_awaited_once_with(.86, .891, settle=.65)
    assert game.wait_text.await_args.args == ("追踪", overworld_navigation.BUTTON)
    game.ensure_map.assert_awaited_once()


async def test_untrack_waits_for_delayed_confirmation_without_pressing_again(monkeypatch):
    title = TextHit("废弃演训场", .99, .846, .094, .08, .025)
    button = TextHit("取消追踪", .99, .86, .891, .1, .03)
    clear = TextHit("追踪", .99, .86, .891, .06, .03)
    game = SimpleNamespace(
        tap=AsyncMock(), ensure_map=AsyncMock(), capture_evidence=AsyncMock(),
        find=AsyncMock(return_value=title),
        wait_text=AsyncMock(side_effect=[button, TaskError("game_page_not_recognized", "过渡中"), clear]),
    )
    monkeypatch.setattr(overworld_navigation, "open_map", AsyncMock())

    await overworld_navigation.untrack_ground(game)

    game.tap.assert_awaited_once_with(.86, .891, settle=.65)
    game.wait_text.assert_awaited_with("追踪", overworld_navigation.BUTTON)
    game.capture_evidence.assert_not_awaited()
    game.ensure_map.assert_awaited_once()


@pytest.mark.parametrize("code", ["account_in_use", "no_video", "game_page_not_recognized"])
async def test_untrack_never_repeats_the_toggle_on_interruption_or_timeout(monkeypatch, code):
    title = TextHit("废弃演训场", .99, .846, .094, .08, .025)
    button = TextHit("取消追踪", .99, .86, .891, .1, .03)
    error = TaskError(code, "未能确认追踪状态")
    game = SimpleNamespace(
        tap=AsyncMock(), ensure_map=AsyncMock(), capture_evidence=AsyncMock(return_value="failed.png"),
        find=AsyncMock(return_value=title), wait_text=AsyncMock(side_effect=[button, error, error]),
    )
    monkeypatch.setattr(overworld_navigation, "open_map", AsyncMock())

    with pytest.raises(TaskError) as failed:
        await overworld_navigation.untrack_ground(game)

    assert failed.value is error
    game.tap.assert_awaited_once_with(.86, .891, settle=.65)
    game.ensure_map.assert_not_awaited()
    if code == "game_page_not_recognized":
        assert game.wait_text.await_count == 3
        assert error.details["untrack_evidence"] == "failed.png"
    else:
        assert game.wait_text.await_count == 2
        game.find.assert_awaited_once()
        game.capture_evidence.assert_not_awaited()


@pytest.mark.asyncio
async def test_untrack_resolves_named_camp_in_stacked_map_selection(monkeypatch):
    title = TextHit("废弃演训场", .99, .846, .094, .08, .025)
    choice = TextHit("废弃演训场", .99, .53, .37, .08, .025)
    clear = TextHit("追踪", .99, .86, .891, .06, .03)
    game = SimpleNamespace(
        frame=AsyncMock(return_value=SimpleNamespace(pixels=frame("north.png"))),
        tap=AsyncMock(), ensure_map=AsyncMock(), find=AsyncMock(side_effect=[None, choice]),
        wait_text=AsyncMock(side_effect=[TaskError("game_page_not_recognized", "等待地点面板"), title, clear]),
    )
    monkeypatch.setattr(overworld_navigation, "open_map", AsyncMock())
    monkeypatch.setattr(overworld_navigation, "locate", lambda *_, **__: (958, 387))
    monkeypatch.setattr(overworld_navigation, "landmark_icon", lambda *_: (958, 387))
    pick = AsyncMock(return_value=True)
    monkeypatch.setattr(overworld_navigation, "tap_landmark", pick)
    monkeypatch.setattr(overworld_navigation, "cancel_pin_editor", AsyncMock(return_value=False))

    await overworld_navigation.untrack_ground(game)

    pick.assert_awaited_once_with(game, (958, 387), "camp")
    game.tap.assert_awaited_once_with(choice.x, choice.y, settle=.65)
    game.ensure_map.assert_awaited_once()


@pytest.mark.asyncio
async def test_farm_does_not_select_an_empty_or_obscured_booth():
    north = cv2.resize(frame("north.png"), (1920, 1080))
    pixels = SimpleNamespace(pixels=north.copy())
    game = SimpleNamespace(tap=AsyncMock(), drag=AsyncMock(), frame=AsyncMock(return_value=pixels))
    assert await overworld_navigation.find_north(game, booth=True) == pytest.approx((534,482), abs=2)
    pins = cv2.resize(frame("patrol.png"), (1920, 1080))
    for cover in (np.zeros((42,42,3),np.uint8), pins[150:192,1228:1270]):
        pixels.pixels[461:503,513:555] = cover
        game.tap.reset_mock()
        with pytest.raises(TaskError, match="未在北部路网"):
            await overworld_navigation.find_north(game, booth=True)
        # Only the zoom slider received a click, even with an exact road fix.
        game.tap.assert_awaited_once_with(.05, .670)


def test_adding_moving_and_removing_player_pins_preserves_the_map_fix():
    field = cv2.resize(frame("patrol.png"), (1920, 1080))
    before = camp_position(field)
    mask = np.zeros(field.shape[:2], np.uint8)
    for center in [(1037, 259), (1249, 171)]:
        cv2.circle(mask, center, 24, 255, -1)
    cleaned = cv2.inpaint(field, mask, 5, cv2.INPAINT_TELEA)
    assert camp_position(cleaned) == pytest.approx(before, abs=.003)
    pin = field[150:192, 1228:1270]
    # Cover both visible map anchors, including the bridge, with real pin art.
    for x, y in [(626, 390), (1192, 415)]:
        cleaned[y-21:y+21, x-21:x+21] = pin
    assert camp_position(cleaned) == pytest.approx(before, abs=.003)


def test_offscreen_arrow_and_night_approach():
    assert camp_position(cv2.resize(frame("offscreen.png"), (1920, 1080))) is None
    outside = camp_position(cv2.resize(frame("south_approach.png"), (1920, 1080)))
    assert outside == pytest.approx((.524, 1.172), abs=.004)
    assert on_south_approach(outside)
    assert arrow(frame("night_pointer.png"), (30,30)) == pytest.approx(0, abs=.06)


@pytest.mark.parametrize(("words", "enabled", "expected"), [
    (["电话亭"], True, "active"), (["电话亭未激活"], False, "locked"),
    (["尚未解锁"], True, "locked"), (["电话亭"], False, "unknown"),
])
def test_phone_states(words, enabled, expected):
    assert phone_state(words, enabled) == expected


@pytest.mark.parametrize(("screens", "clicks"), [
    (["loading"], 1),
    (["dimmed"], 1),
    (["other_panel"], 1),
    (["phone", "loading"], 2),
    (["phone", "phone", "loading"], 3),
    (["phone", "phone", "phone"], 3),
])
async def test_phone_gate_retries_only_a_confirmed_enabled_phone_panel(monkeypatch, screens, clicks):
    navigation = overworld_navigation
    monkeypatch.setattr(navigation, "open_map", AsyncMock())
    monkeypatch.setattr(navigation, "find_north", AsyncMock(return_value=(600, 400)))
    monkeypatch.setattr(navigation, "select_map_point", AsyncMock())
    monkeypatch.setattr(navigation.asyncio, "sleep", AsyncMock())
    states = iter(["phone", *screens])
    state = None

    async def capture(*, fresh):
        nonlocal state
        assert fresh
        state = next(states)
        fill = 90 if state == "dimmed" else 200
        return SimpleNamespace(width=800, height=450, pixels=np.full((450, 800, 3), fill, np.uint8))

    async def find(label, region, **options):
        if label == "电话亭":
            assert region == navigation.PANEL and options["contains"]
            return state == "phone"
        assert label == "传送" and region == navigation.BUTTON and options["score"] == .85
        if state != "loading":
            return SimpleNamespace(x=.85 + game.tap.await_count * .001, y=.89)

    game = SimpleNamespace(ctx=SimpleNamespace(log=lambda _: None), frame=capture, find=find,
                           texts=AsyncMock(return_value=[]), tap=AsyncMock(), wait_map=AsyncMock(),
                           capture_evidence=AsyncMock())
    confirm = AsyncMock()
    if screens[-1] == "phone":
        with pytest.raises(TaskError, match="三次点击"):
            await navigation.phone_gate(game, after_teleport=confirm)
        game.capture_evidence.assert_awaited_once()
        confirm.assert_not_awaited()
        game.wait_map.assert_not_awaited()
        assert not game.overworld_phone_spawn
    else:
        assert await navigation.phone_gate(game, after_teleport=confirm) == "active"
        confirm.assert_awaited_once()
        game.wait_map.assert_awaited_once()
        assert game.overworld_phone_spawn
    assert [call.args for call in game.tap.await_args_list] == [(.85 + i * .001, .89) for i in range(clicks)]


@pytest.mark.asyncio
async def test_locked_booth_skips_before_team_or_vehicle(monkeypatch):
    config = RoutineConfig()
    ctx = SimpleNamespace(expected_uid="account", account_state={}, log=lambda message: None)
    game = SimpleNamespace(ctx=ctx)
    monkeypatch.setattr(overworld, "phone_gate", AsyncMock(return_value="locked"))
    actual = await overworld.run_route(game, config, PatrolJournal(game, config))
    assert actual.status == "skipped" and actual.message == "请先激活废弃演训场南侧的电话亭"


@pytest.mark.asyncio
@pytest.mark.parametrize("code", ["overworld_route_blocked", "combat_surface_changed", "combat_surface_unavailable"])
async def test_recoverable_stop_keeps_a_confirmed_quiet_field(monkeypatch, code):
    config = RoutineConfig()
    control = SimpleNamespace(release=AsyncMock())
    game = SimpleNamespace(ctx=SimpleNamespace(account_state={}), browser=SimpleNamespace(input=control))
    async def blocked(game, *_):
        game.overworld_in_field = True
        raise TaskError(code, "现场未确认")
    monkeypatch.setattr(overworld, "run_route", blocked)
    monkeypatch.setattr(overworld, "calm_field", AsyncMock(return_value=True))
    teleport = AsyncMock()
    monkeypatch.setattr(overworld, "phone_gate", teleport)
    with pytest.raises(TaskError, match="现场未确认"):
        await overworld.overworld(game, config)
    control.release.assert_awaited_once()
    teleport.assert_not_awaited()


@pytest.mark.asyncio
async def test_resume_walks_only_remaining_stops(monkeypatch):
    config = RoutineConfig()
    ctx = SimpleNamespace(account_state={}, log=lambda message: None, persist_state=AsyncMock())
    game = SimpleNamespace(ctx=ctx)
    journal = PatrolJournal(game, config)
    current = journal.current_round(1)
    current["visited"] = [s.name for s in STOPS[:2]]
    choices = []
    async def walk(game, stop, start, watch, fight, checkpoint):
        choices.append(stop.name)
        await checkpoint(stop.point)
        return stop.point
    monkeypatch.setattr(overworld, "walk_to_stop", walk)
    await overworld.patrol(game, config, journal, current, GATE)
    assert len(choices) == len(set(choices)) == len(STOPS) - 2
    assert set(choices) == {s.name for s in STOPS[2:]}
    assert "返回南门" not in choices
    assert current["finished"] == "route"


@pytest.mark.asyncio
@pytest.mark.parametrize(("from_booth", "recovery", "expected"), [
    (True, True, 1.30), (False, True, .9), (True, False, .9),
])
async def test_bike_summon_steps_into_traffic_lane_only_at_the_south_booth(from_booth, recovery, expected):
    hold = AsyncMock()
    game = SimpleNamespace(browser=SimpleNamespace(input=SimpleNamespace(hold=hold)),
                           tap=AsyncMock(), press=AsyncMock(), wait_text=AsyncMock(),
                           overworld_phone_spawn=from_booth)
    await overworld_navigation.mount(game, recover_spawn=recovery)
    assert [entry.args for entry in hold.await_args_list] == [("a", expected), ("w", .85)]


@pytest.mark.asyncio
async def test_smart_drive_correction_requires_confirmed_off_state(monkeypatch):
    async def wait(label, *_args, **_kwargs):
        if label == "退出智能驾驶":
            raise TaskError("game_page_not_recognized", "未启动")
    game = SimpleNamespace(wait_text=wait, press=AsyncMock(), find=AsyncMock(return_value=True),
                           capture_evidence=AsyncMock())
    retry = AsyncMock()
    monkeypatch.setattr(overworld_navigation, "restart_ride", retry)
    await overworld_navigation.autodrive(game)
    retry.assert_awaited_once_with(game, None)
    with pytest.raises(TaskError, match="智能驾驶仍未开启"):
        await overworld_navigation.autodrive(game, retry=False)
    assert retry.await_count == 1
    game.capture_evidence.assert_awaited_once_with("overworld_bike_smart_drive_off", required=True)


@pytest.mark.asyncio
async def test_restarting_a_parked_bike_reuses_the_existing_verified_camp_route(monkeypatch):
    game = SimpleNamespace(find=AsyncMock(return_value=True), press=AsyncMock(), wait_map=AsyncMock(),
                           ctx=SimpleNamespace(log=lambda _: None))
    phone = AsyncMock(return_value="active")
    track, mount, drive = AsyncMock(), AsyncMock(), AsyncMock()
    for name, fn in (("phone_gate", phone), ("track_ground", track), ("mount", mount), ("autodrive", drive)):
        monkeypatch.setattr(overworld_navigation, name, fn)
    await overworld_navigation.restart_ride(game)
    phone.assert_awaited_once_with(game)
    track.assert_awaited_once_with(game, reuse_guidance=True)
    mount.assert_awaited_once_with(game, recover_spawn=True, booth_strafe_seconds=1.55)
    drive.assert_awaited_once_with(game, retry=False, on_arrival=None)


def test_driving_arrival_and_encounter_replays():
    assert not road_arrival(frame("road_moving.png"))
    assert road_arrival(frame("road_arrived.png"))
    assert not overworld_navigation.stopped_meter(frame("braking.png"))
    assert overworld_navigation.stopped_meter(frame("stopped.png"))
    assert not enemies(frame("field_road.jpg"))
    assert enemies(frame("field_enemy.jpg"))
    assert enemies(frame("depleted.jpg"))
    assert enemies(frame("after_skill.jpg"))
    assert not enemies(frame("hostile.jpg"))  # Full-screen skill animation hides the nameplates.
    assert enemies(frame("sunlit_low_health.jpg"))


def test_real_climbing_buttons_and_real_clockwise_minimap_sweep():
    assert climbing(frame("climb_controls.png"))
    assert not climbing(frame("ground_controls.png"))
    strip = frame("camera_cone_sweep.png")
    samples = np.vsplit(strip, strip.shape[0]//76)
    scan = CameraSweep(samples[0], 1)
    for mini in samples[1:]:
        scan.observe(mini)
    assert scan.complete and 356 <= scan.degrees <= 430
    scan = CameraSweep(samples[0], 1)
    for mini in [samples[2],samples[0]] * 8:
        scan.observe(mini)
    assert not scan.complete
    pinned = frame("camera_pins_after_skill.png")
    samples = np.vsplit(pinned, pinned.shape[0]//76)
    scan = CameraSweep(samples[0], -1)
    for index, mini in enumerate(samples[1:], 1):
        scan.observe(mini)
        if scan.complete:
            break
    assert scan.complete and index <= 13


def test_rejoin_south_street_from_live_crate_position_without_cutting_the_building():
    start = (.490, .617)
    path = overworld_patrol.road_route(start, CENTRAL_SOUTH)
    assert overworld_patrol.map_pixel(path[0]) == (344,432)
    assert all(overworld_patrol.clear_of_buildings(a,b) for a,b in zip(path, path[1:]))


def test_verified_scrolling_rewards_include_short_lived_rows_and_missing_middle_row():
    data = {"materials":{}, "unread":[]}
    feed = LootFeed(data)
    a,b,c = ("甲硬币",48), ("失焦掠影",2), ("悬想幻妄",1)
    for panel in [[a,b,a,c], [a,a,c], [a,b,a,c], [a,c]]:
        feed.observe(panel, verified=True)
    assert data["materials"] == {"甲硬币":96, "失焦掠影":2, "悬想幻妄":1}


def test_west_bank_follows_fence_bends_and_both_banks_connect_over_the_low_bridge():
    ne = overworld_patrol.NE_BRIDGE
    street = overworld_patrol.CENTRAL_EAST
    west = overworld_patrol.WEST_BANK
    route = road_route(west, street)
    assert route.index(west) < route.index(atlas(469,322)) < route.index(atlas(439,315))
    assert set(overworld_patrol.next_leg(west, street)) <= set(route)
    assert overworld_patrol.next_leg(west, street)[-1] == atlas(469,322)
    assert west not in road_route(street, ne)
    route = road_route(ne, street)
    assert route.index(atlas(548, 479)) < route.index(atlas(470, 479))
    assert route[-1] == street
    displaced = (.513, .734)
    route = road_route(displaced, atlas(548,479))
    assert math.dist(route[0], displaced) < .08
    assert route.index(atlas(470, 479)) < route.index(atlas(548, 479))


def test_default_open_route_visits_the_northwest_edge_without_retracing_a_road():
    at = GATE
    visited, roads = [], set()
    while stop := overworld_patrol.next_stop(at, set(visited), {}):
        path = [at, *road_route(at, stop.point)]
        for a, b in zip(path, path[1:]):
            if a == b:
                continue
            edge = frozenset((a, b))
            assert edge not in roads
            roads.add(edge)
        visited.append(stop.name)
        at = stop.point
    assert visited.index("西侧营道") < visited.index("西北林道") < visited.index("北侧环路")
    assert len(visited) == len(STOPS) == 15
    assert visited[-1] == "东北桥"
    assert overworld_patrol.NE_BRIDGE == atlas(533, 147)
    assert atlas(565, 225) in road_route(atlas(548, 479), overworld_patrol.NE_BRIDGE)
    assert overworld_patrol.prefer_west_first(GATE, set(), {})
    assert frozenset((overworld_patrol.NE_BRIDGE,overworld_patrol.WEST_BANK)) not in roads


def test_resume_prefers_more_encounters_only_for_similarly_short_routes():
    east, yard = "中央东街北口", "中央院区"
    visited = {stop.name for stop in STOPS if stop.name not in {east, yard}}
    choose = overworld_patrol.next_stop
    assert choose((.52, .56), visited, {}).name == east
    assert choose((.52, .56), visited, {yard: 1}).name == yard
    assert choose((.54, .56), visited, {yard: 1}).name == east


def test_speed_calibrates_straight_legs_only():
    speed = overworld_patrol.FIELD_SPEED
    adjust = overworld_patrol.measured_walk_speed
    assert speed < adjust(speed, (0,0), [(0,.1)], (0,.12)) < speed*1.1
    assert adjust(speed, (0,0), [(0,.1)], (.12,0)) == speed
    assert adjust(speed, (0,0), [(.1,0),(.1,.1)], (.13,.13)) == speed


def test_completed_legacy_round_keeps_its_original_point_count():
    config = RoutineConfig()
    jour = PatrolJournal(SimpleNamespace(ctx=SimpleNamespace(account_state={})), config)
    current = jour.current_round(1)
    current.update(visited=["南门岗哨","中央院区","东侧桥头","东北桥","北侧环路","西侧营道","返回南门"],
                   finished="route")
    saved = overworld.report(jour, config.overworld, "already_done")
    assert saved["rounds"][0]["total_points"] == saved["total_points"] == 7


@pytest.mark.asyncio
async def test_walk_replans_from_measured_position_after_encounter(monkeypatch):
    actual = GATE
    displaced = (.513, .734)
    positions = []
    async def walk(game, start, end, bearing):
        nonlocal actual
        actual = end
    async def watch(game, movement):
        if not positions:
            return True
        await movement
        return False
    async def fight():
        nonlocal actual
        actual = displaced
        return True
    async def position(game):
        return actual
    async def heading(game):
        return 0
    async def checkpoint(point):
        positions.append(point)
    monkeypatch.setattr(overworld_patrol, "walk_vector", walk)
    monkeypatch.setattr(overworld_patrol, "heading", heading)
    monkeypatch.setattr(overworld_patrol, "position", position)
    monkeypatch.setattr(overworld_patrol, "walk_fix", lambda game, *_args, **kwargs: position(game))
    game = SimpleNamespace(ctx=SimpleNamespace(log=lambda message: None))
    east = next(s for s in STOPS if s.name == "东侧桥头")
    reached = await asyncio.wait_for(overworld_patrol.walk_to_stop(
        game, east, GATE, watch, fight, checkpoint), 2)
    assert positions[0] == displaced and GATE not in positions
    assert reached == east.point


def test_minimap_positions_against_independent_world_map_fixes():
    from cloud_nte.game.modules.overworld.overworld_minimap import minimap_position

    with np.load(FRAMES / "minimap_survey.npz") as samples:
        accepted = []
        for mini, known, group in zip(samples["mini"], samples["xy"], samples["group"]):
            point = minimap_position(mini)
            if point is not None:
                assert math.dist(point, known) < .020
                accepted.append(group)
        assert len(accepted) >= 53 and set(accepted) == {0,1}
    assert minimap_position(np.zeros((76,76,3), np.uint8)) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(("observations", "source"), [
    ([(.495, .495), (.498, .5)], "minimap"),
    ([(.495, .495), None, (.498, .5)], "map"),
    ([(.470, .480), (.530, .510), (.474, .480)], "map"),
    ([(.91, .87)] * 3, "map"),
])
async def test_walk_fix_requires_two_consistent_local_readings_before_skipping_map(monkeypatch, observations, source):
    game = SimpleNamespace(frame=AsyncMock(side_effect=observations))
    for name in ("reference", "minimap", "minimap_position"):
        monkeypatch.setattr(overworld_patrol, name, lambda value: value)
    monkeypatch.setattr(overworld_patrol, "field_hud", lambda _: True)
    map_fix = AsyncMock(return_value=(.507, .5))
    monkeypatch.setattr(overworld_patrol, "position", map_fix)

    result = await overworld_patrol.walk_fix(game, (.48, .47), (.50, .50), use_mini=True)

    assert game.overworld_fix_source == source
    assert all(call.kwargs == {"fresh": True} for call in game.frame.await_args_list)
    if source == "minimap":
        map_fix.assert_not_awaited()
        assert result == observations[-1]
    else:
        map_fix.assert_awaited_once_with(game)
        assert result == map_fix.return_value


def test_field_search_is_bounded_by_time_or_a_quarter_turn():
    observer = FieldObserver.__new__(FieldObserver)
    observer.scan_started = 10
    observer.sweep = CameraSweep(np.zeros((76,76,3), np.uint8), 1)
    observer.sweep.degrees = 28
    assert not observer.scan_done(12.9)
    assert observer.scan_done(13)
    observer.sweep.degrees = 94
    assert observer.scan_done(10.7)
    observer.sweep = None
    assert not observer.scan_done(15)


def test_quest_tracking_pin_is_independent_of_map_guidance():
    assert tracked_quest_row(frame("quest_idle.png")) is None
    assert tracked_quest_row(frame("quest_tracked.png")) == pytest.approx((50, 194), abs=2)


def test_overworld_configuration():
    default = OverworldConfig()
    assert "weekly_safes" not in default.model_dump()
    assert (default.max_rounds, default.max_minutes) == (1, 60)
    assert not target_met({"物品": 2}, {})
    assert target_met({"物品": 2}, {"物品": 2})
    assert not target_met({"物品": 2}, {"物品": 2, "另一物品": 1})
    for targets in ({"": 2}, {"　": 1}, {"物品": True}, {"物品": 0}, {"物品": -3}):
        with pytest.raises(ValidationError):
            OverworldConfig(material_targets=targets)


def test_loot_feed_persists_overlap_and_counts_second_identical_pickup():
    run = {"materials": {}, "unread": []}
    a, b = ("高级材料", 3), ("材料碎片", 2)
    feed = LootFeed(run)
    for rows in ([a], [a], [a], [a, b], [a, b]):
        feed.observe(rows)
    feed = LootFeed(run)  # Worker restarted while the two old rows remained onscreen.
    for rows in ([a, b], [a, b], [b], [b], [b, b], [b, b], [], [], [a], [a]):
        feed.observe(rows)
    assert run["materials"] == {a[0]: 6, b[0]: 4}
    assert total_drops({"rounds": [run, {"materials": {b[0]: 1}}]}) == {a[0]: 6, b[0]: 5}


def test_ocr_separate_quantity_and_unread():
    def hit(text, x, y):
        return TextHit(text, .97, x, y, .06, .02)
    assert loot_rows([hit("×3", .13, .6), hit("混沌材料", .06, .6), hit("待核对材料", .07, .68)]) == [
        ("混沌材料", 3), ("待核对材料", None)]
    assert loot_rows([hit("U-00NE×1", .06, .60)]) == [("U-00NE", 1)]
    for reading in ("U-O0NE×1", "U-0ONE×1", "U-OONE×1"):
        assert loot_rows([hit(reading, .06, .60)]) == [("U-00NE", 1)]
    run = {"materials": {}, "unread": []}
    feed = LootFeed(run)
    for readings in (["甲硬币×48"], ["申硬币×48","甲硬市×48"],
                     ["甲硬币×48","甲硬币×48","渴念幻妄×2"], ["喝念幻妄×2"]):
        feed.observe(loot_rows([hit(word, .06, .55+i*.05) for i,word in enumerate(readings)]),
                     verified=True)
    assert run["materials"] == {"甲硬币": 96, "渴念幻妄": 2}


def test_growing_and_scrolling_feed_confirms_rows_without_an_identical_viewport():
    run = {"materials": {}, "unread": []}
    feed = LootFeed(run)
    a, b, c = ("甲硬币", 48), ("U-00NE", 1), ("褪色掠影", 2)
    for rows in ([a], [a, b], [a, b, a], [b, a, c], [a, c], [c]):
        feed.observe(rows)
    assert run["materials"] == {"甲硬币": 96, "U-00NE": 1, "褪色掠影": 2}


def test_unread_quantity_is_reconciled_once():
    run = {"materials": {}, "unread": []}
    feed = LootFeed(run)
    for amount in [None, None, 3, 3, None, None, 3, 3]:
        feed.observe([("拾取材料", amount)])
    assert run["materials"] == {"拾取材料": 3}
    assert run["unread"] == []


def test_a_coin_that_scrolled_off_cannot_match_a_later_stack():
    run = {"materials": {}, "unread": []}
    feed = LootFeed(run)
    coin, card, stone = ("甲硬币", 48), ("褪色掠影", 2), ("渴念幻妄", 1)
    for rows in ([coin, coin, card, stone, coin], [card, stone, coin], [stone, coin, coin], [coin] * 3):
        feed.observe(rows, verified=True)
    assert run["materials"] == {"甲硬币": 240, "褪色掠影": 2, "渴念幻妄": 1}


def test_pickups_require_a_loot_heading():
    original = frame("pickup_panel.png")
    ok, jpeg = cv2.imencode(".jpg", original, [cv2.IMWRITE_JPEG_QUALITY, 90])
    assert ok and loot_heading(cv2.imdecode(jpeg, cv2.IMREAD_COLOR))
    assert not loot_heading(frame("field_road.jpg"))
    boxes = [[[3,20],[75,20],[75,43],[3,43]], [[67,66],[180,66],[180,86],[67,86]]]
    rendered = {"texts":["获得道具","甲硬币×48"],"scores":[.97,.96],"boxes":boxes}
    assert pickup_text(rendered) == [("甲硬币", 48)]
    assert pickup_text({**rendered, "texts":["任务目标","甲硬币×48"]}) is None
    remaining = {k: v[1:] for k, v in rendered.items()}
    assert pickup_text(remaining, continuation=True) == [("甲硬币", 48)]
    assert pickup_text({**remaining, "texts":["返回伊波恩"]}, continuation=True) is None


@pytest.mark.parametrize("notice", [
    "通缉教学", "按下查看通教学", "查看通", "按下查看", "通缉状态", "部分行为被限制", "按下 查看通缉教学×2",
])
def test_pickups_ignore_wanted_banner_next_to_real_materials(notice):
    texts = ["获得道具", notice, "甲硬币×48", "待核对材料"]
    boxes = [[[x, y], [x+64, y], [x+64, y+20], [x, y+20]]
             for x, y in [(3, 10), (65, 65), (65, 100), (65, 140)]]
    assert pickup_text({"texts": texts, "scores": [.98]*4, "boxes": boxes}) == [
        ("甲硬币", 48), ("待核对材料", None),
    ]


def test_short_enemy_bar_occlusion_requires_a_new_quiet_interval():
    observer = FieldObserver.__new__(FieldObserver)
    observer.last_hp = {}
    observer.hud = SimpleNamespace(active_slot=2, health_ratio=.8)
    observer.saw_enemy, observer.quiet_since, observer.last_seen = False, None, 0
    def seen(at, visible):
        return observer.input_allowed(SimpleNamespace(captured_at=at), visible)
    assert seen(1, True)
    assert seen(2, False)
    assert not seen(2.5, False)
    assert not observer.ready_to_verify_exit(4.5)
    assert seen(4.8, True)
    assert seen(5, False)  # Continue a short basic input across a momentary occlusion.
    assert not observer.ready_to_verify_exit(7)
    assert observer.ready_to_verify_exit(8.6)


def test_field_party_rotation_chains_e_and_attacks_without_direction_keys():
    planner = FieldRotation(("黑羽", "明音凛", "伊洛伊", "安魂曲"), RoutineConfig().combat)
    hud = SimpleNamespace(active_slot=1, health_ratio=.98, skill=SimpleNamespace(ready=True),
                          ultimate=SimpleNamespace(ready=False), party_usable=(True,)*4,
                          switch_ready=(True,)*4)
    now = 50.
    for slot in range(1, 5):
        hud.active_slot = slot
        inputs = []
        for _ in range(5):
            decision = planner.decide(hud, now)
            inputs.append(decision)
            planner.sent(decision, now)
            if decision.kind == "skill":
                assert planner.decide(hud, now + .30).kind == "wait"
                now += max(.55, planner.slots[slot].profile.e_settle_seconds)
            now += .14
        assert [d.kind for d in inputs] == ["skill", "attack", "attack", "jump_attack", "switch"]
        assert inputs[-1].slot == slot % 4 + 1
        assert planner.decide(hud, now).kind == "attack"
    assert planner.rounds == 1


def test_periods_respect_local_reset():
    config = RoutineConfig()
    def keys(stamp):
        return periods(config, datetime.fromisoformat(stamp).timestamp())
    assert keys("2026-11-16T04:59:59+08:00") == ("day:2026-11-15", "week:2026-11-09")
    assert keys("2026-11-16T05:00:00+08:00") == ("day:2026-11-16", "week:2026-11-16")
    assert periods(config.model_copy(update={"refresh_hour": 7}),
                   datetime.fromisoformat("2026-11-16T06:30:00+08:00").timestamp())[0] == "day:2026-11-15"


@pytest.mark.asyncio
async def test_account_checkpoint_resume_and_isolation(tmp_path):
    database, sessions = make_database("sqlite:///" + (tmp_path / "game.db").as_posix())
    config = RoutineConfig()
    day, week = periods(config)
    try:
        with sessions.begin() as db:
            account, other = Account(name="one"), Account(name="two")
            db.add_all([account, other])
            db.flush()
            account_id, other_id = account.id, other.id
        async def persist(kind, key, value):
            assert kind == "overworld"
            with sessions.begin() as db:
                save_period(db, account_id, "game1", key, value)
        game = SimpleNamespace(ctx=SimpleNamespace(account_state={}, persist_state=persist))
        journal = PatrolJournal(game, config)
        run = journal.current_round(1)
        run["visited"] = ["南门岗哨"]
        run["materials"] = {"材料": 2}
        await journal.commit()
        with sessions() as db:
            state = read_periods(db, account_id, "game1", (day, week))
            assert not read_periods(db, other_id, "game1", (day, week))
            assert not read_periods(db, account_id, "game2", (day, week))
        with sessions.begin() as db:
            contact = {"last_fix": STOPS[0].point, "cleared_at": 10}
            past = {"rounds": [{"visited":[STOPS[0].name], "encounters":[contact, contact]}]}
            save_period(db, account_id, "game1", "day:2025-02-01", past)
            save_period(db, account_id, "game1", "day:2025-02-02", {"rounds":[{"visited":[STOPS[0].name], "encounters":[]}]})
            save_period(db, account_id, "game1", "day:2025-02-03", past)
        with sessions() as db:
            assert encounter_rates(db, account_id, "game1", "day:2025-02-03") == {STOPS[0].name: .5}
            assert not encounter_rates(db, account_id, "other", "day:2025-02-03")
            assert not encounter_rates(db, other_id, "game1", "day:2025-02-03")
        game.ctx.account_state = {"overworld": state}
        resumed = PatrolJournal(game, config)
        assert resumed.current_round(1)["visited"] == ["南门岗哨"]
        resumed.current_round(1)["finished"] = "route"
        assert resumed.current_round(1) is None
    finally:
        database.dispose()



def test_overworld_config_defaults_to_preserving_user_team_slot():
    from cloud_nte.planning.routine import OverworldConfig

    assert OverworldConfig().team_slot is None


@pytest.mark.asyncio
async def test_overworld_enter_and_scout_never_select_first_or_press_slot_one(monkeypatch):
    from cloud_nte.game.modules.overworld import overworld as ow_mod
    from cloud_nte.game.modules.overworld import overworld_navigation as ow_nav

    forbid = AsyncMock(side_effect=AssertionError("select_first should not be called"))
    monkeypatch.setattr(ow_nav, "select_first", forbid, raising=False)
    monkeypatch.setattr(ow_mod, "clear_quest", AsyncMock())
    monkeypatch.setattr(ow_mod, "track_ground", AsyncMock())
    monkeypatch.setattr(ow_mod, "mount", AsyncMock())
    monkeypatch.setattr(ow_mod, "autodrive", AsyncMock())
    monkeypatch.setattr(ow_mod, "finish_approach", AsyncMock(return_value=(0.5, 0.5)))

    game = SimpleNamespace(
        ctx=SimpleNamespace(log=lambda *_args, **_kw: None),
        press=AsyncMock(),
    )
    at = await ow_mod.enter(game, None)
    assert at == (0.5, 0.5)
    forbid.assert_not_awaited()
    assert not any(call.args and call.args[0] == "1" for call in game.press.await_args_list)


@pytest.mark.asyncio
async def test_overworld_mount_failure_captures_required_evidence_and_trigger_state(monkeypatch):
    from cloud_nte.game.modules.overworld import overworld_navigation as ow_nav
    from cloud_nte.runtime.browser import TaskError

    monkeypatch.setattr(ow_nav, "select_first", AsyncMock(side_effect=AssertionError("forbidden")), raising=False)
    game = SimpleNamespace(
        tap=AsyncMock(),
        press=AsyncMock(),
        browser=SimpleNamespace(input=SimpleNamespace(hold=AsyncMock())),
        wait_text=AsyncMock(side_effect=TaskError("game_page_not_recognized", "未看到驾驶")),
        capture_evidence=AsyncMock(),
        map_ready=AsyncMock(return_value=True),
        texts=AsyncMock(return_value=[SimpleNamespace(text="当前无提示")]),
    )
    with pytest.raises(TaskError) as exc_info:
        await ow_nav.mount(game)
    assert exc_info.value.code == "overworld_bike_missing"
    assert exc_info.value.details["trigger_state"]["map_ready"] is True
    game.capture_evidence.assert_awaited_once_with("overworld_mount_missing", required=True)


@pytest.mark.parametrize("zoom,presses", [([False], 1), ([True, False], 2), ([True, True], 3)])
async def test_close_guidance_retries_only_on_visible_map_controls(monkeypatch, zoom, presses):
    frames = iter(zoom)
    game = SimpleNamespace(frame=AsyncMock(), press=AsyncMock(), wait_map=AsyncMock())
    monkeypatch.setattr(overworld_navigation, "reference", lambda frame: frame)
    monkeypatch.setattr(overworld_navigation, "map_zoom_controls", lambda _: next(frames))
    await overworld_navigation.close_guidance_map(game)
    assert [c.args[0] for c in game.press.await_args_list] == ["Escape"] * presses
    game.wait_map.assert_awaited_once()


async def test_empty_quest_page_returns_to_map(monkeypatch):
    monkeypatch.setattr(overworld_navigation, "reference", lambda _: np.zeros((1080, 1920, 3), np.uint8))
    game = SimpleNamespace(ensure_map=AsyncMock(), press=AsyncMock(), frame=AsyncMock(),
                           find=AsyncMock(side_effect=[True, False]), wait_map=AsyncMock())
    await overworld_navigation.clear_quest(game)
    game.press.assert_awaited_with("Escape")
    game.wait_map.assert_awaited_once()


@pytest.mark.asyncio
async def test_clear_quest_reopens_a_loaded_menu_after_unconfirmed_cancel():
    title = TextHit("全部", .99, .08, .05, .06, .03)
    button = TextHit("取消追踪", .99, .85, .92, .08, .03)
    clear = TextHit("追踪", .99, .85, .92, .05, .03)
    timeout = TaskError("game_page_not_recognized", "取消追踪未确认")
    game = SimpleNamespace(
        ensure_map=AsyncMock(), press=AsyncMock(), frame=AsyncMock(), wait_map=AsyncMock(),
        find=AsyncMock(side_effect=[title, button, title, button]),
        click_text=AsyncMock(), wait_text=AsyncMock(side_effect=[timeout, title, clear]),
    )
    game.frame.return_value = SimpleNamespace(pixels=np.zeros((1080, 1920, 3), np.uint8))

    await overworld_navigation.clear_quest(game)

    assert [call.args[0] for call in game.press.await_args_list] == ["j", "Escape", "j", "Escape"]
    assert game.wait_map.await_count == 2
    assert game.click_text.await_count == 2
    game.click_text.assert_awaited_with("取消追踪", (.75, .86, .205, .12))


@pytest.mark.asyncio
async def test_clear_quest_does_not_escape_when_menu_is_not_confirmed():
    timeout = TaskError("game_page_not_recognized", "取消追踪未确认")
    game = SimpleNamespace(
        ensure_map=AsyncMock(), press=AsyncMock(), frame=AsyncMock(), wait_map=AsyncMock(),
        find=AsyncMock(side_effect=[TextHit("全部", .99, .08, .05, .06, .03),
                                    TextHit("取消追踪", .99, .85, .92, .08, .03),
                                    TextHit("全部", .99, .08, .05, .06, .03), None]),
        click_text=AsyncMock(), wait_text=AsyncMock(side_effect=[timeout]),
    )
    game.frame.return_value = SimpleNamespace(pixels=np.zeros((1080, 1920, 3), np.uint8))

    with pytest.raises(TaskError) as failed:
        await overworld_navigation.clear_quest(game)

    assert failed.value is timeout
    assert [call.args[0] for call in game.press.await_args_list] == ["j"]
    game.wait_map.assert_not_awaited()


async def test_tracking_button_is_sufficient_without_route_pixels(monkeypatch):
    for name in ("open_map", "select_map_point", "close_guidance_map"):
        monkeypatch.setattr(overworld_navigation, name, AsyncMock())
    monkeypatch.setattr(overworld_navigation, "find_north", AsyncMock(return_value=(900, 500)))
    game = SimpleNamespace(find=AsyncMock(return_value=False), click_text=AsyncMock(), wait_text=AsyncMock())
    await overworld_navigation.track_ground(game)
    game.click_text.assert_awaited_once_with("追踪", overworld_navigation.BUTTON)
    game.wait_text.assert_awaited_once_with("取消追踪", overworld_navigation.BUTTON)
    overworld_navigation.close_guidance_map.assert_awaited_once_with(game)


@pytest.mark.parametrize("stale, controls", [(False, True), (True, True), (False, False)])
async def test_untrack_closes_only_a_verified_map_panel_directly(monkeypatch, stale, controls):
    game = SimpleNamespace(
        current=SimpleNamespace(stale=stale, pixels=np.zeros((1080, 1920, 3), dtype=np.uint8)),
        find=AsyncMock(return_value=TextHit("废弃演训场", .99, .84, .09, .08, .025)),
        wait_text=AsyncMock(return_value=TextHit("追踪", .99, .86, .89, .06, .03)),
        ensure_map=AsyncMock(),
    )
    close = AsyncMock()
    monkeypatch.setattr(overworld_navigation, "open_map", AsyncMock())
    monkeypatch.setattr(overworld_navigation, "map_zoom_controls", lambda _: controls)
    monkeypatch.setattr(overworld_navigation, "close_guidance_map", close)

    await overworld_navigation.untrack_ground(game)
    if controls and not stale:
        close.assert_awaited_once_with(game)
        game.ensure_map.assert_not_awaited()
    else:
        close.assert_not_awaited()
        game.ensure_map.assert_awaited_once()
