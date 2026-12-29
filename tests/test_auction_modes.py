"""Additional paid-hall scenarios, including settlement and interrupted operations."""

import time
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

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
        dict(minutes=721),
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
        assert "出售普通藏品" in reason(keep.model_copy(update={"red_policy": "sell_all"}))
    assert reason(paid(), remaining=90)
    assert reason(paid(), assets=999_999)
    assert reason(paid(balance_floor=1_995_000))
    assert spendable(paid(balance_floor=1_800_000), 2_000_000, 5000) == 2_000_000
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
    scanned_rows=None,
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
        scanned_rows=scanned_rows,
        targets=targets,
    )


def previous(rd, rival, **extra):
    return dict(round_no=rd - 1, verified=True, rivals={"1": rival, "3": 0, "4": 1}, **extra)


@pytest.mark.parametrize("mode,base,coral", [("profit", 450000, 180000), ("red", 462000, 220000)])
def test_opening_defense_ignores_previous_prices(mode, base, coral):
    assert ruleset_for(AuctionConfig(mode=mode)) == ("pearl-21" if mode == "red" else "pearl-20")
    assert ruleset_for(paid(mode=mode)) == "coral-6"
    options = dict(mode=mode, assistant="小吱")
    # With just 12,000 revealed, 小吱 adds it to the 450,000 base only in red mode.
    assert pearl(**options).amount == 430_000
    assert pearl(**options, venue="珊瑚场").amount == coral - 5000
    expected = 439_000
    assert pearl(2, **options).amount == expected
    prior = previous(2, 900001)
    assert pearl(2, **options, history=[prior]).amount == expected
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


@pytest.mark.parametrize("rd", [2, 3, 4, 5])
@pytest.mark.parametrize("mode", ["profit", "red"])
@pytest.mark.parametrize("field", ["标准对局", "天黑了"])
@pytest.mark.parametrize("name,estimate", [("永恒之心", 1_300_000), ("碧波天垂", 11_235_813)])
def test_named_target_ignores_rival_prices_and_ranks(rd, mode, field, name, estimate):
    opts = dict(mode=mode, field=field, estimate=estimate, targets=(name,), spend_limit=1_210_000)
    result = pearl(rd, **opts)
    assert result.target is result.rival is None
    assert 0 < result.amount <= result.ceiling == 1_190_000
    for rank in (1, 3, 4, None):
        for price in (1, 600_000, 1_100_000, 99_999_999):
            assert pearl(rd, **opts, history=[previous(rd, price, rank=rank)]) == result


def test_compensation_and_visibility_do_not_replace_evidence():
    assert pearl(3, estimate=1, reds=3, gold=5).value == 1100000
    assert pearl(3, estimate=907065, reds=4, gold=3).value == 1607065
    assert pearl(3, estimate=1, venue="珊瑚场").value == 280001
    assert pearl(3, estimate=1300000, reds=1) == pearl(3, estimate=1300000, reds=None)
    assert (
        pearl(3, estimate=1300000, reds=1).ceiling
        < pearl(3, estimate=1300000, targets=("永恒之心",)).ceiling
    )


@pytest.mark.parametrize("mode,scout", [("profit", False), ("red", False), ("red", True)])
@pytest.mark.parametrize("field", ["标准对局", "天黑了", "金色加倍", "福利多多"])
@pytest.mark.parametrize("rd", [2, 3, 4, 5])
@pytest.mark.parametrize("rows", [None, 15, 21, 25])
def test_ordinary_offer_ignores_all_rival_prices_and_ranks(mode, scout, field, rd, rows):
    for estimate, reds, gold in [
        (100_259, 1, 0),
        (202_628, 0, 5),
        (420_539, 1, 4),
        (679_804, 6, 5),
        (1_200_000, 2, 6),
        (11_730_267, None, None),
    ]:
        turns = [
            dict(
                round_no=n,
                verified=True,
                estimate=estimate - 100,
                visible_red=reds,
                visible_gold=gold,
                scanned_rows=rows,
                bid=900_000,
            )
            for n in range(1, rd)
        ]
        opts = dict(
            rd=rd,
            mode=mode,
            red_scout=scout,
            field=field,
            estimate=estimate,
            reds=reds,
            gold=gold,
            history=turns,
            scanned_rows=rows,
            instruments=10000,
        )
        expected = pearl(**opts)
        assert expected.rival is None and expected.target is None
        for rank, bids in [
            (1, [0, 0, 0]),
            (2, [900_001]),
            (3, [11, 1_000_000, 1_500_000]),
            (4, [3_000_000, 8_000_000, 90_000_000]),
        ]:
            for t in turns:
                t.update(
                    rank=rank,
                    rivals={str(i): x * t["round_no"] for i, x in enumerate(bids)},
                    rival=max(bids),
                    target=40_000_000,
                )
            assert pearl(**opts) == expected


