"""Additional paid-hall scenarios, including settlement and interrupted operations."""

import time
from dataclasses import replace
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from cloud_nte.game.modules.auction import task
from cloud_nte.game.modules.auction.analytics import account_analysis, analysis, settled
from cloud_nte.game.modules.auction.config import AuctionConfig
from cloud_nte.game.modules.auction.ledger import SessionBook
from cloud_nte.game.modules.auction.loadout import choose_tool
from cloud_nte.game.modules.auction.policy import (
    fixed_offer,
    ruleset_for,
    spendable,
    stop_reason,
)
from cloud_nte.game.modules.auction.sale import stitch
from cloud_nte.game.modules.auction.session import run_session
from cloud_nte.game.modules.auction.vision import Sample, classify_pair
from cloud_nte.runtime.browser import TaskError
from tests.test_auction_live import board, final_card, hall, hit, keypad, modal, sea_game, wallet


def paid(**kwargs):
    return AuctionConfig.model_validate({"mode": "profit", "venue": "珊瑚场", **kwargs})


@pytest.mark.parametrize(
    "options",
    [
        dict(mode="dividend", venue="真珠场"),
        dict(mode="dividend", instruments="stock"),
        dict(mode="dividend", red_target=1),
        dict(spend_limit=0),
        dict(spend_limit=5000),
        dict(run_by="goal"),
        dict(venue="海贝场"),
        dict(red_target=True),
        dict(red_policy="invalid"),
        dict(red_policy="by_item", red_sell_below=None),
        dict(red_policy="by_item", red_sell_below=0),
        dict(red_policy="by_item", red_sell_below=False),
        dict(red_policy="by_item", red_sell_below="400000"),
        dict(red_policy="by_item", red_sell_below=400000.5),
        dict(red_policy="by_item", red_sell_below=1_000_000_000),
        dict(mode="dividend", red_policy="by_item"),
        dict(red_policy=None),
        dict(red_policy="sell_all", red_target=1),
        dict(mode="red", red_policy="sell_all", red_target=1),
        dict(mode="dividend", red_policy="keep_all"),
        dict(balance_goal=8000, balance_floor=8000),
        dict(minutes=421),
        dict(max_matches=1000),
    ],
)
def test_reject_unsafe_config(options):
    with pytest.raises(ValidationError):
        paid(**options)


def test_modes_and_stopping():
    assert paid().spend_limit is None and paid().helper == "小吱"
    assert AuctionConfig(mode="red").helper == "哈尼娅"
    assert AuctionConfig(spend_limit=5000000).mode == "observe"
    info = dict(matches=0, elapsed=0, reds=0, assets=2_000_000, spent=0)

    def reason(config, **after):
        return stop_reason(config, **{**info, **after})

    assert not reason(paid())
    assert reason(paid(), matches=1)
    assert not reason(paid(run_by="time"), matches=1, elapsed=1799)
    assert reason(paid(run_by="time"), matches=1, elapsed=1800)
    for key, after in [
        ("red_target", {"reds": 3}),
        ("balance_goal", {"assets": 3_000_000}),
        ("balance_floor", {"assets": 1_000_000}),
    ]:
        config = paid(
            mode="red" if key == "red_target" else "profit",
            run_by="goal",
            **{key: next(iter(after.values()))},
        )
        assert not reason(config, matches=15)
        assert reason(config, **after)
    for mode in ("profit", "red"):
        assert paid(mode=mode).red_policy == "protect"
        assert paid(mode=mode, red_policy="by_item").red_policy == "keep_all"
        assert paid(mode=mode, red_policy="keep_all").red_sell_below == 400_000
        assert (
            paid(mode=mode, red_policy="by_item", red_sell_below=150_000).red_sell_below == 150_000
        )
        for policy in ("protect", "keep_all", "by_item"):
            keep = paid(mode=mode, run_by="goal", red_policy=policy, red_target=1)
            assert not reason(keep)
            assert reason(keep, reds=1)
        assert "全卖" in reason(keep.model_copy(update={"red_policy": "sell_all"}))
    assert reason(paid(), remaining=90)
    assert reason(paid(), assets=999_999)
    assert reason(paid(balance_floor=1_995_000))
    assert spendable(paid(balance_floor=1_800_000), 2_000_000, 5000) == 200_000
    assert spendable(paid(spend_limit=500_000), 3_000_000, 410_000) == 90_000


def pearl(
    rd=1,
    *,
    mode="profit",
    reds=0,
    gold=0,
    estimate=12_000,
    history=(),
    field="标准对局",
    targets=(),
    instruments=0,
    venue="真珠场",
    **limits,
):
    current = SimpleNamespace(round_no=rd, estimate=estimate, assets=40_000_000, field=field)
    return fixed_offer(
        AuctionConfig(mode=mode, venue=venue, **limits),
        current,
        starting=40_020_000,
        spent=20_000,
        history=list(history),
        reds=reds,
        gold=gold,
        instruments=instruments,
        targets=targets,
    )


def previous(rd, rival, **extra):
    return dict(round_no=rd - 1, verified=True, rivals={"1": rival, "3": 0, "4": 1}, **extra)


@pytest.mark.parametrize("mode,base,coral", [("profit", 450000, 180000), ("red", 600000, 220000)])
def test_opening_defense_and_verified_hold(mode, base, coral):
    assert ruleset_for(AuctionConfig(mode=mode)) == ("pearl-8" if mode == "red" else "pearl-7")
    assert ruleset_for(paid(mode=mode)) == "coral-4"
    options = dict(mode=mode, assistant="小吱")
    assert pearl(**options).amount == base - 20000
    assert pearl(**options, venue="珊瑚场").amount == coral - 5000
    expected = base * 102 // 100 - 20000
    assert pearl(2, **options).amount == expected
    prior = previous(2, 900001)
    assert pearl(2, **options, history=[prior]).amount == max(562612, expected)
    for bad in [
        dict(prior, verified=False),
        dict(prior, round_no=0),
        dict(prior, rivals={"1": 900001}),
        previous(2, 1200000),
    ]:
        assert pearl(2, **options, history=[bad]).amount == expected
    assert pearl(2, **options, history=[prior], field="天黑了").rival is None
    assert pearl(1, **options, estimate=0).amount == 0
    assert pearl(1, **options, estimate=1_000_000).reason == "估价决胜"
    assert pearl(2, **options, history=[previous(2, 100, estimate=1_200_000)]).reason != "试探防守"
    assert pearl(1, mode=mode, assistant="哈尼娅", reds=1).reason == "估价决胜"
    assert pearl(2, mode=mode, assistant="哈尼娅").reason == "估价决胜"


@pytest.mark.parametrize(
    "estimate,value,low,high",
    [
        (1, 700001, 95, 108),
        (300000, 1000000, 95, 108),
        (1000000, 1700000, 94, 103),
        (2000000, 2233333, 85, 90),
        (5000000, 5000000, 75, 80),
        (10000000, 10000000, 50, 55),
        (20000000, 20000000, 50, 55),
        (20000001, 20000001, 32, 35),
    ],
)
def test_curve_boundaries(estimate, value, low, high):
    for mode, pct in [("profit", low), ("red", high)]:
        result = pearl(3, mode=mode, estimate=estimate, instruments=10_000)
        assert result.value == value
        weighted = 2_000_000 * 103 if mode == "red" and estimate == 2_000_000 else value * pct
        assert result.ceiling == weighted * 104 // 10_000 - 30_000
        assert 0 < result.amount <= result.ceiling and result.amount % 1000


