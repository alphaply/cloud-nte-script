"""Timed route, WebUI selections, and the single protected repeat boundary."""

import time
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import cv2
import numpy as np
import pytest

from cloud_nte.game.modules.trackless_realm import encounter, navigation, picker, task, vision
from cloud_nte.game.modules.trackless_realm.config import LAYOUTS, TracklessRealmConfig
from cloud_nte.game.modules.trackless_realm.party import Strategy, solve_parties
from cloud_nte.game.modules.trackless_realm.receipts import journal_path, load_ledger
from cloud_nte.game.modules.trackless_realm.snapshot import LaneInfo
from cloud_nte.planning.routine import RoutineConfig
from cloud_nte.runtime.browser import TaskError
from tests.test_trackless_realm_game import FakeBrowserFlow, frame, game_stub, rows_image
from tests.test_trackless_realm_navigation import MOMENT, PICKER_TABS, cards, label, picker_frame
from tests.test_trackless_realm_planning import PRESETS, PREVIEW, snapshot


def test_defaults_and_old_profile_settings_round_trip():
    cfg = TracklessRealmConfig()
    assert (cfg.route, cfg.start.mode, cfg.team_mode, cfg.buff_mode) == (
        "limited",
        "first_incomplete",
        "game",
        "skip",
    )
    assert cfg.max_attempts == 1 and cfg.stop_after == "route" and cfg.prefer_owned
    assert (
        cfg.max_stations == 12
        and cfg.max_minutes == 60
        and not any(cfg.policy.model_dump().values())
    )
    assert "retest_full_star" not in cfg.model_dump()
    assert TracklessRealmConfig(route="permanent").max_stations == 10
    assert cfg.team("up").mode == "keep"
    old = TracklessRealmConfig.model_validate(
        {
            "route": "permanent",
            "lanes": {"down": {"team": {"mode": "preset", "preset": 5}, "buff": {"mode": "smart"}}},
            "policy": {"extra_retries_per_lane": 3},
        }
    )
    assert (old.team_mode, old.buff_mode, old.max_attempts) == ("custom", "preferences", 2)
    old.team_mode = "game"
    old.buff_mode = "skip"
    assert TracklessRealmConfig.model_validate_json(old.model_dump_json()) == old
    assert old.team("down").mode == "keep" and old.lanes.down.team.preset == 5


def test_timed_guide_uses_card_countdown_instead_of_first_non_permanent_label():
    # An additional non-timed card is not evidence of this period.
    hits = [*cards(), label("晨风环线", 301, 545)]
    found = navigation.guide_card(vision.Scan(frame(), hits), "limited", now=MOMENT)
    assert found and found.name == "缄默环线" and found.button == (1727 / 1920, 466 / 1080)
    shifted = [*cards()[:4], *(replace(h, y=h.y - 142 / 1080) for h in cards() if h.y * 1080 > 375)]
    first = navigation.guide_card(vision.Scan(frame(), shifted), "limited", now=MOMENT)
    assert first and first.name == found.name and first.button[1] == pytest.approx(324 / 1080)
    assert not navigation.guide_card(vision.Scan(frame(), cards()[:-1]), "limited", now=MOMENT)
    assert vision.route_period("晴空环线", "012天9小时", MOMENT) == vision.route_period(
        "晴空环线", "12天9小时", MOMENT
    )


def map_screen(stars, seq=1):
    pixels = frame(seq=seq)
    hits = [
        label("轨外之境", 180, 62),
        label("全日路线", 90, 155),
        label("节理环线", 122, 272),
        label("特别路线", 88, 353),
        label("12天7小时", 118, 398),
        label("冬雪环线", 121, 471),
        label(f"{sum(stars)}/36", 1732, 215),
    ]
    for i, n in enumerate(stars):
        y = 286 + 150 * i
        hits.append(label(f"{i + 1:02d}", 1714, y))
        for k, x in enumerate((1647, 1703, 1759)):
            cv2.circle(
                pixels.pixels, (x, y + 81), 11, (30, 180, 240) if k < n else (80, 80, 80), -1
            )
    return vision.Scan(pixels, hits)


