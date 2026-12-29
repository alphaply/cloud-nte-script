import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from cloud_nte.game.common.visual import TextHit
from cloud_nte.game.modules.stamina.budget import StaminaLedger
from cloud_nte.game.modules.stamina.planning import cultivation_decision, preview
from cloud_nte.game.modules.stamina.reward_panel import (
    TITLE_REGION,
    Offer,
    RewardPanel,
    choose,
    hunter_costs,
    inspect_panel,
    simulate,
    submit,
)
from cloud_nte.game.modules.stamina.weekly import receipt_week, weekly_available
from cloud_nte.planning.routine import RoutineConfig
from cloud_nte.runtime.browser import TaskError


@pytest.mark.parametrize("budget,requested,price", [(119, 2, 0), (120, 2, 120), (239, 2, 120),
                                                      (240, 2, 240), (240, 1, 120)])
def test_simulation_budget_and_bonus(budget, requested, price):
    panel = RewardPanel("模拟关卡", 1, (Offer("领取", 120, 1, .4, .6),
                                      Offer("双倍领取", 240, 2, .65, .6)), "活动奖励×2")
    ledger = StaminaLedger(budget, 20)
    offer = choose(panel, ledger, 260, portions=requested)
    event = simulate(panel, offer)
    assert event["estimated_cost"] == price
    assert not event["claim_submitted"] and ledger.claims == ledger.spent == ledger.weekly_claims == 0
    assert ledger.receipts == []


@pytest.mark.parametrize("state", ["unreadable", "empty", "configured"])
@pytest.mark.parametrize("fallback", ["stop", "list", "console"])
def test_fallback_requires_explicit_policy(state, fallback):
    read = SimpleNamespace(state=state, blocked=[], targets=[], materials=[])
    decision, reason = cultivation_decision(RoutineConfig(after_cultivation=fallback), read)
    assert decision == fallback
    assert reason == {"empty":"cultivation_unset","unreadable":"cultivation_unreadable",
                      "configured":"cultivation_satisfied"}[state]


def test_weekly_uses_confirmed_account_receipts_and_remaining_separately():
    config = RoutineConfig(weekly={"weekly_limit": 1})
    state = {"weekly_receipts": {}}
    game = SimpleNamespace(ctx=SimpleNamespace(account_state=state))
    ledger = StaminaLedger(240, 0)
    assert weekly_available(game, config, ledger, 1)
    assert not weekly_available(game, config, ledger, 0)
    assert not weekly_available(game, config, ledger, None)
    state["weekly_receipts"][receipt_week(config)] = 1
    assert not weekly_available(game, config, ledger, 2)


async def test_read_120_240_panel_and_keep_activity_multiplier_separate():
    def label(text, x=.4):
        return TextHit(text, .99, x, .65, .03, .03)

    game = SimpleNamespace(
        frame=AsyncMock(return_value=SimpleNamespace(captured_at=123)),
        wait_text=AsyncMock(), find=AsyncMock(side_effect=[label("领取奖励"), label("本性像素"), label("领取")]),
        texts=AsyncMock(side_effect=[[label("120")], [label("240"), label("双倍领取", .67), label("活动奖励×2")]]),
        tap=AsyncMock(), ctx=SimpleNamespace(emit=Mock()),
    )
    panel = await inspect_panel(game, "domain", {"target_name": "模拟关卡", "reward_cost": 120})
    selection = choose(panel, StaminaLedger(239, 0), 360, portions=2)
    assert selection.cost == 120 and selection.portions == 1
    assert simulate(panel, selection)["activity_bonus"] == "活动奖励×2"
    game.tap.assert_not_awaited()


