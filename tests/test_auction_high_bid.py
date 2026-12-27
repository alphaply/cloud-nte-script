"""Replays of the 09:34 high-bid dialog, including a lost leading price group."""

import os
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from cloud_nte.game.common.visual import GameFrame
from cloud_nte.game.modules.auction import session, task
from cloud_nte.game.modules.auction.config import AuctionConfig
from cloud_nte.game.modules.auction.policy import spendable
from cloud_nte.game.modules.auction.vision import Sample, Screen, classify_pair, high_bid_amount
from cloud_nte.runtime.browser import TaskError
from cloud_nte.runtime.vision import Vision
from tests.test_auction_live import modal
from tests.test_auction_recovery import history

PRICE = 2_220_920
WALLET = 6_615_575


def body(value):
    return f"检测到当前出价{value:,}疑似异常过高，是否确认出价？"


def auction(tmp_path, **settings):
    ctx = SimpleNamespace(expected_uid="a", artifact_dir=tmp_path, run_id="r", emit=Mock())
    config = AuctionConfig(mode="red", venue="真珠场", assistant="小吱", **settings)
    live = session.AuctionSession(SimpleNamespace(ctx=ctx), config)
    live.controls.button = AsyncMock()
    live.book = Mock()
    live.log.begin_match(28)
    live.log.rounds[1] = dict(round_no=1, planned=PRICE, bid=PRICE, ceiling=PRICE)
    live.pending = PRICE
    board = Screen("bidding", "", round_no=1, seat_no=2, assets=WALLET, estimate=1_196_858)
    return live, board, dict(round_no=1, bid=PRICE, verified=False)


def warning(price, start=1, *, crop=None):
    hits = modal(body(price))
    at = time.monotonic() - 1.5 + start / 10
    a = Sample(start, at, "a", hits, numbers={"warning": crop or price}, warning_button=True)
    b = replace(a, captured_at=at + 0.05, video_frames=start + 1, digest="b")
    return classify_pair(a, b), [a, b]


async def test_high_bid_private_frame_checks_real_ocr_and_confirms_once(tmp_path, monkeypatch):
    path = os.environ.get("CLOUD_NTE_AUCTION_HIGH_BID_FRAME")
    if not path:
        pytest.skip("Set CLOUD_NTE_AUCTION_HIGH_BID_FRAME to replay the private 09:34 frame")
    live, board, bid = auction(tmp_path)
    game = live.game
    game.vision = Vision(Path(".runtime"))
    raw = Path(path).read_bytes()
    image = game.vision.decode(raw)
    f = GameFrame(image, raw, image.shape[1], image.shape[0], time.monotonic(), video_frames=10)
    hits = task.captured_lines(f, game.vision)
    assert high_bid_amount(hits) == PRICE
    game.frame = AsyncMock(
        side_effect=[f, replace(f, captured_at=f.captured_at + 0.35, video_frames=17)]
    )
    game.texts = AsyncMock(return_value=hits)
    monkeypatch.setattr(session.asyncio, "sleep", AsyncMock())
    view, pair, _ = await task.read_pair(game)
    assert view.phase == "bid_warning" and view.entered == PRICE
    assert all(s.numbers["warning"] == PRICE and s.warning_button for s in pair)
    assert spendable(live.settings, board.assets, live.spent) == WALLET
    live.read = AsyncMock(side_effect=[(view, pair), (Screen("settlement", ""), pair)])
    assert await live.next_board(board, bid, time.monotonic() + 20.8) is None
    live.controls.button.assert_awaited_once()
    assert live.controls.button.await_args.args[1:] == (session.CONFIRM, "确认")
    live.book.action.assert_called_once_with(28, "high_bid_1", WALLET, PRICE)
    live.book.reserve.assert_not_called()


@pytest.mark.parametrize("last", [PRICE, 220_920, PRICE + 1])
def test_lost_prefix_needs_full_corroboration(monkeypatch, last):
    reads = [(body(220_920), 0.99594), (body(PRICE), 0.99752), (body(last), 0.99)]
    monkeypatch.setattr(task, "read_crop", Mock(side_effect=reads))
    assert (task.warning_number(None, None, PRICE) == PRICE) == (last == PRICE)


