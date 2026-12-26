"""Timed-route production policy and isolated diagnostic input boundaries."""

import time
from unittest.mock import AsyncMock

import pytest

from cloud_nte.game.inspection import actions
from cloud_nte.game.modules.trackless_realm import encounter, navigation, task, vision
from cloud_nte.game.modules.trackless_realm.config import TracklessRealmConfig
from cloud_nte.game.modules.trackless_realm.party import Strategy
from cloud_nte.game.modules.trackless_realm.receipts import journal_path, load_ledger
from cloud_nte.game.modules.trackless_realm.snapshot import LaneInfo
from cloud_nte.planning.plans import ModuleInstance, module_config
from cloud_nte.planning.routine import RoutineConfig
from cloud_nte.runtime.browser import TaskError
from tests.test_trackless_realm_game import FakeBrowserFlow, game_stub
from tests.test_trackless_realm_special import map_screen

START = {"mode": "station", "station": 7}
BASE = {"start": START, "stop_after": "route", "max_stations": 6}


@pytest.mark.parametrize("marks", [0, 1, 2])
async def test_normal_flow_does_not_protect_partial_stars(tmp_path, marks, monkeypatch):
    game = game_stub(tmp_path)
    cfg = TracklessRealmConfig()
    nav = navigation.RealmNavigator(game, cfg)
    scores = [3, 3, marks, 0]
    nav.observe = AsyncMock(side_effect=[map_screen(scores), map_screen(scores, 2)])
    nav.total = sum(scores), 36
    nav.route_name = "冬雪环线"
    monkeypatch.setattr(navigation.asyncio, "sleep", AsyncMock())
    ticket = await nav.select(2)
    assert (ticket.number, ticket.stars) == (3, marks)
    assert nav.protected == {2: 3} and not nav.retest_full_star
    game.tap.assert_awaited_once_with(ticket.x, ticket.y)


def test_switch_route_does_not_import_authorization():
    defaults = RoutineConfig(
        trackless_realm={"policy": {"exchange": True, "allow_replace": True, "feather_budget": 200}}
    )
    step = ModuleInstance(
        kind="trackless_realm", params={"trackless_realm": {"route": "permanent"}}
    )
    saved = module_config(defaults, step).trackless_realm
    assert saved.max_stations == 10 and not any(saved.policy.model_dump().values())


@pytest.mark.parametrize("flag", [False, None, "true", 1])
async def test_debug_action_requires_literal_true(tmp_path, flag):
    game = game_stub(tmp_path)
    game.ctx.run_id = "inspection"
    with pytest.raises(TaskError, match="诊断台"):
        await actions.trackless_realm_retest(game, {"retest_full_star": flag})
    game.tap.assert_not_awaited()


@pytest.mark.parametrize(
    "run,options",
    [
        ("daily", {}),
        ("inspection", {"route": "permanent"}),
        ("inspection", {"start": {}}),
        ("inspection", {"team_mode": "custom"}),
        ("inspection", {"stop_after": "preview"}),
        ("inspection", {"max_attempts": 2}),
        ("inspection", {"buff_mode": "preferences"}),
        ("inspection", {"policy": {"claim": True}}),
        ("inspection", {"policy": {"feather_budget": 201}}),
        (
            "inspection",
            {
                "buff_mode": "preferences",
                "start": {"mode": "station", "station": 12},
                "stop_after": "station",
            },
        ),
    ],
)
async def test_retest_entry_refuses_other_contexts_and_terminal_buffs(tmp_path, run, options):
    game = game_stub(tmp_path)
    game.ctx.run_id = run
    cfg = RoutineConfig(trackless_realm={**BASE, **options})
    with pytest.raises(TaskError, match="诊断台"):
        await task.trackless_realm(game, cfg, retest_full_star=True)
    game.tap.assert_not_awaited()


@pytest.mark.parametrize(
    "mode,allow,expected",
    [("skip", True, False), ("preferences", False, False), ("preferences", True, True)],
)
async def test_supply_inspection_requires_choice_and_confirmation(
    tmp_path, monkeypatch, mode, allow, expected
):
    flow = FakeBrowserFlow(1)
    flow.view.supply_station = True
    flow.view.info["up"] = LaneInfo(current=flow.view.presets[0].members)
    cfg = RoutineConfig(
        trackless_realm={
            "route": "permanent",
            "buff_mode": mode,
            "stop_after": "station",
            "lanes": {"up": {"buff": {"mode": "specific", "selected": "核心锚定"}}},
            "policy": {"allow_replace": allow},
        }
    )
    monkeypatch.setattr(
        task, "fight_lane", AsyncMock(return_value=encounter.LaneResult(1, 371, 22.6))
    )
    await task.RealmTask(game_stub(tmp_path), cfg, flow, Strategy(), time.monotonic() + 1800).run()
    assert ("supplies" in flow.events) == expected


@pytest.mark.parametrize("defeat,all_full", [(False, True), (False, False), (True, False)])
async def test_full_retest_runs_all_lanes_but_only_clicks_cancel(
    tmp_path, monkeypatch, defeat, all_full
):
    game = game_stub(tmp_path)
    game.ctx.run_id = "inspection"
    cfg = RoutineConfig(trackless_realm=BASE)
    nav = navigation.RealmNavigator(game, cfg.trackless_realm)
    nav.season = "缄默环线@20270108"
    nav.route_name = "缄默环线"
    nav.expires_at = int(time.time()) + 9999
    nav.total = (36, 36)
    nav.last_frame = 12
    trace = []

    async def select(station):
        nav.ticket = vision.Ticket(station, 3, 0.9, 0.45)
        return nav.ticket

    async def prepare():
        number = nav.ticket.number
        last = number == 12
        view = FakeBrowserFlow(3 if last else 2, stars=3, terminal=last).view
        view.station, view.season, view.route, view.expires_at = (
            number,
            nav.season,
            "limited",
            nav.expires_at,
        )
        for i, lane in enumerate(view.lanes):
            view.info[lane] = LaneInfo(
                current=view.presets[i].members,
                record_seconds=57 if last else None,
                supply_slot="occupied" if last else "empty",
            )
        return view

    async def start(expected, *, before_submit, lane=None):
        before_submit()
        nav.terminal_lane = lane
        nav.original_seconds = 57 if lane else None
        nav.comparison = None
        nav.world_verified = False

    async def fight(
        game, combat, strategy, station, lane, team, *, solo, following, terminal=False
    ):
        assert terminal == (station == 12)
        trace.append((station, lane, following))
        if defeat and (station, lane) == (7, "down"):
            raise TaskError("trackless_defeat", "已确认挑战失败")
        return encounter.LaneResult(2, 221, 82.1)

    async def wait_for_map():
        nav.world_verified = True

    nav.return_after_defeat = AsyncMock(side_effect=wait_for_map)

    async def finish():
        n = nav.ticket.number
        lane = nav.terminal_lane
        await nav.resolve_comparison(
            vision.RecordPrompt(
                "缄默环线",
                n,
                3,
                3 if all_full else (2 if lane == "middle" else 3) if lane else n % 4,
                (0.411, 0.80),
                (0.59, 0.80),
                lane,
                nav.original_seconds,
                174 if lane == "middle" and not all_full else 61 if lane else None,
            )
        )
        nav.world_verified = True
        return 3

    nav.enter = AsyncMock()
    nav.reopen_terminal = AsyncMock(side_effect=lambda view, **kw: view)
    nav.select, nav.preparation, nav.start, nav.finish = select, prepare, start, finish
    nav.apply_preset = AsyncMock()
    nav.inspect_supplies = AsyncMock()
    monkeypatch.setattr(task, "RealmNavigator", lambda *_: nav)
    monkeypatch.setattr(task, "fight_lane", fight)
    run = await task.trackless_realm(game, cfg, retest_full_star=True)
    assert run.verified and run.details["stations_cleared"] == 6 - int(defeat)
    skipped = [] if all_full else [8, 9, 10, 12]
    assert run.details["skipped_stations"] == ([7] if defeat else []) + skipped
    assert run.status == ("succeeded" if all_full else "skipped")
    assert nav.return_after_defeat.await_count == int(defeat)
    attempts = run.details["attempts"][int(defeat) :]
    expected = [3] * 6 if all_full else [n % 4 for n in range(7 + int(defeat), 12)] + [2]
    assert [x["stars"] for x in attempts] == expected
    assert all(x["retained"] == 3 for x in attempts)
    assert not run.details["record_overwritten"] and not run.details["feathers_spent"]
    assert len(run.details["lane_results"]) == 13 - int(defeat)
    assert trace == [
        (n, lane, following)
        for n in range(7, 12)
        for lane, following in (("up", "down"), ("down", None))
    ] + [(12, k, None) for k in ("up", "middle", "down")]
    assert nav.reopen_terminal.await_count == 2
    assert [c.args for c in game.tap.await_args_list] == [(0.411, 0.80)] * (8 - int(defeat))
    nav.inspect_supplies.assert_not_awaited()
    nav.apply_preset.assert_not_awaited()
    period = load_ledger(journal_path(tmp_path, "known", "limited"), "limited").seasons[nav.season]
    assert period.snapshot.station == 12
    assert sum(row.stage == "challenge" for row in period.history) == 8