@pytest.mark.parametrize("age, waits", [(0.0, 0), (1.5, 1)])
async def test_recent_reward_title_reuses_frame_but_checks_the_current_offer(age, waits):
    def hit(text):
        return TextHit(text, .99, .5, .65, .03, .03)

    frame = SimpleNamespace(captured_at=time.monotonic() - age, regions={TITLE_REGION: [hit("领取奖励")]})
    game = SimpleNamespace(current=frame, frame=AsyncMock(return_value=frame), wait_text=AsyncMock(),
                           find=AsyncMock(side_effect=lambda name, *args, **kwargs: hit(name)),
                           texts=AsyncMock(side_effect=[[hit("40")], []]), ctx=SimpleNamespace(emit=Mock()))
    result = await inspect_panel(game, "domain", {"target_name": "硬币记", "reward_cost": 40})
    assert game.wait_text.await_count == waits
    game.frame.assert_awaited_once_with(fresh=False)
    assert result.offers[0].cost == 40


async def test_weekly_uses_its_single_claim_even_if_double_text_is_visible():
    def hit(text, y=.66):
        return TextHit(text, .99, .50, y, .04, .03)

    region = (.25, .58, .5, .14)
    game = SimpleNamespace(
        frame=AsyncMock(return_value=SimpleNamespace(captured_at=1)), wait_text=AsyncMock(),
        find=AsyncMock(side_effect=lambda name, *args, **kw: hit(name)),
        texts=AsyncMock(return_value=[hit("60"), hit("120", .714), hit("双倍领取", .714),
                                     hit("活动奖励×2", .715)]), ctx=SimpleNamespace(emit=Mock()),
    )
    panel = await inspect_panel(game, "weekly", {"target_name": "贵腐巢母", "reward_cost": 60})
    assert [(o.label, o.cost, o.portions) for o in panel.offers] == [("领取", 60, 1)]
    assert panel.activity_bonus == "活动奖励×2"
    game.texts.assert_awaited_once_with(region)
    game.find.assert_any_await("领取", (.4, .59, .22, .13), score=.85)


@pytest.mark.parametrize("first_cost", [None, "60"])
async def test_domain_panel_rechecks_missing_price_but_stops_on_changed_price(first_cost):
    def hit(text):
        return TextHit(text, .98, .4, .65, .03, .03)

    game = SimpleNamespace(
        frame=AsyncMock(side_effect=[SimpleNamespace(captured_at=1), SimpleNamespace(captured_at=2)]),
        wait_text=AsyncMock(), find=AsyncMock(side_effect=lambda name, *args, **kw: hit(name)),
        texts=AsyncMock(side_effect=[[hit(first_cost)] if first_cost else [], [hit("40")], []]),
        tap=AsyncMock(), ctx=SimpleNamespace(emit=Mock()),
    )
    reading = inspect_panel(game, "domain", {"target_name": "合订本", "reward_cost": 40})
    if first_cost:
        with pytest.raises(TaskError, match="单次体力消耗") as error:
            await reading
        assert error.value.code == "reward_cost_changed" and game.frame.await_count == 1
    else:
        panel = await reading
        assert panel.frame_at == 2 and panel.offers[0].cost == 40
    game.tap.assert_not_awaited()


@pytest.mark.parametrize("wide,narrow,error", [
    (["是否消耗60「本性像素」领取奖励"], [], None),
    (["是否消耗60「本性像素」领", "领取奖励"], ["是否消耗60「本性像素」领取奖励"], None),
    (["是否消耗80「本性像素」领取奖励"], ["是否消耗60「本性像素」领取奖励"], "reward_cost_changed"),
    (["是否消耗60「本性像素」领", "领取奖励"], ["66/360"], "reward_cost_unreadable"),
])
async def test_hunter_checks_complete_cost_sentence_from_one_frame(wide, narrow, error):
    def hits(lines):
        return [TextHit(line, .98, .5, .5, .25, .04) for line in lines]

    regions = {(.2, .4, .6, .2): hits(wide), (.35, .45, .32, .1): hits(narrow),
               (.50, .58, .25, .14): []}
    game = SimpleNamespace(
        frame=AsyncMock(return_value=SimpleNamespace(captured_at=123)), wait_text=AsyncMock(),
        find=AsyncMock(side_effect=lambda name, *args, **kwargs: hits([name])[0]),
        texts=AsyncMock(side_effect=regions.__getitem__), tap=AsyncMock(), ctx=SimpleNamespace(emit=Mock()),
    )
    inspection = inspect_panel(game, "hunter", {"target_name": "音霸魔王", "reward_cost": 60})
    if error:
        with pytest.raises(TaskError) as exc:
            await inspection
        assert exc.value.code == error
    else:
        panel = await inspection
        assert [(offer.label, offer.cost) for offer in panel.offers] == [("确认", 60)]
    game.tap.assert_not_awaited()


