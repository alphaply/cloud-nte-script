"""Stopped auction diagnostics can reconcile a loss but never replay a charge."""

import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from cloud_nte.game.inspection import auction
from cloud_nte.game.modules.auction import loadout
from cloud_nte.game.modules.auction import session as live
from cloud_nte.game.modules.auction.analytics import account_analysis
from cloud_nte.game.modules.auction.config import AuctionConfig
from cloud_nte.game.modules.auction.vision import loss_wallet
from cloud_nte.runtime.browser import TaskError
from tests.test_auction_live import final_card, hit


def supervised_session(tmp_path):
    ctx = SimpleNamespace(
        expected_uid="test", artifact_dir=tmp_path / "artifacts", run_id="test", emit=Mock()
    )
    game = SimpleNamespace(ctx=ctx, tap=AsyncMock())
    return live.AuctionSession(game, AuctionConfig(mode="red"))


async def test_wait_for_updated_estimate_checks_every_identity_field(tmp_path, monkeypatch):
    from dataclasses import replace

    from cloud_nte.game.modules.auction.vision import Screen

    session = supervised_session(tmp_path)
    source = Screen(
        "bidding",
        "",
        round_no=3,
        lot="保险箱",
        seat_no=1,
        field="标准对局",
        assets=6000000,
        seconds=45,
        estimate=50000,
    )
    panel = replace(source, seconds=38, estimate=500000)
    pair = [SimpleNamespace(captured_at=time.monotonic())] * 2
    monkeypatch.setattr(live.asyncio, "sleep", AsyncMock())
    session.read = AsyncMock(side_effect=[(Screen("unknown", ""), pair), (panel, pair)])
    assert await session.wait_for_intel(source, pair) == (panel, pair)
    for change in (
        dict(round_no=4),
        dict(seat_no=2),
        dict(lot="另一件"),
        dict(field="天黑了"),
        dict(assets=5999000),
        dict(seconds=49),
    ):
        session.read = AsyncMock(return_value=(replace(panel, **change), pair))
        with pytest.raises(TaskError):
            await session.wait_for_intel(source, pair)
    for board in (panel, replace(source, field="紧迫危机")):
        session.read = AsyncMock()
        assert await session.wait_for_intel(board, pair) == (board, pair)
        session.read.assert_not_awaited()
    session.game.tap.assert_not_awaited()


@pytest.mark.parametrize("resumed", [True, False])
async def test_settlement_discards_only_one_frozen_pair_and_never_replays_input(
    tmp_path, monkeypatch, resumed
):
    from cloud_nte.game.modules.auction.vision import Sample, Screen

    session = supervised_session(tmp_path)
    dead = Sample(1, 1, "same", [])
    frozen = (Screen("unknown", ""), [dead, dead], None)
    good = (Screen("settlement", ""), [Sample(2, 2, "new", []), Sample(3, 3, "recent", [])], None)
    read = AsyncMock(side_effect=[frozen, good if resumed else frozen])
    monkeypatch.setattr(live, "read_pair", read)
    monkeypatch.setattr(live.asyncio, "sleep", AsyncMock())
    if resumed:
        assert await session.read(settling=True) == good[:2]
    else:
        with pytest.raises(TaskError, match="视频未连续推进"):
            await session.read(settling=True)
    assert read.await_count == 2
    assert not session.controls.last_input
    session.game.tap.assert_not_awaited()


@pytest.mark.parametrize("first,second", [(3, 4), (4, 4)])
async def test_after_exit_discard_stale_lobby_without_repeating_exit(
    tmp_path, monkeypatch, first, second
):
    from cloud_nte.game.modules.auction.vision import Sample, Screen

    session = supervised_session(tmp_path)
    session.controls.last_sample = Sample(2, 2, "card", [])
    session.controls.last_input = 3
    lobby = Screen("lobby", "", venue="真珠场", assets=7_000_000)
    frozen = (lobby, [Sample(first, 4, "a", []), Sample(second, 5, "b", [])], None)
    fresh = (lobby, [Sample(6, 6, "c", []), Sample(7, 7, "d", [])], None)
    read = AsyncMock(side_effect=[frozen, fresh])
    monkeypatch.setattr(live, "read_pair", read)
    monkeypatch.setattr(live.asyncio, "sleep", AsyncMock())
    assert await session.lobby(venue="真珠场", assets=7_000_000) == fresh[:2]
    assert read.await_count == 2 and session.controls.last_input == 3
    session.game.tap.assert_not_awaited()