def test_original_team_can_end_with_a_confirmed_empty_slot_but_never_has_a_gap():
    from pydantic import ValidationError

    from cloud_nte.game.modules.trackless_realm.party import solve_parties
    from tests.test_trackless_realm_planning import snapshot

    down = ["戊", "己", "庚"]
    view = snapshot(
        info={
            "up": {"current": ["甲", "乙", "丙", "丁"]},
            "down": {"current": down, "occupied_slots": [1, 2, 3]},
        }
    )
    plan = solve_parties(TracklessRealmConfig(), view)
    assert not plan.conflicts and not plan.apply_order
    assert plan.teams["down"].members == down and plan.teams["down"].unchanged
    assert len(plan.teams["down"].rotation.slot_plans) == 3
    custom = TracklessRealmConfig(
        lanes={
            "up": {"team": {"mode": "keep"}},
            "down": {"team": {"mode": "manual", "members": [*down, "辛"]}},
        }
    )
    assert solve_parties(custom, view).teams["down"].mismatched_slots == [4]
    with pytest.raises(ValidationError):
        LaneInfo(current=down, occupied_slots=[1, 3, 4])
    with pytest.raises(ValidationError):
        LaneInfo(current=down)
    with pytest.raises(ValidationError):
        TracklessRealmConfig(lanes={"down": {"team": {"mode": "manual", "members": down}}})


def test_ticket_handle_and_small_party_need_positive_pixel_evidence():
    import cv2
    import numpy as np

    from cloud_nte.game.modules.trackless_realm import picker

    pixels = np.zeros((1080, 1920, 3), dtype=np.uint8)
    pixels[663:889, 1846:1854] = 202
    assert vision.ticket_thumb(pixels) == 775.5
    pixels[711:733, 1846:1854] = 0
    assert vision.ticket_thumb(pixels) is None
    rng = np.random.default_rng(118)
    for x in picker.PARTY_X[:3]:
        cv2.circle(pixels, (x, 792), 54, (10, 160, 245), 8)
        pixels[759:829, x - 35 : x + 35] = rng.integers(0, 256, (70, 70, 3), dtype=np.uint8)
    x = picker.PARTY_X[3]
    pixels[774:814, x - 6 : x + 6] = 221
    pixels[788:800, x - 20 : x + 20] = 221
    assert len(picker.lineup_faces(pixels, picker.PARTY_X, 794)) == 3
    pixels[759:829, x - 35 : x + 35] = 0
    assert picker.lineup_faces(pixels, picker.PARTY_X, 794) is None


def test_enemy_level_next_to_timer_does_not_invalidate_the_active_wave():
    from tests.test_trackless_realm_game import frame, hit

    page = vision.Scan(
        frame(),
        [
            hit("第七站上行线", 0.12, 0.295),
            hit("怪物波次2/2", 0.14, 0.344),
            hit("Lv.77", 0.46, 0.14),
            hit("06:18", 0.50, 0.16),
        ],
    )
    assert encounter.battle_from_scan(page, False) == encounter.BattleReading(7, "up", (2, 2), 378)
    page.hits.append(hit("09:11", 0.54, 0.14))
    assert encounter.battle_from_scan(page, False) is None


@pytest.mark.parametrize("slots", [3, 4])
@pytest.mark.parametrize("active", [1, 2, 3])
def test_shifted_rail_digit_in_partial_and_complete_rows(slots, active):
    from types import SimpleNamespace

    import numpy as np

    digits = [np.full((30, 30, 3), 43, np.uint8) for _ in range(slots)]
    for i, tile in enumerate(digits):
        tile[4:21, [17, 21, 25]] = 78 if i + 1 == active else 239
    tiles = SimpleNamespace(tile=lambda k: digits[int(k[-1]) - 1])
    assert encounter.active_digit(tiles, [0.4] * slots) == active
    digits[active - 1][4:21, [17, 21, 25]] = 239
    assert encounter.active_digit(tiles, [0.4] * slots) is None


async def test_rail_search_reacquires_after_loss_and_respects_gate(tmp_path, monkeypatch):
    from types import SimpleNamespace

    import cv2
    import numpy as np

    game = game_stub(tmp_path)
    observer = encounter.TracklessObserver(game, station=7, lane="up", solo=False, following="down")
    field = np.zeros((413, 960, 3), np.uint8)
    cv2.circle(field, (105, 243), 4, (208, 191, 248), -1)
    assert encounter.alert_direction(field) == -1
    assert encounter.alert_direction(np.flip(field, axis=1)) == 1
    assert encounter.alert_direction(np.zeros_like(field)) == 0
    observer.field_source = SimpleNamespace(
        capture=AsyncMock(
            return_value=SimpleNamespace(tile=lambda _: field, captured_at=time.monotonic())
        ),
        close=AsyncMock(),
    )
    monkeypatch.setattr(observer, "matches", lambda _: True)
    turn = AsyncMock()
    monkeypatch.setattr(encounter, "turn", turn)
    monkeypatch.setattr(encounter, "enemy_anchor", lambda *a, **kw: None)
    await observer.seek()
    observer.field_source.capture.assert_not_awaited()
    observer.gate = True
    await observer.seek()
    turn.assert_not_awaited()
    observer.target_seen_at -= 5
    observer.next_search = 0
    await observer.seek()
    assert (
        turn.await_count == 2
        and turn.await_args.kwargs["bursts"] == 2
        and turn.await_args.args[1] < 0
        and observer.closing
    )
    assert observer.gate and not observer.input_lock.locked()
    game.browser.input.hold.assert_not_awaited()
    observer.gate = True
    observer.next_search = 0
    monkeypatch.setattr(encounter, "enemy_anchor", lambda *a, **kw: 0.47)
    await observer.seek()
    assert not observer.closing
    game.tap.assert_not_awaited()
    game.browser.input.hold.assert_awaited_once_with("w", 0.55)
    observer.source.close = AsyncMock()
    await observer.close()
    observer.field_source.close.assert_awaited_once()


async def test_defeat_return_accepts_map_or_world_without_reopening_ticket(tmp_path):
    game = game_stub(tmp_path)
    nav = navigation.RealmNavigator(game, TracklessRealmConfig())
    nav.ticket = vision.Ticket(7, 3, 0.91, 0.3)
    nav.season, nav.total = "缄默环线@20270108", (36, 36)
    nav.wait = AsyncMock(return_value=(object(), "map"))
    nav.enter, nav.leave_map = AsyncMock(), AsyncMock()
    nav.select = AsyncMock(return_value=nav.ticket)
    await nav.return_after_defeat()
    nav.select.assert_not_called()
    nav.leave_map.assert_awaited_once()
    nav.wait.return_value = (object(), "world")
    await nav.return_after_defeat()
    assert nav.world_verified
    nav.leave_map.assert_awaited_once()
    game.tap.assert_not_called()
    game.press.assert_not_called()


async def test_sweep_does_not_keep_attacking_into_the_boundary(tmp_path, monkeypatch):
    from types import SimpleNamespace

    game = game_stub(tmp_path)
    observer = encounter.TracklessObserver(game, station=7, lane="up", solo=False, following="down")
    observer.field_source = SimpleNamespace(
        capture=AsyncMock(
            side_effect=lambda: SimpleNamespace(tile=lambda _: None, captured_at=time.monotonic())
        )
    )
    observer.target_seen_at -= 8
    observer.lost_scans = 3
    monkeypatch.setattr(observer, "matches", lambda _: True)
    monkeypatch.setattr(encounter, "alert_direction", lambda _: 0)
    monkeypatch.setattr(encounter, "enemy_anchor", lambda *a, **kw: None)
    monkeypatch.setattr(encounter.asyncio, "sleep", AsyncMock())
    for _ in range(2):
        observer.next_search = 0
        observer.gate = True
        await observer.seek()
        assert observer.gate and not observer.input_lock.locked()
    assert [i.args for i in game.browser.input.hold.await_args_list] == [("s", 0.68), ("w", 0.85)]
    observer.next_search = 0
    observer.gate = True
    monkeypatch.setattr(observer, "matches", lambda _: False)
    await observer.seek()
    assert game.browser.input.hold.await_count == 2
    game.browser.input.move_relative.assert_not_called()