@pytest.mark.parametrize(
    "mode,opted,target", [("preview", False, 2), ("station", False, 2), ("station", True, 2)]
)
async def test_special_selects_lowest_eligible_ticket_and_saves_protected_ones(
    tmp_path, monkeypatch, mode, opted, target
):
    game = game_stub(tmp_path)
    nav = navigation.RealmNavigator(
        game, TracklessRealmConfig(stop_after=mode, policy={"allow_record_overwrite": opted})
    )
    s = map_screen([3, 2, 0, 0])
    nav.total = (5, 36)
    nav.route_name = nav._route(s)[0]
    assert nav.route_name == "冬雪环线"
    nav.observe = AsyncMock(side_effect=[s, map_screen([3, 2, 0, 0], 2)])
    monkeypatch.setattr(navigation.asyncio, "sleep", AsyncMock())
    ticket = await nav.select()
    assert ticket.number == target
    assert nav.protected == {1: 3}
    game.tap.assert_awaited_once_with(ticket.x, ticket.y)
    s.hits.pop(4)
    assert nav._route(s, guided="冬雪环线")[0] == "冬雪环线"
    with pytest.raises(TaskError, match="目标环线"):
        nav._route(s, guided="别的环线")
    with pytest.raises(TaskError, match="目标环线"):
        nav._route(s)


def test_terminal_rows_follow_label_and_weakness_not_slot_or_station_number():
    hits = [
        label("开始挑战", 1686, 988),
        label("终点站", 241, 258),
        label("12", 142, 262),
        label("冬雪环线", 267, 175),
    ]
    pixels = frame()
    for lane, y, t, benefit in zip(
        "上中下",
        (245, 465, 682),
        ("00：37", "01:：56", "00:44"),
        ("万象交辉", "众生回唱", "万籁终焉"),
    ):
        hits.extend(
            [
                label(lane + "行线", 746, y),
                label("怪物弱点", 890, y),
                label("通关用时" + t, 1611, y),
                label(benefit, 740, y + 152),
            ]
        )
        cv2.circle(pixels.pixels, (1484, y + 109), 26, (237, 222, 90), -1)
    prep = navigation.prepared(vision.Scan(pixels, hits))
    assert prep.terminal and prep.number == 12 and prep.supply_station
    assert [r.lane for r in prep.rows] == ["up", "middle", "down"]
    info = [vision.lane_info(r, hits, pixels.pixels) for r in prep.rows]
    assert [i.record_seconds for i in info] == [37, 116, 44]
    assert [i.resonance for i in info] == [["万象交辉"], ["众生回唱"], ["万籁终焉"]]
    assert all(i.supply_slot == "occupied" for i in info)
    assert navigation.prepared(vision.Scan(pixels, [h for h in hits if h.text != "中行线"])) is None


def test_ordinary_buff_does_not_hide_a_team_and_weaknesses_are_row_local():
    im = rows_image([619])
    cv2.circle(im, (1616, 793), 28, (216, 212, 90), -1)
    cv2.circle(im, (743, 649), 11, (255, 143, 50), -1)
    hits = [
        label("上行线", 765, 545),
        label("下行线", 780, 720),
        label("怪物弱点", 768, 604),
        label("怪物弱点", 768, 778),
        label("万籁终焉", 344, 584),
    ]
    rows = vision.formation_rows(im, hits)
    assert [(r.lane, r.supply_slot) for r in rows] == [("up", "empty"), ("down", "occupied")]
    assert vision.lane_info(rows[0], hits, im).weaknesses == ["魂"]
    assert vision.lane_info(rows[1], hits, im).weaknesses == []
    assert all(vision.lane_info(r, hits, im).resonance == ["万籁终焉"] for r in rows)


def test_direct_mode_identifies_a_saved_mix_of_presets_without_rearranging_slots():
    rows = picker.read_rows(vision.Scan(frame(picker_frame(0)), PICKER_TABS), set(range(1, 7)))
    faces = {k: v.faces for k, v in rows.items()}
    actual = [faces[3][0], faces[3][1], faces[1][3], faces[3][2]]
    presets = snapshot(1).presets
    members = picker.identify_party(actual, presets, faces)
    assert members == ["角色30", "角色31", "角色13", "角色32"]
    assert picker.identify_party([*actual[:3], actual[1]], presets, faces) is None
    assert picker.identify_party(actual, presets, {1: faces[1]}) is None
    config = TracklessRealmConfig(
        team_mode="game",
        lanes={"up": {"team": {"mode": "preset", "preset": 1}}},
        team_pool={"exclude": members},
    )
    view = snapshot(1, info={"up": {"current": members}})
    solution = solve_parties(config, view)
    assert solution.teams["up"].members == members and not solution.apply_order
    assert solution.teams["up"].verification == "current" and solution.teams["up"].preset is None
    assert not solve_parties(config, snapshot(1)).teams


