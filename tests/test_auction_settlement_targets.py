"""Passive observations use only the aligned card, never earlier bids or later sale pages."""

import time
from dataclasses import replace
from unittest.mock import AsyncMock, Mock

import pytest

from cloud_nte.game.modules.auction import evidence, session
from cloud_nte.game.modules.auction.config import AuctionConfig
from cloud_nte.game.modules.auction.templates import (
    keepsake_templates,
    target_icons,
    target_templates,
)
from cloud_nte.game.modules.auction.vision import Sample, Screen
from tests.test_auction_items import board
from tests.test_auction_live import final_card
from tests.test_auction_recovery import supervised_session


def grid_with(*names, row=0):
    grid = board()
    templates = target_templates() | keepsake_templates()
    for col, name in zip((0, 2, 4, 7), names):
        icon = templates[name]
        x, y = round(28.2 * col) + 4, round(28.2 * row) + 4
        grid[y : y + icon.shape[0], x : x + icon.shape[1]] = icon[:, :, None]
    return grid


def samples(grids, hits=()):
    return tuple(
        Sample(i, time.monotonic(), str(i), list(hits), icons=target_icons(grid))
        for i, grid in enumerate(grids, 1)
    )


@pytest.mark.parametrize(
    "name,minimum",
    [
        ("碧波天垂", 11_000_000),
        ("永恒之心", 1_300_000),
        ("古旧手提箱", 577_777),
        ("烟云盏", 500_000),
    ],
)
def test_settlement_needs_the_same_icon_and_position_on_both_frames(name, minimum):
    grid = grid_with(name)
    same = (grid, grid.copy())
    assert evidence.settlement_targets(samples(same), same, minimum) == (name,)
    assert evidence.settlement_targets(samples(same), same, minimum - 1) == ()
    for other in (grid_with(name, row=1), board()):
        pair = (grid, other)
        assert evidence.settlement_targets(samples(pair), pair, 20_000_000) == ()


@pytest.mark.parametrize("scout", [None, False, True])
@pytest.mark.parametrize("won", [False, True])
async def test_first_card_targets_and_lobby_gaps_reach_receipt_without_extra_input(
    tmp_path, monkeypatch, scout, won
):
    active = supervised_session(tmp_path)
    active.settings = AuctionConfig(mode="red", assistant="小吱", red_scout=scout)
    assets = 6_629_812 if not won else 12_000_000
    opening = assets + active.ticket
    bid = dict(round_no=3, bid=1_240_000, verified=True)
    active.log.begin_match(1)
    active.log.rounds[3] = dict(bid)
    active.book.begin()
    active.book.admit(1, opening, active.ticket)
    active.book.reserve(1, 3, bid["bid"])
    active.pending = bid["bid"]
    start = Screen("bidding", "", assets=assets, field="标准对局", lot="保险箱")
    reward = 0 if won else 7_086
    paid = bid["bid"] if won else 0
    sold = 300_000 if won else 0
    end = Screen(
        "settlement",
        "",
        assets=assets - paid + reward,
        reward=reward,
        actual_value=14_000_000,
        sale_price=paid or 1_500_000,
    )
    lobby = Screen("lobby", "", venue="真珠场", assets=end.assets + sold)
    names = ("永恒之心", "碧波天垂", "烟云盏", "古旧手提箱")
    grids = (grid_with(*names), grid_with(*names))
    pair = samples(
        grids,
        final_card(assets=end.assets, reward=reward, price=end.sale_price, value=end.actual_value),
    )
    active.settlement_grids = grids
    active.read = AsyncMock(side_effect=[(end, pair)])
    active.controls.button = AsyncMock()
    active.lobby = AsyncMock(return_value=(lobby, []))
    sell = AsyncMock(return_value=(lobby, [], {"sold": sold, "protected": True}))
    monkeypatch.setattr(session, "sell_lot", sell)
    result = await active.settle(start)
    active.settlement_grids = ()
    active.close_match(1, opening, start, [bid], result, time.monotonic())
    (receipt,) = active.book.recent()
    assert (
        receipt["settlement_targets"] == receipt["rounds"][-1]["settlement_targets"] == list(names)
    )
    assert "targets" not in receipt["rounds"][-1]
    assert receipt["target_funding_gaps"] == {
        "永恒之心": 0,
        "碧波天垂": 0 if won else 4_363_102,
        "古旧手提箱": 0,
        "烟云盏": 0,
    }
    assert receipt["assets"] == lobby.assets and receipt["paid"] == paid
    assert receipt["cash_change"] == reward + sold - paid - active.ticket
    assert receipt["protected"] is (True if won else None)
    log = active.game.ctx.emit.call_args.args[0]
    assert "结算首屏确认" in log["message"] and all(name in log["message"] for name in names)
    assert ("资金缺口 4,363,102" in log["message"]) == (not won)
    assert log["details"]["target_funding_gaps"] == receipt["target_funding_gaps"]
    active.read.assert_awaited_once_with(settling=True)
    active.game.tap.assert_not_awaited()
    if won:
        sell.assert_awaited_once_with(active, end, pair)
        active.controls.button.assert_not_awaited()
    else:
        sell.assert_not_awaited()
        active.controls.button.assert_awaited_once()
        assert active.controls.button.await_args.args[2] == session.EXIT_LABEL


