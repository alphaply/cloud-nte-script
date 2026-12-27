"""Red 小吱 uses the item-first loadout. All examples use synthetic sealed turns."""

from types import SimpleNamespace

import pytest

from cloud_nte.game.modules.auction.config import VERSION, AuctionConfig
from cloud_nte.game.modules.auction.loadout import choose_tool
from cloud_nte.game.modules.auction.policy import fixed_offer, ruleset_for
from cloud_nte.game.modules.auction.xiaozhi import XiaozhiMarket
from scripts.replay_auction import replay_offer


def bid(
    rd,
    shown,
    *,
    history=(),
    reference=None,
    reds=0,
    gold=1,
    rows=16,
    targets=(),
    field="标准对局",
    cost=10_000,
    **overrides,
):
    settings = AuctionConfig(**{"mode": "red", "assistant": "小吱", **overrides})
    board = SimpleNamespace(round_no=rd, field=field, assets=30_000_000, estimate=shown)
    return fixed_offer(
        settings,
        board,
        reds=reds,
        gold=gold,
        scanned_rows=rows,
        targets=targets,
        history=history,
        instruments=cost,
        starting=30_020_000,
        spent=20_000,
        reference=reference,
    )


def receipt(missing, **extra):
    turn = dict(
        round_no=3,
        estimate=400_000,
        visible_red=1,
        visible_gold=2,
        verified=True,
        instrument_cost=10_000,
        available=30_000_000,
    )
    return dict(
        version=VERSION,
        mode="red",
        venue="真珠场",
        assistant="小吱",
        field="标准对局",
        actual_value=400_000 + missing,
        rounds=[{**turn, **extra}],
    )


def test_xiaozhi_red_is_explicit_and_second_instrument_is_optional():
    settings = AuctionConfig(mode="red", assistant="小吱")
    assert settings.instruments == "refill"
    assert AuctionConfig(mode="red").instruments == "stock"
    assert AuctionConfig(mode="red", assistant="小吱", instruments="stock").instruments == "stock"
    assert AuctionConfig(mode="red", assistant="小吱", instruments="off").instruments == "off"
    assert ruleset_for(settings) == "pearl-19"
    assert ruleset_for(AuctionConfig(mode="profit", assistant="小吱")) == "pearl-17"
    assert ruleset_for(AuctionConfig(mode="red", assistant="auto")) == "pearl-18"
    assert ruleset_for(AuctionConfig(mode="red", assistant="小吱", venue="珊瑚场")) == "coral-5"
    kit = {"超级鉴定仪器", "超级品鉴仪器"}
    b = SimpleNamespace(field="标准对局", estimate=120_000, seconds=45, round_no=1)
    assert choose_tool(settings, b, None, kit) == "超级鉴定仪器"
    b.round_no = 2
    used = ["超级鉴定仪器"]
    assert choose_tool(settings, b, 2, kit, consumed=used) is None
    scout = AuctionConfig(mode="red", assistant="小吱", red_scout=True)
    assert choose_tool(scout, b, 2, kit, consumed=used) == "超级品鉴仪器"
    assert choose_tool(scout, b, 0, kit, consumed=used) is None
    assert choose_tool(scout, b, 2, kit, consumed=[]) is None
    assert choose_tool(scout, b, 2, set(), consumed=used) is None
    b.seconds = 18
    assert choose_tool(scout, b, 2, kit, consumed=used) is None


def test_reference_uses_only_comparable_closed_panels_and_ignores_one_jackpot():
    panel = receipt(0)["rounds"][0]
    rows = [receipt(300_000) for _ in range(11)]
    for change in (
        {"version": "old"},
        {"assistant": "哈尼娅"},
        {"venue": "珊瑚场"},
        {"aborted": True},
        {"actual_value": None},
        {"reconciled": True},
    ):
        rows.append({**receipt(1), **change})
    rows.extend(
        [
            receipt(1, verified=False),
            receipt(1, round_no=2),
            receipt(1, estimate=2_000_000),
            receipt(5_000_000, estimate=1_900_000),
        ]
    )
    market = XiaozhiMarket(rows)
    assert market.reference(panel, {}) is None
    market.observe(receipt(23_000_000, rivals={"1": 999_999}, bid=1000, rank=3))
    ref = market.reference(panel, {})
    assert ref == {"count": 12, "lower": 300_000, "median": 300_000}
    assert (
        market.reference(
            dict(panel, estimate=600_000, visible_red=3, visible_gold=5, scanned_rows=22), {}
        )
        is None
    )
    assert market.reference(dict(panel, rivals={"2": 9999999}, bid=1, rank=2), {}) == ref
    for i in range(40):
        market.observe(receipt(450_000))
    assert market.reference(panel, {})["count"] == 24
    # Prior-lot references are analytics only, even for older recorded turns.
    row = receipt(900_000)
    turn = dict(panel, unseen_reference=ref)
    decision = replay_offer(row, turn, [])
    assert decision.value == 750_000 and decision.ceiling == 690_000
    assert replay_offer(row, panel, []) == decision
    assert replay_offer(dict(row, actual_value=2), turn, []) == decision


