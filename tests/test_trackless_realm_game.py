"""Synthetic 1080p crops and fail-closed station transitions. No game account required."""

import asyncio
import time
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import cv2
import numpy as np
import pytest

from cloud_nte.game.common.visual import GameFrame, TextHit
from cloud_nte.game.modules.trackless_realm import encounter, navigation, task, vision
from cloud_nte.game.modules.trackless_realm.config import LAYOUTS, TracklessRealmConfig
from cloud_nte.game.modules.trackless_realm.party import Strategy
from cloud_nte.game.modules.trackless_realm.receipts import journal_path, load_ledger
from cloud_nte.game.modules.trackless_realm.snapshot import LaneInfo, Preset, RealmSnapshot
from cloud_nte.game.runner import execute_steps
from cloud_nte.planning.plans import ModuleInstance
from cloud_nte.planning.routine import RoutineConfig
from cloud_nte.runtime.browser import TaskError


def hit(text, x=0.5, y=0.5, score=0.96):
    return TextHit(text, score, x, y, 0.05, 0.03)


def frame(pixels=None, seq=41):
    if pixels is None:
        pixels = np.zeros((1080, 1920, 3), dtype=np.uint8)
    return GameFrame(
        pixels, b"", pixels.shape[1], pixels.shape[0], time.monotonic(), video_frames=seq
    )


def rows_image(centers):
    pixels = frame().pixels
    for y in centers:
        cv2.line(pixels, (1591, y), (1641, y), (240, 240, 240), 5)
        cv2.line(pixels, (1616, y - 25), (1616, y + 25), (240, 240, 240), 5)
    return pixels