def test_incomplete_grid_or_template_error_does_not_invent_a_hit_or_lose_a_known_bid_target(
    monkeypatch,
):
    grid = grid_with("永恒之心", "烟云盏")
    grids = (grid, grid.copy())
    pair = samples(grids)
    missing = tuple(replace(sample, icons=()) for sample in pair)
    matcher = Mock(side_effect=RuntimeError("optional matcher unavailable"))
    monkeypatch.setattr(evidence, "keepsake_icons", matcher)
    assert evidence.settlement_targets(missing, (), 11_000_000) is None
    assert evidence.settlement_targets(pair, grids, None) is None
    matcher.assert_not_called()
    assert evidence.settlement_targets(missing, grids, 11_000_000) is None
    assert evidence.settlement_targets(pair, grids, 11_000_000) == ("永恒之心",)


async def test_unavailable_observation_still_closes_once_and_reports_the_wallet(
    tmp_path, monkeypatch
):
    active = supervised_session(tmp_path)
    active.settings = AuctionConfig(mode="red", assistant="小吱", red_scout=False)
    active.log.begin_match(1)
    active.log.rounds[1] = {"round_no": 1}
    assets = 6_800_000
    start = Screen("bidding", "", assets=assets, lot="保险箱", field="标准对局")
    end = Screen(
        "settlement", "", assets=assets, sale_price=5_000_000, actual_value=12_000_000, reward=0
    )
    lobby = Screen("lobby", "", assets=assets, venue="真珠场")
    grids = (board(), board())
    active.settlement_grids = grids
    active.read = AsyncMock(
        side_effect=[
            (
                end,
                samples(
                    grids, final_card(assets=assets, price=end.sale_price, value=end.actual_value)
                ),
            )
        ]
    )
    active.lobby = AsyncMock(return_value=(lobby, []))
    active.controls.button = AsyncMock()
    active.book.close = Mock()
    monkeypatch.setattr(evidence, "keepsake_icons", Mock(side_effect=RuntimeError("bad crop")))
    result = await active.settle(start)
    active.close_match(1, assets + active.ticket, start, [], result, time.monotonic())
    active.book.close.assert_called_once()
    active.read.assert_awaited_once()
    active.controls.button.assert_awaited_once()
    receipt = active.receipts[0]
    assert receipt["settlement_targets"] is None
    assert receipt["target_funding_gaps"]["碧波天垂"] == 4_200_000
    assert receipt["cash_change"] == -active.ticket
    assert "结算首屏确认" not in active.game.ctx.emit.call_args.args[0]["message"]


def test_tier_seven_retention_requires_single_red_or_independent_icons():
    from cloud_nte.game.modules.auction.items import TIER_SEVEN, retained_tier_seven

    single = dict(sale_policy="keep_red", red_total=1, red_acquired=1)
    for name, price in TIER_SEVEN.items():
        sale = dict(single, red_value=price)
        assert retained_tier_seven(sale) == (name,)
        for change in (
            {"red_total": None},
            {"red_total": 2, "red_acquired": 2},
            {"red_value": price + 1},
            {"return_credit": price},
            {"sale_policy": "converted_all"},
            {"sale_policy": "sell_all"},
        ):
            assert retained_tier_seven({**sale, **change}) == ()
    assert not retained_tier_seven(dict(single, red_value=500_001))
    assert not retained_tier_seven(dict(single, red_value=577_777, settlement_targets=["烟云盏"]))
    mixed = dict(sale_policy="keep_red", settlement_targets=["永恒之心", "烟云盏"])
    assert retained_tier_seven(dict(mixed, red_value=2_000_000)) == ("永恒之心", "烟云盏")
    assert not retained_tier_seven(dict(mixed, red_value=1_700_000))


def test_won_suitcase_below_first_card_is_retained_and_visible_in_older_analysis(tmp_path):
    from cloud_nte.game.modules.auction.analytics import analysis
    from cloud_nte.game.modules.auction.items import retained_tier_seven

    active = supervised_session(tmp_path)
    active.settings = AuctionConfig(mode="red", assistant="小吱", red_policy="keep_all")
    assets, price, sold = 7_109_949, 2_503_046, 777_664
    opening = assets + active.ticket
    bid = dict(round_no=3, bid=price, verified=True, estimate=1_484_741, targets=["古旧手提箱"])
    active.log.begin_match(1)
    active.log.rounds[3] = dict(bid)
    active.book.begin()
    active.book.admit(1, opening, active.ticket)
    active.book.reserve(1, 3, price)
    active.pending = price
    start = Screen("bidding", "", assets=assets, field="标准对局", lot="保险箱")
    end = Screen(
        "settlement", "", assets=assets - price, reward=0, actual_value=2_096_472, sale_price=price
    )
    lobby = Screen("lobby", "", venue="真珠场", assets=end.assets + sold)
    sale = dict(
        sold=sold,
        sale_policy="keep_red",
        red_minimum=3,
        red_acquired=None,
        red_value=1_318_808,
        settlement_targets=[],
    )
    active.close_match(1, opening, start, [bid], (lobby, [], end, 3, sale), time.monotonic())
    (receipt,) = active.book.recent()
    assert receipt["settlement_targets"] == []
    assert receipt.pop("retained_tier_seven") == ["古旧手提箱"]
    assert analysis([receipt])["recent"][0]["retained_tier_seven"] == ["古旧手提箱"]
    assert "retained_tier_seven" not in receipt
    for change in (dict(verified=False), dict(estimate=577_776), dict(targets=[])):
        assert not retained_tier_seven(dict(receipt, rounds=[{**bid, **change}]))
    for change in (dict(won=False), dict(return_credit=1), dict(red_acquired=0)):
        assert not retained_tier_seven({**receipt, **change})
    assert retained_tier_seven(dict(receipt, rounds=[bid, bid])) == ("古旧手提箱",)
