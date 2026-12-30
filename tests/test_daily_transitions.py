"""Replay the 28 Dec guide and weekly placement OCR without storing player frames."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from cloud_nte.game import runner
from cloud_nte.game.common import navigation, visual
from cloud_nte.game.common.results import complete
from cloud_nte.game.common.visual import (
    GUIDE_DOMAIN_TABS,
    GameFrame,
    TextHit,
    VisualGame,
)
from cloud_nte.game.modules.city import city
from cloud_nte.game.modules.stamina import farming
from cloud_nte.game.modules.stamina.budget import StaminaLedger
from cloud_nte.game.modules.stamina.weekly import read_allowance
from cloud_nte.game.modules.volleyball import task as volleyball
from cloud_nte.planning.plans import ModuleInstance
from cloud_nte.planning.routine import FarmTarget, RoutineConfig
from cloud_nte.runtime.browser import TaskError


def hit(text, x, y, score=.99):
    return TextHit(text, score, x, y, .05, .03)


# Same-frame OCR from the failing guide and the two independent trophy captures.
ACTIVITY = [hit("探索指南", .0932, .0567), hit("活跃度", .2154, .2613),
            *(hit("领取", x, .7676) for x in (.2388, .4029, .5669))]
TABS = [ACTIVITY[0], hit("经验及甲硬币", .24, .15), hit("异象巡礼", .66, .15)]
TROPHY = [hit("获得冠军", .4634, .3678), hit("周赛奖励：", .4523, .5771),
          hit("世界积分：", .2882, .6019)]
WORLD = [hit("ESC F1 F2 F3", .79, .08), hit("600/600", .50, .95)]
SHOP = [hit("「一咖舍」", .84, .095), hit("（卷叶榕大道店）", .86, .247),
        hit("追踪", .86, .89), hit("64(", .701, .054)]


def replay(monkeypatch, scenes, *, stale=()):
    game = object.__new__(VisualGame)
    game.ctx = SimpleNamespace(emit=Mock(), log=Mock(), ocr_profile="low_cpu")
    game.browser = SimpleNamespace(input=SimpleNamespace(release=AsyncMock()))
    game.current = None
    game.tap, game.press = AsyncMock(), AsyncMock()
    game.capture_evidence = AsyncMock(return_value="failure.png")
    clock = [0.]
    frames = iter(scenes)

    async def sleep(delay):
        clock[0] += delay

    async def texts(region=visual.FULL, *, fresh=False):
        if fresh or game.current is None:
            serial, hits = next(frames)
            game.current = GameFrame(
                hits, b"", 1920, 1080, clock[0], video_frames=serial, stale=serial in stale
            )
        x, y, w, h = region
        return [t for t in game.current.pixels if x <= t.x < x + w and y <= t.y < y + h]

    game.texts = texts
    monkeypatch.setattr(visual, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(visual, "asyncio", SimpleNamespace(sleep=sleep))
    monkeypatch.setattr(volleyball, "asyncio", visual.asyncio)
    return game


@pytest.mark.parametrize("unchanged", [0, 1, 2, 4])
async def test_guide_reselects_only_sidebar_after_two_activity_frames(monkeypatch, unchanged):
    allowance = [hit("本周领取奖励次数", .52, .22), hit("3/3", .63, .22)]
    game = replay(monkeypatch, enumerate([ACTIVITY] * (1 + unchanged) + [TABS, TABS, allowance]))
    assert await read_allowance(game) == 3
    assert [c.args for c in game.tap.await_args_list] == [
        *[(.055, .564)] * (2 if unchanged >= 2 else 1), (.66, .15),
    ]
    game.press.assert_not_awaited()


@pytest.mark.parametrize("second", [
    (1, ACTIVITY), (0, ACTIVITY), (None, ACTIVITY),
    (2, ACTIVITY[1:]), (2, ACTIVITY[:1]), (2, [ACTIVITY[0], hit("活跃度", .7, .77)]),
    (2, [ACTIVITY[0], hit("活跃度", .2154, .2613, .80)]),
])
async def test_partial_or_repeated_guide_frame_does_not_retry(monkeypatch, second):
    game = replay(monkeypatch, [(0, ACTIVITY), (1, ACTIVITY), second, (3, TABS)])
    await game.guide("domains")
    assert [c.args for c in game.tap.await_args_list] == [(.055, .564)]


async def test_guide_from_world_disregards_stale_activity_while_tabs_load(monkeypatch):
    game = replay(
        monkeypatch, enumerate([WORLD, WORLD, ACTIVITY, ACTIVITY, ACTIVITY, TABS]), stale={4}
    )
    await game.guide("domains")
    game.press.assert_awaited_once_with("F1", settle=.35)
    game.tap.assert_awaited_once_with(.055, .564, settle=.35)


async def test_stale_shop_and_map_close_before_reading_guide_stamina(monkeypatch):
    world_map = [hit("640/360", .77, .05)]
    guide = [*TABS, hit("185/360", .81, .05)]
    game = replay(monkeypatch, enumerate([
        SHOP, SHOP, world_map, world_map, world_map, WORLD, ACTIVITY, TABS, guide,
    ]))
    await game.guide("domains")
    assert await navigation.read_stamina(game) == (185, 360)
    assert [c.args[0] for c in game.press.await_args_list] == ["Escape", "Escape", "F1"]
    game.tap.assert_awaited_once_with(.055, .564, settle=.35)


async def test_opening_heal_reads_guide_before_using_shop_as_tower_anchor(monkeypatch):
    guide = [*TABS, hit("185/360", .81, .05)]
    tower = [hit("维特海默塔", .84, .09), hit("传送", .79, .89)]
    game = replay(monkeypatch, enumerate([
        TABS, guide, [hit("都市闲趣", .32, .15)], [hit("店长特供", .74, .35)],
        SHOP, SHOP, tower, tower, WORLD,
    ]))
    monkeypatch.setattr(city, "open_city", AsyncMock())
    game.scroll = AsyncMock()
    game.markers = AsyncMock(return_value=[hit("map_tower", .468, .509)])
    ledger = StaminaLedger(160, 0)
    target = FarmTarget(category="coins", target_name="硬币记")
    assert await farming.try_opening_heal(game, target, RoutineConfig(), ledger, None)
    assert ledger.current_stamina == 185 and not ledger.spent
    game.markers.assert_awaited_once_with("map_tower", (.43, .46, .065, .085), fresh=True)
    assert [c.args for c in game.tap.await_args_list] == [
        (.527, .473), (.74, .35), (.468, .509), (.79, .89),
    ]
    game.press.assert_not_awaited()


async def test_after_tower_reopens_correct_weekly_target_without_claiming(monkeypatch):
    name = "永不谢幕的阿拉克涅"
    rows = [hit("贵腐巢母", .5, .34), hit("前往", .91, .34),
            hit(name, .5, .47), hit("前往", .91, .47)]
    panel = [hit(name, .87, .09), hit("收取奖励消耗", .81, .35),
             hit("×60", .94, .35), hit("传送", .86, .89)]
    game = replay(monkeypatch, enumerate([
        WORLD, WORLD, ACTIVITY, ACTIVITY, ACTIVITY, TABS, TABS, rows, panel, panel, WORLD,
    ]))
    game.scroll = AsyncMock()
    ledger = StaminaLedger(limit=180, reserve=0)
    ledger.observe(180, 360)
    target = FarmTarget(category="weekly", target_name=name)
    entry = await navigation.goto_domain(game, target, ledger=ledger)
    assert entry["target_name"] == entry["arena_name"] == name
    assert entry["reward_cost"] == 60 and ledger.spent == ledger.claims == 0
    game.press.assert_awaited_once_with("F1", settle=.35)
    assert [c.args for c in game.tap.await_args_list] == [
        (.055, .564), (.055, .564), (.66, .15), (.91, .47), (.86, .89),
    ]


async def test_stuck_guide_reports_original_timeout_and_no_reward_clicks(monkeypatch):
    game = replay(monkeypatch, enumerate([ACTIVITY] * 90))
    with pytest.raises(TaskError) as caught:
        await game.guide("domains")
    assert caught.value.code == "game_page_not_recognized"
    assert caught.value.details["region"] == GUIDE_DOMAIN_TABS
    assert caught.value.details["timeout_seconds"] == 35
    assert [c.args for c in game.tap.await_args_list] == [(.055, .564)] * 2


async def test_guide_already_on_domains_never_toggles_sidebar(monkeypatch):
    game = replay(monkeypatch, [(1, TABS)])
    await game.guide("domains")
    game.press.assert_not_awaited()
    game.tap.assert_not_awaited()


@pytest.mark.parametrize("scenes,clicks", [
    ([(1, TROPHY), (2, WORLD)], 1),
    ([(1, []), (2, TROPHY), (3, WORLD)], 1),
    ([(1, TROPHY), (1, TROPHY), (1, TROPHY)], 1),
    ([(2, TROPHY), (1, TROPHY), (1, TROPHY)], 1),
    ([(1, TROPHY), (None, TROPHY), (None, TROPHY)], 1),
    ([(1, TROPHY), (2, TROPHY[:1])], 1),
    ([(1, TROPHY), (2, [hit("获得亚军", .46, .37), *TROPHY[1:]])], 1),
    ([(1, TROPHY[:1]), (2, TROPHY[1:])], 0),
    ([(1, [hit("晋级冠军赛", .46, .37)]), (2, [hit("获得冠军", .46, .22)])], 0),
    ([(1, [hit("获得冠军", .54, .66)]), (2, WORLD)], 0),
])
async def test_weekly_placement_click_requires_current_title_and_rewards(monkeypatch, scenes, clicks):
    game = replay(monkeypatch, scenes)
    monkeypatch.setattr(volleyball, "leave_settlement", AsyncMock())
    game.ensure_map = AsyncMock()
    await volleyball.return_from_match(game, "weekly_finished")
    assert [c.args for c in game.tap.await_args_list] == [(.4634, .3678)] * clicks
    game.ensure_map.assert_awaited_once()


async def test_weekly_placement_ignores_stale_reward_frame(monkeypatch):
    game = replay(monkeypatch, [(1, TROPHY), (2, TROPHY)], stale={2})
    await volleyball.close_weekly_placement(game)
    game.tap.assert_awaited_once_with(.4634, .3678, settle=.8)


@pytest.mark.parametrize("reason,marker", [("matches", "wc_next"), ("inspection_limit", "restart")])
async def test_ordinary_settlement_only_uses_leave_button(monkeypatch, reason, marker):
    monkeypatch.setattr(volleyball, "markers", lambda pixels, name: name == marker)
    leave = hit("离开", .1, .83)
    game = SimpleNamespace(
        frame=AsyncMock(return_value=SimpleNamespace(pixels=None)),
        find=AsyncMock(side_effect=[leave, hit("球员经验", .75, .28)]),
        tap=AsyncMock(), ensure_map=AsyncMock(),
    )
    await volleyball.return_from_match(game, reason)
    game.tap.assert_awaited_once_with(.1, .83, settle=1.2)
    game.ensure_map.assert_awaited_once()


async def test_weekly_return_stops_on_interruption_before_retry(monkeypatch):
    game = replay(monkeypatch, [])
    monkeypatch.setattr(volleyball, "leave_settlement", AsyncMock())
    game.current = GameFrame(TROPHY, b"", 1920, 1080, 0, video_frames=1)
    conflict = TaskError("account_in_use", "账号已在其他设备登录", "waiting_login")
    game.find = AsyncMock(side_effect=[TROPHY[0], TROPHY[1], conflict])
    game.ensure_map = AsyncMock()
    with pytest.raises(TaskError) as caught:
        await volleyball.return_from_match(game, "weekly_finished")
    assert caught.value is conflict
    game.tap.assert_awaited_once_with(.4634, .3678, settle=.8)
    game.ensure_map.assert_not_awaited()


@pytest.mark.parametrize("stuck", [False, True])
async def test_weekly_trophy_then_activity_requires_world_and_never_replays_match(monkeypatch, stuck):
    # First tap ignored. The second frame still has both placement and reward labels.
    before = [*ACTIVITY, hit("0", .215, .222)]
    after = [*ACTIVITY[:2], hit("30", .215, .222)]
    success = [WORLD, WORLD, WORLD, ACTIVITY, ACTIVITY, before, after, [hit("获得道具", .5, .3)]]
    game = replay(monkeypatch, enumerate([TROPHY, TROPHY] + ([TROPHY] * 35 if stuck else success)))
    monkeypatch.setattr(volleyball, "leave_settlement", AsyncMock())
    match = AsyncMock(return_value=complete("周赛结束", stop_reason="weekly_finished",
                                           matches=5, completion="champion"))
    monkeypatch.setattr(volleyball, "volleyball", match)

    game.markers = AsyncMock(return_value=[])
    game.dismiss_reward = AsyncMock(return_value=True)
    monkeypatch.setattr(
        runner.daily, "claim_battle_pass_f2",
        AsyncMock(return_value={"mission_claims": 0, "reward_claimed": False}),
    )
    rewards = AsyncMock(wraps=runner.daily.activity_rewards)
    monkeypatch.setattr(runner.daily, "activity_rewards", rewards)
    modules = [ModuleInstance(kind=s) for s in ("volleyball", "activity_rewards")]
    result = await runner.execute_steps(
        game, RoutineConfig(), [m.kind for m in modules], modules=modules, step_offset=8
    )
    match.assert_awaited_once()
    assert result["steps"][0]["status"] == "succeeded"
    assert result["steps"][0]["details"]["matches"] == 5
    closed = [(.4634, .3678), (.36, .82)]
    if stuck:
        assert [c.args for c in game.tap.await_args_list] == closed
        assert result["status"] == "partial" and result["code"] == "map_not_ready"
        assert len(result["steps"]) == 1
        rewards.assert_not_awaited()
    else:
        assert result["status"] == "succeeded"
        assert [s["index"] for s in result["steps"]] == [9, 10]
        assert [s["module_id"] for s in result["steps"]] == [m.id for m in modules]
        assert result["steps"][1]["details"]["thresholds"] == [20]
        assert [c.args for c in game.tap.await_args_list] == [
            *closed, (.055, .305), (.2388, .7676), (.356, .225),
        ]
        rewards.assert_awaited_once()
        game.press.assert_awaited_once_with("F1", settle=.8)