@pytest.mark.parametrize("rd", range(1, 6))
@pytest.mark.parametrize("field", ["标准对局", "天黑了", "加倍!!!"])
def test_ordinary_xiaozhi_has_no_rival_or_rank_input_and_respects_costs(rd, field):
    last = dict(round_no=rd - 1, verified=True, estimate=400_000, bid=700_000)
    base = bid(rd, 420_000, history=[last], field=field)
    for extreme in [1, 23_000_000]:
        t = dict(last, rivals={"1": 1, "3": extreme, "4": 5}, rank=4)
        assert bid(rd, 420_000, history=[t], field=field) == base
    assert base.target is base.rival is None
    assert base.ceiling == bid(rd, 420_000, history=[last], field=field, cost=0).ceiling - 10_000
    limited = bid(
        rd, 420_000, history=[last], field=field, spend_limit=300_000, balance_floor=29_790_000
    )
    # balance_floor is a stop condition between matches, not a second bid cap.
    assert 0 < limited.amount <= limited.ceiling == 300_000 - 20_000


@pytest.mark.parametrize("rd", [1, 2])
def test_xiaozhi_defends_from_profit_floor_until_a_deep_scan_shows_red(rd):
    ref = {"count": 12, "median": 1_000_000, "lower": 900_000}
    factor = 100 if rd == 1 else 102
    for rows, reds in ((None, 1), (15, 2), (20, 1), (21, 0), (25, None)):
        assert bid(rd, 100_000, rows=rows, reds=reds, reference=ref).amount == (
            450_000 * factor // 100 - 30_000
        )
    assert bid(rd, 100_000, rows=21, reds=1, reference=ref).amount == (
        700_000 * factor // 100 - 30_000
    )
    for rows in (15, 25):
        assert bid(rd, 100_000, rows=rows, reds=1, defense_bid=500_000).amount == (
            500_000 * factor // 100 - 30_000
        )


def test_defend_then_reprice_and_do_not_turn_a_multiplier_into_cash():
    assert bid(1, 650_000).amount == 1_100_000 * 85 // 100 - 30_000
    assert bid(2, 650_000, defense_bid=510_000).amount == 490_200
    assert bid(1, 100_000).amount < bid(1, 650_000).amount
    assert bid(3, 520_000, reds=4, gold=2, rows=21).amount == 1_170_000 * 96 // 100 - 30_000
    assert bid(3, 680_000, reds=2, gold=2, rows=15).amount < 1_130_000
    # A stalled reveal clips the allowance to 400k. Use a lot above that band.
    prior = dict(round_no=3, verified=True, estimate=510_000)
    flat = bid(4, 530_000, history=[prior], field="加倍!!!")
    assert flat == bid(4, 530_000, history=[prior])
    assert flat.amount < bid(4, 530_000, history=[dict(prior, estimate=210_000)]).amount
    assert bid(4, 640_000, reds=2, gold=4, rows=21).amount > 1_300_000
    assert bid(5, 12_000_000).amount > 11_000_000
    assert bid(3, 12_000_000, spend_limit=8_000_000).ceiling == 7_980_000


@pytest.mark.parametrize(
    "shown,rows,old,new,discount,quote",
    [
        (761_747, 21, 900_000, 800_000, 97, 1_484_894),
        (1_196_858, 15, 1_100_000, 1_000_000, 98, 2_122_920),
    ],
)
def test_only_ordinary_third_round_reduces_high_allowances(shown, rows, old, new, discount, quote):
    ordinary = dict(reds=2, gold=3, rows=rows)
    reduced = bid(3, shown, **ordinary)
    assert reduced.value == shown + new
    assert reduced.amount == reduced.ceiling == quote == (shown + new) * discount // 100 - 30_000
    assert (
        bid(3, shown, **ordinary, bid_aggressiveness="aggressive").ceiling == shown + new - 30_000
    )
    for rd in (1, 2, 4, 5):
        assert bid(rd, shown, **ordinary).value == shown + old
    strong = bid(3, shown, rows=21, reds=2, gold=4)
    assert strong.value == shown + old
    assert strong.ceiling == (shown + old) * 98 // 100 - 30_000


