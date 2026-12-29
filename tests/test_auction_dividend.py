"""Opt-in 10,000 bids, single-item relief and showcase credits in the free hall."""

import time
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call

import pytest

from cloud_nte.game.modules.auction import session, task
from cloud_nte.game.modules.auction.analytics import analysis
from cloud_nte.game.modules.auction.config import DIVIDEND_BID, AuctionConfig
from cloud_nte.game.modules.auction.controls import fill_price, paid_bid_budget
from cloud_nte.game.modules.auction.policy import fixed_offer, spendable, stop_reason
from cloud_nte.game.modules.auction.vision import Sample, classify_pair
from cloud_nte.runtime.browser import TaskError
from tests.test_auction_live import (
    FREE,
    board,
    final_card,
    hall,
    hit,
    keypad,
    revealed,
    sea_game,
    wallet,
)


def fixed(**kwargs):
    return AuctionConfig(mode="dividend", dividend_bid=DIVIDEND_BID, **kwargs)


@pytest.mark.parametrize(
    "fault", ["", "ocr_wallet", "wallet", "seat", "reversal", "digits", "unstable", "typed"]
)
async def test_estimate_reveal_during_empty_keypad_gets_one_passive_pair(fault):
    # Sea match 3, round 3. The estimate changed 12,137 -> 72,362 as the
    # keypad opened. Both the digit reader and panel agreed on EACH frame.
    def sample(i, value, *, panel=keypad, seat=2, text=None, wallet=1_200_000, digits=None):
        hits = panel(*([text] if text else []), number=3, seconds=48 - i)
        hits[5] = replace(hits[5], text=f"{value:,}")
        # Match 6 used wallet OCR only. It still has to agree on both frames.
        numbers = {"estimate": digits or value}
        if fault != "ocr_wallet":
            numbers["wallet"] = wallet
        return Sample(i, time.monotonic(), str(i), hits, seat, numbers=numbers)

    def pair(a, b):
        return classify_pair(a, b), (a, b)

    current, frames = pair(*(sample(i, 12_137, panel=board) for i in (1, 2)))
    controls = SimpleNamespace(button=AsyncMock(), tap=AsyncMock(), last_sample=frames[-1])
    changed = 12_136 if fault == "reversal" else 72_362
    opening = pair(
        sample(3, 12_137, digits=12_138 if fault == "digits" else None),
        sample(
            4,
            changed,
            seat=1 if fault == "seat" else 2,
            wallet=1_299_000 if fault == "wallet" else 1_200_000,
            text="10,000" if fault == "typed" else None,
        ),
    )
    stable = pair(*(sample(i, 12_137 if fault == "unstable" else changed) for i in (5, 6)))
    echo = pair(*(sample(i, changed, text="10,000") for i in (7, 8)))
    read = AsyncMock(side_effect=[opening, stable, echo])
    reprice = Mock(return_value=10_000)
    fill = fill_price(controls, read, current, frames, 10_000, compact=True, reprice=reprice)
    if fault not in ("", "ocr_wallet"):
        with pytest.raises(TaskError):
            await fill
        controls.tap.assert_not_awaited()
        reprice.assert_not_called()
        assert read.await_count == (2 if fault == "unstable" else 1)
    else:
        screen, _, _ = await fill
        assert screen.entered == 10_000 and read.await_count == 3
        assert controls.tap.await_count == 2  # 1 + 0000
        reprice.assert_called_once_with(replace(current, estimate=changed))
    controls.button.assert_awaited_once()