@pytest.mark.parametrize("wave", ["怪物波次212", "怪物波次2/2"])
def test_confirm_outlined_slash_when_hud_fraction_reads_as_212(wave):
    assert encounter.read_battle("第七站上行线", wave, "08:23") == encounter.BattleReading(
        7, "up", (2, 2), 503
    )
    for unrelated in ("212", "怪物波次2122", "怪物波次312", "怪物波次Lv.77212"):
        assert encounter.read_battle("第七站上行线", unrelated, "08:23") is None


@pytest.mark.parametrize("x,y,inner,rim", [(225, 482, 7, 12), (285, 379, 5, 9)])
def test_edge_marker_may_cover_the_counter_on_second_lane(x, y, inner, rim):
    import cv2
    import numpy as np

    from tests.test_trackless_realm_game import frame, hit

    img = np.zeros((1080, 1920, 3), np.uint8)
    cv2.circle(img, (x, y), inner, (242, 254, 179), -1)
    cv2.circle(img, (x, y), rim, (222, 230, 137), 2)
    page = vision.Scan(
        frame(img),
        [
            hit("第七站下行线", 0.107, 0.294),
            hit("怪物波次26m2", 0.137, 0.34),
            hit("击败所有敌人", 0.11, 0.395),
        ],
    )
    assert encounter._marker(img) == x
    assert bool(encounter.at_trigger(page, 7, "down")) == (x == 285)
    assert not encounter.at_trigger(page, 7, "up")
    page.hits.append(hit("06:04", 0.5, 0.16))
    assert not encounter.at_trigger(page, 7, "down")


def test_reserve_shared_clock_once_with_time_for_both_triggers_and_exit(tmp_path):
    flow = FakeBrowserFlow(2)
    game = game_stub(tmp_path)
    runner = task.RealmTask(game, RoutineConfig(), flow, Strategy(), time.monotonic() + 750)
    assert not runner.enough_time(flow.view)
    runner.deadline = time.monotonic() + 840
    assert runner.enough_time(flow.view)


@pytest.mark.parametrize("x", [856, 848])
def test_comparison_missing_first_glyph_needs_matching_strokes_in_question(x):
    from tests.test_trackless_realm_special import label, score_screen

    sc = score_screen(3, 2)
    sc.hits[1] = label("是否覆盖默环线第7站的挑战成绩", 961, 244)
    assert vision.record_prompt(sc) is None
    pixels = sc.frame.pixels
    pixels[233:256, x : x + 23] = (26, 104, 232)
    assert vision.record_prompt(sc) is None
    for y in (239, 243, 249):
        pixels[y, x + 9 : x + 18] = 0
    prompt = vision.record_prompt(sc)
    assert (prompt.route, prompt.station, prompt.original, prompt.result) == ("缄默环线", 7, 3, 2)


def test_return_guide_and_actual_end_punctuation():
    from tests.test_trackless_realm_game import frame, hit

    npc = hit("浮游小姐2001号", 0.21, 0.22)
    for title in ("幽灵号乘务员", "幽灵号】乘务员", "【幽灵号】乘务员", "[幽灵号]乘务员"):
        sc = vision.Scan(frame(), [npc, hit(title, 0.211, 0.25)])
        assert encounter.exit_npc(sc) == ("attendant", npc)
    sc.hits[1] = hit("幽灵号司机", 0.211, 0.25)
    assert encounter.exit_npc(sc) is None
    sc.hits[1] = hit("幽灵号乘务员", 0.315, 0.25)
    assert encounter.exit_npc(sc) is None
    end = hit("结束行程。", 0.736, 0.752)
    sc.hits = [hit("浮游小姐", 0.5, 0.77), hit("再次游览。", 0.736, 0.68), end]
    assert encounter.exit_npc(sc) == ("dialog", end)


async def test_roster_profile_uses_same_frame_nameplate_not_low_confidence_guess(
    tmp_path, monkeypatch
):
    from tests.test_trackless_realm_game import hit

    game = game_stub(tmp_path)
    full = [
        hit("养成指南", 0.83, 0.06),
        hit("角色列表", 0.22, 0.81),
        hit("鬼尔沐", 0.7, 0.19, 0.83),
    ]
    game.texts.side_effect = [full, [hit("曳尔沐", 0.7, 0.19)]]
    monkeypatch.setattr(vision, "stop_if_account_in_use", AsyncMock())
    sc = await vision.scan(game)
    assert sc.text(vision.PROFILE_NAME) == "曳尔沐"
    assert game.frame.await_count == 1
    game.texts.assert_awaited_with(vision.PROFILE_NAME)