def test_third_round_keeps_other_bands_wallet_and_tail():
    assert bid(3, 538_973, rows=21, reds=3, gold=4).amount == 1_380_193
    assert bid(3, 761_747, rows=20, reds=2).value == 761_747 + 550_000
    assert bid(3, 1_100_000, rows=14, reds=2).value == 1_100_000 + 700_000
    assert bid(3, 1_500_000, rows=21, reds=2).value == 1_500_000 + 800_000
    limited = bid(3, 900_000, rows=21, reds=2, spend_limit=1_320_000)
    assert (limited.ceiling, limited.amount) == (1_300_000, 1_299_999)
    dark = bid(3, 761_747, rows=21, reds=2, field="天黑了")
    assert (dark.ceiling, dark.amount) == (1_484_894, 1_480_000)


@pytest.mark.parametrize(
    "name,shown,ceiling",
    [("永恒之心", 1_300_000, 2_212_432), ("碧波天垂", 11_000_000, 10_420_000)],
)
def test_third_round_preserves_current_and_prior_confirmed_premiums(name, shown, ceiling):
    prior = dict(round_no=2, verified=True, estimate=shown, targets=[name])
    current = bid(3, shown, rows=21, reds=2, targets=[name])
    assert current.ceiling == ceiling
    assert current == bid(3, shown, rows=21, reds=2, history=[prior])
    assert current == bid(3, shown, rows=21, reds=2, targets=[name], red_scout=True)


@pytest.mark.parametrize(("target", "shown"), [("碧波天垂", 11_000_000), ("永恒之心", 1_300_000)])
def test_confirmed_targets_alone_enable_chasing_and_retain_financial_limits(target, shown):
    last = dict(
        round_no=2,
        verified=True,
        bid=1_000_000,
        estimate=300_000,
        rivals={"1": 2_000_000, "3": 100, "4": 1000},
    )
    opts = dict(history=[last], targets=[target], red_scout=True)
    assert bid(3, shown - 1, **opts).rival is None
    known = bid(3, shown, **opts)
    assert known.rival == 2_000_000 and known.amount >= shown * 0.94 - 30_001
    assert bid(3, shown, **opts, spend_limit=1_100_000).ceiling == 1_080_000
    assert bid(3, shown, **opts, reference={"lower": 0, "median": 0, "count": 24}) == known
    assert bid(6, shown, **opts).amount == 0


async def test_live_quote_ignores_reference_and_recalculates_before_typing(tmp_path, monkeypatch):
    """The estimate can finish animating after the keypad opens. Never resubmit."""
    import time
    from dataclasses import replace
    from unittest.mock import AsyncMock, Mock

    from cloud_nte.game.modules.auction import session as live
    from cloud_nte.game.modules.auction.vision import Sample, Screen
    from tests.test_auction_recovery import supervised_session

    session = supervised_session(tmp_path)
    session.settings = AuctionConfig(mode="red", assistant="小吱", instruments="off")
    session.market = XiaozhiMarket(receipt(300_000) for _ in range(15))
    session.book = Mock()
    session.next_board = AsyncMock(return_value=None)
    session.controls.button = AsyncMock()
    turn = session.log.rounds[3] = {"round_no": 3}
    panel = Screen(
        "bidding",
        "",
        round_no=3,
        seconds=38,
        assets=9_000_000,
        seat_no=2,
        lot="保险箱",
        field="标准对局",
        estimate=390_000,
    )
    pair = tuple(Sample(i, time.monotonic(), str(i), []) for i in (1, 2))

    async def keypad(controls, read, board, frames, amount, *, compact, reprice):
        assert amount == 690_400
        new = reprice(replace(board, estimate=400_000))
        assert new == 699_999
        return None, frames, time.monotonic() + 25

    monkeypatch.setattr(live, "fill_price", keypad)
    bids = await session.play(1, panel, pair, panel.assets)
    assert "unseen_reference" not in turn
    assert turn["estimate"] == 400_000
    assert bids[0]["bid"] == turn["planned"] == 699_999
    session.book.reserve.assert_called_once_with(1, 3, 699_999)
    session.controls.button.assert_awaited_once()