def test_auto_avoids_circular_member_stealing_even_if_the_swap_scores_higher():
    a, b, c = [p["members"] for p in PRESETS[:3]]
    view = snapshot(
        2, info={"up": {"current": a}, "down": {"current": b}}, confirmed_presets=[1, 2, 3]
    )
    cfg = TracklessRealmConfig(
        team_mode="custom",
        team_pool={"presets": [1, 2, 3]},
        lanes={
            "up": {"team": {"mode": "auto", "prefer": b}},
            "down": {"team": {"mode": "auto", "prefer": a}},
        },
    )
    result = solve_parties(cfg, view)
    assert not result.conflicts and any("安全套用" in text for text in result.warnings)
    assert len(result.apply_order) == 2
    first, second = result.apply_order
    assert result.teams[first].members == c
    assert result.teams[second].members == view.lane_info(first).current
    assert sum(t.score for t in result.teams.values()) == 32


def test_unidentified_occupied_slots_are_not_treated_as_an_empty_line():
    image = rows_image([619, 793])
    for i in (0, 2):
        cv2.circle(image, (picker.PARTY_X[i], 793), 54, (35, 80, 240), 6)
    screen = vision.Scan(frame(image), [label("开始挑战", 1610, 978), label("第1站", 704, 199)])
    nav = navigation.RealmNavigator(None, TracklessRealmConfig(team_mode="custom"))
    info = nav._read_rows(screen, navigation.prepared(screen))
    assert info["down"].occupied_slots == [1, 3] and info["down"].current is None
    assert not info["up"].occupied_slots
    view = snapshot(2, info=info, confirmed_presets=[1, 2])
    cfg = TracklessRealmConfig(
        team_mode="custom",
        lanes={
            "up": {"team": {"mode": "preset", "preset": 1}},
            "down": {"team": {"mode": "preset", "preset": 2}},
        },
    )
    result = solve_parties(cfg, view)
    assert not result.conflicts and result.apply_order == ["down", "up"]
    view.info["up"].occupied_slots = [1]
    result = solve_parties(cfg, view)
    assert not result.apply_order and "跨路抢人" in result.conflicts[0]


@pytest.mark.parametrize("count", [1, 2, 3])
async def test_direct_mode_does_not_select_preset_or_enter_supply_station(
    tmp_path, monkeypatch, count
):
    flow = FakeBrowserFlow(count)
    flow.view.supply_station = True
    for i, lane in enumerate(flow.view.lanes):
        flow.view.info[lane] = LaneInfo(current=flow.view.presets[i].members)
    cfg = RoutineConfig(
        trackless_realm={
            "route": "permanent",
            "stop_after": "station",
            "team_mode": "game",
            "buff_mode": "skip",
            "lanes": {
                "up": {
                    "team": {"mode": "preset", "preset": 3},
                    "buff": {"mode": "specific", "selected": "原质盈涌", "on_miss": "pause"},
                }
            },
        }
    )
    fight = AsyncMock(return_value=encounter.LaneResult(2, 305, 15.1))
    monkeypatch.setattr(task, "fight_lane", fight)
    result = await task.RealmTask(
        game_stub(tmp_path), cfg, flow, Strategy(), time.monotonic() + 1500
    ).run()
    assert result.verified and flow.events == [
        "enter",
        "select",
        "prepare",
        "challenge",
        "return",
    ]
    assert [c.args[5].members for c in fight.await_args_list] == [
        x.members for x in flow.view.presets[:count]
    ]
    assert result.details["feathers_spent"] == 0 and result.details["open_lanes"] == list(
        LAYOUTS[count - 1]
    )