async def test_hunter_reads_settled_frame_before_one_submission():
    def hit(text):
        return TextHit(text, .98, .61, .66, .03, .03)

    game = SimpleNamespace(
        frame=AsyncMock(side_effect=[SimpleNamespace(captured_at=1), SimpleNamespace(captured_at=2)]),
        wait_text=AsyncMock(), find=AsyncMock(side_effect=lambda name, *args, **kw: hit(name)),
        texts=AsyncMock(side_effect=[
            [hit("是否消耗")], [], [hit("是否消耗60「本性像素」领取奖励")], [],
        ]),
        tap=AsyncMock(), ctx=SimpleNamespace(emit=Mock()),
    )
    offer, _ = await submit(game, "hunter", {"target_name": "黑之书", "reward_cost": 60},
                            StaminaLedger(60, 0), 170)
    assert offer.cost == 60 and game.frame.await_count == 2
    game.tap.assert_awaited_once_with(.61, .66, settle=.5)


@pytest.mark.parametrize("suffix_x,suffix_y,expected", [
    (.55, .50, [60]), (.55, .56, []), (.65, .50, []),
])
def test_split_hunter_price_must_be_one_contiguous_sentence(suffix_x, suffix_y, expected):
    hits = [TextHit("「本性像素」领取奖励", .98, suffix_x, suffix_y, .12, .03),
            TextHit("是否消耗", .98, .44, .50, .06, .03),
            TextHit("60", .98, .48, .50, .02, .03)]
    assert hunter_costs(hits) == expected


async def test_submission_persists_before_browser_can_send_a_click(monkeypatch):
    from cloud_nte.game.modules.stamina import reward_panel
    from cloud_nte.runtime.browser import TaskError

    panel = RewardPanel("硬币记", 1, (Offer("领取", 40, 1, .4, .6),), None)
    monkeypatch.setattr(reward_panel, "inspect_panel", AsyncMock(return_value=panel))
    persist = AsyncMock(side_effect=TaskError("state_unconfirmed", "保存失败"))
    game = SimpleNamespace(ctx=SimpleNamespace(persist_state=persist), tap=AsyncMock())
    with pytest.raises(TaskError, match="保存失败"):
        await submit(game, "domain", {"target_name": "硬币记"}, StaminaLedger(120, 0), 120)
    assert persist.await_args.args[0] == "stamina_reward"
    game.tap.assert_not_awaited()


@pytest.mark.parametrize("cultivation,auto,expected", [
    (True, False, 200), (False, False, 40), (True, True, 40),
])
def test_preview_distinguishes_list_cap_from_cultivation_budget(cultivation, auto, expected):
    config = RoutineConfig(
        prefer_game_cultivation=cultivation, auto_weekly_first=auto, after_cultivation="list",
        manual_stamina_limit=40, stamina_budget=240, stamina_reserve=20,
        default_targets=[{"category": "coins", "target_name": "硬币记", "runs": 5}],
    )
    plan = preview(config, None, resources={"stamina": {"value": 220}})
    assert plan["estimate"]["spent"] == expected
    assert plan["estimate"]["remaining"]["value"] == 220 - expected
    if not auto:
        assert plan["items"][0]["cost"] == 40