def history(stamp, outcome="竞拍失败", amount=10240):
    aborted = outcome == "退出竞拍"
    row = dict(
        record_time=datetime.fromtimestamp(stamp, timezone(timedelta(hours=8))).strftime(
            "%Y-%m-%d %H:%M:%S"
        ),
        venue="真珠场",
        outcome=outcome,
        actual_value=None if aborted else 400000,
        highest_bid=None if aborted else 502400,
        reported_income=None if aborted else amount,
    )
    return dict(
        venue="真珠场", assets=6000000 + amount, lobby_restored=True, observation={"records": [row]}
    )


def test_italic_reward_digit_also_detected_on_label_needs_a_full_overlapping_amount():
    from dataclasses import replace

    from cloud_nte.game.modules.auction.vision import classify

    hits = [h for h in final_card() if "奖励金" not in h.text]
    title = replace(hit("奖励金获取：1", 0.4698, 0.9375), width=0.0917)
    digits = replace(hit("104,916", 0.5417, 0.9384), width=0.0719)
    assert classify([*hits, title, digits]).reward == 104_916
    for ambiguous in (
        replace(digits, x=0.57),
        replace(digits, y=0.957),
        replace(digits, text="104,91"),
        replace(digits, text="204,916"),
        replace(digits, score=0.6),
    ):
        assert classify([*hits, title, ambiguous]).reward is None


def missed_price(assets=6_010_240, reward=10_240):
    from cloud_nte.game.modules.auction.vision import Sample

    card = final_card(assets=assets, reward=reward, price=502_400)
    return [Sample(i, i, str(i), [h for h in card if h.text != "502,400"]) for i in (1, 2)]


@pytest.mark.parametrize("reward", [0, 10_240])
def test_partial_card_only_allows_exit_after_confirmed_nonnegative_reward(reward):
    from dataclasses import replace

    assets = 6_000_000 + reward
    a, b = missed_price(assets, reward)
    assert loss_wallet((a, b), 6_000_000) == assets
    assert loss_wallet((a, b), 6_000_001) is None
    assert loss_wallet((a, replace(b, numbers={"wallet": 99})), 6_000_000) is None
    assert loss_wallet((a, replace(b, hits=b.hits[:-1])), 6_000_000) is None
    assert loss_wallet((a, replace(b, hits=b.hits[:-2] + b.hits[-1:])), 6_000_000) is None
    sale = replace(b, hits=[*b.hits, hit("出售价值", 0.77, 0.8)])
    assert loss_wallet((a, sale), 6_000_000) is None


@pytest.mark.parametrize("expired", [True, False])
async def test_loss_history_recovery_rechecks_lobby_and_never_repeats_exit(
    tmp_path, monkeypatch, expired
):
    from cloud_nte.game.modules.auction.vision import Screen

    session = supervised_session(tmp_path)
    session.entered_at = time.time() - 120
    partial = (Screen("settlement", ""), missed_price())
    lobby = (Screen("lobby", "", venue="真珠场", assets=6_010_240), [])
    session.read = AsyncMock(side_effect=[partial, partial, lobby if expired else partial])
    session.controls.button = AsyncMock()
    session.lobby = AsyncMock(return_value=lobby)
    observed = AsyncMock(return_value=history(time.time()))
    monkeypatch.setattr(live, "read_history", observed)
    monkeypatch.setattr(live.asyncio, "sleep", AsyncMock())
    result = await session.settle(SimpleNamespace(assets=6_000_000))
    assert result[:2] == lobby and result[-1]["history_verified"]
    assert result[2].sale_price == 502_400 and result[2].reward == 10_240
    assert session.lobby.await_count == (1 if expired else 2)
    observed.assert_awaited_once_with(session.game, confirmed=lobby)
    assert session.controls.button.await_count == (0 if expired else 1)
    session.game.tap.assert_not_awaited()


@pytest.mark.parametrize("reason", ["debit", "expired", "venue", "won", "aborted", "tool"])
async def test_do_not_continue_when_history_can_hide_an_unsettled_action(
    tmp_path, monkeypatch, reason
):
    from cloud_nte.game.modules.auction.vision import Screen

    session = supervised_session(tmp_path)
    session.entered_at = time.time() - (450 if reason == "expired" else 90)
    session.pending_tool = ("pending", 1) if reason == "tool" else None
    session.lobby = AsyncMock()
    assets = 5_999_999 if reason == "debit" else 6_000_000
    venue = "珊瑚场" if reason == "venue" else "真珠场"
    hall = Screen("lobby", "", assets=assets, venue=venue)
    outcome = "竞拍成功" if reason == "won" else "退出竞拍"
    observed = AsyncMock(return_value=history(time.time(), outcome, 0))
    monkeypatch.setattr(live, "read_history", observed)
    with pytest.raises(TaskError):
        await session.check_loss_history(SimpleNamespace(assets=6_000_000), hall, [])
    assert observed.await_count == int(reason in ("won", "aborted"))
    session.lobby.assert_not_awaited()
    session.game.tap.assert_not_awaited()