def test_user_locks_preview_mismatches_and_order_to_release_members_first(client):
    first, second, third = [x["members"] for x in PRESETS[:3]]
    view = snapshot(
        2, confirmed_presets=[1, 2, 3], info={"up": {"current": first}, "down": {"current": second}}
    )
    config = {
        "route": "permanent",
        "team_mode": "custom",
        "lanes": {
            "up": {"team": {"mode": "manual", "members": second, "preferred_main_dps": second[2]}},
            "down": {"team": {"mode": "preset", "preset": 3}},
            "middle": {"team": {"mode": "preset", "preset": 1}},
        },
    }
    payload = {"config": config, "snapshot": view.model_dump(mode="json")}
    response = client.post(PREVIEW, json=payload)
    assert response.status_code == 200, response.text
    plan = response.json()["parties"]
    assert plan["apply_order"] == ["down", "up"] and not plan["conflicts"]
    assert plan["teams"]["up"]["main"] == second[2]
    assert plan["teams"]["up"]["mismatched_slots"] == [1, 2, 3, 4]
    assert plan["teams"]["up"]["verification"] == "preset"
    assert plan["teams"]["down"]["members"] == third and "middle" not in plan["teams"]
    config["lanes"]["down"]["team"]["preset"] = 1
    conflict = client.post(PREVIEW, json=payload).json()
    assert "抽走" in conflict["conflicts"][0] and conflict["parties"]["apply_order"] == []
    config["lanes"]["down"]["team"]["preset"] = 2
    assert "下行与上行角色冲突" in client.post(PREVIEW, json=payload).json()["conflicts"][0]


@pytest.mark.parametrize(
    "lower,final,expected", [(2, 3, "succeeded"), (2, 2, "skipped"), (2, 1, "skipped")]
)
async def test_two_complete_attempts_refresh_preparation_before_repeat(
    tmp_path, monkeypatch, lower, final, expected
):
    flow = FakeBrowserFlow(1)
    flow.view.info["up"] = LaneInfo(current=flow.view.presets[0].members)
    flow.view.route = "limited"
    flow.season = flow.view.season = "本期环线@20270108"
    flow.view.expires_at = int(time.time()) + 3000
    flow.total = (0, 36)
    attempts = iter([lower, final])
    ready = []

    async def finish():
        n = next(attempts)
        old = flow.view.stars
        flow.comparison = SimpleNamespace(result=n) if old else None
        flow.world_verified = True
        flow.view.stars = max(n, old)
        flow.total = (flow.view.stars, 36)
        ready.append(flow.view.stars)
        return flow.view.stars

    flow.finish = finish
    cfg = RoutineConfig(
        trackless_realm={
            "stop_after": "station",
            "max_attempts": 2,
            "policy": {"allow_record_overwrite": True},
        }
    )
    monkeypatch.setattr(
        task, "fight_lane", AsyncMock(return_value=encounter.LaneResult(2, 305, 15.1))
    )
    result = await task.RealmTask(
        game_stub(tmp_path), cfg, flow, Strategy(), time.monotonic() + 2000
    ).run()
    assert result.status == expected and result.verified and result.details["world_verified"]
    assert result.details["record_before"] == 0 and result.details["record_after"] == max(
        lower, final
    )
    assert ready == [lower, max(lower, final)]
    assert flow.events.count("enter") == flow.events.count("challenge") == 2
    assert len(result.details["completed_stations"]) == 1
    assert result.details["attempts"][-1] == dict(
        station=1, attempt=2, stars=final, retained=max(lower, final)
    )
    assert result.details["record_overwritten"] == (final > lower)
    ledger = load_ledger(journal_path(tmp_path, "known", "limited"), "limited").seasons[flow.season]
    assert ledger.snapshot.stars == max(lower, final)
    assert [e.attempt for e in ledger.history if e.stage == "challenge"] == [1, 2]