@pytest.mark.parametrize("centers", [[619], [619, 793], [354, 574, 794], [442, 604, 766]])
@pytest.mark.parametrize("height", [720, 1080, 1440])
def test_dynamic_rows_use_actual_preparation_and_two_anchors(centers, height):
    pixels = cv2.resize(rows_image(centers), (height * 16 // 9, height))
    compressed = cv2.imdecode(cv2.imencode(".jpg", pixels, [cv2.IMWRITE_JPEG_QUALITY, 78])[1], 1)
    screen = vision.Scan(frame(compressed), [hit("第3站", 0.36, 0.19), hit("开始挑战", 0.82, 0.91)])
    assert [row.lane for row in navigation.prepared(screen).rows] == list(LAYOUTS[len(centers) - 1])
    screen.hits.pop()
    assert not navigation.prepared(screen)


def test_ambiguous_rows_do_not_collapse_into_a_solo_or_rearrange_middle():
    assert not vision.formation_rows(rows_image([619, 625]))
    assert not vision.formation_rows(rows_image([619, 794]), [hit("中行线")])
    obscured = rows_image([619])
    obscured[755:833, 800:1450] = 155
    assert not vision.formation_rows(obscured)
    assert not vision.formation_rows(rows_image([354, 794]))


def test_station_reads_marks_from_each_ticket_and_refuses_gaps_or_misaligned_numbers():
    image = frame().pixels
    hits = []
    for number, stars in [(1, 3), (2, 1), (3, 2)]:
        top = 104 + number * 180
        hits.append(hit(f"0{number}", 0.882, top / 1080 + 0.015))
        for i, x in enumerate((1647, 1703, 1759)):
            cv2.circle(image, (x, top + 96), 10, (30, 180, 245) if i < stars else (72, 72, 72), -1)
    tickets = vision.visible_tickets(image, hits, "permanent")
    assert [t.stars for t in tickets.values()] == [3, 1, 2]
    assert vision.choose_station(tickets, "permanent", None).number == 2
    assert vision.choose_station(tickets, "permanent", 3).number == 3
    del tickets[1]
    with pytest.raises(TaskError, match="第 1 站"):
        vision.choose_station(tickets, "permanent", None)
    with pytest.raises(TaskError, match="站号重复"):
        vision.visible_tickets(image, hits + [hits[0]], "permanent")
    assert not vision.read_star_row(image, 1012)


def test_live_rail_footer_is_not_a_zero_stamp_or_a_reason_to_abort_the_route():
    image = rows_image([619])
    hits = []
    for number, y in enumerate((286, 437, 586, 736, 885), 1):
        hits.append(hit(f"{number:02d}", 1714 / 1920, y / 1080))
        for x in (1647, 1703, 1759):
            # The faded fifth ticket is followed by the textured station background.
            color = (35, 195, 230) if number < 5 else (35, 35, 35)
            cv2.circle(image, (x, y + 77), 11, color, -1)
    tickets = vision.visible_tickets(image, hits, "permanent")
    assert {n: ticket.stars for n, ticket in tickets.items()} == dict.fromkeys(range(1, 5), 3)
    assert vision.read_star_row(image, 966) is None
    assert vision.station_number("始发站") == 1


@pytest.mark.parametrize(
    "text,expected",
    [
        ("12 / 30", (12, 30)),
        ("36／36", (36, 36)),
        ("3636", None),
        ("37/36", None),
        ("0/3", None),
        ("1/30 2/36", None),
        ("30/30/36", None),
    ],
)
def test_ticket_header_needs_a_single_complete_fraction(text, expected):
    assert vision.ticket_total(text) == expected


def test_season_partitions_do_not_reuse_names():
    now = datetime(2026, 12, 26, tzinfo=vision.ZONE).timestamp()
    assert vision.route_period("节理环线", "", now) == ("节理环线", None)
    season, expiry = vision.route_period("缄默环线", "2027年1月8日05:00", now)
    assert season == "缄默环线@20270108" and expiry > now
    assert vision.route_period("缄默环线", "剩余12天", now) == ("缄默环线", None)


def test_read_only_supplies_require_status_and_kind_and_dont_guess_ownership():
    card = [hit("核心锚定"), hit("特异激活", 0.55), hit("幽翎羽×200", 0.48)]
    assert not vision.supply_items(card[:1])
    assert not vision.supply_items(card + [hit("幽翎羽×100")])
    parsed = vision.supply_items(card)
    assert parsed[0].price == 200 and not parsed[0].owned
    assert not vision.supply_items([*card, hit("上行装备"), hit("下行装备")])


def test_supply_ownership_never_comes_from_an_unavailable_or_ambiguous_button():
    card = [hit("核心锚定"), hit("特异激活", 0.55)]
    assert not vision.supply_items(card + [hit("上行未装备")])
    assert not vision.supply_items(card + [hit("上行可装备"), hit("已拥有")])
    assert not vision.supply_items(card + [hit("上行装备中"), hit("顷刻裁决")])
    locked = vision.supply_items(card + [hit("下行线已装备"), hit("已锁定")])
    assert locked[0].equipped == "down" and locked[0].locked


def test_portraits_require_all_four_in_same_order():
    rng = np.random.default_rng(7)
    image = rng.integers(0, 255, (1080, 1920, 3), dtype=np.uint8)
    portraits = navigation.portrait_strip(image, (200, 500, 800, 1100), 550)
    assert navigation.same_party(portraits, portraits)
    assert not navigation.same_party(portraits, list(reversed(portraits)))
    assert not navigation.same_party(portraits, portraits[:-1])
    assert not navigation.portrait_strip(np.zeros_like(image), (200, 500, 800, 1100), 550)


def game_stub(tmp_path):
    controls = SimpleNamespace(release=AsyncMock(), hold=AsyncMock(), move_relative=AsyncMock())
    browser = SimpleNamespace(profile=tmp_path, input=controls)
    ctx = SimpleNamespace(
        expected_uid="known",
        combat_party=("old",),
        combat_party_slot=6,
        browser=browser,
        emit=Mock(),
        log=Mock(),
    )
    return SimpleNamespace(
        browser=browser,
        ctx=ctx,
        ensure_map=AsyncMock(),
        press=AsyncMock(),
        tap=AsyncMock(),
        frame=AsyncMock(return_value=frame()),
        texts=AsyncMock(return_value=[]),
    )


@pytest.mark.parametrize(
    "message", ["确定", "消费确认", "是否替换", "覆盖原有记录", "取消", "挑战成绩", "支付"]
)
async def test_unknown_dialog_stops_at_start_with_no_recovery(tmp_path, message):
    game = game_stub(tmp_path)
    game.texts.return_value = [hit(message)]
    game.map_ready = AsyncMock(return_value=False)
    with pytest.raises(TaskError):
        await task.trackless_realm(game, RoutineConfig())
    game.press.assert_not_awaited()
    game.tap.assert_not_awaited()
    game.ensure_map.assert_not_awaited()
    game.browser.input.release.assert_awaited()
    assert game.ctx.combat_party is None


async def test_repeated_stale_frames_and_takeover_are_not_evidence(tmp_path):
    game = game_stub(tmp_path)
    nav = navigation.RealmNavigator(game, TracklessRealmConfig())
    await nav.observe()
    with pytest.raises(TaskError, match="重复"):
        await nav.observe()
    game.frame.return_value.stale = True
    with pytest.raises(TaskError, match="新画面"):
        await nav.observe()
    game.ctx.cancel_requested = lambda: True
    with pytest.raises(TaskError, match="停止"):
        await nav.observe()


async def test_login_conflict_has_priority_over_other_ui(tmp_path):
    game = game_stub(tmp_path)
    game.texts.return_value = [hit("账号已在其他设备登录，此客户端被强制下线")]
    with pytest.raises(TaskError) as err:
        await vision.scan(game)
    assert err.value.status == "waiting_login" and err.value.code == "account_in_use"


def test_observer_requires_wave_timer_and_lane_and_fresh_result():
    assert encounter.read_battle("第3站", "怪物波次1/2", "03:12") is None
    assert encounter.read_battle("第3站上行线", "15/2", "03:12") is None
    assert encounter.read_battle("第3站上行线", "波次1/2", "03:82") is None
    reading = encounter.read_battle("第3站上行线", "怪物波次1/2", "03:12")
    assert reading and reading.seconds == 192
    observer = encounter.TracklessObserver(
        SimpleNamespace(), station=3, lane="up", solo=True, following=None
    )
    assert observer.accept(reading) == "fighting"
    observer.accept(None, exit_text="挑战成功")
    assert not observer.outcome
    observer.accept(encounter.read_battle("第3站", "怪物波次2/2", "02:34", solo=True))
    observer.accept(None, exit_text="挑战成功")
    assert not observer.outcome
    observer.accept(None, exit_text="挑战成功")
    assert observer.outcome == "cleared"


def test_unexpected_lane_or_wave_regression_is_not_completion():
    observer = encounter.TracklessObserver(
        SimpleNamespace(), station=3, lane="up", solo=False, following="down"
    )
    observer.accept(encounter.BattleReading(3, "up", (1, 3), 50))
    observer.accept(encounter.BattleReading(3, "up", (0, 3), 45))
    assert observer.last_wave == (1, 3)
    observer.accept(encounter.BattleReading(3, "down", (0, 3), 42))
    assert not observer.outcome
    observer.accept(encounter.BattleReading(3, "up", (3, 3), 30))
    for _ in range(2):
        observer.accept(encounter.BattleReading(3, "down", (0, 2), 29))
    assert observer.outcome == "cleared"


def test_ambiguous_title_needs_both_guide_geometry_and_visible_glyph():
    page = frame()
    header = hit("绒默环线", 301 / 1920, 411 / 1080)
    assert vision.guide_label(page, header) is None
    glyph = page.pixels[395:427, 247:276]
    glyph[[8, 12, 16, 22], 16:20] = 158
    glyph[9:18, 13:15] = glyph[9:18, 21:23] = 154
    assert vision.guide_label(page, header).text == "缄默环线"
    assert vision.guide_label(page, hit("默环线")) is None
    assert vision.guide_label(page, hit("星海环线")).text == "星海环线"
    glyph[19, 16:20] = 166
    assert vision.guide_label(page, header) is None


async def test_supply_inventory_waits_for_two_stable_frames_and_no_second_click(
    tmp_path, monkeypatch
):
    game = game_stub(tmp_path)
    nav = navigation.RealmNavigator(
        game, TracklessRealmConfig(route="permanent", buff_mode="preferences")
    )
    nav.prep = navigation.Preparation(1, [vision.Row("up", 0.57)], (0.91, 0.89), True)
    monkeypatch.setattr(navigation, "prepared", lambda screen: nav.prep)
    monkeypatch.setattr(navigation.asyncio, "sleep", AsyncMock())
    title = hit("异境补给站", 0.13, 0.08)
    card = [hit("核心锚定"), hit("特异激活", 0.55), hit("上行装备", 0.48)]
    game.frame.side_effect = [frame(seq=i) for i in range(4)]
    game.texts.side_effect = [
        [hit("异境补给站", 0.86, 0.7)],
        [title, *card, hit("幽翎羽×1", 0.75, 0.05)],
        *[[title, *card, hit("幽翎羽×150", 0.75, 0.05)]] * 2,
    ]
    view = await nav.inspect_supplies(FakeBrowserFlow(count=1, terminal=True).view)
    assert view.feathers == 150 and view.supplies[0].equipped == "up"
    assert game.frame.await_count == 4
    game.tap.assert_awaited_once_with(0.86, 0.7)
    game.press.assert_not_called()
    with pytest.raises(TaskError, match="归属不唯一"):
        navigation.supply_panel(vision.Scan(frame(), [title, *card, *card]))
    assert not navigation.supply_panel(vision.Scan(frame(), card))
    assert navigation.supply_panel(
        vision.Scan(frame(), [title, hit("幽翎羽×123456", 0.75, 0.06)])
    ) == ([], None)


def trigger(seq, x=None):
    screen = vision.Scan(
        frame(seq=seq), [hit("第1站上行线", 0.1, 0.26), hit("挑战区域", 0.11, 0.35)]
    )
    if x is not None:
        points = np.array([[x, 420], [x + 20, 440], [x, 460], [x - 20, 440]], dtype=np.int32)
        cv2.fillConvexPoly(screen.frame.pixels, points, (240, 234, 2))
    return screen


async def test_approach_requires_expected_lane_and_fresh_markers(tmp_path, monkeypatch):
    game = game_stub(tmp_path)
    assert encounter.at_trigger(trigger(1), 1, "up")
    assert not encounter.at_trigger(trigger(1), 1, "down")
    assert not encounter.at_trigger(trigger(1), 2, "up")
    monkeypatch.setattr(encounter.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(
        encounter,
        "scan",
        AsyncMock(side_effect=[trigger(2, 1420), trigger(3, 960), trigger(3, 960)]),
    )
    with pytest.raises(TaskError, match="画面未推进"):
        await encounter.approach(game, 1, "up", solo=False)
    game.browser.input.move_relative.assert_awaited_once_with(110, 0)
    game.browser.input.hold.assert_awaited_once_with("w", 1.3)


async def test_approach_will_not_move_blindly_without_a_unique_marker(tmp_path, monkeypatch):
    game = game_stub(tmp_path)
    monkeypatch.setattr(encounter.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(encounter, "scan", AsyncMock(side_effect=[trigger(i) for i in range(5)]))
    with pytest.raises(TaskError, match="停止移动"):
        await encounter.approach(game, 1, "up", solo=False)
    assert game.browser.input.move_relative.await_count == 4
    game.browser.input.hold.assert_not_called()


async def test_shared_fight_runs_real_observer_status_and_cleans_party(tmp_path, monkeypatch):
    """Only video/OCR are doubled. Exercise the public combat entry and cleanup."""
    game = game_stub(tmp_path)
    game.capture_evidence = AsyncMock()
    config = RoutineConfig(
        trackless_realm={"route": "permanent", "team_mode": "custom"}, combat={"auto_dodge": False}
    )
    squad = task.solve_parties(config.trackless_realm, FakeBrowserFlow(1).view).teams["up"]
    labels = [hit("第1站", 0.1, 0.26), hit("怪物波次0/1", 0.12, 0.33), hit("01:30", 0.5, 0.13)]
    game.frame.side_effect = [frame(seq=i) for i in range(4)]
    game.texts.side_effect = [labels, labels, [hit("挑战成功")], [hit("挑战成功")]]
    signals = {"rail_title": "第1站", "rail_wave": "怪物波次1/1", "rail_timer": "01:29"}

    tiles = {k: np.zeros((64, 360, 3), dtype=np.uint8) for k in signals}
    labels_by_tile = {id(tiles[k]): text for k, text in signals.items()}

    async def get_tiles(observer):
        for i in (1, 2):
            observer.latest = SimpleNamespace(
                frame_id=i, captured_at=time.monotonic(), source="video_tiles", tile=tiles.get
            )
            while not (observer.exit_signal if i == 1 else observer.outcome):
                await asyncio.sleep(0.005)

    async def ocr(observer, pixels):
        return {"texts": [labels_by_tile[id(pixels)]], "scores": [0.99]}

    monkeypatch.setattr(encounter.TracklessObserver, "_produce", get_tiles)
    monkeypatch.setattr(encounter.TracklessObserver, "read_pixels", ocr)
    wave = await asyncio.wait_for(
        encounter.fight_lane(
            game, config.combat, Strategy(), 1, "up", squad, solo=True, following=None
        ),
        timeout=3,
    )
    assert wave.waves == 1 and wave.seconds_left == 89 and game.frame.await_count == 4
    assert game.ctx.combat_party is game.ctx.combat_party_slot is None
    game.capture_evidence.assert_awaited_once_with("trackless_1_up_cleared")
    game.browser.input.hold.assert_not_called()
    game.tap.assert_not_called()


def test_exit_requires_speaker_and_companion_evidence(monkeypatch):
    monkeypatch.setattr(
        encounter, "interaction_key_visible", lambda frame, ready_row: ready_row == 0.53
    )
    end = hit("结束行程", 0.82, 0.69)
    assert encounter.exit_npc(vision.Scan(frame(), [end])) is None
    assert encounter.exit_npc(vision.Scan(frame(), [hit("浮游小姐", 0.66, 0.47)])) is None
    npc = hit("浮游小姐", 0.66, 0.53)
    assert encounter.exit_npc(vision.Scan(frame(), [npc])) == ("prompt", npc)
    assert encounter.exit_npc(vision.Scan(frame(), [npc, end])) == ("dialog", end)


class FakeBrowserFlow:
    def __init__(self, count=2, *, stars=0, steal=False, terminal=False):
        self.view = RealmSnapshot(
            route="permanent",
            season="节理环线",
            station=1,
            stars=stars,
            lanes=list(LAYOUTS[count - 1]),
            supply_station=terminal,
            terminal=terminal,
            presets=[
                Preset(slot=i, members=[f"角色{i}{j}" for j in range(4)]) for i in range(1, 4)
            ],
            confirmed_presets=[1, 2, 3],
        )
        self.events = []
        self.total = (stars, 30)
        self.season = self.view.season
        self.world_verified = False
        self.last_frame = 10
        self.steal = steal

    async def enter(self):
        self.world_verified = False
        self.events.append("enter")

    async def select(self, requested):
        self.events.append("select")
        return vision.Ticket(self.view.station, self.view.stars, 0.9, 0.5)

    async def preparation(self):
        self.events.append("prepare")
        return self.view.model_copy(deep=True)

    async def inspect_supplies(self, view):
        self.events.append("supplies")
        return view

    async def apply_preset(self, lane, slot, *, before_submit):
        before_submit()
        self.events.append(("apply", lane))
        self.view.info[lane] = LaneInfo(current=self.view.presets[slot - 1].members)
        if lane == "down" and self.steal:
            self.view.info["up"].current = None
        return self.view.model_copy(deep=True)

    async def start(self, expected, *, before_submit):
        assert expected == self.view
        before_submit()
        self.events.append("challenge")

    async def finish(self):
        self.events.append("return")
        self.world_verified = True
        return 3


@pytest.mark.parametrize("count", [1, 2, 3])
async def test_preview_stops_before_any_changes_even_with_explicit_policy(tmp_path, count):
    flow = FakeBrowserFlow(count, terminal=True)
    game = game_stub(tmp_path)
    config = RoutineConfig(
        trackless_realm={
            "route": "permanent",
            "team_mode": "custom",
            "stop_after": "preview",
            "policy": {
                "claim": True,
                "allow_record_overwrite": True,
                "exchange": True,
                "allow_replace": True,
                "feather_budget": 600,
            },
        }
    )
    result = await task.RealmTask(game, config, flow, Strategy(), time.monotonic() + 1200).run()
    assert result.verified and result.details["open_lanes"] == list(LAYOUTS[count - 1])
    assert flow.events == ["enter", "select", "prepare"]
    assert not result.details["claim_submitted"] and not result.details["feathers_spent"]
    assert not result.details["record_overwritten"]


@pytest.mark.parametrize("count", [1, 2, 3])
async def test_station_starts_only_after_all_team_checks_and_resets_between_lanes(
    tmp_path, monkeypatch, count
):
    game = game_stub(tmp_path)
    flow = FakeBrowserFlow(count)
    config = RoutineConfig(
        trackless_realm={"route": "permanent", "team_mode": "custom", "stop_after": "station"}
    )
    monkeypatch.setattr(task, "RealmNavigator", lambda *args: flow)
    monkeypatch.setattr(encounter, "approach", AsyncMock())
    observers, planners = [], []

    async def fight(
        game,
        settings,
        *,
        observer,
        advance,
        planner,
        progress_reader,
        strict_party_read,
        evidence_prefix,
    ):
        assert not advance and strict_party_read and callable(progress_reader)
        assert game.ctx.combat_party == tuple(flow.view.lane_info(observer.lane).current)
        observers.append(observer)
        planners.append(planner)
        flow.events.append(("battle", observer.lane))
        observer.outcome = "cleared"
        observer.last_wave = (2, 2)
        return {"cleared": True}

    monkeypatch.setattr(encounter.continuous_combat, "fight", fight)
    result = await task.trackless_realm(game, config)
    assert result.status == "succeeded" and result.details["world_verified"]
    assert flow.events == [
        "enter",
        "select",
        "prepare",
        *[("apply", lane) for lane in flow.view.lanes],
        "prepare",
        "challenge",
        *[("battle", lane) for lane in flow.view.lanes],
        "return",
    ]
    assert game.ctx.combat_party is game.ctx.combat_party_slot is None
    assert len(set(map(id, observers))) == len(set(map(id, planners))) == count
    assert game.browser.input.release.await_count >= count * 2
    period = load_ledger(journal_path(tmp_path, "known", "permanent"), "permanent").seasons[
        "节理环线"
    ]
    assert period.history[-1].record_after == 3
    assert period.snapshot.stars == 3 and period.history[-1].record_before == 0
    assert period.snapshot.info == flow.view.info


@pytest.mark.parametrize("mismatch", [False, True])
async def test_return_checks_new_station_marks_against_total_without_opening_station(
    tmp_path, monkeypatch, mismatch
):
    game = game_stub(tmp_path)
    game.map_ready = AsyncMock(return_value=True)
    nav = navigation.RealmNavigator(
        game, TracklessRealmConfig(route="permanent", team_mode="custom", stop_after="station")
    )
    nav.total = (3, 30)
    nav.ticket = vision.Ticket(2, 0, 0.91, 0.49)
    nav.route_name = nav.season = "节理环线"
    title = [hit("浮游小姐", 0.46, 0.74), hit("结束行程", 0.83, 0.68)]
    count = 5 if mismatch else 6
    tickets = [hit("节理环线", 0.16, 0.24), hit(f"{count}/30", 0.92, 0.18), hit("02", 0.88, 0.30)]
    pixels = frame().pixels
    for x in (1647, 1703, 1759):
        cv2.circle(pixels, (x, 404), 11, (30, 180, 245), -1)
    game.frame.side_effect = [frame(pixels, seq=i) for i in range(16)]
    game.texts.side_effect = [title, title, [], [], *[tickets] * 6, []]
    monkeypatch.setattr(navigation.asyncio, "sleep", AsyncMock())
    assert await nav.finish() == 3 and nav.world_verified
    assert [c.args for c in game.tap.await_args_list] == [(0.83, 0.68), (0.958, 0.055)]
    game.press.assert_not_called()


@pytest.mark.parametrize("stars", [2, 3])
async def test_route_rechecks_station_and_layout_and_continues_after_partial_marks(
    tmp_path, monkeypatch, stars
):
    flow = FakeBrowserFlow(1)
    game = game_stub(tmp_path)
    requested = []

    async def select(station):
        requested.append(station)
        if station == 2:
            flow.view = FakeBrowserFlow(2).view.model_copy(update={"station": 2})
        return vision.Ticket(station, 0, 0.9, 0.47)

    async def leave():
        flow.world_verified = True
        return stars

    flow.select, flow.finish = select, leave
    monkeypatch.setattr(task, "RealmNavigator", lambda *args: flow)
    fight = AsyncMock(return_value=encounter.LaneResult(2, 312, 13.5))
    monkeypatch.setattr(task, "fight_lane", fight)
    routine = RoutineConfig(
        trackless_realm={
            "route": "permanent",
            "team_mode": "custom",
            "start": {"mode": "station", "station": 1},
            "stop_after": "route",
            "max_stations": 2,
        }
    )
    result = await task.trackless_realm(game, routine)
    assert result.status == ("succeeded" if stars == 3 else "skipped")
    assert requested == [1, 2]
    assert result.details["skipped_stations"] == ([] if stars == 3 else [1, 2])
    assert result.details["stations_cleared"] == len(requested)
    assert result.details["completed_stations"] == [
        {"station": n, "stars": stars} for n in requested
    ]
    assert [c.args[4] for c in fight.await_args_list] == ["up", "up", "down"]
    assert result.details["world_verified"] and result.verified


async def test_time_limit_during_challenge_keeps_only_diagnostics(tmp_path, monkeypatch):
    game = game_stub(tmp_path)
    flow = FakeBrowserFlow(1)
    monkeypatch.setattr(task, "RealmNavigator", lambda *args: flow)
    monkeypatch.setattr(task, "fight_lane", AsyncMock(side_effect=TimeoutError()))
    with pytest.raises(TaskError, match="时长上限") as exc:
        await task.trackless_realm(
            game,
            RoutineConfig(
                trackless_realm={
                    "route": "permanent",
                    "team_mode": "custom",
                    "stop_after": "station",
                }
            ),
        )
    assert "pending_action" not in exc.value.details
    journal = load_ledger(journal_path(tmp_path, "known", "permanent"), "permanent").seasons[
        "节理环线"
    ]
    assert "challenge" in {r.stage for r in journal.history}
    assert journal.history[-1].stop_reason == "trackless_timeout"
    assert not flow.world_verified and "return" not in flow.events
    game.browser.input.release.assert_awaited()


async def test_last_line_stealing_prior_character_stops_before_start(tmp_path, monkeypatch):
    game = game_stub(tmp_path)
    flow = FakeBrowserFlow(steal=True)
    monkeypatch.setattr(task, "RealmNavigator", lambda *args: flow)
    with pytest.raises(TaskError, match="抽走"):
        await task.trackless_realm(
            game,
            RoutineConfig(
                trackless_realm={
                    "route": "permanent",
                    "team_mode": "custom",
                    "stop_after": "station",
                }
            ),
        )
    assert "challenge" not in flow.events
    game.ensure_map.assert_not_awaited()


async def test_preview_is_guarded_at_the_input_boundary_too(tmp_path):
    game = game_stub(tmp_path)
    nav = navigation.RealmNavigator(game, TracklessRealmConfig(stop_after="preview"))
    commit = Mock()
    with pytest.raises(TaskError, match="不能套用"):
        await nav.apply_preset("up", 1, before_submit=commit)
    with pytest.raises(TaskError, match="不能开战"):
        await nav.start(FakeBrowserFlow(1).view, before_submit=commit)
    commit.assert_not_called()
    game.tap.assert_not_awaited()


async def test_unreadable_picker_before_submit_does_not_create_false_pending(tmp_path, monkeypatch):
    game = game_stub(tmp_path)
    flow = FakeBrowserFlow(1)
    flow.apply_preset = AsyncMock(side_effect=TaskError("trackless_preset", "预设不清"))
    monkeypatch.setattr(task, "RealmNavigator", lambda *args: flow)
    with pytest.raises(TaskError, match="预设不清"):
        await task.trackless_realm(
            game,
            RoutineConfig(
                trackless_realm={
                    "route": "permanent",
                    "team_mode": "custom",
                    "stop_after": "station",
                }
            ),
        )
    period = load_ledger(journal_path(tmp_path, "known", "permanent"), "permanent").seasons[
        "节理环线"
    ]
    assert not any(event.stage == "apply_preset" for event in period.history)


async def test_later_unreadable_preset_blocks_all_writes(tmp_path):
    flow = FakeBrowserFlow(3)
    flow.view.confirmed_presets = [1, 2]
    config = RoutineConfig(
        trackless_realm={"route": "permanent", "team_mode": "custom", "stop_after": "station"}
    )
    result = await task.RealmTask(
        game_stub(tmp_path), config, flow, Strategy(), time.monotonic() + 1200
    ).run()
    assert result.status == "partial" and "所有行均未套用" in result.message
    assert flow.events == ["enter", "select", "prepare"]


@pytest.mark.parametrize("changed", [True, False])
async def test_launch_validates_every_portrait_in_the_launch_frame(tmp_path, changed):
    game = game_stub(tmp_path)
    nav = navigation.RealmNavigator(
        game, TracklessRealmConfig(route="permanent", team_mode="custom", stop_after="station")
    )
    flow = FakeBrowserFlow(2)
    pixels = rows_image([619, 793])
    rng = np.random.default_rng(33)
    nav.presets = flow.view.presets
    for lane, slot, y in (("up", 1, 619), ("down", 2, 793)):
        pixels[y - 40 : y + 40, 900:1450] = rng.integers(0, 255, (80, 550, 3), dtype=np.uint8)
        nav.portraits[slot] = navigation.portrait_strip(pixels, (967, 1102, 1243, 1378), y)
        flow.view.info[lane] = LaneInfo(current=nav.presets[slot - 1].members)
    game.frame.return_value = frame(pixels)
    game.texts.return_value = [hit("第1站", 0.36, 0.19), hit("开始挑战", 0.82, 0.91)]
    nav.prep = navigation.prepared(vision.Scan(game.frame.return_value, game.texts.return_value))
    commit = Mock()
    if changed:
        pixels[579:659, 930:1002] = 0
        with pytest.raises(TaskError, match="队伍或成绩"):
            await nav.start(flow.view, before_submit=commit)
        game.tap.assert_not_awaited()
        commit.assert_not_called()
    else:
        await nav.start(flow.view, before_submit=commit)
        commit.assert_called_once()
        game.tap.assert_awaited_once_with(0.82, 0.91, settle=1)


@pytest.mark.parametrize("stars,minutes,terminal", [(3, 20, False), (0, 2, False), (3, 20, True)])
async def test_no_mutations_when_full_or_out_of_time(tmp_path, stars, minutes, terminal):
    flow = FakeBrowserFlow(stars=stars, terminal=terminal)
    config = RoutineConfig(
        trackless_realm={
            "route": "permanent",
            "team_mode": "custom",
            "stop_after": "station",
            "max_minutes": minutes,
        }
    )
    result = await task.RealmTask(
        game_stub(tmp_path), config, flow, Strategy(), time.monotonic() + minutes * 60
    ).run()
    assert result.status == ("skipped" if stars else "partial") and "challenge" not in flow.events
    assert not any(isinstance(event, tuple) for event in flow.events)


async def test_combat_cancellation_clears_party_without_blocking_a_fresh_challenge(
    tmp_path, monkeypatch
):
    game = game_stub(tmp_path)
    flow = FakeBrowserFlow(1)
    monkeypatch.setattr(task, "RealmNavigator", lambda *args: flow)
    monkeypatch.setattr(encounter, "approach", AsyncMock())
    monkeypatch.setattr(
        encounter.continuous_combat, "fight", AsyncMock(side_effect=asyncio.CancelledError)
    )
    config = RoutineConfig(
        trackless_realm={"route": "permanent", "team_mode": "custom", "stop_after": "station"}
    )
    with pytest.raises(asyncio.CancelledError):
        await task.trackless_realm(game, config)
    assert game.ctx.combat_party is None
    monkeypatch.setattr(
        task, "fight_lane", AsyncMock(return_value=encounter.LaneResult(1, 234, 50))
    )
    result = await task.trackless_realm(game, config)
    assert result.status == "succeeded" and "pending_action" not in result.details
    assert flow.events.count("challenge") == 2


async def test_console_action_cannot_import_write_authority(tmp_path, monkeypatch):
    from cloud_nte.game.common.results import complete
    from cloud_nte.game.inspection import actions

    monkeypatch.setattr("importlib.reload", lambda module: module)
    monkeypatch.setattr(actions, "preflight_reload", Mock())
    run = AsyncMock(return_value=complete("仅预演"))
    monkeypatch.setattr(task, "trackless_realm", run)
    command = {
        "collect_samples": "true",
        "trackless_realm": {
            "route": "limited",
            "stop_after": "route",
            "lanes": {"down": {"buff": {"activate": True}}},
            "policy": {
                "claim": True,
                "allow_replace": True,
                "exchange": True,
                "feather_budget": 500,
                "allow_record_overwrite": True,
            },
        },
    }
    result = await actions.trackless_realm_preview(game_stub(tmp_path), command)
    config = run.await_args.args[1].trackless_realm
    assert result["verified"] and config.route == "limited"
    assert config.stop_after == "preview" and not any(config.policy.model_dump().values())
    assert not config.lanes.down.buff.activate and not run.await_args.kwargs["collect_samples"]
    assert command["trackless_realm"]["lanes"]["down"]["buff"]["activate"] is True


async def test_runner_does_not_press_escape_or_continue_after_preview(tmp_path, monkeypatch):
    game = game_stub(tmp_path)
    flow = FakeBrowserFlow(1)
    monkeypatch.setattr(task, "RealmNavigator", lambda *args: flow)
    modules = [
        ModuleInstance(
            kind="trackless_realm",
            params={
                "trackless_realm": {
                    "route": "permanent",
                    "team_mode": "custom",
                    "stop_after": "preview",
                }
            },
        ),
        ModuleInstance(kind="mail"),
    ]
    result = await execute_steps(game, RoutineConfig(), [m.kind for m in modules], modules=modules)
    assert result["status"] == "partial" and result["steps"][1]["code"] == "trackless_review"
    game.ensure_map.assert_not_awaited()
    game.press.assert_not_awaited()


async def test_production_entry_does_not_recover_party_or_sample_stamina_before_preview(
    monkeypatch,
):
    from cloud_nte.game import runner

    plan = {"name": "单独预演", "modules": [{"kind": "trackless_realm"}, {"kind": "stamina"}]}
    ctx = SimpleNamespace(plan_config=plan, routine_config={}, account_state={}, emit=Mock())
    run = AsyncMock(return_value={"status": "succeeded", "steps": []})
    actual = runner.run_game
    monkeypatch.setattr(runner, "run_game", run)
    await runner.daily_task(ctx, runner.RoutineParams())
    assert run.await_args.kwargs["read_only_entry"] is True
    assert run.await_args.kwargs["sample_stamina"] is False
    ctx.account_state = {"party_recovery": {"slot": 2}}
    with pytest.raises(TaskError, match="待恢复"):
        await actual(ctx, runner.RoutineParams(), AsyncMock(), read_only_entry=True)