@pytest.mark.parametrize(
    "changed", ["time", "wallet", "venue", "duplicate", "won", "missing", "negative"]
)
def test_reject_ambiguous_history(changed):
    stamp = time.time()
    result = history(stamp)
    row = result["observation"]["records"][0]
    if changed == "time":
        result = history(stamp - 100)
    if changed == "venue":
        row["venue"] = "珊瑚场"
    if changed == "duplicate":
        result["observation"]["records"].append(history(stamp - 1)["observation"]["records"][0])
    if changed == "wallet":
        result["assets"] += 1
    if changed == "won":
        row["outcome"] = "竞拍成功"
    if changed == "missing":
        row["actual_value"] = None
    if changed == "negative":
        row["reported_income"] = -10
    with pytest.raises(TaskError):
        auction.history_result(result, "真珠场", stamp - 30, stamp, 6000000)


@pytest.mark.parametrize("aborted", [True, False])
async def test_unbid_stopped_with_refill_and_instrument(tmp_path, monkeypatch, aborted):
    run = "auction_live_12345"
    ctx = SimpleNamespace(
        expected_uid="test_uid", artifact_dir=tmp_path / "artifacts", run_id=run, emit=Mock()
    )
    game = SimpleNamespace(ctx=ctx, browser=SimpleNamespace(input=AsyncMock()), tap=AsyncMock())
    settings = AuctionConfig(mode="red", instruments="refill")
    session = live.AuctionSession(game, settings)
    session.book.begin()
    tool = "超级品鉴仪器"
    log = session.log
    log.write("start", settings=settings.model_dump())
    log.begin_match(1)
    session.book.action(1, "refill", 6040000, 20000, items=[tool, "超级鉴定仪器"])
    log.write("refill", cost=20000)
    session.book.admit(1, 6020000, 20000)
    session.book.action(1, "admission", 6020000, 20000, venue="真珠场")
    log.write("admission", venue="真珠场", assets=6020000, entry_fee=20000)
    log.write(
        "panel", phase="bidding", round_no=1, field="标准对局", assets=6000000, lot="完整的包裹"
    )
    session.book.action(1, "instrument_1", 6000000, 10000, instrument=tool)
    log.write("instrument_intent", name=tool, round_no=1)
    log.write("stopped", code="account_in_use", committed=0)
    stamp = time.time()
    observed = history(stamp, "退出竞拍", 0) if aborted else history(stamp)
    monkeypatch.setattr(auction, "history", AsyncMock(return_value=observed))
    pair = (None, None)
    lobby = SimpleNamespace(assets=observed["assets"])
    monkeypatch.setattr(live.AuctionSession, "lobby", AsyncMock(return_value=(lobby, pair)))

    async def consume(original, hall, samples):
        loadout.consumed(original, tool)
        return hall, samples

    monkeypatch.setattr(loadout, "reconcile_consumption", consume)
    ctx.run_id = "inspection"
    command = dict(previous_run=run, from_history=True)
    r = await auction.unbid_settlement(game, command, settings)
    assert ctx.run_id == "inspection"
    assert r["reconciled"] and r.get("aborted", False) == aborted
    assert not r["paid"] and not r["bids"] and r["instrument_cost"] == 10000
    assert r["refill"] == r["ticket"] == 20000
    assert r["cash_change"] == (-40000 if aborted else -29760)
    assert r["net_income"] == r["cash_change"] + 10000
    assert r["actual_value"] == (None if aborted else 400000)
    assert account_analysis(session.book.path, "test_uid", 0, time.time() + 10)["pending"] is None
    with pytest.raises(TaskError):
        await auction.unbid_settlement(game, command, settings)
    game.tap.assert_not_called()


def test_concurrent_reservation_blocks_reconciliation(tmp_path):
    ctx = SimpleNamespace(
        expected_uid="test_uid", artifact_dir=tmp_path / "artifacts", run_id="original"
    )
    book = live.AuctionSession(SimpleNamespace(ctx=ctx), AuctionConfig(mode="profit")).book
    book.begin()
    book.admit(1, 6050000, 20000)
    book.action(1, "admission", 6050000, 20000, venue="真珠场")
    before = book.pending_unbid()
    book.reserve(1, 1, 500000)
    with pytest.raises(TaskError):
        book.close(1, {"paid": 0}, recovery=before)
    assert not book.recent()
    assert account_analysis(book.path, "test_uid", 0, time.time())["pending"]["bid"] == 500000