@pytest.mark.parametrize("fault", ["", "dynamic", "amount", "round", "seat", "wallet", "lower"])
async def test_second_reveal_while_typing_preserves_only_verified_fixed_bid(fault):
    def frame(i, shown, text=None):
        edit = text is not None
        number = 4 if edit and fault == "round" else 3
        seat = 1 if edit and fault == "seat" else 2
        args = {"number": number, "seconds": 48 - i}
        hits = board(**args) if i < 3 else keypad(text, **args) if edit else keypad(**args)
        hits[5] = replace(hits[5], text=f"{shown:,}")
        if edit and fault == "wallet":
            hits[1] = replace(hits[1], text="1,199,999")
        return Sample(i, time.monotonic(), str(i), hits, seat)

    panels = []
    for index, amount in [(1, 1_086), (3, 9_630), (5, 9_629 if fault == "lower" else 19_728)]:
        text = ("10,001" if fault == "amount" else "10,000") if index == 5 else None
        pair = [frame(i, amount, text) for i in (index, index + 1)]
        panels.append((classify_pair(*pair), pair))
    current, start = panels.pop(0)
    controls = SimpleNamespace(button=AsyncMock(), tap=AsyncMock(), last_sample=start[-1])
    read = AsyncMock(side_effect=panels)
    reprice = Mock(return_value=10_000)
    run = fill_price(
        controls,
        read,
        current,
        start,
        10_000,
        compact=True,
        reprice=reprice,
        fixed_dividend=fault != "dynamic",
    )
    if fault:
        with pytest.raises(TaskError):
            await run
    else:
        echo, _, _ = await run
        assert (echo.entered, echo.estimate) == (10_000, 19_728)
    assert controls.tap.await_count == 2 and read.await_count == 2
    controls.button.assert_awaited_once()
    reprice.assert_called_once_with(replace(current, estimate=9_630))


@pytest.mark.parametrize(
    "case",
    [
        "reopen",
        "delayed",
        "dynamic",
        "amount",
        "lower",
        "rollback",
        "seat",
        "wallet",
        "lot",
        "round",
        "late",
    ],
)
async def test_missed_fixed_keypad_open_can_follow_an_own_reveal_once(case):
    # Second run, sea match 26. The keyboard stayed closed while the estimate
    # advanced from 18,112 to 308,352. No digits had been typed yet.
    now = time.monotonic()

    def panel(i, hits, value, age, span=0.7):
        hits[5] = replace(hits[5], text=f"{value:,}")
        pair = (
            Sample(i, now - age - span, str(i), hits, 2),
            Sample(i + 1, now - age, str(i + 1), hits, 2),
        )
        return classify_pair(*pair), pair

    start, frames = panel(1, board(seconds=48), 18_112, 7)
    missed, fresh = panel(3, board(seconds=46), 308_352, 4, 0.3 if case == "delayed" else 0.7)
    changes = {
        "lower": dict(estimate=18_111),
        "seat": dict(seat_no=3),
        "wallet": dict(assets=start.assets - 1),
        "lot": dict(lot="其他"),
        "round": dict(round_no=2),
        "late": dict(seconds=14),
    }
    read = AsyncMock(
        side_effect=[
            (replace(missed, **changes.get(case, {})), fresh),
            panel(5, keypad(seconds=44), 18_112 if case == "rollback" else 308_352, 2),
            panel(7, keypad("10,000", seconds=42), 308_352, 0.1),
        ]
    )
    controls = SimpleNamespace(button=AsyncMock(), tap=AsyncMock(), last_sample=frames[-1])
    fill = fill_price(
        controls,
        read,
        start,
        frames,
        10_001 if case == "amount" else 10_000,
        compact=True,
        reprice=Mock(return_value=10_000),
        fixed_dividend=case != "dynamic",
    )
    if case in {"reopen", "delayed"}:
        echo, _, _ = await fill
        assert (echo.entered, echo.estimate, controls.tap.await_count) == (10_000, 308_352, 2)
    else:
        with pytest.raises(TaskError):
            await fill
        controls.tap.assert_not_awaited()
    assert controls.button.await_count == (2 if case in {"reopen", "rollback"} else 1)
    assert all(c.args[2] == "出价" for c in controls.button.await_args_list)


@pytest.mark.parametrize("value", [True, False, "10000", 9999, 10_001, 0, -1, 10000.0])
def test_fixed_bid_has_only_one_price(value):
    with pytest.raises(ValueError):
        AuctionConfig(mode="dividend", dividend_bid=value)


@pytest.mark.parametrize("mode", ["red", "profit", "progressive", "bargain", "observe"])
def test_fixed_bid_rejects_other_modes(mode):
    with pytest.raises(ValueError, match="无本分红"):
        AuctionConfig(mode=mode, dividend_bid=10_000)