@pytest.mark.parametrize("case", ["lower", "higher", "wallet", "cap", "pending", "spent", "lost"])
async def test_wrong_or_unaffordable_warning_cancels_without_rebooking(tmp_path, monkeypatch, case):
    monkeypatch.setattr(session.asyncio, "sleep", AsyncMock())
    live, board, bid = auction(tmp_path, spend_limit=PRICE if case == "spent" else None)
    value = {"lower": 220_920, "higher": 22_209_200}.get(case, PRICE)
    if case == "wallet":
        board = replace(board, assets=PRICE - 1)
    elif case == "cap":
        live.log.rounds[1]["ceiling"] -= 1
    elif case == "pending":
        live.pending += 1
    elif case == "spent":
        live.spent = 1
    elif case == "lost":
        value = PRICE + 1
    following = warning(value, 5) if case == "lost" else (Screen("editing", "", entered=value), [])
    live.read = AsyncMock(side_effect=[warning(value), following])
    assert await live.next_board(board, bid, time.monotonic() + 20) is None
    assert [c.args[1:] for c in live.controls.button.await_args_list] == [
        (session.CANCEL, "取消")
    ] * (2 if case == "lost" else 1)
    assert live.log.rounds[1]["high_bid_declined"] and not bid["verified"]
    assert live.pending and not live.book.mock_calls


async def test_fresh_exact_warning_recovers_from_mixed_crop(tmp_path, monkeypatch):
    monkeypatch.setattr(session.asyncio, "sleep", AsyncMock())
    live, board, bid = auction(tmp_path)
    live.read = AsyncMock(
        side_effect=[
            warning(PRICE, crop=220_920),
            warning(PRICE, 5),
            (Screen("settlement", ""), warning(PRICE, 9)[1]),
        ]
    )
    assert await live.next_board(board, bid, time.monotonic() + 21) is None
    live.controls.button.assert_awaited_once()
    assert live.controls.button.await_args.args[2] == "确认"
    live.book.action.assert_called_once_with(28, "high_bid_1", WALLET, PRICE)


@pytest.mark.parametrize("debit", [0, 1])
async def test_declined_warning_closes_only_after_matching_exit_history(
    tmp_path, monkeypatch, debit
):
    monkeypatch.setattr(session.asyncio, "sleep", AsyncMock())
    live, board, bid = auction(tmp_path / "artifacts")
    live.log.index = 1
    live.book = session.SessionBook(live.game.ctx)
    live.book.begin()
    opening = WALLET + live.ticket
    live.book.admit(1, opening, live.ticket)
    live.book.action(1, "admission", opening, live.ticket)
    live.book.reserve(1, 1, PRICE)
    live.entered_at = time.time() - 45
    hall = Screen("lobby", "", venue="真珠场", assets=WALLET - debit)
    live.read = AsyncMock(side_effect=[warning(PRICE + 1), (hall, [])])
    live.lobby = AsyncMock(return_value=(hall, []))
    record = history(time.time(), "退出竞拍", 0)
    record["assets"] = WALLET
    observed = AsyncMock(return_value=record)
    monkeypatch.setattr(session, "read_history", observed)

    assert await live.next_board(board, bid, time.monotonic() + 20) is None
    live.controls.button.assert_awaited_once()
    assert live.controls.button.await_args.args[2] == "取消"
    assert live.pending == PRICE
    if debit:
        with pytest.raises(TaskError, match="大厅余额已扣款"):
            await live.settle(board)
        observed.assert_not_awaited()
        with pytest.raises(TaskError, match="未核对的报价"):
            live.book.begin()
        return

    result = await live.settle(board)
    observed.assert_awaited_once()
    live.close_match(1, opening, board, [bid], result, time.monotonic() - 45)
    (receipt,) = live.book.recent()
    assert receipt["history_verified"] and receipt["aborted"] and not receipt["paid"]
    assert receipt["cash_change"] == -live.ticket and not live.pending
    live.book.admit(2, WALLET, live.ticket)