async def test_requested_second_attempt_does_not_need_a_separate_overwrite_switch(
    tmp_path, monkeypatch
):
    flow = FakeBrowserFlow(1)
    flow.view.info["up"] = LaneInfo(current=flow.view.presets[0].members)

    async def finish():
        flow.world_verified = True
        if flow.view.stars:
            flow.comparison = SimpleNamespace(result=1)
        flow.view.stars = 1
        return 1

    flow.finish = finish
    cfg = RoutineConfig(
        trackless_realm={"route": "permanent", "stop_after": "station", "max_attempts": 2}
    )
    monkeypatch.setattr(
        task, "fight_lane", AsyncMock(return_value=encounter.LaneResult(2, 305, 15.1))
    )
    result = await task.RealmTask(
        game_stub(tmp_path), cfg, flow, Strategy(), time.monotonic() + 1400
    ).run()
    assert result.status == "skipped" and result.verified and "已跳过" in result.message
    assert flow.events.count("challenge") == 2 and not result.details["record_overwritten"]


@pytest.mark.parametrize("stop", ["station", "route"])
async def test_verified_defeat_skips_without_retry_click_or_false_stars(
    tmp_path, monkeypatch, stop
):
    flow = FakeBrowserFlow(2)
    for i, k in enumerate(flow.view.lanes):
        flow.view.info[k] = LaneInfo(current=flow.view.presets[i].members)
    game = game_stub(tmp_path)
    observer = encounter.TracklessObserver(game, station=1, lane="up", solo=False, following="down")
    observer.accept(encounter.BattleReading(1, "up", (1, 2), 320))
    assert observer.accept(None, exit_text="挑战失败 重新挑战") == "waiting"
    assert not observer.gate and not observer.outcome
    with pytest.raises(TaskError, match="未通关") as err:
        observer.accept(None, exit_text="挑战失败 重新挑战")
    fight = AsyncMock(side_effect=err.value)
    monkeypatch.setattr(task, "fight_lane", fight)

    async def wait_return():
        flow.world_verified = True
        flow.events.append("auto_return")
        flow.select = AsyncMock(return_value=None)
        flow.leave_map = AsyncMock(side_effect=lambda: setattr(flow, "world_verified", True))

    flow.return_after_defeat = wait_return
    cfg = RoutineConfig(
        trackless_realm={
            "route": "permanent",
            "stop_after": stop,
            "max_attempts": 2,
            "policy": {"allow_record_overwrite": True},
        }
    )
    result = await task.RealmTask(game, cfg, flow, Strategy(), time.monotonic() + 2000).run()
    assert result.verified and result.status == "skipped" and result.details["world_verified"]
    assert "未通关" in result.message and "全线已满星" not in result.message
    assert result.details["attempts"] == [{"station": 1, "attempt": 1, "defeated_lane": "up"}]
    assert result.details["skipped_stations"] == [1] and flow.events.count("auto_return") == 1
    assert not result.details["completed_stations"] and result.details["record_after"] == 0
    assert flow.events.count("challenge") == 1 and "return" not in flow.events
    assert fight.await_count == 1 and not game.tap.called and not game.press.called
    period = load_ledger(journal_path(tmp_path, "known", "permanent"), "permanent").seasons[
        flow.season
    ]
    assert period.history[-2].stage == "challenge_defeated"
    with pytest.raises(TaskError, match="未核实结算"):
        observer.accept(None, exit_text="重新挑战")


def score_screen(old, new):
    pixels = frame()
    for marks, xs in [(old, (676, 730, 783)), (new, (1639, 1694, 1748))]:
        for j, x in enumerate(xs):
            cv2.circle(
                pixels.pixels, (x, 387), 12, (30, 175, 239) if j < marks else (85, 85, 85), -1
            )
    return vision.Scan(
        pixels,
        [
            label("确认记录", 961, 134),
            label("是否覆盖节理环线第1站的挑战成绩", 962, 246),
            label("原纪录", 600, 388),
            label("新纪录", 1563, 388),
            label("取消", 796, 860),
            label("确认", 1125, 860),
        ],
    )