def test_ordinary_sixth_round_checks_eligibility_only():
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
        assert pearl(**opts, targets=(target,), balance_floor=39999990) == with_target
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
        high.rival is None
        and high.amount % 10000 == 0
        and high == pearl(3, history=[dict(round_no=2, verified=True)], **dark)
    )
    assert pearl(3, history=[dict(rank, verified=False)], **dark) == pearl(3, **dark)


def test_tails_respect_small_headroom_and_dark_badge_precision():
    from cloud_nte.game.modules.auction.policy import price_with_tail

    # The old hold was tied to an opponent. A binding budget still needs an exact badge.
    opts = dict(mode="red", estimate=100_259, reds=1, instruments=10_000)
    assert pearl(2, **opts, history=[previous(2, 600_520)], spend_limit=395_325).amount == 375_324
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
    [dict(mode="profit"), dict(venue="珊瑚场"), dict(instruments="off")],
)
def test_red_scout_requires_compatible_explicit_settings(override):
    with pytest.raises(ValueError, match="二轮品鉴"):
        AuctionConfig(**{"mode": "red", "red_scout": True, **override})


@pytest.mark.parametrize("name,value", [("永恒之心", 1_314_520), ("碧波天垂", 11_235_813)])
def test_red_scout_stays_within_original_budget_and_needs_a_verified_item(name, value):
    assert ruleset_for(AuctionConfig(mode="red", red_scout=True)) == "pearl-21"
    opts = dict(rd=2, mode="red", reds=2, estimate=value, history=[previous(2, value // 3)])
    assert pearl(**opts, red_scout=True) == pearl(**opts)
    ordinary = pearl(**opts, targets=[name])
    target = pearl(**opts, targets=[name], red_scout=True)
    assert ordinary == target and target.amount == target.ceiling
    limited = pearl(**opts, targets=[name], red_scout=True, balance_floor=39_000_000)
    assert limited == target
    assert pearl(**opts, red_scout=True, targets=["未知"]) == pearl(**opts)


@pytest.mark.parametrize("rd", [2, 3, 4, 5])
def test_repeated_red_evidence_only_boosts_collection_mode_within_budget(rd):
    prior = previous(rd, 0, estimate=628_811, visible_red=5)
    opts = dict(rd=rd, estimate=679_804, reds=6, gold=5, history=[prior])
    red = pearl(**opts, mode="red", red_scout=True)
    assert red.value == 1_579_804 and red.target is None and red.rival is None
    assert pearl(**opts, mode="red") == red
    assert pearl(**opts).value == 1_379_804
    assert pearl(**dict(opts, reds=3), mode="red").value == 1_379_804
    assert (
        pearl(**dict(opts, reds=9, history=[dict(prior, visible_red=8)]), mode="red").value
        == 1_679_804
    )
    for change in [
        dict(visible_red=3),
        dict(visible_red=None),
        dict(verified=False),
        dict(round_no=rd - 2),
    ]:
        assert pearl(**dict(opts, history=[dict(prior, **change)]), mode="red").value == 1_379_804
    assert pearl(**opts, mode="red", balance_floor=39_950_000).ceiling == red.ceiling
    assert pearl(**opts, mode="red", spend_limit=100_000).ceiling == 80_000
    assert pearl(**dict(opts, estimate=2_500_000), mode="red").value == 2_500_000


def test_scout_retains_priced_heart_evidence_but_never_chases_rank_or_deficit():
    prior = previous(5, 2_400_000, estimate=2_204_804, targets=["永恒之心"], rank=4, bid=2_350_000)
    opts = dict(
        rd=5, field="天黑了", mode="red", red_scout=True, estimate=2_256_792,
        reds=None, gold=5, instruments=10_000,
    )
    offer = pearl(**opts, history=[prior])
    assert offer.value == 2_370_289 and "永恒之心" in offer.reason
    assert offer == pearl(**opts, history=[prior], heart_bonus=250_000)
    assert offer.amount > pearl(**opts, history=[prior], heart_bonus=0).amount
    assert pearl(**opts, history=[prior], spend_limit=2_020_000).amount == 2_000_000
    for change in [dict(rank=1), dict(rank=None), dict(bid=0), dict(rivals={"1": 2_400_000})]:
        assert pearl(**opts, history=[dict(prior, **change)]) == offer
    for change in [dict(verified=False), dict(estimate=1_299_999), dict(targets=[])]:
        current = dict(opts, history=[dict(prior, **change)])
        assert pearl(**current) == pearl(**current, heart_bonus=0)
        assert "永恒之心" not in pearl(**current).reason


def test_first_scout_can_identify_during_a_colour_reveal():
    settings = AuctionConfig(mode="red", red_scout=True, instruments="stock")
    board = SimpleNamespace(field="标准对局", round_no=1, seconds=42, estimate=88104)
    kit = {"超级品鉴仪器", "超级鉴定仪器"}
    assert choose_tool(settings, board, None, kit) == "超级鉴定仪器"
    assert choose_tool(AuctionConfig(mode="profit", instruments="stock"), board, None, kit) is None
    board.round_no = 2
    assert choose_tool(settings, board, None, kit, consumed=["超级鉴定仪器"]) is None


@pytest.mark.parametrize("rd", [3, 4, 5])
@pytest.mark.parametrize("mode", ["profit", "red"])
def test_flat_lot_needs_two_known_red_counts_and_a_small_gain(rd, mode):
    prior = previous(rd, 1_700_005, estimate=140_000, visible_red=1)
    opts = dict(mode=mode, rd=rd, estimate=149_078, reds=1, gold=2, history=[prior])
    flat = pearl(**opts)
    assert flat.value == 600_000 and "停涨" in flat.reason
    assert flat.amount == flat.ceiling * 90 // 100 + 111
    for change in [
        dict(visible_red=None),
        dict(visible_red=0),
        dict(estimate=150_000),
        dict(estimate=99_078),
        dict(estimate=None),
    ]:
        fresh = pearl(**dict(opts, history=[dict(prior, **change)]))
        assert fresh.value == 700_000 and "停涨" not in fresh.reason
    for change in [dict(reds=None), dict(gold=None), dict(history=[dict(prior, verified=False)])]:
        assert pearl(**dict(opts, **change)).value == (850_000 if "history" in change else 849_078)
    dark = pearl(**opts, field="天黑了")
    assert dark.ceiling == flat.ceiling and dark.amount % 10 == 0
    bonus = pearl(**opts, field="加倍!!!")
    assert bonus.ceiling == flat.ceiling + 450_000
    assert pearl(**opts, spend_limit=120_123).amount == 100_123


def test_only_priced_named_icons_activate_premium_without_peer_evidence():
    prior = previous(3, 2_400_000, estimate=1_299_999, targets=["永恒之心"], bid=2_100_000)
    opts = dict(
        mode="red", red_scout=True, rd=3, estimate=1_299_999, history=[prior], reds=3, gold=4
    )
    for targets in [(), ("永恒之心",), ("碧波天垂",), ("烟云盏",), ("未知",)]:
        assert pearl(**opts, targets=targets).rival is None
    assert pearl(**dict(opts, estimate=2_000_000)).rival is None
    assert "永恒之心" in pearl(**dict(opts, estimate=1_300_000), targets=("永恒之心",)).reason
    assert "永恒之心" in pearl(**dict(opts, history=[dict(prior, estimate=1_300_000)])).reason


def test_numeric_template_conflict_cannot_submit():
    a = Sample(1, 1, "a", keypad("1,100,000"), 2, numbers={"amount": 110000})
    other = replace(a, digest="b", video_frames=2, captured_at=2)
    assert classify_pair(a, other).phase == "unknown"


def test_scout_dark_wave_replay():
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
    assert pearl(**wave, red_scout=True).amount == 9490000
    assert pearl(**wave, red_scout=True, balance_floor=30824254).amount == pearl(**wave, red_scout=True).amount
    wave["history"][0]["rank"] = 1
    assert pearl(**wave, red_scout=True).amount == 9490000


@pytest.mark.parametrize(
    "reds,gold,expected", [(0, 0, 350000), (0, 2, 450000), (1, 1, 500000), (2, 7, 700000)]
)
def test_colour_allowance_uses_only_visible_goods(reds, gold, expected):
    history = [previous(2, 3_000_000, visible_red=reds, estimate=180_000)]
    opts = dict(mode="red", history=history, estimate=202_628, reds=reds, gold=gold)
    base = pearl(2, **opts)
    assert base.value == max(202_628, (reds + gold) * 50000) + expected
    assert pearl(2, **opts, red_scout=True) == base
    assert pearl(2, **opts, venue="珊瑚场").value == max(202_628, (reds + gold) * 50000) + 280000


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


@pytest.mark.parametrize("fault", ["", "fee", "paid"])
async def test_late_entry_button_only_waits_on_the_expected_fee(tmp_path, monkeypatch, fault):
    monkeypatch.setattr(task, "red_corners", lambda grid: ())
    partial = TICKET[:-1]
    if fault == "fee":
        partial = modal("匹配成功后将扣除入场费20,000，是否继续？")[:-1]
    if fault == "paid":
        partial.append(hit("付费时长", 0.8, 0.15, 0.4))
    game = sea_game(
        tmp_path,
        monkeypatch,
        coral(1200000),
        partial,
        *coral_steps(5000),
        final_card(assets=1196000, reward=1000, price=50000, value=40000),
        coral(1196000),
    )
    if fault:
        with pytest.raises(TaskError, match="未核实入场"):
            await run_session(game, paid(spend_limit=10000))
    else:
        result = await run_session(game, paid(spend_limit=10000))
        assert result.details["ticket"] == 5000
    taps = [c.args for c in game.tap.await_args_list]
    assert taps.count((0.86, 0.92)) == 1
    assert taps.count((0.6, 0.66)) == int(not fault)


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
    assert confirmations[0].kwargs["hover_settle"] == 0.48
    assert confirmations[0].kwargs["press_ms"] == 220
    turn = result.details["receipts"][0]["rounds"][0]
    assert turn["confirmation_stalled"] and turn["submission_unknown"] and not turn["verified"]
    assert result.details["spent"] == 5000


@pytest.mark.parametrize("fades", [False, True])
def test_brief_storage_toast_carries_no_lobby_permission(fades):
    lobby = coral(1_200_000)
    toast = hit("当前仓库剩余空间少于200格，请及时清理以免自动出售新藏品。", 0.496, 0.5)
    notice = [*lobby, toast]
    a, b = (notice, lobby) if fades else (lobby, notice)
    panel = classify_pair(Sample(1, 1, "a", a), Sample(2, 2, "b", b))
    assert panel.phase == "storage_notice" and panel.assets is None and panel.venue is None
    conflict = [*notice, hit("确认出售", 0.6, 0.7)]
    assert classify_pair(Sample(1, 1, "a", lobby), Sample(2, 2, "b", conflict)).phase == "blocked"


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
        ("protect", 600000, False, False, False),
        ("protect", 600000, False, True, False),
        ("protect", 123456, False, False, False),
        ("protect", 123455, False, False, False),
        ("protect", 499999, False, False, True),
        ("protect", 499999, True, False, True),
        ("protect", 499999, False, True, False),
        ("sell_loss", 50000, False, False, True),
        ("sell_loss", 50000, True, False, True),
        ("sell_loss", 50000, False, True, False),
        ("sell_loss", 65000, False, False, False),  # Stricter user warehouse threshold.
        ("sell_loss", 398400, False, False, False),  # Break-even for 哈尼娅, gain for 小吱.
        ("sell_loss", 450000, False, False, False),
        ("sell_loss", 499999, False, False, True),
        ("sell_loss", 500000, False, False, False),
        ("sell_loss", 577777, False, False, False),
        ("sell_loss", 700000, False, False, False),
        ("keep_all", 50000, False, False, False),
        ("keep_all", 900_000, False, True, False),
        ("sell_all", 900_000, False, True, False),
        ("sell_all", 500000, False, False, False),
        ("sell_all", 499999, False, True, False),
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
    if red_policy == "sell_loss" and red_value >= 499999:
        # Simulate a losing bid even above the keepsake and high-price cutoffs.
        from cloud_nte.game.modules.auction import session
        from cloud_nte.game.modules.auction.policy import Offer

        price = 900000
        monkeypatch.setattr(
            session, "fixed_offer", lambda *a, **kw: Offer(price, price, price, "测试")
        )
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
    incomplete = red_policy == "sell_loss" and sell_all
    monkeypatch.setattr(task, "empty_bottom", lambda grid: not incomplete)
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
        clean_full_warehouse=red_policy == "sell_loss",
        warehouse_on_demand=red_policy == "sell_loss",
        red_sell_below=65000 if red_value == 65000 else 700000,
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
    assert stats["recent"][0]["red_total"] == (None if incomplete else 2)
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
    if case in ("partial", "all", "venue"):
        result = await run_session(game, config)
        assert result.details["matches"] == 1
        if case == "venue":
            assert result.details["venue"] == "珊瑚场"
            assert result.details["restored_venue"] == "海贝场"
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
        partial = case != "all"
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
    assert standard.amount <= stronger.amount <= stronger.ceiling == standard.ceiling
    assert (stronger.amount > standard.amount) == (rd < 5)
    assert stronger == pearl(
        **dict(opts, history=[dict(round_no=rd - 1, verified=True)]),
        bid_aggressiveness="aggressive",
    )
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
        assert 0 <= offer.amount <= offer.ceiling <= min(limit - 20_000, 40_000_000)


@pytest.mark.parametrize(
    "every,expected", [(None, [1, 5]), (3, [1, -3]), (4, [1, -4]), (0, [])]
)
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
        max_matches=5,
        red_policy="keep_all",
        clean_full_warehouse=True,
        warehouse_clean_every=every or None,
        warehouse_on_demand=every == 0,
    )
    result = await run_session(game, settings)
    assert result.details["won_matches"] == 4
    assert checks == expected


@pytest.mark.parametrize(
    "case,expected",
    [
        ("finish", ["check", "finish"]),
        ("periodic", ["check", "periodic"]),
        ("cancel", ["check"]),
        ("disabled", ["check"]),
    ],
)
async def test_final_cleanup_needs_opt_in_and_never_repeats_or_runs_on_cancel(
    tmp_path, monkeypatch, case, expected
):
    from cloud_nte.game.modules.auction import session

    monkeypatch.setattr(task, "red_corners", lambda grid: ())
    lobby = coral(1_200_000)
    loss = final_card(assets=1_200_000, reward=5000, price=50000, value=40000)
    game = sea_game(tmp_path, monkeypatch, lobby, *coral_steps(5000), loss, lobby)
    calls = []

    async def check_storage(current, index, hall, pair, *, periodic=False, finishing=False):
        assert index == 1
        assert len(current.receipts) == int(periodic or finishing)
        calls.append("finish" if finishing else "periodic" if periodic else "check")
        return hall, pair

    monkeypatch.setattr(session, "ensure_space", check_storage)
    if case == "cancel":
        game.ctx.cancel_requested = lambda: bool(SessionBook(game.ctx).recent())
    result = await run_session(game, paid(
        red_policy="keep_all", clean_full_warehouse=True, defense_bid=10000,
        warehouse_clean_every=1 if case == "periodic" else None,
        warehouse_clean_at_end=case != "disabled",
    ))
    assert result.details["matches"] == 1
    assert calls == expected


@pytest.mark.parametrize("every", [None, 1, 3, 0])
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
        warehouse_clean_every=every or None,
        warehouse_on_demand=every == 0,
    )
    result = await run_session(game, settings)
    assert result.details["matches"] == 3
    assert checks == {None: [1, 2], 1: [1, -1, -2, -3], 3: [1, 2, -3], 0: [2]}[every]
    updates = [
        c.args[0]
        for c in game.ctx.emit.call_args_list
        if "阶段性汇报" in c.args[0].get("message", "")
    ]
    assert len(updates) == 3 and "3/3 局" in updates[-1]["message"]
    final = updates[-1]["details"]
    assert final["remaining_seconds"] == final["win_rate"] == final["won_matches"] == 0
    assert final["cumulative_net_income"] == final["cumulative_cash_change"] == 0


def test_single_red_does_not_follow_two_high_consensus_rounds():
    history = [
        dict(
            round_no=n,
            verified=True,
            visible_red=1,
            estimate=410_000,
            rivals={"1": 1_000_000, "2": 1_500_000, "3": 0},
        )
        for n in (2, 3)
    ]
    opts = dict(mode="red", history=history, estimate=420_539, reds=1)
    result = pearl(4, **opts)
    assert result.value == 841_078 and result.ceiling < 1_000_000
    assert pearl(4, balance_floor=39_950_000, **opts).ceiling == result.ceiling
    for turn in history:
        turn.pop("rivals")
    assert pearl(4, **opts) == result


@pytest.mark.parametrize("venue", ["真珠场", "珊瑚场"])
@pytest.mark.parametrize("mode", ["profit", "red"])
def test_hidden_value_and_decisive_price_do_not_drop_at_million(venue, mode):
    samples = [990_000, 999_999, 1_000_000, 1_100_000, 1_600_000, 1_750_000, 2_500_000]
    offers = [pearl(3, venue=venue, mode=mode, estimate=n) for n in samples]
    assert [x.value for x in offers] == sorted(x.value for x in offers)
    assert [x.amount for x in offers] == sorted(x.amount for x in offers)
    assert offers[-1].value == 2_500_000
    assert offers[-2].value == (2_100_000 if venue == "真珠场" else 1_750_000)


def test_target_competition_and_opening_caps():
    assert pearl(mode="red", defense_bid=510_000).amount == 490_000
    assert pearl(mode="red", balance_floor=39_900_000).amount == 580_000
    assert pearl(mode="red").amount == 580_000
    options = dict(mode="red", assistant="小吱", history=[previous(2, 1_100_000)])
    assert pearl(2, **options).amount == 439_000
    assert pearl(2, **options, defense_bid=600_000).amount == 592_000
    for name, estimate, minimum in [
        ("永恒之心", 1_300_000, 2_000_000),
        ("碧波天垂", 12_000_000, 9_000_000),
    ]:
        opts = dict(mode="red", estimate=estimate, targets=[name])
        assert pearl(**opts).amount > minimum
        final = pearl(5, **opts, history=[previous(5, 1_000_000)])
        assert final.target is final.rival is None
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


def test_partial_scroll_must_repeat_and_never_overrules_a_deeper_read():
    prior = previous(3, 0, estimate=309_075, visible_red=1, scanned_rows=15)
    opts = dict(rd=3, mode="red", estimate=315_539, reds=1, gold=3)
    old = pearl(**opts, history=[prior])
    now = pearl(**opts, scanned_rows=16, history=[prior])
    assert now.value == old.value - 180_000 and now.amount < old.amount
    first = previous(2, 0, estimate=296_545, visible_red=1, scanned_rows=21)
    assert pearl(**opts, scanned_rows=16, history=[first, prior]) == old
    assert pearl(**opts, scanned_rows=16, history=[dict(prior, scanned_rows=None)]) == old
    unverified = [dict(prior, verified=False)]
    assert pearl(**opts, scanned_rows=16, history=unverified) == pearl(**opts, history=unverified)
    strong = dict(opts, estimate=1_000_000)
    assert pearl(**strong, scanned_rows=16, history=[prior]) == pearl(**strong, history=[prior])


@pytest.mark.parametrize(
    "rows,reds,gold,bonus",
    [(21, 3, 5, 200_000), (21, 3, 4, 0), (25, 2, 7, 200_000), (25, 1, 7, 0)],
)
def test_supported_red_lot_has_a_single_allowance(rows, reds, gold, bonus):
    prior = previous(2, 8_000_000, estimate=430_000, visible_red=2, scanned_rows=21)
    opts = dict(rd=2, mode="red", history=[prior], estimate=600_000, reds=reds, gold=gold)
    base = pearl(**opts)
    priced = pearl(**opts, scanned_rows=rows)
    assert priced.value == base.value + bonus
    assert priced.rival is None and priced.target is None
    assert pearl(**opts, scanned_rows=rows, spend_limit=500_000).ceiling == 480_000
    many = dict(opts, history=[dict(prior, visible_red=6)], reds=6, gold=4)
    assert pearl(**many, scanned_rows=25).value == pearl(**many).value == 1_600_000
    assert pearl(**dict(many, gold=8), scanned_rows=25).value == 1_700_000
    assert pearl(**dict(many, gold=12), scanned_rows=25).value == 1_750_000


def test_late_stalled_red_premium_fades_without_raising_the_small_lot_discount():
    prior = previous(5, 1, estimate=662_000, visible_red=5, scanned_rows=21)
    opts = dict(rd=5, mode="red", history=[prior], estimate=717_000, reds=6, gold=2)
    assert pearl(**opts, scanned_rows=21).value == pearl(**opts).value
    opts.update(reds=5)
    assert pearl(**opts, scanned_rows=21).value == 1_417_000
    assert pearl(**opts).value == 1_617_000
    assert pearl(**dict(opts, estimate=1_000_000), scanned_rows=21).value == 1_900_000


@pytest.mark.parametrize("rows", [15, 25])
def test_scan_adjustment_is_exclusive_to_ordinary_pearl_red_lots(rows):
    prior = previous(4, 9_000_000, estimate=665_000, visible_red=4, scanned_rows=rows)
    opts = dict(rd=4, mode="red", history=[prior], estimate=710_000, reds=4, gold=5)
    for extra in (
        dict(mode="profit"),
        dict(venue="珊瑚场"),
        dict(estimate=1_350_000, targets=["永恒之心"]),
        dict(estimate=11_700_000, targets=["碧波天垂"]),
        dict(reds=None),
        dict(gold=None),
    ):
        args = {**opts, **extra}
        assert pearl(**args, scanned_rows=rows) == pearl(**args)


def test_named_wave_bidding_preserves_explicit_bonus_and_actual_funds():
    prior = previous(3, 0, bid=9_170_000, rank=2)
    params = dict(
        rd=3,
        mode="red",
        red_scout=True,
        field="天黑了",
        estimate=11_730_267,
        assistant="小吱",
        targets=["碧波天垂"],
        instruments=10_000,
        history=[prior],
    )
    confirmed = pearl(**params)
    assert confirmed.ceiling == 11_730_267 * 95 // 100 - 30_000
    assert confirmed.amount == 11_110_000
    for updates in (dict(verified=False), dict(rank=1), dict(rank=None), dict(bid=0)):
        assert pearl(**dict(params, history=[dict(prior, **updates)])).ceiling == confirmed.ceiling
    standard = dict(params, field="标准对局")
    for rival in (9_170_001, 50_000_000):
        prev = previous(3, rival, bid=9_170_000)
        assert pearl(**dict(standard, history=[prev])).ceiling == confirmed.ceiling
    assert (
        pearl(**dict(standard, history=[dict(prior, rivals={"1": 99_000_000})])).ceiling
        == confirmed.ceiling
    )
    assert pearl(**params, wave_bonus=0).ceiling < confirmed.ceiling
    assert pearl(**params, balance_floor=30_824_254).amount == confirmed.amount
    assert "碧波天垂" not in pearl(**dict(params, targets=[])).reason
    assert "碧波天垂" not in pearl(**dict(params, estimate=10_999_999)).reason


@pytest.mark.parametrize(
    "claim,warehouse,limit,cleanup_mode",
    [
        (198_990, 1_521_511, 2, "demand"),  # Refill after crossing the entry threshold.
        (181_406, 0, 2, "demand"),  # Exactly enough to play, with no more eligible items.
        (0, 181_405, 2, "demand"),  # Still one short. Never buy a coral ticket.
        (1_200_000, None, 2, "demand"),  # The claim alone removes the cash trigger.
        (0, None, 1, "demand"),  # The last match needs a receipt, not another recovery attempt.
        (23_912, 366_112, 2, "finish"),
        (23_912, 157_493, 2, "finish"),
        (0, 366_112, 1, "finish"),  # A run limit must survive a profitable cleanup.
        (23_912, 366_112, 2, "cancel"),
    ],
)
async def test_pearl_win_demoted_lobby_settles_before_recovery(
    tmp_path, monkeypatch, claim, warehouse, limit, cleanup_mode
):
    from cloud_nte.game.common.results import complete, skip
    from cloud_nte.game.modules.auction import session

    def pearl_hall(assets):
        return [
            replace(h, text="当前：真珠场") if h.text.startswith("当前") else h
            for h in coral(assets)
        ]

    price, sold, value = 2_302_759, 615_183, 2_145_051
    assets = 4_818_594
    after = assets + claim + (warehouse or 0)
    demand = cleanup_mode == "demand"
    admitted = limit > 1 and after >= 5_000_000 and cleanup_mode != "cancel"
    ticket = modal("匹配成功后将扣除入场费20,000，是否继续？")
    cards = [
        hit("请选择一个拍卖场", 0.5, 0.85),
        hit("海贝场", 0.24, 0.74),
        hit("珊瑚场", 0.50, 0.74),
        hit("真珠场", 0.76, 0.74),
    ]
    steps = [
        pearl_hall(6_526_170),
        ticket,
        wallet(board(), 6_506_170),
        [
            *final_card(assets=assets - sold, price=price, value=value),
            hit("出售价值", 0.721, 0.812),
            hit(f"{sold:,}", 0.836, 0.812),
            hit("一键出售", 0.896, 0.849),
        ],
        [
            hit("获得物品", 0.5, 0.435),
            hit(f"{sold:,}", 0.5, 0.581),
            hit("点击空白区域关闭", 0.5, 0.887),
        ],
        [*final_card(assets=assets, price=price, value=value), hit("出售价值", 0.721, 0.812)],
        coral(assets),
    ]
    if limit > 1:
        steps.append(coral(assets + claim))
    if warehouse is not None:
        steps.append(coral(after))
    if admitted:
        steps.extend(
            [
                cards,
                pearl_hall(after),
                ticket,
                wallet(board(), after - 20_000),
                final_card(assets=after, reward=20_000),
                pearl_hall(after),
            ]
        )
    elif after >= 5_000_000 and cleanup_mode != "cancel":
        steps.extend([cards, pearl_hall(after)])  # Restore original venue without joining.

    flags = [(True,) * 5 + (False,)] * 2 + [(False,) * 6] * 2
    monkeypatch.setattr(task, "filters", lambda frame: flags.pop(0))
    monkeypatch.setattr(task, "empty_bottom", lambda grid: True)
    monkeypatch.setattr(task, "red_corners", lambda grid: ((0, 0), (1, 2), (3, 4)))
    game = sea_game(tmp_path, monkeypatch, *steps)
    config = paid(
        mode="red",
        assistant="小吱",
        venue="真珠场",
        max_matches=limit,
        instruments="off",
        red_policy="keep_all",
        clean_full_warehouse=True,
        warehouse_on_demand=demand,
        warehouse_clean_at_end=not demand,
        warehouse_clean_every=None if demand else 20,
        auto_sell_low_red=True,
        protect_red_min=400_000,
    )
    current = session.AuctionSession(game, config)

    async def play(index, *_args):
        if index == 2:
            return []
        current.book.reserve(index, 3, price)
        current.pending = price
        current.log.rounds[3] = dict(round_no=3, bid=price)
        return [dict(round_no=3, bid=price)]

    async def income(game, *, expected_assets):
        assert current.book.recent()[0]["assets"] == expected_assets == assets
        assert current.receipts[0]["venue"] == "真珠场"
        if not claim:
            return skip("暂无收益", verified=True)
        return complete("已核对收益", pearls_claimed=claim)

    async def cleanup(current, index, hall, pair, *, finishing=False):
        if not demand:
            if not finishing or index == 2:
                assert hall.venue == "真珠场"
                return hall, pair
            if cleanup_mode == "cancel":
                current.game.ctx.cancel_requested = lambda: True
        assert hall.venue == "珊瑚场" and hall.assets == assets + claim
        assert index == (2 if demand else 1)
        current.warehouse_credit += warehouse
        return await current.lobby(assets=after)

    current.play = play
    monkeypatch.setattr(session, "claim_lobby_income", AsyncMock(side_effect=income))
    monkeypatch.setattr(session, "ensure_space", AsyncMock(side_effect=cleanup))
    result = await current.run()
    assert result.details["matches"] == 1 + int(admitted)
    assert result.details["showcase_credit"] == claim and result.details["assets"] == after
    assert result.details["warehouse_credit"] == (warehouse or 0)
    assert result.details["net_income"] == value - price - 20_000
    assert result.details["red_acquired"] == 3 and result.details["sold"] == sold
    assert session.claim_lobby_income.await_count == int(limit > 1)
    assert session.ensure_space.await_count == (
        int(warehouse is not None) if demand else 2 + int(admitted)
    )
    assert not account_analysis(current.book.path, "account", 0, time.time() + 1)["pending"]
    taps = [c.args for c in game.tap.await_args_list]
    assert taps.count((0.86, 0.92)) == 1 + int(admitted)
    assert taps.count((0.76, 0.74)) == int(after >= 5_000_000 and cleanup_mode != "cancel")
    assert taps.count((860 / 960, 440 / 540)) == 1
    if cleanup_mode == "cancel":
        assert "取消请求" in result.details["stop_reason"]
    elif not admitted and limit > 1:
        assert "还差 1，停止匹配" in result.details["stop_reason"]


@pytest.mark.parametrize("after", [990_000, 1_200_000])
async def test_cash_recovery_below_venue_rechecks_assets_before_ticket(tmp_path, monkeypatch, after):
    from cloud_nte.game.modules.auction import session

    monkeypatch.setattr(task, "red_corners", lambda grid: ())
    loss = final_card(assets=1_200_000, reward=5000, price=50000, value=40000)
    lobby = coral(after)
    game = sea_game(tmp_path, monkeypatch, coral(990_000), lobby, *coral_steps(5000), loss, lobby)

    async def recover(current, index, hall, pair):
        assert hall.assets == 990_000 and index == 1
        current.warehouse_credit += after - hall.assets
        return await current.lobby()

    cleanup = AsyncMock(side_effect=recover)
    monkeypatch.setattr(session, "ensure_space", cleanup)
    result = await run_session(
        game,
        paid(
            max_matches=1,
            red_policy="keep_all",
            clean_full_warehouse=True,
            defense_bid=10000,
            warehouse_on_demand=True,
        ),
    )
    cleanup.assert_awaited_once()
    assert result.details["matches"] == int(after == 1_200_000)


async def test_low_cash_does_not_rescan_unchanged_stock_after_losses(tmp_path, monkeypatch):
    from cloud_nte.game.modules.auction import session

    monkeypatch.setattr(task, "red_corners", lambda grid: ())
    lobby = coral(1_190_000)
    step = [
        TICKET,
        wallet(board(), 1_185_000),
        wallet(keypad("可输入范围0~1,185,000", seconds=33), 1_185_000),
        wallet(keypad("5,000", seconds=26), 1_185_000),
        final_card(assets=1_190_000, reward=5000, price=50000, value=40000),
        lobby,
    ]
    game = sea_game(tmp_path, monkeypatch, lobby, *step * 3)
    cleanup = AsyncMock(side_effect=lambda current, i, hall, pair: (hall, pair))
    monkeypatch.setattr(session, "ensure_space", cleanup)
    result = await run_session(
        game,
        paid(
            max_matches=3,
            red_policy="keep_all",
            clean_full_warehouse=True,
            defense_bid=10000,
            warehouse_on_demand=True,
        ),
    )
    assert result.details["matches"] == 3
    cleanup.assert_awaited_once()
    assert cleanup.await_args.args[1] == 1