def test_draft_preview_budgets_for_dynamic_rows():
    config = RoutineConfig(prefer_game_cultivation=False, stamina_budget=120, default_targets=[
        {"category": "hunter", "target_name": "未知历史目标", "runs": 1},
        {"category": "coins", "target_name": "硬币记", "runs": 4},
    ])
    plan = preview(config, None)
    dynamic, coins = plan["items"]
    assert dynamic["name"] == "未知历史目标" and dynamic["planned_portions"] == 1 and not dynamic["status"]
    assert coins["planned_portions"] == 1 and coins["cost"] == 40


def test_draft_preview_distinguishes_unknown_weekly_allowance_and_known_zero():
    config = RoutineConfig(
        prefer_game_cultivation=False, stamina_budget=200, stamina_reserve=40,
        weekly={"weekdays": [3, 6], "weekly_limit": 2, "max_rewards": 1},
        default_targets=[
            {"category": "weekly", "target_name": "贵腐巢母", "runs": 3},
            {"category": "coins", "target_name": "硬币记", "runs": 5},
        ],
    )
    balance = {"stamina": {"value": 190}}
    pending = preview(config, None, resources=balance, weekday=3)
    assert pending["weekly_pending"] and all(row["pending"] for row in pending["items"])
    assert not any(row["planned_portions"] for row in pending["items"])
    for skip in (
        preview(config, None, resources=balance, weekday=1),
        preview(config, None, resources=balance, weekday=3, confirmed_weekly=2),
        preview(config, None, resources={**balance, "weekly_remaining": {"value": 0}}, weekday=6),
    ):
        assert not skip["weekly_pending"]
        assert [row["planned_portions"] for row in skip["items"]] == [0, 3]
    capped = preview(config, None, resources={**balance, "weekly_remaining": {"value": 3}}, weekday=6)
    assert [row["cost"] for row in capped["items"]] == [60, 80]


def test_preview_simulated_day_is_validated_and_does_not_save(client, account):
    path = f"/api/v1/accounts/{account['id']}"
    original = client.get(path + "/week-plan").json()
    payload = {"auto_weekly_first": True, "weekly": {"weekdays": [6]}}
    route = path + "/stamina-preview"
    assert client.post(route, json=payload).is_success
    assert client.post(route + "?weekday=0", json=payload).status_code == 422
    assert client.post(route + "?weekday=8", json=payload).status_code == 422
    friday = client.post(route + "?weekday=5", json=payload).json()
    saturday = client.post(route + "?weekday=6", json=payload).json()
    assert friday["weekday"] == 5 and not friday["weekly_pending"]
    assert saturday["weekday"] == 6 and saturday["weekly_pending"]
    assert saturday["confirmed_weekly"] == 0
    assert client.get(path + "/week-plan").json() == original


def test_preview_unlocks_weekly_cultivation_and_recommended_console_fallback():
    weekly_snapshot = {
        "state": "configured",
        "materials": [
            {
                "name": "空心花籽",
                "owned": 6,
                "needed": 8,
                "source": {"category": "weekly", "target_name": "贵腐巢母", "runs": 1},
            }
        ],
    }
    weekly_plan = preview(RoutineConfig(), weekly_snapshot)
    assert weekly_plan["decision"] == "cultivate"
    assert "贵腐巢母" in weekly_plan["current"]
    assert "暂不可用" not in weekly_plan["current"]

    console_plan = preview(RoutineConfig(after_cultivation="console"), {"state": "configured", "materials": []})
    assert console_plan["decision"] == "console"
    assert "培养推荐空幕" in console_plan["current"]

    empty_list_plan = preview(
        RoutineConfig(after_cultivation="list", default_targets=[]),
        {"state": "configured", "materials": []},
    )
    assert empty_list_plan["decision"] == "console"
    assert "培养计划推荐空幕" in empty_list_plan["next"]