def test_preserves_zero_spend_plans_and_explicit_spending_caps():
    old = AuctionConfig(mode="dividend")
    assert old.dividend_bid is None and old.spend_limit == 0
    assert "dividend_bid" not in old.model_dump()
    with pytest.raises(ValueError):
        fixed(spend_limit=0)
    with pytest.raises(ValueError):
        fixed(spend_limit=9999)
    with pytest.raises(ValueError):
        fixed(warehouse_clean_at_start=True)
    with pytest.raises(ValueError):
        fixed(venue="真珠场")
    with pytest.raises(ValueError):
        fixed(instruments="stock")
    assert fixed().spend_limit is None
    assert AuctionConfig.model_validate(fixed().model_dump()) == fixed()


@pytest.mark.parametrize("rd", range(1, 7))
@pytest.mark.parametrize("estimate", [0, 333, 10_000, 9_999_999])
def test_no_rival_estimate_or_round_changes_dividend(rd, estimate):
    cfg = fixed(spend_limit=20_000, balance_floor=500_000)
    b = SimpleNamespace(round_no=rd, assets=510_000, estimate=estimate)
    kwargs = dict(
        starting=510_000,
        reds=2,
        gold=4,
        history=[dict(verified=True, round_no=rd - 1, rivals={"1": 900_000}, rank=4)],
    )
    price = fixed_offer(cfg, b, spent=10_000, **kwargs)
    assert price.amount == price.ceiling == spendable(cfg, b.assets, 10_000) == 10_000
    assert fixed_offer(cfg, b, spent=10_001, **kwargs).amount == 0
    b.assets -= 1
    assert fixed_offer(cfg, b, spent=0, **kwargs).amount == 0
    assert stop_reason(cfg, matches=0, elapsed=0, reds=0, assets=b.assets, spent=0)
    assert stop_reason(cfg, matches=0, elapsed=0, reds=0, assets=900_000, spent=10_001)


def test_fixed_short_budget_uses_actual_read_time_even_for_the_full_board():
    now = 100.0
    # 11 seconds shown, 10.453 left after both full frames of the same board.
    pair = [Sample(i, now - age, str(i), []) for i, age in enumerate((1.394, 0.547), 1)]
    short = SimpleNamespace(field="紧迫危机")
    panel = SimpleNamespace(field="标准对局")
    assert paid_bid_budget(short, pair, 10_000, now, fixed_dividend=True) == 10
    assert paid_bid_budget(short, pair, 10_000, now) == 16
    assert paid_bid_budget(short, pair, 10_001, now, fixed_dividend=True) == 16
    assert paid_bid_budget(panel, pair, 10_000, now, fixed_dividend=True) == 16
    assert paid_bid_budget(short, pair, 10_000, now + 0.7, fixed_dividend=True) == 16


@pytest.mark.parametrize(
    "seconds,echo,verified", [(11, 5, True), (10, None, False), (11, 3, False)]
)
async def test_fixed_short_offer_still_needs_time_for_the_echo_and_confirmation(
    tmp_path, monkeypatch, seconds, echo, verified
):
    start = board(seconds=seconds)
    start[8] = replace(start[8], text="紧迫危机")
    steps = [hall(), FREE, start]
    if echo:
        steps.extend([keypad(seconds=8), keypad("10,000", seconds=echo)])
    if verified:
        steps.append(revealed(1, 10_000))
    game = sea_game(tmp_path, monkeypatch, *steps, final_card(price=208_603, value=316_527), hall())
    result = await session.run_session(game, fixed())
    (receipt,) = result.details["receipts"]
    (turn,) = receipt["rounds"]
    clicks = [c.args for c in game.tap.await_args_list]
    assert turn["planned"] == 10_000
    assert bool(turn.get("verified")) == verified
    assert clicks.count((0.687, 0.885)) == int(verified)
    assert clicks.count((0.24, 0.535)) == clicks.count((0.414, 0.891)) == int(bool(echo))
    assert receipt["cash_change"] == 0