@pytest.mark.parametrize(
    "old,new,allowed,action",
    [
        (3, 3, True, "cancel"),
        (1, 3, False, "confirm"),
        (1, 3, True, "confirm"),
        (2, 1, True, "cancel"),
        (2, 2, True, "cancel"),
    ],
)
async def test_only_a_verified_improvement_can_be_saved(tmp_path, old, new, allowed, action):
    sc = score_screen(old, new)
    with pytest.raises(TaskError, match="成绩确认"):
        sc.guard()
    prompt = vision.record_prompt(sc)
    game = game_stub(tmp_path)
    nav = navigation.RealmNavigator(
        game,
        TracklessRealmConfig(
            route="permanent", stop_after="station", policy={"allow_record_overwrite": allowed}
        ),
    )
    nav.ticket = vision.Ticket(1, old, 0.8, 0.5)
    nav.route_name = "节理环线"
    if action:
        await nav.resolve_comparison(prompt)
        game.tap.assert_awaited_once_with(*getattr(prompt, action), settle=0.8)
    await nav.resolve_comparison(prompt)
    assert game.tap.await_count == 1
    sc.hits.append(label("支付", 980, 550))
    assert not vision.record_prompt(sc)


def test_pink_hair_needs_the_muted_switch_digit_not_a_dark_background():
    rng = np.random.default_rng(328)
    digits = [np.full((30, 30, 3), v, np.uint8) for v in (58, 22, 147, 55)]
    for i, tile in enumerate(digits):
        for x in (10, 14, 17):
            tile[5:19, x : x + 2] = 166 if i == 2 else 242
        tile[:4] = rng.integers(0, 255, tile[:4].shape, np.uint8)
    tiles = SimpleNamespace(tile=lambda name: digits[int(name[-1]) - 1])
    assert encounter.active_digit(tiles, (0.0, 0.42, 0.29, 0.0)) == 3
    digits[1][:] = 0
    assert encounter.active_digit(tiles, (0.0, 0.42, 0.29, 0.0)) is None


def test_transient_damage_occlusion_cannot_infer_clear_or_extend_the_input_gate(monkeypatch):
    ob = encounter.TracklessObserver(
        SimpleNamespace(), station=1, lane="up", solo=True, following=None
    )
    reading = encounter.read_battle("始发站Lv.43", "怪物波次2/2", "07:50", solo=True)
    assert ob.accept(reading) == "fighting" and not ob.outcome
    ob.hud = SimpleNamespace(health_ratio=0.75)
    monkeypatch.setattr(ob, "matches", lambda _: True)
    ob.verified_at = 80
    tiles = SimpleNamespace(captured_at=80.5)
    assert ob.wave_occluded(tiles, "始发站", "怪物波次14624", "07:49")
    assert not ob.wave_occluded(tiles, "第二站", "怪物波次", "07:49")
    assert not ob.wave_occluded(tiles, "始发站", "怪物波次1/2", "07:49")
    tiles.captured_at = 81.5
    assert not ob.wave_occluded(tiles, "始发站", "怪物波次", "07:49")
    assert ob.verified_at == 80 and not ob.outcome


async def test_resonance_only_dismisses_the_explanation_once(tmp_path, monkeypatch):
    game = game_stub(tmp_path)
    text = [
        label("始发站", 158, 316),
        label("叠锋之律", 714, 430),
        label("今日不再提示", 1140, 688),
        label("点击空白区域关闭", 961, 906),
    ]
    battle = [label("始发站", 160, 318), label("怪物波次1/2", 172, 370), label("10:00", 968, 172)]
    monkeypatch.setattr(
        encounter,
        "scan",
        AsyncMock(
            side_effect=[
                vision.Scan(frame(seq=1), text),
                vision.Scan(frame(seq=2), text),
                vision.Scan(frame(seq=3), battle),
            ]
        ),
    )
    monkeypatch.setattr(encounter.asyncio, "sleep", AsyncMock())
    assert (await encounter.approach(game, 1, "up", solo=True)).seconds == 600
    game.tap.assert_awaited_once_with(1181 / 1920, 853 / 1080, settle=0.5)
    game.press.assert_not_called()


def test_white_star_on_crit_card_is_not_an_empty_supply_slot():
    im = rows_image([793])
    cv2.circle(im, (1616, 619), 49, (95, 20, 230), -1)
    cv2.line(im, (1616, 590), (1616, 634), (246, 246, 246), 5)
    cv2.line(im, (1594, 612), (1638, 612), (246, 246, 246), 5)
    hits = [
        label("上行线", 765, 545),
        label("下行线", 780, 720),
        label("怪物弱点", 768, 604),
        label("怪物弱点", 768, 778),
    ]
    assert [row.supply_slot for row in vision.formation_rows(im, hits)] == ["occupied", "empty"]