@pytest.mark.parametrize("source", ["game", "custom"])
async def test_unknown_roster_faces_can_be_found_in_reverse_order(tmp_path, monkeypatch, source):
    from types import SimpleNamespace

    import numpy as np

    from tests.test_trackless_realm_game import frame, hit

    game = game_stub(tmp_path)
    game.drag = AsyncMock()
    nav = navigation.RealmNavigator(game, TracklessRealmConfig(team_mode=source))
    nav.aliases = {"甲": "甲", "乙": "乙"}
    screen = vision.Scan(frame(), [hit("角色", 0.71, 0.90)])
    faces = [np.zeros((70, 70, 3), np.uint8), np.ones((70, 70, 3), np.uint8)]
    prep = SimpleNamespace(terminal=False, rows=[SimpleNamespace(y=0.55)], key=lambda: 1)
    monkeypatch.setattr(navigation, "lineup_faces", lambda *_: faces)
    monkeypatch.setattr(navigation.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(
        navigation, "grid_portrait", lambda page, face: (125, 230) if face is faces[page] else None
    )
    nav.wait = AsyncMock(
        side_effect=[
            (None, None),
            (1, True),
            (1, "乙"),
            (0, True),
            (0, "甲"),
            (None, None),
            (screen, prep),
        ]
    )
    assert await nav._read_extra_faces(screen, prep) is screen
    assert [name for name, _ in nav.extra_faces] == ["乙", "甲"]
    game.drag.assert_awaited_once()


async def test_uncatalogued_preset_name_is_rechecked_in_same_column_only(tmp_path):
    from tests.test_trackless_realm_game import hit

    game = game_stub(tmp_path)
    nav = navigation.RealmNavigator(game, TracklessRealmConfig())
    nav.aliases = {"曳尔沐": "曳尔沐", "陌生人": "陌生人"}
    game.texts.return_value = [hit("曳尔沐", 0.62, 0.721)]
    assert await nav._preset_name(2, "鬼尔沐") == "曳尔沐"
    assert await nav._preset_name(1, "鬼尔沐") == "鬼尔沐"
    game.texts.return_value = [hit("陌生人", 0.62, 0.721)]
    assert await nav._preset_name(2, "鬼尔沐") == "鬼尔沐"
    game.texts.return_value = [hit("曳尔沐", 0.62, 0.721, 0.92)]
    assert await nav._preset_name(2, "鬼尔沐") == "鬼尔沐"
    assert await nav._preset_name(2, "曳尔沐") == "曳尔沐"
    assert game.texts.await_count == 4


def test_transient_loss_does_not_silence_audio_or_force_full_scan(tmp_path):
    from types import SimpleNamespace

    ob = encounter.TracklessObserver(
        game_stub(tmp_path), station=8, lane="up", solo=False, following="down"
    )
    ob.gate = True
    ob.anchor = object()
    ob.hud = SimpleNamespace(health_ratio=0.94)
    reading = encounter.BattleReading(8, "up", (1, 1), 565)
    assert not ob.needs_exit_scan(reading, 1)
    ob.accept(reading)
    assert not ob.needs_exit_scan(None, 1.1)
    assert ob.gate and ob.anchor is not None
    assert ob.input_allowed(None, False)
    assert ob.accept(None) == "waiting" and ob.gate
    assert not ob.needs_exit_scan(reading, 1.3)
    assert ob.missing_since is None
    assert not ob.needs_exit_scan(None, 2)
    assert ob.needs_exit_scan(None, 2.6)
    assert ob.needs_exit_scan(reading, 4.1)
    assert not ob.needs_exit_scan(encounter.BattleReading(8, "up", (1, 1), 564), 4.5)


async def test_fixed_boss_bar_must_shrink_to_prevent_reacquisition(tmp_path, monkeypatch):
    from types import SimpleNamespace

    import numpy as np

    bar = np.full((13, 624, 3), (30, 20, 13), np.uint8)
    bar[2:10, :34] = (86, 55, 210)
    bar[2:10, 19:21] = 0
    bar[2:10, 50:54] = (86, 55, 210)
    assert encounter.boss_health_width(bar) == 34
    assert encounter.boss_health_width(np.flip(bar, axis=1)) is None
    game = game_stub(tmp_path)
    observer = encounter.TracklessObserver(game, station=8, lane="down", solo=False, following=None)
    observer.field_source = SimpleNamespace(
        capture=AsyncMock(
            side_effect=lambda: SimpleNamespace(
                tile=lambda name: bar if name == "arena_boss" else None,
                captured_at=time.monotonic(),
            )
        )
    )
    monkeypatch.setattr(observer, "matches", lambda _: True)
    monkeypatch.setattr(encounter, "alert_direction", lambda _: 0)
    monkeypatch.setattr(encounter, "enemy_anchor", lambda *a, **kw: None)
    turn = AsyncMock()
    monkeypatch.setattr(encounter, "turn", turn)
    for width in (34, 23, 20):
        observer.target_seen_at -= 9
        observer.next_search = 0
        observer.gate = True
        bar[:, width:] = 0
        await observer.seek()
        assert observer.lost_scans == 0 and observer.gate
        turn.assert_not_awaited()
    observer.target_seen_at -= 9
    observer.next_search = 0
    await observer.seek()
    assert (
        observer.lost_scans == 1 and turn.await_count == 2 and turn.await_args.kwargs["bursts"] == 2
    )


@pytest.mark.parametrize("drop", [False, True])
async def test_frozen_score_can_search_behind_camera_but_never_replays_cancel(
    tmp_path, monkeypatch, drop
):
    from tests.test_trackless_realm_game import frame, hit

    game = game_stub(tmp_path)
    nav = navigation.RealmNavigator(game, TracklessRealmConfig())
    nav.ticket = vision.Ticket(8, 3, 0.8, 0.6)
    game.texts.return_value = [hit("1/1", 0.16, 0.34)]
    hud = [
        hit("第八站 下行线", 0.1, 0.29),
        hit("怪物波次" if drop else "怪物波次1/1", 0.1, 0.34),
        hit("04:49", 0.5, 0.16),
    ]
    actor = hit("浮游小姐2001号", 0.62, 0.21)
    visible = [*hud, actor, hit("幽灵号乘务员", 0.62, 0.24)]
    items = [[*hud[:-1], hit("04:50", 0.5, 0.16)], hud, hud, visible, visible]
    nav.observe = AsyncMock(
        side_effect=[vision.Scan(frame(seq=i), value) for i, value in enumerate(items)]
    )
    turn = AsyncMock()
    monkeypatch.setattr(navigation, "turn", turn)
    monkeypatch.setattr(navigation.asyncio, "sleep", AsyncMock())
    assert (await nav._find_return())[1] == ("attendant", actor)
    assert nav.settlement_seconds == 289 and nav.observe.await_count == 4
    assert game.texts.await_count == (3 if drop else 0)
    turn.assert_awaited_once_with(game, 120, bursts=4)
    game.tap.assert_not_awaited()
    game.press.assert_not_awaited()


@pytest.mark.parametrize("ignored", [False, True])
async def test_retry_close_only_on_two_more_profile_frames(tmp_path, monkeypatch, ignored):
    from types import SimpleNamespace

    game = game_stub(tmp_path)
    nav = navigation.RealmNavigator(game, TracklessRealmConfig())
    prepared = SimpleNamespace(key=lambda: ("signed", 9))
    screens = ["profile"] * (2 if ignored else 0) + ["moved", "station", "station"]
    nav.observe = AsyncMock(side_effect=screens)
    monkeypatch.setattr(navigation, "prepared", lambda s: prepared if s == "station" else None)
    monkeypatch.setattr(navigation, "profile_open", lambda s: s == "profile")
    monkeypatch.setattr(navigation, "grid_open", lambda s: False)
    monkeypatch.setattr(navigation.asyncio, "sleep", AsyncMock())
    assert await nav._close_profile() == ("station", prepared)
    assert game.tap.await_count == 1 + ignored
    assert all(t.args == (1834 / 1920, 63 / 1080) for t in game.tap.await_args_list)
    game.press.assert_not_awaited()


@pytest.mark.parametrize(
    "fraction,score,ok",
    [("1/1", 0.89, True), ("1/1", 0.64, False), ("11", 0.99, False), ("2/1", 0.95, False)],
)
async def test_entry_tight_fraction_must_read_real_digits_and_slash(tmp_path, fraction, score, ok):
    from tests.test_trackless_realm_game import frame, hit

    game = game_stub(tmp_path)
    screen = vision.Scan(
        frame(),
        [
            hit("第九站上行线", 0.09, 0.29),
            hit("怪物波次11", 0.1, 0.34),
            hit("LV.80音霸魔王", 0.5, 0.04),
            hit("09:59", 0.5, 0.16),
        ],
    )
    game.texts.return_value = [hit(fraction, 0.16, 0.34, score)]
    found = await encounter.entry_reading(game, screen, False)
    assert found == (encounter.BattleReading(9, "up", (1, 1), 599) if ok else None)
    game.texts.assert_awaited_once_with(encounter.WAVE_DIGITS)
    game.frame.assert_not_awaited()
    game.tap.assert_not_awaited()


@pytest.mark.parametrize(
    "case", ["returns", "frozen", "foreign", "duplicate", "conflict", "twice", "lost"]
)
async def test_short_freezes_recover_on_the_same_live_lane_until_the_deadline(
    tmp_path, monkeypatch, case
):
    from types import SimpleNamespace

    from tests.test_trackless_realm_game import frame, hit

    game = game_stub(tmp_path)
    game.site = SimpleNamespace(raise_service_error=AsyncMock())
    cfg = RoutineConfig(trackless_realm={"route": "permanent", "team_mode": "custom"})
    team = task.solve_parties(cfg.trackless_realm, FakeBrowserFlow(1).view).teams["up"]
    initial = encounter.BattleReading(1, "up", (1, 1), 93)
    approach = AsyncMock(return_value=initial)
    monkeypatch.setattr(encounter, "approach", approach)
    monkeypatch.setattr(encounter.asyncio, "sleep", AsyncMock())
    game.frame.side_effect = [frame(seq=1 if case == "duplicate" else i) for i in range(1, 6)]
    if case == "conflict":
        game.site.raise_service_error.side_effect = TaskError(
            "account_in_use", "占用", "waiting_login"
        )
    game.texts.side_effect = [
        [
            hit("第2站" if case == "foreign" else "第1站", 0.1, 0.26),
            hit("怪物波次1/1", 0.12, 0.33),
            hit("01:30" if case == "frozen" else f"01:{30 - i}", 0.5, 0.13),
        ]
        for i in range(5)
    ]
    tries = []

    async def fight(game, settings, *, observer, planner, advance, **kwargs):
        assert not advance
        tries.append((settings.timeout_seconds, observer, planner))
        if case == "lost":
            raise TaskError("no_video", "已断流")
        if len(tries) == 1 or (case == "twice" and len(tries) == 2):
            raise TaskError("video_stalled", "无新帧")
        assert observer.seconds_left == (87 if case == "twice" else 89)
        observer.outcome = "cleared"
        return {"cleared": True}

    monkeypatch.setattr(encounter.continuous_combat, "fight", fight)
    result = encounter.fight_lane(
        game, cfg.combat, Strategy(), 1, "up", team, solo=True, following=None
    )
    if case in {"returns", "twice"}:
        assert (await result).seconds_left == (87 if case == "twice" else 89)
        assert tries[0][1] is not tries[1][1] and tries[0][2] is not tries[1][2]
        assert tries[1][0] < tries[0][0]
    else:
        with pytest.raises(TaskError) as exc:
            await result
        assert exc.value.code == {"lost": "no_video", "conflict": "account_in_use"}.get(
            case, "video_stalled"
        )
    assert len(tries) == {"returns": 2, "twice": 3}.get(case, 1)
    approach.assert_awaited_once()
    game.tap.assert_not_awaited()
    game.press.assert_not_awaited()
    assert game.ctx.combat_party is None and game.ctx.combat_party_slot is None


@pytest.mark.parametrize(
    "label,x,duration",
    [
        ("33m", 1029, 3.8),
        ("16m", 1047, 2.18),
        ("16m", 1300, 1.3),
        ("2m", 1047, 1.3),
        ("166m", 1047, 1.3),
    ],
)
def test_trigger_distance_must_belong_to_the_visible_marker(label, x, duration):
    from tests.test_trackless_realm_game import hit, trigger

    s = trigger(1, 1045)
    s.hits.append(hit(label, x / 1920, 308 / 1080))
    assert encounter.approach_duration(s, 1045) == duration


async def test_far_spawn_continues_past_three_short_steps(tmp_path, monkeypatch):
    from tests.test_trackless_realm_game import hit, trigger

    game = game_stub(tmp_path)
    sequence = [trigger(i, 960) for i in range(5)]
    final = trigger(6)
    final.hits.extend([hit("怪物波次1/1", 0.1, 0.34), hit("08:14", 0.5, 0.16)])
    monkeypatch.setattr(encounter, "scan", AsyncMock(side_effect=[*sequence, final]))
    monkeypatch.setattr(encounter.asyncio, "sleep", AsyncMock())
    assert (await encounter.approach(game, 1, "up", solo=False)).seconds == 494
    assert game.browser.input.hold.await_count == 5
    game.tap.assert_not_awaited()


def test_first_clear_requires_the_checked_goal_not_only_a_full_wave():
    import cv2
    import numpy as np

    from tests.test_trackless_realm_game import frame, hit

    s = vision.Scan(frame(), [hit("击败所有敌人", 192 / 1920, 428 / 1080)])
    patch = s.frame.pixels[413:445, 272:304]
    ink = (132, 73, 223)
    cv2.circle(patch, (16, 16), 12, ink, 3)
    assert not encounter.goal_checked(s)
    cv2.polylines(patch, [np.array([[11, 16], [15, 19], [23, 11]])], False, ink, 3)
    assert encounter.goal_checked(s)
    assert not encounter.goal_checked(vision.Scan(s.frame, [hit("击败所有敌人", 0.53, 0.4)]))
    patch[:] = ink
    assert not encounter.goal_checked(s)


def test_only_numbered_guide_with_centered_green_sign_can_replace_obscured_title():
    from tests.test_trackless_realm_game import frame, hit

    npc = hit("浮游小姐2001号", 0.5, 0.35)
    sc = vision.Scan(frame(), [npc])
    assert encounter.exit_npc(sc) is None
    sc.frame.pixels[319:351, 948:972] = (125, 220, 10)
    assert encounter.exit_npc(sc) == ("attendant", npc)
    sc.hits[0] = hit("浮游小姐", 0.5, 0.35)
    assert encounter.exit_npc(sc) is None
    sc.hits[0] = hit("浮游小姐2001号", 0.507, 0.35)
    assert encounter.exit_npc(sc) is None


@pytest.mark.parametrize(
    "station,lane,title",
    [(10, "up", "终点站上行线"), (12, "middle", "终点站中行线"), (12, "down", "终点站下行线")],
)
def test_terminal_clock_is_bound_to_verified_ticket_not_number_of_rows(station, lane, title):
    from tests.test_trackless_realm_game import frame, hit

    screen = vision.Scan(
        frame(),
        [
            hit(title, 0.106, 0.293),
            hit("怪物波次0/1", 0.115, 0.343),
            hit("三关均击败所有敌人", 0.115, 0.397),
        ],
    )
    assert not encounter.at_trigger(screen, station, lane)
    assert encounter.at_trigger(screen, station, lane, terminal=True)
    assert encounter.read_battle(title, "怪物波次1/1", "04:58") is None
    assert encounter.read_battle(
        title, "怪物波次1/1", "04:58", terminal_station=station
    ) == encounter.BattleReading(station, lane, (1, 1), 298)
    assert encounter.battle_station("20m" + title, station) == station
    assert encounter.battle_station(title + "36m", station) == station
    assert encounter.battle_station("终点站未知行线", station) is None
    assert encounter.battle_station("第七站上行线", station) == 7


def test_terminal_focus_ignores_hover_and_requires_exactly_one_silver_row():
    from tests.test_trackless_realm_game import frame

    image = frame().pixels
    rows = [
        vision.Row(lane, y / 1080, "occupied", True)
        for lane, y in zip(("up", "middle", "down"), (354, 575, 792))
    ]
    image[492:497, 663:1680] = (107, 45, 220)
    assert vision.focused_terminal_lane(image, rows) is None
    for i, y in enumerate((354, 575, 792)):
        image[y - 50 : y + 50, 665:855] = 183
        assert vision.focused_terminal_lane(image, rows) == rows[i].lane
        image[y - 50 : y + 50, 665:855] = 65
    image[260:650, 665:855] = 183
    assert vision.focused_terminal_lane(image, rows) is None


async def test_same_label_cache_always_reads_clock_and_expires_on_wave_or_lane_change(tmp_path):
    from types import SimpleNamespace

    import numpy as np

    observer = encounter.TracklessObserver(
        game_stub(tmp_path), station=7, lane="up", solo=False, following="down"
    )
    tiles = {
        k: np.zeros((54, width, 3), dtype=np.uint8)
        for k, width in (("rail_title", 375), ("rail_wave", 347), ("rail_timer", 460))
    }
    tiles["rail_title"][8:32, 66:150:5] = 255
    tiles["rail_wave"][8:32, 42:125:6] = 255
    tiles["rail_wave"][8:32, 218:252] = (0, 187, 232)
    sample = SimpleNamespace(tile=tiles.__getitem__, captured_at=1.0)
    text = [
        "第七站上行线",
        "怪物波次1/2",
        "07:03",
        "07:02",
        "第七站上行线",
        "怪物波次2/2",
        "07:01",
        "第七站上行线",
        "怪物波次2/2",
        "06:59",
        "第七站下行线",
        "怪物波次1/2",
        "06:57",
    ]
    observer.read_pixels = AsyncMock(side_effect=[{"texts": [t], "scores": [0.99]} for t in text])
    assert (await observer.read_progress_tiles(sample))[1].seconds == 423
    sample.captured_at = 1.45
    assert (await observer.read_progress_tiles(sample))[1].seconds == 422
    assert observer.read_pixels.await_count == 4
    sample.captured_at = 1.91
    tiles["rail_wave"][8:32, 218:231] = 0
    assert (await observer.read_progress_tiles(sample))[1].wave == (2, 2)
    sample.captured_at = 3.6
    assert (await observer.read_progress_tiles(sample))[1].seconds == 419
    sample.captured_at = 4.0
    tiles["rail_title"][8:32, 132:150] = 0
    assert (await observer.read_progress_tiles(sample))[1].lane == "down"
    assert observer.label_reference is None and observer.read_pixels.await_count == 13


def test_distant_return_marker_requires_an_unambiguous_bright_center_and_dark_border():
    from tests.test_trackless_realm_game import frame

    image = frame().pixels
    gate = image[415:435, 1152:1168]
    mint = (125, 220, 10)
    gate[:, 0:5] = gate[:, 11:] = gate[13:18] = mint
    gate[18:, :3] = gate[18:, 13:] = 0
    assert encounter.distant_conductor(image) is None
    gate[7:10, 7:9] = 255
    assert encounter.distant_conductor(image) == pytest.approx(1160 / 1920)
    image[415:435, 910:926] = gate
    assert encounter.distant_conductor(image) is None


def terminal_comparison(old, new, seconds_before, seconds_after):
    from tests.test_trackless_realm_special import label, score_screen

    screen = score_screen(old, new)
    image = screen.frame.pixels
    image[447:487] = image[367:407]
    image[367:407] = 0

    def clock(n):
        return f"{n // 60:02}:{n % 60:02}"

    screen.hits[1:4] = [
        label("是否覆盖缄默环线第12站的挑战成绩", 962, 246),
        label("上行线", 307, 467),
        label("原纪录" + clock(seconds_before), 535, 467),
        label("上行线", 1270, 467),
        label("新纪录" + clock(seconds_after), 1493, 467),
    ]
    return screen


@pytest.mark.parametrize(
    "before,after,old,new,retest,button",
    [
        (37, 77, 3, 3, True, "cancel"),
        (37, 219, 3, 1, True, "cancel"),
        (210, 209, 1, 2, False, "confirm"),
        (150, 149, 2, 3, False, "confirm"),
        (198, 157, 2, 2, False, "cancel"),
        (160, 230, 2, 1, False, "cancel"),
    ],
)
async def test_terminal_comparison_binds_both_clocks_to_marks_and_original_lane(
    tmp_path, before, after, old, new, retest, button
):
    from tests.test_trackless_realm_special import label

    screen = terminal_comparison(old, new, before, after)
    prompt = vision.record_prompt(screen)
    assert prompt and (prompt.lane, prompt.original_seconds, prompt.result_seconds) == (
        "up",
        before,
        after,
    )
    game = game_stub(tmp_path)
    nav = navigation.RealmNavigator(game, TracklessRealmConfig())
    nav.ticket = vision.Ticket(12, old, 0.89, 0.45)
    nav.route_name, nav.expires_at = "缄默环线", time.time() + 2000
    nav.retest_full_star = retest
    nav.terminal_lane = "middle"
    nav.original_seconds = before
    await nav.resolve_comparison(prompt)
    game.tap.assert_awaited_once_with(*prompt.cancel, settle=0.8)
    nav.comparison = None
    game.tap.reset_mock()
    nav.terminal_lane = "up"
    nav.original_seconds += 1
    await nav.resolve_comparison(prompt)
    await nav.resolve_comparison(prompt)
    game.tap.assert_awaited_once_with(*getattr(prompt, button), settle=0.8)
    screen.hits[4] = label("下行线", 1270, 467)
    assert vision.record_prompt(screen) is None
    assert vision.record_prompt(terminal_comparison(3, 1, 37, 77)) is None
    assert vision.record_prompt(terminal_comparison(3, 1, 37, 300)) is None


def final_view(records=(37, 116, 44), stars=3):
    view = FakeBrowserFlow(3, stars=stars, terminal=True).view
    view.station = 10
    for i, lane in enumerate(view.lanes):
        view.info[lane] = LaneInfo(
            current=view.presets[i].members, record_seconds=records[i], supply_slot="occupied"
        )
    return view


@pytest.mark.parametrize(
    "changed", ["same_grade", "worse", "another_lane", "supply", "team", "ticket", "missing"]
)
def test_terminal_journal_uses_current_screen_after_interruption(tmp_path, changed):
    from cloud_nte.game.modules.trackless_realm.receipts import RealmJournal

    view = final_view((37, 180, 44), 2)
    cfg = TracklessRealmConfig(route="permanent")
    path = tmp_path / "ledger.json"
    journal = RealmJournal(path, cfg, view)
    journal.record("challenge", lane="middle")
    after = view.model_copy(deep=True)
    if changed in ("same_grade", "worse", "missing"):
        after.info["middle"].record_seconds = {"same_grade": 170, "worse": 226, "missing": None}[
            changed
        ]
    elif changed == "another_lane":
        after.info["up"].record_seconds = 34
    elif changed == "supply":
        after.info["down"].supply_slot = "empty"
    elif changed == "team":
        after.info["up"].current.reverse()
    elif changed == "ticket":
        after.stars = 3
    resumed = RealmJournal(path, cfg, after)
    assert resumed.period.snapshot == after
    resumed.record("challenge", lane="middle")
    assert [row.stage for row in resumed.period.history] == ["prepared", "challenge"] * 2


@pytest.mark.parametrize(
    "old,new,expected",
    [(None, 172, ["middle", "middle"]), (219, 173, ["middle", "middle"]), (164, 87, ["middle"])],
)
async def test_terminal_production_challenges_only_incomplete_lanes_and_rechecks_after_return(
    tmp_path, monkeypatch, old, new, expected
):
    game = game_stub(tmp_path)
    flow = FakeBrowserFlow(3, stars=0, terminal=True)
    flow.view = final_view((37, old, 44), vision.terminal_grade(old) if old is not None else 0)
    flow.total = (27 + flow.view.stars, 30)
    routine = RoutineConfig(trackless_realm={"route": "permanent", "max_attempts": 2})
    seen = []

    async def start(view, *, before_submit, lane):
        assert (
            lane == "middle"
            and view.info[lane].record_seconds == flow.view.info[lane].record_seconds
        )
        before_submit()
        seen.append(lane)
        flow.world_verified = False

    async def finish():
        previous = flow.view.info["middle"].record_seconds
        seconds = new if len(seen) == 1 else 97
        flow.comparison = (
            vision.RecordPrompt(
                "节理环线",
                10,
                vision.terminal_grade(previous),
                vision.terminal_grade(seconds),
                (0.42, 0.8),
                (0.58, 0.8),
                "middle",
                previous,
                seconds,
            )
            if previous is not None
            else None
        )
        flow.comparison_saved = previous is not None and vision.terminal_grade(
            seconds
        ) > vision.terminal_grade(previous)
        flow.settlement_seconds = 300 - seconds
        flow.view.info["middle"].record_seconds = seconds
        flow.view.stars = vision.terminal_grade(seconds)
        flow.world_verified = True
        return flow.view.stars

    async def reopen(view, *, first_clear):
        assert flow.world_verified and first_clear == ("middle" if old is None else None)
        assert flow.view == view
        return flow.view.model_copy(deep=True)

    flow.start = start
    flow.finish = finish
    flow.reopen_terminal = AsyncMock(side_effect=reopen)
    monkeypatch.setattr(
        task, "fight_lane", AsyncMock(return_value=encounter.LaneResult(1, 111, 128.6))
    )
    run = await task.RealmTask(game, routine, flow, Strategy(), time.monotonic() + 2400).run()
    assert seen == expected and run.verified and run.status == "succeeded"
    assert flow.reopen_terminal.await_count == len(seen) - 1
    assert run.details["lane_results"][0]["record_seconds"] == new
    assert run.details["lane_results"][0]["original_seconds"] == old
    assert run.details["record_after"] == 3 and run.details["stations_cleared"] == 1
    assert run.details["record_overwritten"] and "pending_action" not in run.details
    assert "supplies" not in flow.events and "apply" not in flow.events


@pytest.mark.parametrize("lane", ["up", "middle", "down"])
async def test_terminal_selection_opens_blank_margin_and_verifies_focus_without_selecting_presets(
    tmp_path, monkeypatch, lane
):
    from tests.test_trackless_realm_game import frame, hit

    view = final_view()
    rows = [vision.Row(k, y / 1080, "occupied", True) for k, y in zip(view.lanes, [354, 575, 792])]
    selected = rows[view.lanes.index(lane)]
    prep = navigation.Preparation(10, rows, (0.89, 0.91), True, True)
    game = game_stub(tmp_path)
    nav = navigation.RealmNavigator(game, TracklessRealmConfig(route="permanent"))
    nav.prep = prep
    nav.retest_full_star = True
    screen = vision.Scan(frame(), [hit("开始挑战", 0.88, 0.91)])
    nav.observe = AsyncMock(return_value=screen)
    monkeypatch.setattr(navigation, "prepared", lambda s: prep)
    monkeypatch.setattr(navigation, "picker_open", lambda s: True)
    monkeypatch.setattr(navigation, "formation_rows", lambda *args: rows)
    monkeypatch.setattr(nav, "_read_rows", lambda s, p: view.info)

    async def wait(read, *args, **kwargs):
        assert read(screen) is None
        y = round(selected.y * 1080)
        screen.frame.pixels[y - 50 : y + 50, 665:855] = 177
        return screen, read(screen)

    nav.wait = wait
    calls = []
    await nav.start(view, lane=lane, before_submit=lambda: calls.append(game.tap.await_count))
    assert calls == [1] and nav.original_seconds == view.info[lane].record_seconds
    assert [call.args for call in game.tap.await_args_list] == [
        (1398 / 1920, selected.y),
        (0.88, 0.91),
    ]
    assert nav.terminal_lane == lane and not game.press.called


@pytest.mark.parametrize("lane_x", [160, 168, 192])
def test_rail_title_rejects_lane_change_but_not_white_background(lane_x):
    import numpy as np

    image = np.zeros((54, 375, 3), np.uint8)
    image[15:37, 75:145:4] = 255
    image[28:31, lane_x : lane_x + 19] = 255
    image[15:30, lane_x + 8 : lane_x + 11] = 255
    first = encounter.battle_text_mask(image)
    image[0:10, 65:262] = 245
    image[:, 221:260] = 252
    after = encounter.battle_text_mask(image)
    assert encounter.same_battle_title(after, first, lane_x=lane_x)
    image[14:36, lane_x : lane_x + 20] = 0
    image[15:18, lane_x : lane_x + 19] = 255
    image[15:30, lane_x + 8 : lane_x + 11] = 255
    changed = encounter.battle_text_mask(image)
    assert not encounter.same_battle_title(changed, first, lane_x=lane_x)
    assert not encounter.same_battle_title(
        encounter.battle_text_mask(np.full_like(image, 255)), first, lane_x=lane_x
    )


def test_bright_empty_tail_of_confirmed_short_team_is_ineligible(tmp_path):
    from types import SimpleNamespace

    from cloud_nte.game.combat.combat_hud import CombatHUD, SkillReading

    game = game_stub(tmp_path)
    game.ctx.combat_party = ("甲", "乙", "丙")
    ob = encounter.TracklessObserver(game, station=7, lane="down", solo=False, following=None)
    skill = SkillReading(False, None, 0.02)
    hud = CombatHUD(1, 4, 175, 200, (True,) * 4, skill, skill, (0.0, 0.0, 0.0, 0.75))
    import numpy as np

    tiles = SimpleNamespace(captured_at=1.0, tile=lambda _: np.zeros((30, 30, 3), np.uint8))
    updated = ob.refine_critical_health(tiles, hud)
    assert updated.active_slot is None
    assert updated.party_usable == (True, True, True, False)


async def test_diagnostic_single_station_defeat_waits_for_automatic_return(tmp_path, monkeypatch):
    flow = FakeBrowserFlow(2, stars=3)
    flow.retest_full_star = True
    flow.view.station = 11
    flow.view.season = flow.season = "缄默环线@20270108"
    flow.view.route = "limited"
    flow.view.expires_at = int(time.time()) + 3600
    for i, lane in enumerate(flow.view.lanes):
        flow.view.info[lane] = LaneInfo(current=flow.view.presets[i].members, supply_slot="empty")
    flow.total = (36, 36)
    game = game_stub(tmp_path)
    game.ctx.run_id = "inspection"
    routine = RoutineConfig(
        trackless_realm={"stop_after": "station", "start": {"mode": "station", "station": 11}}
    )

    async def auto_return():
        flow.world_verified = True

    flow.return_after_defeat = AsyncMock(side_effect=auto_return)
    monkeypatch.setattr(
        task, "fight_lane", AsyncMock(side_effect=TaskError("trackless_defeat", "未通关"))
    )
    run = await task.RealmTask(game, routine, flow, Strategy(), time.monotonic() + 2400).run()
    assert run.status == "skipped" and run.details["world_verified"]
    assert run.details["record_after"] == 3 and run.details["skipped_stations"] == [11]
    flow.return_after_defeat.assert_awaited_once()
    game.tap.assert_not_awaited()


@pytest.mark.parametrize("missing", [0, 1, 2, 3, 5])
async def test_partial_record_always_cancels_then_returns_without_replaying(tmp_path, missing):
    from tests.test_trackless_realm_special import score_screen

    game = game_stub(tmp_path)
    nav = navigation.RealmNavigator(game, TracklessRealmConfig(route="permanent"))
    nav.route_name = "节理环线"
    nav.ticket = vision.Ticket(1, 1, 0.9, 0.4)
    screen = score_screen(1, 3)
    screen.hits.pop(missing)
    prompt = vision.comparison_dialog(screen)
    assert prompt and not prompt.confirm and prompt.result is None
    nav.wait = AsyncMock(return_value=(screen, prompt))
    nav._find_return = AsyncMock(return_value=(screen, ("map", None)))
    nav.leave_map = AsyncMock()
    assert await nav.finish() == 1 and not nav.comparison_saved
    game.tap.assert_awaited_once_with(*prompt.cancel, settle=0.8)
    nav.leave_map.assert_awaited_once()


def test_non_comparison_cannot_trigger_cancel():
    from tests.test_trackless_realm_special import label, score_screen

    screen = score_screen(1, 3)
    screen.hits[0] = label("消费确认", 961, 134)
    screen.hits[1] = label("需要消耗幽翎羽", 962, 246)
    assert not vision.comparison_dialog(screen)
    screen = score_screen(1, 3)
    screen.hits.pop(4)
    assert not vision.comparison_dialog(screen)


def test_direct_observation_unknown_portraits_keep_slot_and_generic_rotation():
    from cloud_nte.game.modules.trackless_realm.party import solve_parties
    from tests.test_trackless_realm_planning import snapshot

    view = snapshot(
        info={
            "up": {"current": ["浔", "未知槽位2·up", "九原", "早雾"]},
            "down": {"occupied_slots": [1, 2, 3]},
        }
    )
    result = solve_parties(TracklessRealmConfig(), view)
    assert not result.conflicts and not result.apply_order
    assert result.teams["up"].members == view.info["up"].current
    assert len(result.teams["down"].rotation.slot_plans) == 3
    assert "通用轮转" in result.teams["up"].verification_message


def test_one_supply_confirmation_and_budget_does_not_require_exchange_checkbox():
    lanes = {"up": {"buff": {"mode": "specific", "selected": "轨外谐音-暴击率"}}}
    for budget in (0, 50, 100):
        cfg = TracklessRealmConfig(
            lanes=lanes,
            buff_mode="preferences",
            policy={"allow_replace": True, "feather_budget": budget},
        )
        assert cfg.use_supplies(["up"])
        assert cfg.policy.exchange == bool(budget)
        assert not cfg.use_supplies(["down"])
    legacy = TracklessRealmConfig(
        lanes=lanes,
        buff_mode="preferences",
        policy={"allow_replace": True, "feather_budget": 50, "exchange": False},
    )
    assert not legacy.policy.exchange


async def test_continuous_offscreen_marker_keeps_turning_instead_of_backtracking(
    tmp_path, monkeypatch
):
    from types import SimpleNamespace

    game = game_stub(tmp_path)
    ob = encounter.TracklessObserver(game, station=7, lane="up", solo=False, following="down")
    ob.gate = True
    ob.target_seen_at -= 4
    ob.field_source = SimpleNamespace(
        capture=AsyncMock(
            side_effect=lambda: SimpleNamespace(tile=lambda _: None, captured_at=time.monotonic())
        )
    )
    monkeypatch.setattr(ob, "matches", lambda _: True)
    monkeypatch.setattr(encounter, "alert_direction", lambda _: -1)
    monkeypatch.setattr(encounter, "enemy_anchor", lambda *a, **kw: None)
    turn = AsyncMock()
    monkeypatch.setattr(encounter, "turn", turn)
    for _ in range(6):
        ob.next_search = 0
        await ob.seek()
        assert ob.gate
    assert turn.await_count == 17 and all(call.args[1] == -120 for call in turn.await_args_list)
    game.browser.input.hold.assert_not_called()


async def test_result_fade_retries_then_returns_a_real_comparison_without_input(
    tmp_path, monkeypatch
):
    from tests.test_trackless_realm_special import score_screen

    game = game_stub(tmp_path)
    screen = score_screen(3, 3)
    game.frame.return_value = screen.frame
    game.texts.side_effect = [screen.hits[:1], screen.hits[:2], screen.hits]
    monkeypatch.setattr(vision.asyncio, "sleep", AsyncMock())
    prompt = vision.comparison_dialog(await vision.scan(game, result=True))
    assert prompt and prompt.original == prompt.result == 3
    assert game.frame.await_count == 3
    game.tap.assert_not_called()
    game.press.assert_not_called()


async def test_resume_on_result_never_restarts_combat(tmp_path, monkeypatch):
    from tests.test_trackless_realm_special import score_screen

    game = game_stub(tmp_path)
    screen = score_screen(3, 3)
    game.frame.return_value = screen.frame
    game.texts.return_value = screen.hits
    fight = AsyncMock()
    monkeypatch.setattr(encounter.continuous_combat, "fight", fight)
    result = await encounter.fight_lane(
        game, RoutineConfig().combat, Strategy(), 1, "up", None, solo=True, following=None
    )
    assert result.waves is result.seconds_left is None and result.elapsed == 0
    fight.assert_not_called()
    game.tap.assert_not_called()
    game.press.assert_not_called()
    game.browser.input.hold.assert_not_called()


def test_rail_eight_merged_strokes_use_the_bound_lane():
    from tests.test_trackless_realm_game import frame, hit

    screen = vision.Scan(
        frame(),
        [
            hit("第人站", 0.08, 0.29),
            hit("上行线", 0.13, 0.29),
            hit("怪物波次", 0.09, 0.34),
            hit("0/1", 0.16, 0.34),
            hit("击败所有敌人", 0.1, 0.4),
        ],
    )
    assert encounter.at_trigger(screen, 8, "up")
    assert not encounter.at_trigger(screen, 8, "down")
    assert not encounter.at_trigger(screen, 7, "up")
    assert not vision.station_number("第人站")
    assert encounter.read_battle("第人站下行线", "怪物波次1/1", "06:51").station == 8


def test_far_cyan_platform_can_be_approached_before_attendant_text_appears():
    import cv2
    import numpy as np

    from tests.test_trackless_realm_game import frame

    image = frame().pixels
    image[:] = (118, 100, 50)
    icon = image[425:490, 730:752]
    cv2.fillConvexPoly(
        icon, np.array([(0, 12), (7, 0), (13, 3), (21, 23), (17, 29), (1, 23)]), (192, 174, 0)
    )
    assert encounter.distant_platform(image) is None
    icon[30:63, 12:15] = 12
    assert encounter.distant_platform(image) == pytest.approx(741 / 1920)
    image[425:490, 1058:1080] = icon
    assert encounter.distant_platform(image) is None


async def test_lingering_skill_after_f_reacquires_conductor_without_another_cancel(
    tmp_path, monkeypatch
):
    from tests.test_trackless_realm_special import score_screen

    game = game_stub(tmp_path)
    nav = navigation.RealmNavigator(game, TracklessRealmConfig(route="permanent"))
    nav.ticket = vision.Ticket(1, 3, 0.9, 0.42)
    screen = score_screen(3, 3)
    prompt = vision.comparison_dialog(screen)
    nav.wait = AsyncMock(return_value=(screen, prompt))
    nav.observe = AsyncMock(return_value=screen)
    nav._find_return = AsyncMock(return_value=(screen, ("prompt", None)))
    nav._settled_hud = AsyncMock(return_value=None)
    nav._exit_with_npc = AsyncMock(
        side_effect=[TaskError("trackless_unconfirmed", "未确认结束行程"), None]
    )
    monkeypatch.setattr(navigation, "goal_checked", lambda _: True)
    monkeypatch.setattr(navigation, "return_switch", lambda _: 2)
    assert await nav.finish() == 3
    assert nav._find_return.await_count == nav._exit_with_npc.await_count == 2
    game.browser.input.release.assert_awaited_once()
    game.press.assert_awaited_once_with("2", settle=0.7)
    game.tap.assert_awaited_once_with(*prompt.cancel, settle=0.8)


async def test_recenter_after_the_frozen_timer_if_camera_points_above_the_conductor(
    tmp_path, monkeypatch
):
    from tests.test_trackless_realm_game import frame, hit

    game = game_stub(tmp_path)
    nav = navigation.RealmNavigator(game, TracklessRealmConfig())
    nav.settlement_seconds = 413
    actor = hit("浮游小姐2001号", 0.51, 0.21)
    nav.observe = AsyncMock(
        side_effect=[
            vision.Scan(frame(seq=1), []),
            vision.Scan(frame(seq=2), [actor, hit("幽灵号乘务员", 0.51, 0.24)]),
        ]
    )
    monkeypatch.setattr(navigation, "goal_checked", lambda _: True)
    assert (await nav._find_return())[1] == ("attendant", actor)
    game.tap.assert_awaited_once_with(0.5, 0.5, button="middle", settle=0.35)
    game.press.assert_not_awaited()


@pytest.mark.parametrize("stale", [False, True])
async def test_one_frozen_or_duplicate_navigation_frame_is_reread_without_input(
    tmp_path, monkeypatch, stale
):
    from tests.test_trackless_realm_game import frame

    game = game_stub(tmp_path)
    nav = navigation.RealmNavigator(game, TracklessRealmConfig())
    repeated = frame(seq=1)
    repeated.stale = stale
    game.frame.side_effect = [frame(seq=1), repeated, frame(seq=2)]
    monkeypatch.setattr(navigation.asyncio, "sleep", AsyncMock())
    await nav.observe()
    assert (await nav.observe()).evidence_id() == 2
    assert game.frame.await_count == 3
    game.tap.assert_not_awaited()
    game.press.assert_not_awaited()


def test_highlighted_platform_row_with_a_reflected_keycap_still_opens_the_dialog(monkeypatch):
    from tests.test_trackless_realm_game import frame, hit

    monkeypatch.setattr(encounter, "interaction_key_visible", lambda *a, **kw: False)
    npc = hit("浮游小姐2001号", 1282 / 1920, 590 / 1080)
    screen = vision.Scan(frame(), [npc])
    image = screen.frame.pixels
    image[568:612, 1155:1208] = (139, 76, 220)
    assert encounter.exit_npc(screen) is None
    image[582:598, 1170:1187] = (121, 186, 34)
    assert encounter.exit_npc(screen) == ("prompt", npc)
    screen.hits[:] = [hit("别的交互", npc.x, npc.y)]
    assert encounter.exit_npc(screen) is None


def test_rail_bench_arc_distinguishes_low_hp_from_fallen_with_bright_reaction():
    import numpy as np

    portrait = np.full((111, 111, 3), 245, np.uint8)
    assert encounter.bench_arc(portrait, True) is True
    portrait[59:67, 17:22] = (77, 58, 22)
    assert encounter.bench_arc(portrait, True) is None
    assert encounter.bench_arc(portrait, False) is False
    portrait[59:67, 11:22] = (70, 51, 193)
    assert encounter.bench_arc(portrait, False) is False
    portrait[59:67, 11:16] = (110, 92, 55)
    portrait[59:67, 17:22] = (22, 12, 190)
    assert encounter.bench_arc(portrait, False) is True
    portrait[59:67, 17:22] = (45, 27, 124)
    assert encounter.bench_arc(portrait, None) is True
    assert encounter.bench_arc(portrait[:30, :30], True) is True


@pytest.mark.parametrize("lane, label", [("up", "上行线"), ("down", "下行线")])
def test_bound_ticket_handles_duplicate_terminal_prefix_after_return(lane, label):
    from tests.test_trackless_realm_game import frame, hit

    page = vision.Scan(
        frame(),
        [
            hit("终点站下行线" + label, 0.13, 0.295),
            hit("怪物波次0/1", 0.14, 0.344),
            hit("三关均击败所有敌人", 0.12, 0.39),
        ],
    )
    assert encounter.at_trigger(page, 11, lane)
    page.hits.append(hit("09:57", 0.50, 0.16))
    assert encounter.battle_from_scan(page, False) is None
    assert encounter.battle_from_scan(page, False, station=11) == encounter.BattleReading(
        11, lane, (0, 1), 597
    )
    assert encounter.live_title("终点站下行线", 11) == "终点站下行线"
    assert encounter.live_title("第七站上行线", 11) == "第七站上行线"


@pytest.mark.parametrize("size", [3, 4])
async def test_unidentified_original_slots_reach_combat_with_generic_profiles(
    tmp_path, monkeypatch, size
):
    from cloud_nte.game.modules.trackless_realm.party import solve_parties
    from tests.test_trackless_realm_planning import snapshot

    game = game_stub(tmp_path)
    view = snapshot(1, info={"up": {"occupied_slots": list(range(1, size + 1))}})
    team = solve_parties(TracklessRealmConfig(), view).teams["up"]

    async def fight(game, settings, *, strict_party_read, observer, planner, advance, **kwargs):
        assert not strict_party_read and not advance
        assert game.ctx.combat_party == tuple(team.members)
        assert len(planner.names) == size
        assert set(planner.profile_metadata["sources"].values()) == {"generic"}
        observer.outcome = "cleared"
        observer.last_wave = (1, 1)
        return {"cleared": True}

    monkeypatch.setattr(encounter, "approach", AsyncMock())
    monkeypatch.setattr(encounter.continuous_combat, "fight", fight)
    result = await encounter.fight_lane(
        game, RoutineConfig().combat, Strategy(), 1, "up", team, solo=True, following=None
    )
    assert result.waves == 1 and game.ctx.combat_party is None


async def test_settlement_reads_timed_ticket_when_old_terminal_label_overlaps(tmp_path):
    from tests.test_trackless_realm_game import frame, hit

    game = game_stub(tmp_path)
    nav = navigation.RealmNavigator(game, TracklessRealmConfig())
    nav.ticket = vision.Ticket(11, 3, 0.0, 0.0)
    page = vision.Scan(
        frame(),
        [
            hit("终点站下行线下行线", 0.12, 0.295),
            hit("怪物波次1/1", 0.14, 0.344),
            hit("06:33", 0.50, 0.16),
        ],
    )
    assert await nav._settled_hud(page) == encounter.BattleReading(11, "down", (1, 1), 393)


def test_settled_arena_skips_fallen_lead_and_ignores_noninteractive_revive_toast(monkeypatch):
    from tests.test_trackless_realm_game import frame, hit

    page = vision.Scan(
        frame(),
        [
            hit("由于挑战限制", 0.432, 0.241),
            hit("自前无法使用复活道具", 0.541, 0.24),
        ],
    )
    page.guard()
    page.hits.append(hit("是否使用复活道具", 0.50, 0.48))
    with pytest.raises(TaskError, match="弹窗"):
        page.guard()
    monkeypatch.setattr(encounter, "portrait_state", lambda _: (2, (None, True, False, False), ()))
    pixels = page.frame.pixels
    pixels[:] = 0
    assert encounter.return_switch(pixels) is None
    y = encounter.SLOT_Y[3]
    pixels[y + 4 : y + 12, 1757:1762] = (16, 21, 186)
    assert encounter.return_switch(pixels) == 4