@pytest.mark.parametrize("fault", ["", "other_amount", "not_cropped", "digits", "no_submit"])
async def test_reveal_crossing_into_settlement_only_waits_for_a_fresh_card(
    tmp_path, monkeypatch, fault
):
    live = session.AuctionSession(sea_game(tmp_path, monkeypatch), fixed())
    live.pending = 0 if fault == "no_submit" else 10_000
    first = Sample(
        1,
        1.0,
        "old",
        revealed(1, 11_000 if fault == "other_amount" else 10_000),
        seat_no=2,
        cropped=fault != "not_cropped",
    )
    second = Sample(
        2,
        1.2,
        "new",
        [hit("最终成交价", 0.52, 0.51)],
        numbers={"price": 824_520} if fault == "digits" else {},
    )
    transition = classify_pair(first, second)
    assert transition.phase == "settlement" and transition.sale_price is None
    live.end_panel = transition, (first, second)
    live._probe_post_reveal = AsyncMock(return_value="reveal")
    live.read = AsyncMock(side_effect=TaskError("no_video", "复核帧中断"))
    with pytest.raises(TaskError, match="复核帧中断"):
        await live.settle(SimpleNamespace(assets=1_200_000))
    if fault:
        live._probe_post_reveal.assert_not_awaited()
    else:
        live._probe_post_reveal.assert_awaited_once_with(limit=3.5)
    live.read.assert_awaited_once_with(settling=True)
    live.game.tap.assert_not_awaited()
    assert not live.receipts


async def test_changed_wallet_and_winner_banner_do_not_close_the_lot(tmp_path, monkeypatch):
    probe = AsyncMock(return_value="reveal")
    monkeypatch.setattr(session.AuctionSession, "_probe_post_reveal", probe)
    price = 217_776
    assets = 1_206_430
    game = sea_game(
        tmp_path,
        monkeypatch,
        hall(),
        FREE,
        board(),
        keypad(seconds=33),
        keypad("10,000", seconds=27),
        wallet(revealed(1, 10000), assets),
        [hit("最终成交价", 0.52, 0.51), hit("217,776", 0.54, 0.58)],
        [*final_card(price=price, value=9_938, assets=assets)[:-2], hit("跳过动画", 0.755, 0.928)],
        final_card(price=price, value=153_471, reward=6_430, assets=assets),
        wallet(hall(), assets),
    )
    result = await session.run_session(game, fixed())
    (receipt,) = result.details["receipts"]
    assert probe.await_args_list == [call(limit=9.5), call(limit=2.5)]
    assert (receipt["actual_value"], receipt["reward"]) == (153_471, 6_430)
    assert [c.args for c in game.tap.await_args_list][-2:] == [(0.755, 0.928), (0.91, 0.93)]


async def test_stuck_fixed_confirmation_is_never_replayed_or_counted_as_verified(
    tmp_path, monkeypatch
):
    game = sea_game(
        tmp_path,
        monkeypatch,
        hall(),
        FREE,
        board(),
        keypad(seconds=38),
        keypad("10,000", seconds=35),
        keypad("10,000", seconds=32),
        keypad("10,000", seconds=29),
        final_card(price=90_000, value=115_112),
        hall(),
    )
    result = await session.run_session(game, fixed())
    (receipt,) = result.details["receipts"]
    turn = receipt["rounds"][0]
    assert turn["confirmation_stalled"] and not turn["verified"]
    assert receipt["cash_change"] == 0
    assert [c.args for c in game.tap.await_args_list].count((0.687, 0.885)) == 1


async def test_two_fixed_rounds_ledger_and_summary(tmp_path, monkeypatch):
    game = sea_game(
        tmp_path,
        monkeypatch,
        hall(),
        FREE,
        board(),
        keypad(seconds=33),
        keypad("10,000", seconds=27),
        revealed(1, 10000),
        board(number=2),
        keypad(number=2, seconds=33),
        keypad("10,000", number=2, seconds=27),
        revealed(2, 10000),
        final_card(price=30_000, reward=1_300, assets=1_201_300),
        wallet(hall(), 1_201_300),
    )
    result = await session.run_session(game, fixed())
    data = result.details
    assert data["submitted"] and data["spent"] == 0 and data["reward"] == 1300
    assert data["net_income"] == data["cash_change"] == 1300
    (receipt,) = data["receipts"]
    assert receipt["ruleset"] == "dividend-10k" and receipt["ticket"] == 0
    assert [bid["bid"] for bid in receipt["bids"]] == [10000, 10000]
    confirms = [a for a in game.tap.await_args_list if a.args == (0.687, 0.885)]
    assert [a.kwargs["press_ms"] for a in confirms] == [220, 220]
    assert [a.kwargs["hover_settle"] for a in confirms] == [0.48, 0.48]
    assert analysis([receipt])["summary"]["active"] == 1