@pytest.mark.parametrize("rd,ratio", [(2, 16), (3, 13), (4, 11), (5, 10)])
def test_strict_threshold_and_previous_prices_only(rd, ratio):
    rival = {2: 600000, 3: 800000, 4: 1000000, 5: 1100000}[rd]
    prior = previous(rd, rival)
    result = pearl(rd, estimate=1200000, history=[prior], spend_limit=1_210_000)
    assert result.target == (rival * ratio // 10 if rd != 5 else rival * 104 // 100) + 1
    assert result.amount == result.target + (111 if rd >= 3 else 0)
    assert pearl(rd, history=[prior], field="天黑了").rival is None
    assert pearl(rd, history=[dict(prior, verified=False)]).rival is None
    assert pearl(rd, history=[dict(prior, round_no=rd - 2)]).rival is None
    assert pearl(rd, history=[dict(prior, rivals={"3": 260921})]).rival is None


def test_compensation_and_visibility_do_not_replace_evidence():
    assert pearl(3, estimate=1, reds=3, gold=5).value == 1100000
    assert pearl(3, estimate=907065, reds=4, gold=3).value == 1607065
    assert pearl(3, estimate=1, venue="珊瑚场").value == 280001
    assert pearl(3, estimate=1300000, reds=1) == pearl(3, estimate=1300000, reds=None)
    assert (
        pearl(3, estimate=1300000, reds=1).ceiling
        < pearl(3, estimate=1300000, targets=("永恒之心",)).ceiling
    )


@pytest.mark.parametrize("mode", ["profit", "red"])
def test_low_estimate_floor_needs_two_revealed_competitors_and_visible_goods(mode):
    prior = dict(round_no=3, verified=True, rivals={"1": 1100000, "3": 1000000, "4": 0})
    params = dict(mode=mode, estimate=202628, gold=5, history=[prior])
    assert pearl(4, **params).value == 1_150_000
    assert pearl(4, **params, spend_limit=330000).amount <= 310000
    assert pearl(4, **{**params, "gold": 0}).value == 902628
    for override in (
        {"field": "天黑了"},
        {"history": [dict(prior, verified=False)]},
        {"history": [dict(prior, rivals={"1": 1100000, "3": 1000000})]},
        {"history": [dict(prior, rivals={"1": 3000000, "3": 699999, "4": 0})]},
        {"history": [dict(prior, rivals={"1": 799999, "3": 500000, "4": 0})]},
    ):
        assert pearl(4, **{**params, **override}).value == 950000
    assert pearl(4, **params, venue="珊瑚场").value == 530000
    assert pearl(4, **{**params, "estimate": 1_000_000}).value == 1_700_000
    assert pearl(2, **{**params, "history": [dict(prior, round_no=1)]}).value == 1_150_000


@pytest.mark.parametrize(
    "rd,estimate,reds,gold,rivals",
    [
        (4, 267177, 1, 0, (817520, 699999, 453520)),
        (4, 211647, 1, 0, (0, 693333, 662222)),
        (5, 474783, 1, 4, (1050000, 0, 0)),
    ],
)
def test_profit_late_round_discount_only_on_verified_weak_support(rd, estimate, reds, gold, rivals):
    prior = dict(
        round_no=rd - 1,
        verified=True,
        estimate=estimate,
        rivals=dict(zip(("1", "3", "4"), rivals)),
    )
    params = dict(estimate=estimate, reds=reds, gold=gold, history=[prior])
    reduced = pearl(rd, **params)
    assert reduced.value == estimate + 500_000
    assert reduced.amount <= reduced.ceiling
    assert pearl(rd, mode="red", **params).value >= estimate + 700_000
    assert pearl(rd, field="天黑了", **params).value == estimate + 700_000
    assert pearl(rd, venue="珊瑚场", **params).value == estimate + 280_000
    assert pearl(rd, **{**params, "estimate": 500_000}).value == 1_200_000
    assert pearl(3, **{**params, "history": [dict(prior, round_no=2)]}).value >= estimate + 700_000
    for change in (
        {"estimate": estimate - 1},
        {"verified": False},
        {"rivals": {"1": 550000}},
        {"rivals": {"1": 1_000_000, "3": 500_000, "4": 0}},
    ):
        amount = pearl(rd, **{**params, "history": [dict(prior, **change)]})
        assert amount.value >= estimate + 700_000


@pytest.mark.parametrize(
    "estimate,reds,gold,rival,next_bid",
    [(685_399, 5, 0, 950_000, 959_520), (779_196, 1, 4, 1_783_333, 1_872_222)],
)
def test_deep_lot_holds_through_small_rival_increases(estimate, reds, gold, rival, next_bid):
    prior = previous(2, rival)
    options = dict(mode="red", estimate=estimate, instruments=10_000, history=[prior])
    result = pearl(2, **options, reds=reds, gold=gold)
    assert result.reason == "防绝杀留场"
    assert result.amount == (rival * 105 + 159) // 160 <= result.ceiling < result.target
    assert result.amount * 16 >= next_bid * 10
    base = (rival * 10 + 15) // 16
    assert pearl(2, **options, reds=1, gold=1).amount == base
    assert pearl(2, **options, reds=reds, gold=gold, spend_limit=20_000 + base).amount == base
    assert pearl(2, **options, reds=reds, gold=gold, field="天黑了").rival is None


def test_hold_final_buffer_and_ties_require_evidence():
    assert pearl(3, estimate=80000, history=[previous(3, 900000)]).amount == 692308 + 111
    assert pearl(4, history=[previous(4, 9000000)]).amount == pearl(4).amount
    assert pearl(5, history=[previous(5, 900000)]).amount == pearl(5).amount
    assert pearl(6).amount == 0
    fifth = previous(6, 700000, bid=700000)
    assert pearl(6, history=[fifth]).amount == 700001
    assert pearl(6, history=[dict(fifth, verified=False)]).amount == 0
    assert pearl(6, history=[dict(fifth, bid=600000)]).amount == 0
    assert pearl(6, history=[fifth], spend_limit=720000).amount == 0


@pytest.mark.parametrize("mode,heart,wave", [("profit", 150000, 600000), ("red", 250000, 990000)])
def test_premium_budget_and_conditions(mode, heart, wave):
    for target, estimate, premium in [("永恒之心", 1300000, heart), ("碧波天垂", 11000000, wave)]:
        opts = dict(mode=mode, estimate=estimate)
        with_target = pearl(**opts, targets=(target,))
        floor = {"profit": (95, 60), "red": (103, 70)}[mode][target == "碧波天垂"]
        assert with_target.ceiling == with_target.value * floor // 100 + premium - 20_000
        assert pearl(**opts, targets=(target,), field="福利多多") == with_target
        assert pearl(**opts, targets=(target,), spend_limit=350111).amount == 330111
        assert pearl(**opts, targets=(target,), balance_floor=39999990).amount == 10
        assert (
            pearl(**opts, targets=(target,), instruments=10000).amount == with_target.amount - 10000
        )
        assert pearl(mode=mode, estimate=estimate - 1, targets=(target,)) == pearl(
            mode=mode, estimate=estimate - 1
        )
        seen = dict(round_no=1, verified=True, targets=(target,), estimate=estimate)
        assert pearl(3, **opts, history=[dict(seen, estimate=estimate - 1)]) == pearl(3, **opts)
        assert pearl(3, **opts, targets=(target,), history=[seen]) == pearl(
            3, **opts, history=[seen]
        )
    assert pearl(field="福利多多", mode=mode).amount < pearl(mode=mode).amount
    assert pearl(field="福利多多", mode=mode, estimate=5000000) == pearl(
        mode=mode, estimate=5000000
    )
    assert pearl(field="加倍!!!", mode=mode).amount == pearl(mode=mode).amount + 450000
    assert (
        pearl(field="金色加倍", venue="珊瑚场", mode=mode).amount
        == pearl(venue="珊瑚场", mode=mode).amount + 250000
    )
    assert pearl(field="加倍!", mode=mode) == pearl(mode=mode)
    rank = previous(3, 999999, rank=3)
    dark = dict(mode=mode, field="天黑了", estimate=2000000)
    high = pearl(3, history=[rank], **dark)
    assert (
        high.rival is None and high.amount % 10000 == 0 and high.ceiling > pearl(3, **dark).ceiling
    )
    assert pearl(3, history=[dict(rank, verified=False)], **dark) == pearl(3, **dark)


def test_tails_respect_small_headroom_and_dark_badge_precision():
    from cloud_nte.game.modules.auction.policy import price_with_tail

    # Game 66: a bare 375.325K R2 hold left the small badge ambiguous.
    kwargs = dict(
        mode="red",
        estimate=100_259,
        reds=1,
        instruments=10_000,
        field="加倍!",
        history=[previous(2, 600_520)],
    )
    assert pearl(2, **kwargs).amount == 375_326
    assert pearl(2, **kwargs, spend_limit=395_325).amount == 375_325
    assert price_with_tail(375_325, 900_000, 2, False) == 375_326
    assert price_with_tail(375_325, 375_325, 2, False) == 375_324
    assert price_with_tail(375_325, 375_325, 1, False) == 375_325
    for rd in (3, 4, 5):
        assert price_with_tail(375_325, 375_326, rd, False) == 375_326
        assert price_with_tail(375_325, 375_325, rd, False) == 375_324
    # 944,000 / 1.3 rounded up plus 111 would show an ambiguous 726.265K.
    assert price_with_tail(726_154, 1_006_480, 3, False) == 726_264
    assert price_with_tail(726_154, 726_265, 3, False) == 726_264
    assert price_with_tail(820_889, 900_000, 3, False) == 820_999
    assert price_with_tail(820_000, 820_001, 4, False) == 820_001
    assert price_with_tail(820_000, 820_000, 5, True) == 819_990
    assert price_with_tail(1_004_920, 1_004_920, 5, True) == 1_000_000


def test_stock_policy_obeys_coverage_time_and_explicit_mode():
    b = SimpleNamespace(field="标准对局", round_no=1, seconds=38, estimate=50000)
    kit = {"超级品鉴仪器", "超级鉴定仪器"}
    assert choose_tool(paid(), b, 0, kit) is None
    assert choose_tool(paid(instruments="stock"), b, 0, kit) == "超级鉴定仪器"
    assert choose_tool(paid(instruments="refill", mode="red"), b, 0, kit) == "超级鉴定仪器"
    assert choose_tool(paid(mode="red"), b, 0, {"超级品鉴仪器"}) is None
    assert (
        choose_tool(paid(mode="red"), SimpleNamespace(**{**vars(b), "estimate": 1000000}), 0, kit)
        is None
    )
    b.round_no = 2
    assert choose_tool(paid(instruments="stock", mode="red"), b, 2, kit) is None
    assert choose_tool(paid(instruments="stock", mode="red"), b, None, kit) is None
    b.seconds = 18
    assert choose_tool(paid(instruments="stock"), b, 0, kit) is None


@pytest.mark.parametrize(
    "override",
    [dict(mode="profit"), dict(assistant="小吱"), dict(venue="珊瑚场"), dict(instruments="off")],
)
def test_red_scout_requires_compatible_explicit_settings(override):
    with pytest.raises(ValueError, match="二轮品鉴"):
        AuctionConfig(**{"mode": "red", "red_scout": True, **override})


@pytest.mark.parametrize("name,value", [("永恒之心", 1_314_520), ("碧波天垂", 11_235_813)])
def test_red_scout_stays_within_original_budget_and_needs_a_verified_item(name, value):
    assert ruleset_for(AuctionConfig(mode="red", red_scout=True)) == "pearl-16"
    opts = dict(rd=2, mode="red", reds=2, estimate=value, history=[previous(2, value)])
    assert pearl(**opts, red_scout=True) == pearl(**opts)
    ordinary = pearl(**opts, targets=[name])
    target = pearl(**opts, targets=[name], red_scout=True)
    assert ordinary.amount < target.amount == target.ceiling == ordinary.ceiling
    limited = pearl(**opts, targets=[name], red_scout=True, balance_floor=39_000_000)
    assert limited.amount == limited.ceiling == 1_000_000
    assert pearl(**opts, red_scout=True, targets=["未知"]) == pearl(**opts)


def test_scout_keeps_three_red_lots_alive_without_increasing_valuation():
    opts = dict(
        rd=2,
        mode="red",
        reds=3,
        gold=2,
        estimate=217_745,
        instruments=20_000,
        history=[previous(2, 950_000, bid=891_052, estimate=152_826, visible_red=2)],
    )
    ordinary = pearl(**opts)
    scout = pearl(**opts, red_scout=True)
    assert ordinary.amount == 593_750
    assert scout.ceiling == ordinary.ceiling
    assert scout.amount == 623_438 and scout.amount * 16 > 959_000 * 10
    assert pearl(**opts, red_scout=True, balance_floor=39_400_000).amount == 600_000
    for change in (dict(reds=2), dict(reds=None), dict(field="天黑了")):
        other = {**opts, **change}
        assert pearl(**other, red_scout=True) == pearl(**other)


def test_scout_defends_rich_board_against_two_independent_high_offers():
    prior = previous(2, 1_500_009, bid=570_000, estimate=342_578, visible_red=0)
    prior["rivals"]["3"] = 985_555
    opts = dict(
        rd=2,
        mode="red",
        reds=1,
        gold=6,
        estimate=459_483,
        instruments=20_000,
        history=[prior],
    )
    scout = pearl(**opts, red_scout=True)
    assert pearl(**opts).amount == 937_506
    assert scout.amount == 1_078_132 and scout.amount * 16 > 1_700_009 * 10
    assert scout.ceiling == pearl(**opts).ceiling == 1_178_152
    for change in (dict(gold=None), dict(gold=2), dict(reds=0)):
        other = {**opts, **change}
        assert pearl(**other, red_scout=True) == pearl(**other)
    prior["rivals"]["3"] = 0
    assert pearl(**opts, red_scout=True) == pearl(**opts)


def test_scout_trims_two_red_lots_only_after_price_and_rivals_stall():
    first = previous(2, 696_969, bid=954_817, estimate=211_868, visible_red=2)
    second = previous(3, 696_969, bid=435_606, estimate=215_844, visible_red=2)
    opts = dict(
        rd=3,
        mode="red",
        reds=2,
        gold=3,
        estimate=222_807,
        instruments=10_000,
        history=[first, second],
    )
    assert pearl(**opts).amount == 906_171
    reduced = pearl(**opts, red_scout=True)
    assert reduced.amount == 833_678 and reduced.ceiling == pearl(**opts).ceiling
    for change in (
        dict(reds=3),
        dict(estimate=320_000),
        dict(history=[first, dict(second, visible_red=1)]),
        dict(history=[dict(first, verified=False), second]),
        dict(history=[dict(first, rivals={"2": 696_969}), second]),
        dict(history=[dict(first, rivals={"2": 660_000, "3": 100_000, "4": 1}), second]),
    ):
        other = {**opts, **change}
        assert pearl(**other, red_scout=True) == pearl(**other)


def test_scout_chases_verified_heart_without_the_trial_reserve():
    # Dark lot, R5. The heart was confirmed on an earlier scroll. R4 was
    # fourth. Neither the final settlement nor this turn's rank is known.
    prior = previous(5, 0, estimate=2_204_804, targets=["永恒之心"], rank=4, bid=2_350_000)
    opts = dict(
        rd=5,
        field="天黑了",
        mode="red",
        red_scout=True,
        estimate=2_256_792,
        history=[prior],
        reds=None,
        gold=5,
        instruments=10_000,
    )
    offer = pearl(**opts)
    assert offer.value == 2_956_792 and offer.amount == 3_840_000
    assert "永恒之心" in offer.reason
    assert pearl(**opts, heart_bonus=250_000).amount == 3_120_000
    assert pearl(**opts, heart_bonus=0).amount == 2_870_000
    assert pearl(**opts, balance_floor=37_159_274).amount == 2_840_000
    assert pearl(**opts, spend_limit=2_020_000).amount == 2_000_000
    assert spendable(AuctionConfig(mode="red", red_scout=True), 17_840_726, 20_000) == 17_840_726
    for change in [dict(rank=1), dict(rank=None), dict(bid=0), dict(round_no=3)]:
        assert pearl(**{**opts, "history": [dict(prior, **change)]}).value == 2_370_289
    for change in [dict(verified=False), dict(estimate=1_299_999), dict(targets=[])]:
        current = dict(opts, history=[dict(prior, **change)])
        assert pearl(**current) == pearl(**current, heart_bonus=0)
        assert "永恒之心" not in pearl(**current).reason


def test_open_heart_chase_needs_three_rival_prices_and_a_verified_deficit():
    prior = previous(3, 2_400_000, bid=2_100_000)
    opts = dict(rd=3, estimate=2_100_000, mode="red", red_scout=True, targets=["永恒之心"])
    assert pearl(**opts, history=[prior]).value == 2_800_000
    for change in [dict(bid=2_400_000), dict(rivals={"1": 2_400_000}), dict(verified=False)]:
        offer = pearl(**opts, history=[dict(prior, **change)])
        assert offer.value == 2_286_666
    assert pearl(**opts, history=[prior], heart_bonus=0).value == 2_286_666
    assert pearl(**dict(opts, red_scout=False), history=[prior]).value == 2_286_666


def test_first_scout_can_identify_during_a_colour_reveal():
    settings = AuctionConfig(mode="red", red_scout=True, instruments="stock")
    board = SimpleNamespace(field="标准对局", round_no=1, seconds=42, estimate=88104)
    kit = {"超级品鉴仪器", "超级鉴定仪器"}
    assert choose_tool(settings, board, None, kit) == "超级鉴定仪器"
    assert choose_tool(AuctionConfig(mode="profit", instruments="stock"), board, None, kit) is None
    board.round_no = 2
    assert choose_tool(settings, board, None, kit, consumed=["超级鉴定仪器"]) is None


def test_scout_thin_board_uses_half_margin_only_with_repeated_colour_reads():
    history = [
        previous(2, 780000, visible_red=0, visible_gold=2, estimate=147092),
        previous(3, 817777, visible_red=0, visible_gold=2, estimate=149078),
    ]
    opts = dict(rd=3, mode="red", reds=0, gold=3, estimate=227450, history=history, red_scout=True)
    assert pearl(**opts).ceiling == 600000
    assert pearl(**dict(opts, estimate=345174)).ceiling == 695174
    assert pearl(**opts, balance_floor=39_600_000).ceiling == 400000
    for change in (dict(gold=4), dict(gold=None), dict(field="天黑了")):
        assert pearl(**dict(opts, **change)).ceiling == 800000
    for change in (dict(visible_gold=None), dict(visible_gold=5), dict(estimate=None)):
        assert (
            pearl(**dict(opts, history=[dict(history[0], **change), history[1]])).ceiling == 800000
        )


def test_scout_flat_thin_board_keeps_rival_for_hold_without_repricing_the_lot():
    history = [
        previous(2, 1500001, visible_red=0, visible_gold=1, estimate=345056),
        previous(3, 1500001, visible_red=0, visible_gold=3, estimate=346148),
        previous(4, 1700005, visible_red=1, visible_gold=3, estimate=399625),
    ]
    history[-1]["rivals"]["3"] = 1400000
    opts = dict(rd=4, mode="red", reds=0, gold=1, estimate=401611, history=history)
    original = pearl(**opts)
    limited = pearl(**opts, red_scout=True)
    assert limited.rival == original.rival == 1700005
    assert limited.value == 1101611 and limited.amount < original.amount
    for change in (dict(reds=1), dict(gold=5), dict(estimate=451000), dict(targets=["未知"])):
        assert pearl(**dict(opts, **change), red_scout=True).value == original.value


def test_scout_does_not_count_the_same_competition_twice():
    history = [
        previous(4, 1848885, visible_red=5, estimate=628811),
        previous(5, 2000000, visible_red=6, estimate=679804),
    ]
    history[-1]["rivals"]["3"] = 1848885
    opts = dict(
        rd=5, mode="red", reds=6, gold=7, estimate=684878, instruments=20000, history=history
    )
    offer = pearl(**opts, red_scout=True)
    assert offer.value > 684878 + 700000
    assert offer == pearl(**opts) and offer.amount == 2080112


def test_scout_contested_final_round_limits_premium_and_respects_wallet():
    # Live match 97. The fourth round is the last observable rival bid.
    opts = dict(
        rd=5,
        mode="red",
        reds=4,
        gold=9,
        estimate=660_892,
        instruments=20_000,
        history=[
            previous(4, 1_232_000, visible_red=4, estimate=650_948),
            previous(5, 1_460_000, visible_red=4, estimate=653_929),
        ],
    )
    before = pearl(**opts)
    offer = pearl(**opts, red_scout=True)
    assert before.amount == 1_518_512
    assert offer.amount == before.ceiling + 50_000 == offer.ceiling == 1_607_959
    assert offer.target == 1_688_001 and offer.rival == 1_460_000
    for limit in (dict(balance_floor=38_420_000), dict(spend_limit=1_600_000)):
        constrained = pearl(**opts, red_scout=True, **limit)
        assert before.amount < constrained.amount <= constrained.ceiling <= 1_580_000

    # A lower opponent price can bind the relative increase instead.
    opts.update(estimate=411_415, reds=3, gold=6, instruments=10_000)
    opts["history"] = [
        previous(4, 900_000, visible_red=3, estimate=403_958),
        previous(5, 1_145_144, visible_red=3, estimate=409_926),
    ]
    assert pearl(**opts, red_scout=True).amount == pearl(**opts).amount * 106 // 100


def test_scout_final_round_requires_multi_red_and_two_full_rising_reveals():
    third = previous(4, 1_232_000)
    fourth = previous(5, 1_460_000, visible_red=4, estimate=653_929)
    opts = dict(
        rd=5,
        mode="red",
        reds=4,
        gold=9,
        estimate=660_892,
        instruments=20_000,
        history=[third, fourth],
    )
    for change in (
        dict(reds=2),
        dict(gold=3),
        dict(gold=None),
        dict(estimate=650_000),
        dict(estimate=1_000_000),
        dict(field="金色加倍"),
        dict(targets=["未知"]),
        dict(history=[fourth]),
        dict(history=[dict(third, verified=False), fourth]),
        dict(history=[dict(third, rivals={"1": 1_232_000}), fourth]),
        dict(history=[previous(4, 1_460_000), fourth]),
        dict(history=[previous(4, 1_459_000), fourth]),
        dict(history=[third, dict(fourth, visible_red=2)]),
        dict(history=[third, dict(fourth, estimate=None)]),
        dict(history=[third, dict(fourth, rivals={"1": 1_460_000})]),
        dict(balance_floor=38_500_000),
    ):
        args = dict(opts, **change)
        assert pearl(**args, red_scout=True) == pearl(**args), change


def test_numeric_template_conflict_cannot_submit():
    a = Sample(1, 1, "a", keypad("1,100,000"), 2, numbers={"amount": 110000})
    other = replace(a, digest="b", video_frames=2, captured_at=2)
    assert classify_pair(a, other).phase == "unknown"


def test_scout_weak_lots_and_dark_wave_replay():
    history = [
        previous(2, 710520, visible_red=0, estimate=366655),
        previous(3, 852222, visible_red=0, estimate=376605),
    ]
    ordinary = dict(rd=3, mode="red", reds=0, gold=7, estimate=379586, history=history)
    assert pearl(**ordinary).amount > 800_000
    assert pearl(**ordinary, red_scout=True).ceiling == 800_000
    assert pearl(**ordinary, red_scout=True, field="天黑了").ceiling == 800_000
    assert pearl(**ordinary, red_scout=True, field="加倍!!!").ceiling > 800_000
    history[-1]["rivals"]["3"] = 710_000
    assert pearl(**ordinary, red_scout=True).ceiling > 800_000
    history[-1]["rivals"]["3"] = 0
    history[-1]["visible_red"] = None
    assert pearl(**ordinary, red_scout=True).ceiling > 800_000

    wave = dict(
        rd=3,
        mode="red",
        field="天黑了",
        estimate=11730267,
        targets=["碧波天垂"],
        instruments=10000,
        history=[previous(3, 0, rank=2)],
    )
    assert pearl(**wave).amount == 9490000
    assert pearl(**wave, red_scout=True).amount >= 9600000
    assert pearl(**wave, red_scout=True, balance_floor=30824254).amount == 9170000
    wave["history"][0]["rank"] = 1
    assert pearl(**wave, red_scout=True).amount == 9490000


def test_scout_dark_leader_slows_only_on_verified_small_boards():
    history = [
        previous(2, 0, visible_red=0, estimate=321183),
        previous(3, 0, visible_red=0, estimate=328146),
        previous(4, 0, visible_red=0, estimate=335717, rank=1, bid=799990),
    ]
    opts = dict(
        rd=4,
        mode="red",
        field="天黑了",
        reds=1,
        gold=3,
        estimate=387705,
        instruments=10000,
        history=history,
    )
    baseline = pearl(**opts)
    limited = pearl(**opts, red_scout=True)
    assert baseline.amount == 1_170_000 and limited.amount == 1_060_000
    assert limited.ceiling == baseline.ceiling
    assert limited.reason == "暗场领先，限制加价"
    assert pearl(**opts, red_scout=True, balance_floor=39_090_000).amount == 849990
    for index, change in [
        (0, dict(visible_red=2)),
        (0, dict(visible_red=None)),
        (0, dict(estimate=1_000_000)),
        (1, dict(verified=False)),
        (2, dict(rank=2)),
        (2, dict(estimate=237705)),
    ]:
        changed = history.copy()
        changed[index] = dict(history[index], **change)
        args = dict(opts, history=changed)
        assert pearl(**args, red_scout=True) == pearl(**args)


def test_scout_doubled_round_only_slows_inferred_sparse_winning_bid():
    history = [
        previous(2, 1888888, visible_red=0, estimate=11369),
        previous(3, 1780000, visible_red=0, estimate=16840),
    ]
    history[-1]["rivals"]["4"] = 1666666
    opts = dict(rd=3, mode="red", field="加倍!!!", gold=1, estimate=299000, history=history)
    baseline = pearl(**opts)
    limited = pearl(**opts, red_scout=True)
    assert baseline.amount == 2_314_112 and limited.amount == 2_082_701
    assert limited.ceiling == baseline.ceiling and limited.amount * 10 >= baseline.amount * 9
    assert limited.reason == "加倍场少货，限制跟价"
    for change in [
        dict(reds=1),
        dict(gold=2),
        dict(estimate=500000),
        dict(field="标准对局"),
        dict(balance_floor=38_000_000),
    ]:
        args = dict(opts, **change)
        assert pearl(**args, red_scout=True) == pearl(**args)
    history[0]["visible_red"] = 1
    assert pearl(**opts, red_scout=True) == baseline
    history[0]["visible_red"] = 0
    history[-1]["rivals"]["4"] = 1
    assert pearl(**opts, red_scout=True) == pearl(**opts)


@pytest.mark.parametrize("reds,gold", [(0, 1), (1, 1), (0, 2)])
def test_scout_doubled_low_estimate_trims_once(reds, gold):
    history = [
        previous(2, 1888888, visible_red=0, estimate=11369),
        previous(3, 1780000, visible_red=0, estimate=16840),
    ]
    history[-1]["rivals"]["4"] = 1666666
    opts = dict(
        rd=3, mode="red", field="加倍!!!", reds=reds, gold=gold, estimate=17832, history=history
    )
    baseline = pearl(**opts)
    limited = pearl(**opts, red_scout=True)
    assert limited.amount == 1_966_996 and limited.amount * 100 >= baseline.amount * 85
    assert limited.ceiling == baseline.ceiling
    for change in [dict(reds=2), dict(balance_floor=38_000_000)]:
        args = dict(opts, **change)
        assert pearl(**args, red_scout=True) == pearl(**args)


@pytest.mark.parametrize("rd,amount", [(3, 829329), (4, 701756), (5, 693444)])
def test_scout_flat_single_red_preserves_hold_and_requires_full_reveal(rd, amount):
    history = [
        previous(i + 2, 693333, visible_red=1, estimate=e)
        for i, e in enumerate((157726, 177608, 196572, 196572)[: rd - 1])
    ]
    opts = dict(rd=rd, mode="red", reds=1, gold=2, estimate=196572, history=history)
    limited = pearl(**opts, red_scout=True)
    assert limited.amount == amount
    assert limited.reason == "少红估价停涨，限制跟价"
    for change in [dict(estimate=history[-1]["estimate"] + 50000), dict(estimate=150000)]:
        args = dict(opts, **change)
        assert pearl(**args, red_scout=True) == pearl(**args)
    history[-1]["rivals"].pop("4")
    assert pearl(**opts, red_scout=True) == pearl(**opts)


@pytest.mark.parametrize("rd,amount", [(4, 900010), (5, 925980)])
def test_scout_flat_dark_board_needs_verified_lead_and_no_new_red(rd, amount):
    history = [
        previous(2, 0, visible_red=0, estimate=44857, rank=2, bid=851280),
        previous(3, 0, visible_red=0, estimate=44857, rank=2, bid=851280),
        previous(4, 0, visible_red=1, estimate=95353, rank=1, bid=924720),
        previous(5, 0, visible_red=1, estimate=100427, rank=2, bid=974720),
    ][: rd - 1]
    opts = dict(rd=rd, mode="red", field="天黑了", reds=1, gold=4, estimate=105898, history=history)
    limited = pearl(**opts, red_scout=True)
    assert limited.amount == amount and limited.amount * 10 >= pearl(**opts).amount * 9
    assert limited.reason == "暗场估价停涨，收紧报价"
    args = dict(opts, reds=2)
    assert pearl(**args, red_scout=True) == pearl(**args)
    history[2]["rank"] = None
    assert pearl(**opts, red_scout=True) == pearl(**opts)


def test_scout_stalled_low_reds_require_complete_rivals():
    history = [
        previous(i + 2, 980000, estimate=e, visible_red=2)
        for i, e in enumerate((104045, 172044, 180264))
    ]
    opts = dict(rd=4, mode="red", reds=2, gold=3, history=history, estimate=187227)
    assert pearl(**opts, red_scout=True).ceiling == 800_000
    assert pearl(**opts).ceiling > 800_000
    opts["estimate"] = 240000
    assert pearl(**opts, red_scout=True).ceiling > 800_000
    opts["estimate"] = 187227
    history[-1]["rivals"].pop("4")
    assert pearl(**opts, red_scout=True).ceiling > 800_000


def test_live_third_round_clue_does_not_replace_round_heading():
    first = Sample(
        1,
        1,
        "a",
        [
            *board(number=3),
            hit("显示第一回合展示的8件藏品", 0.46, 0.736),
            hit("本局内所有金色品质藏品的平均价值为128，453。", 0.51, 0.32),
        ],
        2,
    )
    second = replace(first, video_frames=2, captured_at=2, digest="b")
    scene = classify_pair(first, second)
    assert scene.phase == "bidding" and scene.round_no == 3
    assert scene.estimate == 31000
    assert classify_pair(first, replace(second, numbers={"estimate": 310000})).phase == "unknown"


def test_rounded_badge_is_only_corroboration_for_full_reveal():
    first = Sample(1, 1, "a", [*board(button="666.67K"), hit("666,666", 0.16, 0.398)], 2)
    second = replace(first, video_frames=2, captured_at=2, digest="b")
    assert classify_pair(first, second).displayed_bid == 666666
    assert classify_pair(first, replace(second, hits=board(button="666.67K"))).displayed_bid is None
    assert classify_pair(first, replace(second, seat_no=1)).displayed_bid is None
    short = replace(first, hits=[*board(button="78.1K"), hit("78,096", 0.16, 0.398)])
    assert classify_pair(short, replace(second, hits=short.hits)).displayed_bid == 78096
    wrong = replace(short, hits=[*board(button="78.1K"), hit("78,060", 0.16, 0.398)])
    assert classify_pair(wrong, replace(second, hits=wrong.hits)).displayed_bid is None


def test_dark_rank_requires_own_highlight_badge_and_hall():
    hits = [replace(h, text="天黑了") if h.text == "加倍！" else h for h in board(button="18.75K")]
    a = Sample(1, 1, "a", hits + [hit("第3名", 0.164, 0.247)], 1)
    b = replace(a, digest="b", video_frames=2, captured_at=2)
    result = classify_pair(a, b)
    assert (result.phase, result.rank, result.displayed_bid) == ("ranked", 3, 18750)
    for h in (hits, [*board(button="18.75K"), a.hits[-1]], [*hits, hit("第2名", 0.16, 0.398)]):
        assert classify_pair(a, replace(b, hits=h)).rank is None


def test_cell_count_is_not_an_item_count_or_a_guaranteed_price():
    a = Sample(1, 1, "a", board() + [hit("本局内所有金色品质藏品的所占格数为33。", 0.48, 0.31)], 2)
    b = replace(a, digest="b", video_frames=2, captured_at=2)
    info = classify_pair(a, b)
    offer = fixed_offer(paid(), info, starting=1200000, spent=5000, history=[], reds=0, gold=0)
    assert offer.value == 311000


def test_stitch_exact_offset_and_reject_black_rows():
    np = pytest.importorskip("numpy")
    pixels = np.random.default_rng(19).integers(0, 200, (361, 282, 3), dtype=np.uint8)
    assert np.array_equal(stitch(pixels[:281], pixels[80:]), pixels)
    assert stitch(pixels[:281], np.zeros_like(pixels[:281])) is None


def coral(balance, name="小吱"):
    return [
        *(
            replace(h, text="当前：珊瑚场") if h.text.startswith("当前") else h
            for h in wallet(hall(), balance)
        ),
        hit(name, 0.903, 0.835),
    ]


TICKET = modal("匹配成功后将扣除入场费5,000，是否继续？")


def coral_steps(amount):
    return [
        TICKET,
        wallet(board(), 1195000),
        wallet(keypad("可输入范围0~1,195,000", seconds=33), 1195000),
        wallet(keypad(f"{amount:,}", seconds=26), 1195000),
    ]


@pytest.mark.parametrize("extra_lobbies", [1, 2])
async def test_delayed_entry_prompt_never_repeats_a_fee(tmp_path, monkeypatch, extra_lobbies):
    monkeypatch.setattr(task, "red_corners", lambda grid: ())
    game = sea_game(
        tmp_path,
        monkeypatch,
        coral(1200000),
        *([coral(1200000)] * extra_lobbies),
        *coral_steps(5000),
        final_card(assets=1196000, reward=1000, price=50000, value=40000),
        coral(1196000),
    )
    result = await run_session(game, paid(spend_limit=10000))
    assert result.details["ticket"] == result.details["spent"] == 5000
    clicks = [c.args for c in game.tap.await_args_list]
    assert clicks.count((0.86, 0.92)) == extra_lobbies
    assert clicks.count((0.6, 0.66)) == 1


@pytest.mark.parametrize(
    "second", [coral(1195000), coral(1200000), modal("匹配成功后将扣除入场费0，是否继续？")]
)
async def test_entry_miss_has_one_retry_only_on_identical_unpaid_lobby(
    tmp_path, monkeypatch, second
):
    lobby = coral(1200000)
    game = sea_game(tmp_path, monkeypatch, lobby, lobby, second, lobby)
    with pytest.raises(TaskError, match="未核实入场"):
        await run_session(game, paid())
    clicks = [c.args for c in game.tap.await_args_list]
    assert clicks == [(0.86, 0.92)] * (2 if second == lobby else 1)
    assert SessionBook(game.ctx).recent() == []


@pytest.mark.parametrize("dim", [True, False])
async def test_paid_loss_is_not_a_win_and_rewards_never_restore_spend_limit(
    tmp_path, monkeypatch, dim
):
    steps = coral_steps(5000)
    if dim:
        for hits in steps[2:]:
            del hits[4:6]
    monkeypatch.setattr(task, "red_corners", lambda grid: ())
    game = sea_game(
        tmp_path,
        monkeypatch,
        coral(1200000),
        *steps,
        final_card(assets=1196000, reward=1000, price=50000, value=40000),
        coral(1196000),
    )
    result = await run_session(game, paid(max_matches=10, spend_limit=10000))
    assert [a.args for a in game.tap.await_args_list].count((0.687, 0.885)) == 1
    assert result.details["won_matches"] == 0 and result.details["matches"] == 1
    assert result.details["cash_change"] == result.details["net_income"] == -4000
    assert result.details["spent"] == 5000 and "额度" in result.details["stop_reason"]
    rows = settled(tmp_path / "auction.sqlite3", "account", 0, time.time() + 5)
    assert len(rows) == 1 and rows[0]["paid"] == 0 and rows[0]["sold"] == 0
    assert not settled(tmp_path / "auction.sqlite3", "other", 0, time.time() + 5)
    assert analysis(rows)["summary"]["reward"] == 1000
    timing = analysis(rows)["recent"][0]["rounds"][0]["timing_ms"]
    assert 0 <= timing["keypad"] <= timing["to_send"]
    assert 0 <= timing["sent_left"] <= timing["plan_left"]
    assert timing["wait"] >= 0 and timing["read"] >= 0


def test_round_timing_separates_unsent_and_omits_legacy_records():
    from cloud_nte.game.modules.auction.analytics import _round_timing

    legacy = [{"bid": 20}, {"planned": 120, "timing_ms": None}]
    assert _round_timing(legacy) is None
    attempts = [
        {"planned": 0, "timing_ms": {"read": 1000}},
        {"planned": 300, "timing_ms": {"keypad": 30000}},
    ]
    assert _round_timing(attempts) == dict(
        sent=0, unsent=1, median_ms=None, p95_ms=None, min_left_ms=None
    )
    sent = [
        {"bid": 300, "timing_ms": {"to_send": i * 1000, "sent_left": 21000 - i * 1000}}
        for i in range(20, 0, -1)
    ]
    assert _round_timing(legacy + attempts + sent) == dict(
        sent=20, unsent=1, median_ms=10500, p95_ms=19000, min_left_ms=1000
    )


async def test_paid_confirmation_keeps_same_echo_without_a_second_click(tmp_path, monkeypatch):
    monkeypatch.setattr(task, "red_corners", lambda grid: ())
    game = sea_game(
        tmp_path,
        monkeypatch,
        coral(1200000),
        *coral_steps(5000),
        wallet(keypad("5,000", seconds=23), 1195000),
        wallet(keypad("5,000", seconds=18), 1195000),
        final_card(assets=1195000, reward=0, price=50000, value=60000),
        coral(1195000),
    )
    result = await run_session(game, paid(spend_limit=10000))
    confirmations = [c for c in game.tap.await_args_list if c.args == (0.687, 0.885)]
    assert len(confirmations) == 1
    assert confirmations[0].kwargs["hover_settle"] >= 0.3
    assert confirmations[0].kwargs["press_ms"] >= 140
    turn = result.details["receipts"][0]["rounds"][0]
    assert turn["submission_unknown"] and not turn["verified"]
    assert result.details["spent"] == 5000


async def test_storage_toast_requires_a_new_lobby_before_any_input(tmp_path, monkeypatch):
    from cloud_nte.game.modules.auction.session import AuctionSession

    lobby = coral(1200000)
    notice = [*lobby, hit("当前仓库剩余空间少于200格，请及时清理以免自动出售新藏品。", 0.496, 0.5)]
    game = sea_game(tmp_path, monkeypatch, notice, lobby)
    session = AuctionSession(game, paid())
    screen, pair = await session.lobby()
    assert session.storage_notice
    assert screen.phase == "lobby" and screen.assets == 1200000
    assert not any("自动出售" in h.text for sample in pair for h in sample.hits)
    game.tap.assert_not_awaited()


async def test_title_after_paid_loading_stops_without_reentry(tmp_path, monkeypatch):
    title = [hit("进入游戏", 0.501, 0.863)]
    game = sea_game(tmp_path, monkeypatch, coral(1200000), TICKET, title)
    with pytest.raises(TaskError, match="退回标题画面"):
        await run_session(game, paid())
    assert len(game.tap.await_args_list) == 2  # Match and confirm the ticket once.
    book = SessionBook(game.ctx)
    assert book.pending_unbid()[2] == {"admission": 5000}
    assert not book.recent()


@pytest.mark.parametrize(
    "second", [[], [hit("进入游戏", 0.50, 0.61)], [hit("进入游戏", 0.50, 0.86, 0.75)]]
)
def test_title_requires_two_reliable_button_frames(second):
    first = Sample(1, 1.0, "first", [hit("进入游戏", 0.501, 0.863)])
    assert classify_pair(first, Sample(2, 1.3, "second", second)).phase == "unknown"


async def test_interruption_freezes_ticket_before_another_run(tmp_path, monkeypatch):
    game = sea_game(tmp_path, monkeypatch, coral(1200000), TICKET, board())
    with pytest.raises(TaskError, match="资产"):
        await run_session(game, paid())
    book = SessionBook(game.ctx)
    report = account_analysis(book.path, "account", 0, time.time() + 5)
    assert report["pending"]["phase"] == "admission"
    assert report["pending"]["amount"] == 5000
    assert report["summary"]["cash"] == report["summary"]["matches"] == 0
    assert account_analysis(book.path, "other", 0, time.time() + 5)["pending"] is None
    book.reserve(1, 1, 60000)
    pending = account_analysis(book.path, "account", 0, 1)["pending"]
    assert pending["bid"] == 60000 and pending["bid_round"] == 1
    assert "run_id" not in pending and "account" not in pending
    game.ctx.run_id = "second"
    with pytest.raises(TaskError, match="未核对"):
        SessionBook(game.ctx).begin()


@pytest.mark.parametrize(
    "red_policy,red_value,wrong,protected,sell_all",
    [
        ("protect", 500000, False, False, False),
        ("protect", 600000, False, False, True),
        ("protect", 600000, False, True, False),
        ("protect", 123456, False, False, False),
        ("protect", 123455, False, False, False),
        ("protect", 499999, False, False, True),
        ("protect", 499999, True, False, True),
        ("protect", 499999, False, True, False),
        ("keep_all", 50000, False, False, False),
        ("keep_all", 900_000, False, True, False),
        ("sell_all", 900_000, False, True, True),
        ("sell_all", 50000, False, False, True),
        ("sell_all", 50000, True, False, True),
    ],
)
@pytest.mark.parametrize("mode", ["profit", "red"])
async def test_paid_red_settlement_matches_only_local_sale_and_stops(
    tmp_path, monkeypatch, mode, red_policy, red_value, wrong, protected, sell_all
):
    name = "哈尼娅" if mode == "red" else "小吱"
    price, nonred = (405400 if mode == "red" else 175000), 7000
    if protected:
        icon = "碧波天垂" if mode == "red" else "永恒之心"
        monkeypatch.setattr(task, "target_icons", lambda grid: ((icon, 1, 2),))
    sold = nonred + red_value if sell_all else nonred
    retained = 0 if sell_all else 2
    opening = 1195000 - price

    def card(amount):
        return [
            *final_card(assets=opening, price=price, value=nonred + red_value),
            hit("出售价值", 0.721, 0.812),
            hit(f"{amount:,}", 0.836, 0.812),
            hit("一键出售", 0.896, 0.849),
        ]

    flags = [(True,) * i + (False,) * (6 - i) for i in range(6) for _ in range(2)]
    if sell_all:
        flags.extend([(True,) * 6] * 2)
    flags.extend([(False,) * 6] * 2)
    monkeypatch.setattr(task, "filters", lambda frame: flags.pop(0))
    monkeypatch.setattr(task, "empty_bottom", lambda grid: True)
    monkeypatch.setattr(task, "red_corners", lambda grid: ((0, 0), (1, 2)))
    game = sea_game(
        tmp_path,
        monkeypatch,
        coral(1200000, name),
        *coral_steps(price),
        *[card(nonred if i else 0) for i in range(6)],
        *([card(sold - int(wrong))] if sell_all else []),
        *([[hit("获得物品", 0.5, 0.435)]] if mode == "red" else []),
        [
            hit("获得物品", 0.5, 0.435),
            hit(f"{sold:,}", 0.5, 0.581),
            hit("点击空白区域关闭", 0.5, 0.887),
        ],
        [
            *final_card(assets=opening + sold, price=price, value=nonred + red_value),
            hit("出售价值", 0.721, 0.812),
        ],
        coral(opening + sold, name),
    )
    settings = paid(
        protect_red_min={600000: 600001, 123456: 123456, 123455: 0}.get(red_value),
        mode=mode,
        red_policy=red_policy,
        red_target=None if red_policy == "sell_all" else 2,
    )
    if wrong:
        with pytest.raises(TaskError, match="含红全卖"):
            await run_session(game, settings)
        assert not any(c.args == (860 / 960, 440 / 540) for c in game.tap.await_args_list)
        return
    result = await run_session(game, settings)
    assert sum(c.args == (860 / 960, 440 / 540) for c in game.tap.await_args_list) == 1
    assert result.details["matches"] == 1 and result.details["red_acquired"] == retained
    assert result.details["won_matches"] == 1
    assert result.details["inventory_value"] == (0 if sell_all else red_value)
    assert result.details["cash_change"] == sold - price - 5000
    assert result.details["net_income"] == nonred - price - 5000 + red_value
    assert sum(abs(a.args[0] - 918 / 960) < 0.001 for a in game.tap.await_args_list) == int(
        sell_all
    )
    stats = analysis(settled(tmp_path / "auction.sqlite3", "account", 0, time.time() + 5))
    assert stats["summary"]["win_rate"] == 100 and stats["summary"]["reds"] == retained
    assert stats["summary"]["sold_with_red"] == int(sell_all)
    assert stats["recent"][0]["sale_policy"] == ("sell_all" if sell_all else "keep_red")
    assert stats["recent"][0]["red_value"] == red_value
    assert stats["recent"][0]["red_policy"] == red_policy
    assert stats["recent"][0]["protected"] is protected
    assert stats["groups"][0]["red_policy"] == red_policy
    assert stats["recent"][0]["red_total"] == 2
    assert stats["summary"]["active_win_rate"] == 100
    assert (
        account_analysis(
            tmp_path / "auction.sqlite3",
            "account",
            0,
            time.time() + 5,
            "profit" if mode == "red" else "red",
        )["summary"]["matches"]
        == 0
    )
    assert (
        account_analysis(tmp_path / "auction.sqlite3", "account", 0, time.time() + 5, "red")[
            "pending"
        ]
        is None
    )
    assert any(a.args == (860 / 960, 440 / 540) for a in game.tap.await_args_list)
    assert stats["rounds"][0]["wins"] == 1


@pytest.mark.parametrize("mode", ["profit", "red"])
@pytest.mark.parametrize(
    "case", ["partial", "all", "duplicate", "excess", "balance", "venue", "unrelated"]
)
async def test_post_exit_credit_closes_only_an_exact_sale_and_halts_collection(
    tmp_path, monkeypatch, mode, case
):
    name = "哈尼娅" if mode == "red" else "小吱"
    price = 405_400 if mode == "red" else 175_000
    red, sold, credit = 1_014_152, 421_119, 59_440
    if case in ("all", "excess"):
        credit = red + int(case == "excess")
    wallet_before = 1_195_000 - price
    value = red + sold

    def popup(amount):
        return [
            hit("获得物品", 0.5, 0.435),
            hit(f"{amount:,}", 0.508, 0.581),
            hit("点击空白区域关闭", 0.5, 0.887),
        ]

    def card(balance, quote):
        return [
            *final_card(assets=balance, price=price, value=value),
            hit("出售价值", 0.721, 0.812),
            hit(f"{quote:,}", 0.836, 0.812),
            hit("一键出售", 0.896, 0.849),
        ]

    flags = [(True,) * 5 + (False,)] * 2 + [(False,) * 6] * 2
    monkeypatch.setattr(task, "filters", lambda frame: flags.pop(0))
    monkeypatch.setattr(task, "empty_bottom", lambda grid: True)
    monkeypatch.setattr(task, "red_corners", lambda grid: ((0, 0), (1, 2)))
    after = wallet_before + sold + credit
    extra = popup(credit)
    if case == "unrelated":
        extra.append(hit("确认出售", 0.5, 0.7))
    game = sea_game(
        tmp_path,
        monkeypatch,
        coral(1_200_000, name),
        *coral_steps(price),
        card(wallet_before, sold),
        popup(sold),
        card(wallet_before + sold, 0),
        extra,
        *([extra] if case == "duplicate" else []),
        wallet(hall(), after) if case == "venue" else coral(after - int(case == "balance"), name),
    )
    config = paid(
        mode=mode,
        red_policy="protect" if mode == "red" else "keep_all",
        max_matches=10,
        red_target=4,
    )
    path = tmp_path / "auction.sqlite3"
    if case in ("partial", "all"):
        result = await run_session(game, config)
        assert result.details["matches"] == 1
        assert "疑似藏品仓库已满" in result.details["stop_reason"]
        assert result.details["return_credit"] == credit
        assert result.details["sold"] == sold + credit
        assert result.details["cash_change"] == after - 1_200_000
        assert result.details["net_income"] == value - price - 5_000
        assert result.details["inventory_value"] == red - credit
        assert result.details["red_acquired"] == 0
        report = account_analysis(path, "account", 0, time.time() + 5)
        assert not report["pending"] and report["storage_warning"]["credit"] == credit
        assert report["recent"][0]["return_credit"] == credit
        partial = case == "partial"
        assert report["recent"][0]["sale_policy"] == ("partial_red" if partial else "converted_all")
        assert report["recent"][0]["red_acquired"] == (None if partial else 0)
        summary = report["summary"]
        assert summary["unknown_red_counts"] == summary["kept_red"] == int(partial)
        assert summary["red_cost"] is None
        assert summary["red_value"] == red - credit
        assert not summary["sold_with_red"]
        assert summary["return_credit"] == credit
        game.ctx.run_id = "next"
        with pytest.raises(TaskError, match="疑似藏品仓库已满"):
            SessionBook(game.ctx).begin(retaining=True)
        assert game.tap.await_args.args == (0.5, 0.76)
    else:
        with pytest.raises(TaskError):
            await run_session(game, config)
        report = account_analysis(path, "account", 0, time.time() + 5)
        assert not report["recent"] and not report["storage_warning"]
        assert report["pending"]["phase"] == "sale"
    taps = [a.args for a in game.tap.await_args_list]
    assert taps.count((860 / 960, 440 / 540)) == 1
    assert taps.count((0.5, 0.76)) == (1 if case in {"excess", "unrelated"} else 2)


def test_storage_confirmation_is_scoped_to_one_account_and_one_closed_receipt(
    client, settings, account
):
    from cloud_nte.web.sharing import allowed_path

    ctx = SimpleNamespace(
        expected_uid="10001", run_id="first", artifact_dir=settings.data_dir / "artifacts"
    )
    book = SessionBook(ctx)
    book.begin()

    def stage_credit(book):
        book.admit(1, 2_000_000, 5000)
        book.action(1, "admission", 2_000_000, 5000, venue="珊瑚场")
        book.reserve(1, 1, 480_000)
        book.action(1, "won", 1_995_000, 480_000)
        book.action(
            1, "sale", 1_515_000, 421_119, reds=4, red_value=1_014_152, sale_policy="keep_red"
        )

    stage_credit(book)
    receipt = dict(
        ended=30,
        return_credit=59_440,
        sold=480_559,
        red_total=4,
        red_value=1_014_152,
        inventory_value=954_712,
        sale_policy="partial_red",
        paid=480_000,
        ticket=5000,
        refill=0,
        assets=1_995_559,
    )
    with pytest.raises(TaskError, match="停止核销"):
        book.close(1, dict(receipt, sold=421_119))
    book.close(1, receipt)
    path = f"/api/v1/accounts/{account['id']}/auction-analysis"
    endpoint = path + "/storage-cleared"
    assert not allowed_path(endpoint, "POST")

    def warning():
        return client.get(path + "?start=0&end=1&mode=dividend").json()["storage_warning"]

    version = warning()["version"]
    assert account_analysis(book.path, "other", 0, 1)["storage_warning"] is None
    ctx.run_id = "next"
    with pytest.raises(TaskError, match="请先手动整理"):
        SessionBook(ctx).begin(retaining=True)
    assert client.post(endpoint, json={}).status_code == 422
    assert client.post(endpoint, json={"version": "0" * 64}).status_code == 409
    assert (
        client.post(
            endpoint.replace(account["id"], "0" * 32), json={"version": version}
        ).status_code
        == 404
    )
    assert client.post(endpoint, json={"version": version}).status_code == 200
    assert warning() is None
    assert client.post(endpoint, json={"version": version}).status_code == 409
    assert settled(book.path, "10001", 0, 31) == [receipt]
    next_book = SessionBook(ctx)
    next_book.begin(retaining=True)
    stage_credit(next_book)
    next_book.close(1, receipt)
    assert warning()["version"] != version
    assert client.post(endpoint, json={"version": version}).status_code == 409
    ctx.run_id = "no_collection"
    cash_book = SessionBook(ctx)
    cash_book.begin(retaining=False)
    cash_book.action(1, "admission", 2_000_000, 5000, venue="珊瑚场")
    assert client.post(endpoint, json={"version": warning()["version"]}).status_code == 409


async def test_unverified_filters_cannot_sell_or_retry(tmp_path, monkeypatch):
    monkeypatch.setattr(task, "red_corners", lambda grid: ())
    game = sea_game(
        tmp_path,
        monkeypatch,
        coral(1200000),
        *coral_steps(175000),
        final_card(assets=1195000 - 175000, price=175000),
    )
    with pytest.raises(TaskError, match="红品"):
        await run_session(game, paid())
    assert game.tap.await_args_list[-1].args == (0.687, 0.885)
    game.ctx.run_id = "retry"
    with pytest.raises(TaskError):
        SessionBook(game.ctx).begin()


def test_statistics_empty_range_and_ownership(client, account):
    path = f"/api/v1/accounts/{account['id']}/auction-analysis"
    assert client.get(path + "?start=0&end=1").json()["summary"]["matches"] == 0
    assert client.get(path + "?start=3&end=1").status_code == 422
    assert client.get(path + "?start=0&end=1&mode=unknown").status_code == 422
    assert client.get(path.replace(account["id"], "0" * 32) + "?start=0&end=1").status_code == 404


def test_weekly_history_respects_settlement_time_even_after_late_reconciliation(tmp_path):
    ctx = SimpleNamespace(expected_uid="a", run_id="test", artifact_dir=tmp_path / "artifacts")
    book = SessionBook(ctx)
    book.begin()
    with book.write() as db:
        db.executemany(
            "INSERT INTO sea_games(account,run_id,ordinal,receipt) VALUES (?, 'test', ?, ?)",
            [
                ("a", 1, '{"ended":30}'),
                ("a", 2, '{"ended":10}'),
                ("a", 3, '{"ended":20}'),
                ("a", 4, None),
                ("b", 1, '{"ended":22}'),
            ],
        )
    assert settled(book.path, "a", 10, 30) == [{"ended": 20}, {"ended": 10}]
    assert settled(book.path, "a", 30, 40) == [{"ended": 30}]


@pytest.mark.parametrize(
    "bad",
    [
        {"defense_bid": 0},
        {"defense_bid": True},
        {"heart_bonus": -1},
        {"wave_bonus": 1_000_000_000},
        {"protect_red_min": "100000"},
        {"bid_aggressiveness": "unknown"},
        {"mode": "dividend", "heart_bonus": 0},
    ],
)
def test_invalid_strategy_overrides(bad):
    with pytest.raises(ValidationError):
        AuctionConfig.model_validate({"mode": "red", **bad})


def test_optional_prices_and_replay_respect_zero_overrides():
    from scripts.replay_auction import replay_offer

    assert pearl(defense_bid=800_000).amount == 780_000
    assert pearl(defense_bid=600_000, spend_limit=400_000).amount == 380_000
    assert pearl(venue="珊瑚场", defense_bid=260_000).amount == 255_000
    settings = dict(mode="red", assistant="小吱", venue="真珠场", heart_bonus=0, wave_bonus=123456)
    targets = ("永恒之心", "碧波天垂", "碧波天垂")
    base = pearl(estimate=11_000_000, targets=targets, **dict(settings, wave_bonus=0))
    offer = pearl(estimate=11_000_000, targets=targets, **settings)
    assert offer.ceiling == base.ceiling + 123456
    turn = dict(round_no=1, estimate=11_000_000, targets=targets, available=40_000_000)
    assert replay_offer(dict(settings, field="标准对局"), turn, []) == offer


@pytest.mark.parametrize("rd, rival", [(3, 950_000), (4, 950_000), (5, 920_000)])
def test_aggressive_only_raises_strong_verified_pearl_bids(rd, rival):
    opts = dict(rd=rd, history=[previous(rd, rival)], estimate=1_000_000)
    standard = pearl(**opts)
    assert standard == pearl(**opts, bid_aggressiveness="standard")
    stronger = pearl(**opts, bid_aggressiveness="aggressive")
    assert standard.amount < stronger.amount <= stronger.ceiling == standard.ceiling
    for changes in [
        dict(estimate=229_999),
        dict(venue="珊瑚场"),
        dict(history=[]),
        dict(history=[dict(previous(rd, rival), verified=False)]),
    ]:
        current = {**opts, **changes}
        assert pearl(**current) == pearl(**current, bid_aggressiveness="aggressive")
    for limit, floor in [(500_000, 0), (2_000_000, 39_250_000), (50_000, 39_999_997)]:
        offer = pearl(
            **opts, bid_aggressiveness="aggressive", spend_limit=limit, balance_floor=floor
        )
        assert 0 <= offer.amount <= offer.ceiling <= min(limit - 20_000, 40_000_000 - floor)


@pytest.mark.parametrize("every,expected", [(None, [1, 5]), (3, [1, -3]), (4, [1, -4])])
async def test_storage_batches_three_retaining_wins_and_resets_after_cleanup(
    tmp_path, monkeypatch, every, expected
):
    from cloud_nte.game.modules.auction import session

    lobby = coral(1_200_000)
    loss = final_card(assets=1_200_000, reward=5000, price=50000, value=40000)
    price, sold = 175_000, 180_000  # Sale covers the ticket and winning bid.
    win = [
        *coral_steps(price),
        [
            *final_card(assets=1_020_000, price=price, value=230_000),
            hit("出售价值", 0.721, 0.812),
            hit("180,000", 0.836, 0.812),
            hit("一键出售", 0.896, 0.849),
        ],
        [
            hit("获得物品", 0.5, 0.435),
            hit(f"{sold:,}", 0.5, 0.581),
            hit("点击空白区域关闭", 0.5, 0.887),
        ],
        [
            *final_card(assets=1_200_000, price=price, value=230_000),
            hit("出售价值", 0.721, 0.812),
        ],
        lobby,
    ]
    flags = ([(True,) * 5 + (False,)] * 2 + [(False,) * 6] * 2) * 4
    monkeypatch.setattr(task, "filters", lambda frame: flags.pop(0))
    monkeypatch.setattr(task, "empty_bottom", lambda grid: True)
    monkeypatch.setattr(task, "red_corners", lambda grid: ((0, 0), (1, 2)))
    game = sea_game(tmp_path, monkeypatch, lobby, *win, *coral_steps(price), loss, lobby, *win * 3)
    checks = []

    async def check_storage(current, index, hall, pair, *, periodic=False):
        checks.append(-index if periodic else index)
        return hall, pair

    monkeypatch.setattr(session, "ensure_space", check_storage)
    settings = paid(
        max_matches=5, red_policy="keep_all", clean_full_warehouse=True, warehouse_clean_every=every
    )
    result = await run_session(game, settings)
    assert result.details["won_matches"] == 4
    assert checks == expected


@pytest.mark.parametrize("every", [None, 1, 3])
async def test_storage_toast_after_loss_schedules_one_check_on_next_stable_lobby(
    tmp_path, monkeypatch, every
):
    from cloud_nte.game.modules.auction import session

    monkeypatch.setattr(task, "red_corners", lambda grid: ())
    lobby = coral(1_200_000)
    notice = [*lobby, hit("当前仓库剩余空间少于200格，请及时清理以免自动出售新藏品。", 0.496, 0.5)]
    loss = final_card(assets=1_200_000, reward=5000, price=50000, value=40000)
    game = sea_game(
        tmp_path,
        monkeypatch,
        lobby,
        *coral_steps(5000),
        loss,
        notice,
        lobby,
        *coral_steps(5000),
        loss,
        lobby,
        *coral_steps(5000),
        loss,
        lobby,
    )
    checks = []

    async def check_storage(current, index, hall, pair, *, periodic=False):
        assert hall.phase == "lobby" and hall.assets == 1_200_000
        assert not any("自动出售" in h.text for sample in pair for h in sample.hits)
        checks.append(-index if periodic else index)
        return hall, pair

    monkeypatch.setattr(session, "ensure_space", check_storage)
    settings = paid(
        max_matches=3,
        red_policy="keep_all",
        clean_full_warehouse=True,
        defense_bid=10000,
        warehouse_clean_every=every,
    )
    result = await run_session(game, settings)
    assert result.details["matches"] == 3
    assert checks == {None: [1, 2], 1: [1, -1, -2, -3], 3: [1, 2, -3]}[every]
    updates = [
        c.args[0]
        for c in game.ctx.emit.call_args_list
        if "阶段性汇报" in c.args[0].get("message", "")
    ]
    assert len(updates) == 3 and "3/3 局" in updates[-1]["message"]
    final = updates[-1]["details"]
    assert final["remaining_seconds"] == final["win_rate"] == final["won_matches"] == 0
    assert final["cumulative_net_income"] == final["cumulative_cash_change"] == 0


def test_weak_single_red_requires_two_high_consensus_rounds():
    history = [
        dict(round_no=n, verified=True, visible_red=1, rivals={"1": 1000000, "2": 1500000, "3": 0})
        for n in (2, 3)
    ]
    opts = dict(mode="red", history=history, estimate=420539)
    assert pearl(4, reds=1, **opts).ceiling > 1000000
    history[0]["rivals"]["1"] -= 1
    assert pearl(4, reds=1, **opts).ceiling == 999999
    assert pearl(4, reds=1, balance_floor=39950000, **opts).ceiling == 50000
    assert pearl(4, reds=2, **opts).ceiling > 1000000
    assert pearl(4, reds=1, **dict(opts, estimate=500000)).ceiling > 1000000
    history[-1]["visible_red"] = 0
    assert pearl(4, reds=1, **opts).ceiling > 1000000


@pytest.mark.parametrize("venue", ["真珠场", "珊瑚场"])
@pytest.mark.parametrize("mode", ["profit", "red"])
def test_hidden_value_and_decisive_price_do_not_drop_at_million(venue, mode):
    samples = [990_000, 999_999, 1_000_000, 1_100_000, 1_600_000, 1_750_000, 2_500_000]
    offers = [pearl(3, venue=venue, mode=mode, estimate=n) for n in samples]
    assert [x.value for x in offers] == sorted(x.value for x in offers)
    assert [x.amount for x in offers] == sorted(x.amount for x in offers)
    assert offers[-1].value == 2_500_000
    assert offers[-2].value == (2_100_000 if venue == "真珠场" else 1_750_000)


def test_large_consensus_is_bounded_by_evidence_and_wallet():
    prior = dict(round_no=4, verified=True, rivals={"1": 3_000_000, "3": 2_100_000, "4": 0})
    opts = dict(mode="red", history=[prior], reds=1)
    offer = pearl(5, **opts)
    assert offer.value == 2_415_000 and 2_000_000 < offer.amount <= offer.ceiling
    assert pearl(5, **opts, balance_floor=39_950_000).amount <= 50_000
    assert pearl(5, **dict(opts, reds=0, gold=1)).value == 1_800_000
    prior["rivals"]["3"] = 3_000_000
    assert pearl(5, **opts).value == 3_000_000
    prior["rivals"]["3"] = 699_999
    assert pearl(5, **opts).value == 750_000


def test_target_competition_and_opening_caps():
    assert pearl(mode="red", defense_bid=510_000).amount == 490_000
    assert pearl(mode="red", balance_floor=39_900_000).amount == 100_000
    assert pearl(2, mode="red", assistant="小吱", history=[previous(2, 1_100_000)]).amount == 687611
    for name, estimate, minimum in [
        ("永恒之心", 1_300_000, 2_000_000),
        ("碧波天垂", 12_000_000, 9_000_000),
    ]:
        opts = dict(mode="red", estimate=estimate, targets=[name])
        assert pearl(**opts).amount > minimum
        final = pearl(5, **opts, history=[previous(5, 1_000_000)])
        assert final.target == 1_080_001
        assert final.ceiling * 96 // 100 <= final.amount <= final.ceiling


@pytest.mark.parametrize(
    "counts", [(30, 30, 40, 40, 50, 60), (30, 30) * 4, (30, None), (30, 29), (30, 30, 29, 40)]
)
async def test_paid_preview_waits_only_before_reservation(tmp_path, monkeypatch, counts):
    monkeypatch.setattr(task, "red_corners", lambda grid: ())
    game = sea_game(
        tmp_path,
        monkeypatch,
        coral(1200000),
        *([TICKET] * (len(counts) // 2 - 1)),
        *coral_steps(5000),
        final_card(assets=1196000, reward=1000, price=50000, value=40000),
        coral(1196000),
    )
    capture = game.frame
    frames = iter([10, 20, *counts])

    async def frame(fresh):
        current = await capture(fresh)
        return replace(current, video_frames=next(frames, current.video_frames))

    game.frame = frame
    if counts[-1] == 60:
        result = await run_session(game, paid(spend_limit=10000))
        assert result.details["ticket"] == 5000
        assert (
            sum("仅被动复读" in c.args[0].get("message", "") for c in game.ctx.emit.call_args_list)
            == 2
        )
    else:
        with pytest.raises(TaskError, match="门票预览帧"):
            await run_session(game, paid(spend_limit=10000))
        assert not SessionBook(game.ctx).recent()
    clicks = [c.args for c in game.tap.await_args_list]
    assert clicks.count((0.86, 0.92)) == 1
    assert clicks.count((0.6, 0.66)) == int(counts[-1] == 60)