async def test_fixed_win_uses_verified_sale_and_does_not_reinvest(tmp_path, monkeypatch):
    flags = [(True,) * 5 + (False,)] * 2 + [(False,) * 6] * 2
    monkeypatch.setattr(task, "filters", lambda frame: flags.pop(0))
    monkeypatch.setattr(task, "empty_bottom", lambda grid: True)
    monkeypatch.setattr(task, "red_corners", lambda grid: ())
    game = sea_game(
        tmp_path,
        monkeypatch,
        hall(),
        FREE,
        board(),
        keypad(seconds=33),
        keypad("10,000", seconds=27),
        [
            *final_card(price=10_000, assets=1_190_000),
            hit("出售价值", 0.721, 0.812),
            hit("17,000", 0.836, 0.812),
            hit("一键出售", 0.896, 0.849),
        ],
        [
            hit("获得物品", 0.5, 0.435),
            hit("17,000", 0.5, 0.581),
            hit("点击空白区域关闭", 0.5, 0.887),
        ],
        [*final_card(price=10_000, assets=1_207_000), hit("出售价值", 0.721, 0.812)],
        wallet(hall(), 1_207_000),
    )
    result = await session.run_session(game, fixed(spend_limit=10_000, max_matches=10))
    data = result.details
    assert data["matches"] == data["won_matches"] == 1
    assert data["spent"] == 10_000 and data["sold"] == 17_000
    assert data["cash_change"] == data["net_income"] == 7000
    assert data["stop_reason"] == "剩余支出额度不足"
    assert analysis(data["receipts"])["summary"]["wins"] == 1


@pytest.mark.parametrize("floor", [None, 1_196_000])
async def test_fixed_income_and_warehouse_separate_from_match(tmp_path, monkeypatch, floor):
    claim = AsyncMock(return_value=SimpleNamespace(details={"pearls_claimed": 5_000}))
    monkeypatch.setattr(session, "claim_lobby_income", claim)

    async def clean(active, index, lobby, pair):
        assert index == 1 and lobby.assets == 1_205_000
        assert active.settings.allows_warehouse and active.settings.warehouse_clean_at_start
        active.book.reserve_item(
            index, "dividend", lobby.assets, 80_608, 1, "霜铁交响", 80_608, 500_002
        )
        active.book.close_item(index, 1_285_608, 0, 1, "霜铁交响", 80_608)
        active.warehouse_credit += 80_608
        return await active.lobby(assets=1_285_608)

    monkeypatch.setattr(session, "ensure_space", clean)
    game = sea_game(
        tmp_path,
        monkeypatch,
        hall(),
        wallet(hall(), 1_205_000),
        wallet(hall(), 1_285_608),
        FREE,
        wallet(board(), 1_285_608),
        wallet(keypad(seconds=33), 1_285_608),
        wallet(keypad("10,000", seconds=27), 1_285_608),
        final_card(price=80_000, reward=6300, assets=1_291_908),
        wallet(hall(), 1_291_908),
    )
    # With a floor, the showcase alone leaves 9,000 available. Only the
    # explicitly authorized, independently reconciled sale enables a 10k bid.
    cfg = fixed(
        collect_showcase=True,
        clean_full_warehouse=True,
        warehouse_clean_at_start=True,
        balance_floor=floor,
    )
    result = await session.run_session(game, cfg)
    claim.assert_awaited_once_with(game, expected_assets=1_200_000)
    assert result.details["cash_change"] == 6300
    assert result.details["warehouse_credit"] == 80_608
    assert result.details["showcase_credit"] == 5000


@pytest.mark.parametrize(
    "opening,floor,calls", [(False, 1_195_000, 0), (True, 1_200_000, 0), (True, 1_195_000, 1)]
)
async def test_opening_sales_never_override_stop_conditions(
    tmp_path, monkeypatch, opening, floor, calls
):
    game = sea_game(tmp_path, monkeypatch, hall())
    clean = AsyncMock(side_effect=lambda active, index, lobby, pair: (lobby, pair))
    monkeypatch.setattr(session, "ensure_space", clean)
    cfg = fixed(clean_full_warehouse=True, warehouse_clean_at_start=opening, balance_floor=floor)
    result = await session.run_session(game, cfg)
    assert result.details["matches"] == 0
    assert clean.await_count == calls
    game.tap.assert_not_awaited()
