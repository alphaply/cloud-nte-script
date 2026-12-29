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


@pytest.mark.parametrize("change", [0, 32_063, -1])
async def test_uncertain_showcase_claim_only_resumes_from_verified_lobby(
    tmp_path, monkeypatch, change
):
    from cloud_nte.game.modules.auction.vision import Screen

    session = supervised_session(tmp_path)
    before = Screen("lobby", "", venue="真珠场", assets=5_167_476)
    after = Screen("lobby", "", venue="真珠场", assets=before.assets + change)
    claim = AsyncMock(side_effect=TaskError(
        "pearl_balance_unconfirmed", "receipt", details={"claim_submitted": True}
    ))
    monkeypatch.setattr(live, "claim_lobby_income", claim)
    session.lobby = AsyncMock(return_value=(after, []))
    if change < 0:
        with pytest.raises(TaskError, match="余额减少"):
            await session.collect_income(before)
    else:
        assert await session.collect_income(before) == (after, [])
        assert session.income_paused and session.showcase_credit == change
    session.lobby.assert_awaited_once()
    claim.assert_awaited_once_with(session.game, expected_assets=before.assets)
    session.game.tap.assert_not_awaited()


@pytest.mark.parametrize("failure", ["unknown", "cancelled"])
async def test_income_recovery_does_not_bypass_unknown_screen_or_cancellation(
    tmp_path, monkeypatch, failure
):
    session = supervised_session(tmp_path)
    code = "pearl_reward_unconfirmed" if failure == "unknown" else "cancelled"
    claim = AsyncMock(side_effect=TaskError(code, "cancelled", details={"claim_submitted": True}))
    monkeypatch.setattr(live, "claim_lobby_income", claim)
    session.lobby = AsyncMock(side_effect=TaskError("auction_state_unknown", "unknown"))
    with pytest.raises(TaskError, match=failure):
        await session.collect_income(SimpleNamespace(assets=5_167_476))
    assert session.lobby.await_count == int(failure == "unknown")
    claim.assert_awaited_once()
    session.game.tap.assert_not_awaited()


@pytest.mark.parametrize("retry", ["stable", "moving", "changed", "extra", "stale", "misplaced"])
async def test_fee_preview_must_settle_before_reserving(tmp_path, monkeypatch, retry):
    from dataclasses import replace

    from cloud_nte.game.modules.auction.vision import Sample, Screen, classify_pair
    from tests.test_auction_live import modal

    session = supervised_session(tmp_path)
    session.book = Mock()
    session.controls.button = AsyncMock()
    monkeypatch.setattr(live.asyncio, "sleep", AsyncMock())
    hall = Screen("lobby", "", venue="真珠场", assets=6_020_000)
    board = Screen(
        "bidding", "", round_no=1, field="标准对局", lot="保险箱", seat_no=2, assets=6_000_000
    )
    uid = hit("UID:123456789012", 0.048, 0.989)

    def preview(i, state):
        fee = 10_000 if state == "changed" else 20_000
        hits = modal(f"匹配成功后将扣除入场费{fee:,}，是否继续？")
        stamp = time.monotonic() - (20 if state == "stale" else 1)
        a = Sample(i, stamp, str(i), hits)
        other = list(hits)
        if state == "moving":
            other[-1] = replace(other[-1], x=0.616)
        other.append(replace(uid, x=0.5) if state == "misplaced" else uid)
        if state == "extra":
            other.append(hit("确认购买", 0.5, 0.45))
        b = Sample(i + 1, stamp + 0.1, str(i + 1), other)
        return classify_pair(a, b), (a, b)

    session.read = AsyncMock(side_effect=[preview(1, "moving"), preview(3, retry), (board, [])])
    if retry in ("stable", "misplaced"):
        assert await session.join(hall, [], 1) == (board, [])
        session.book.admit.assert_called_once_with(1, hall.assets, 20_000)
        session.book.action.assert_called_once()
        assert [c.args[2] for c in session.controls.button.await_args_list] == ["开始匹配", "确认"]
    else:
        with pytest.raises(TaskError):
            await session.join(hall, [], 1)
        session.book.admit.assert_not_called()
        session.book.action.assert_not_called()
        assert session.read.await_count == 2
        assert [c.args[2] for c in session.controls.button.await_args_list] == ["开始匹配"]


async def test_lingering_exact_card_waits_for_auto_exit_without_clicking(tmp_path, monkeypatch):
    from cloud_nte.game.modules.auction.vision import Sample, Screen

    session = supervised_session(tmp_path)
    card = Screen("settlement", "", assets=32_980_384, sale_price=1_888_888, actual_value=1_921_402)
    lobby = Screen("lobby", "", venue="真珠场", assets=card.assets)
    elapsed = 0

    async def wait(delay):
        nonlocal elapsed
        elapsed += delay

    async def read(**kwargs):
        nonlocal elapsed
        elapsed += 3
        if elapsed >= 85:
            return lobby, []
        hits = [hit(f"退出({int(85 - elapsed)}s)", 0.91, 0.93)]
        return card, [Sample(i, elapsed, str(i), hits) for i in (1, 2)]

    session.read = read
    monkeypatch.setattr(live.asyncio, "sleep", wait)
    assert await session.lobby(
        venue="真珠场", assets=card.assets, attempts=10, after_exit=True
    ) == (
        lobby,
        [],
    )
    session.game.tap.assert_not_awaited()
    assert elapsed < 110


@pytest.mark.parametrize(
    "case", ["miss", "still", "changed", "short", "unclear", "transition", "balance", "blocked"]
)
async def test_exit_retries_only_the_original_complete_card(tmp_path, monkeypatch, case):
    from dataclasses import replace

    from cloud_nte.game.modules.auction.vision import Sample, Screen

    session = supervised_session(tmp_path)
    card = Screen(
        "settlement", "", assets=17227512, sale_price=2222223, actual_value=2897282, reward=0
    )
    lobby = Screen("lobby", "", venue="真珠场", assets=card.assets)
    other = {
        "changed": replace(card, sale_price=2222222),
        "balance": replace(card, assets=card.assets + 1),
        "transition": Screen("unknown", ""),
        "blocked": Screen("blocked", "网络异常"),
    }.get(case, card)

    def shown(view, i):
        seconds = 7 if case == "short" else 60 - i
        hits = [] if case == "unclear" else [hit(f"退出({seconds}s)", 0.91, 0.93)]
        return view, [Sample(j, j, str(j), hits) for j in (2 * i, 2 * i + 1)]

    latest = shown(other, 2)
    reads = [shown(card, 1), latest]
    if case != "miss":
        reads.extend([shown(card, 3), shown(card, 4)])
    reads.append((lobby, []))
    session.read = AsyncMock(side_effect=reads)
    session.controls = AsyncMock()
    monkeypatch.setattr(live.asyncio, "sleep", AsyncMock())
    result = session.lobby(
        venue="真珠场", assets=card.assets, attempts=10, after_exit=True, exit_card=card
    )
    if case == "blocked":
        with pytest.raises(TaskError, match="网络异常"):
            await result
    else:
        assert await result == (lobby, [])
    if case in ("miss", "still"):
        session.controls.button.assert_awaited_once_with(
            latest[1], live.EXIT, live.EXIT_LABEL, minimum=0.90, deliberate=True
        )
        session.controls.leave_card.assert_awaited_once()
    else:
        session.controls.button.assert_not_awaited()
    session.controls.tap.assert_not_awaited()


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


@pytest.mark.parametrize(
    "change",
    ["", "wallet", "seat", "round", "decrease", "typed", "late", "wrong", "clock", "digest"],
)
async def test_late_helper_reveal_only_reprices_on_the_same_empty_keypad(tmp_path, change):
    from dataclasses import replace

    from cloud_nte.game.modules.auction.vision import Sample, classify_pair
    from tests.test_auction_live import board, keypad

    session = supervised_session(tmp_path)
    session.book = Mock()
    session.next_board = AsyncMock(return_value=None)
    turn = session.log.rounds[3] = {"round_no": 3}

    def sample(i, hits, estimate, seat=2):
        hits[5] = replace(hits[5], text=f"{estimate:,}")
        return Sample(i, time.monotonic(), str(i), hits, seat)

    pair = tuple(sample(i, board(number=3, seconds=38), 400_708) for i in (1, 2))
    start = replace(classify_pair(*pair), field="标准对局")
    session.controls = SimpleNamespace(
        button=AsyncMock(), tap=AsyncMock(), last_sample=pair[-1], frame_rechecks=0
    )

    def price(screen):
        return live.fixed_offer(
            session.settings,
            screen,
            starting=start.assets,
            spent=0,
            history=[],
            reds=None,
            gold=None,
        ).amount

    new_price = price(replace(start, estimate=406_676))
    assert new_price != price(start)

    async def read():
        i = session.controls.last_sample.video_frames + 1
        if i == 3:
            hits = keypad(
                number=4 if change == "round" else 3, seconds=40 if change == "clock" else 34
            )
            if change == "typed":
                hits = keypad("1,000,000", number=3, seconds=34)
            if change == "wallet":
                hits[1] = replace(hits[1], text="1,300,000")
                hits[11] = replace(hits[11], text="可输入范围0~1,300,000")
            estimate = 400_707 if change == "decrease" else 406_676
        else:
            assert i == 5
            hits = keypad(f"{new_price + (change == 'wrong'):,}", number=3, seconds=27)
            estimate = 406_677 if change == "late" else 406_676
        fresh = [sample(j, hits, estimate, 1 if change == "seat" else 2) for j in (i, i + 1)]
        if change == "digest":
            fresh[0] = replace(fresh[0], digest=session.controls.last_sample.digest)
        session.controls.last_sample = fresh[-1]
        return classify_pair(*fresh), fresh

    session.read_keypad = AsyncMock(side_effect=read)
    bids = await session.play(1, start, pair, start.assets)
    assert turn["frame_rechecks"] == 0
    assert bool(turn.get("input_failure")) is bool(change)
    if change:
        assert not bids
        session.controls.button.assert_awaited_once()
        session.book.reserve.assert_not_called()
        if change not in ("wrong", "late"):
            session.controls.tap.assert_not_awaited()
        return
    assert session.read_keypad.await_count == 2
    assert session.controls.button.await_count == 2
    assert len(bids) == 1 and bids[0]["bid"] == turn["planned"] == turn["bid"] == new_price
    assert bids[0]["estimate"] == turn["estimate"] == 406_676
    session.book.reserve.assert_called_once_with(1, 3, new_price)
    session.next_board.assert_awaited_once()


@pytest.mark.parametrize("bad", ["", "expired", "unclear", "valuable", "out", "slow"])
async def test_reconsider_instrument_once_after_first_round_intel(tmp_path, monkeypatch, bad):
    from dataclasses import replace

    from cloud_nte.game.modules.auction.vision import Sample, Screen

    session = supervised_session(tmp_path)
    session.available = {"超级鉴定仪器"} if bad != "out" else set()
    session.log.rounds[1] = {"round_no": 1}
    original = Screen(
        "bidding",
        "",
        round_no=1,
        assets=35_001_818,
        seconds=42,
        estimate=307_640,
        field="加倍!",
        lot="锈蚀的保险箱",
        seat_no=2,
    )
    updated = replace(
        original,
        seconds=34 if bad == "expired" else 40,
        estimate=1_000_000 if bad == "valuable" else 307_640,
    )
    now = time.monotonic()
    pair = [Sample(1, now - 0.4, "a", []), Sample(2, now, "b", [])]
    fresh = [
        Sample(3, now - (5 if bad == "slow" else 0.4), "c", [], red_origins=((4, 6),)),
        Sample(4, now, "d", [], red_origins=None if bad == "unclear" else ((4, 6),)),
    ]
    session.wait_for_intel = AsyncMock(return_value=(updated, fresh))
    used = AsyncMock(return_value=None)
    monkeypatch.setattr(live, "use_tool", used)
    monkeypatch.setattr(
        live, "fill_price", AsyncMock(side_effect=TaskError("auction_unconfirmed", "键盘未打开"))
    )
    assert await session.play(1, original, pair, original.assets) == []
    session.wait_for_intel.assert_awaited_once()
    if bad:
        used.assert_not_awaited()
    else:
        used.assert_awaited_once_with(session, 1, updated, fresh, "超级鉴定仪器")
    session.game.tap.assert_not_awaited()


@pytest.mark.parametrize("seconds,ready", [(38, True), (35, False)])
async def test_second_scout_rechecks_zero_red_after_assistant_reveal(
    tmp_path, monkeypatch, seconds, ready
):
    from dataclasses import replace

    from cloud_nte.game.modules.auction.vision import Sample, Screen

    session = supervised_session(tmp_path)
    session.settings = AuctionConfig(mode="red", red_scout=True)
    session.available = {"超级品鉴仪器"}
    session.consumed = ["超级鉴定仪器"]
    session.log.rounds = {1: dict(bid=570000, verified=True), 2: {}}
    board = Screen("bidding", "", round_no=2, seconds=47, assets=3000000, estimate=160000)
    updated = replace(board, seconds=seconds, estimate=210000)
    now = time.monotonic()
    pair = [Sample(i, now - (3 - i) * 0.3, str(i), [], red_origins=()) for i in (1, 2)]
    fresh = [replace(s, video_frames=s.video_frames + 2, red_origins=((0, 2),)) for s in pair]
    session.wait_for_intel = AsyncMock(return_value=(updated, fresh))
    used = AsyncMock(return_value=None)
    monkeypatch.setattr(live, "use_tool", used)
    monkeypatch.setattr(live, "inspect_bid", AsyncMock(return_value=None))
    await session.play(1, board, pair, board.assets)
    if ready:
        used.assert_awaited_once_with(session, 1, updated, fresh, "超级品鉴仪器")
    else:
        used.assert_not_awaited()
    session.game.tap.assert_not_awaited()


@pytest.mark.parametrize("resumed", [True, False])
async def test_settlement_bounds_frozen_pairs_and_never_replays_input(
    tmp_path, monkeypatch, resumed
):
    from cloud_nte.game.modules.auction.vision import Sample, Screen

    session = supervised_session(tmp_path)
    dead = Sample(1, 1, "same", [])
    frozen = (Screen("unknown", ""), [dead, dead], None)
    good = (Screen("settlement", ""), [Sample(2, 2, "new", []), Sample(3, 3, "recent", [])], None)
    read = AsyncMock(side_effect=[frozen] * 5 + [good if resumed else frozen])
    monkeypatch.setattr(live, "read_pair", read)
    monkeypatch.setattr(live.asyncio, "sleep", AsyncMock())
    if resumed:
        assert await session.read(settling=True) == good[:2]
    else:
        with pytest.raises(TaskError, match="视频未连续推进"):
            await session.read(settling=True)
    assert read.await_count == 6
    assert not session.controls.last_input
    session.game.tap.assert_not_awaited()


@pytest.mark.parametrize("verified", [True, False])
async def test_static_scoreboard_only_waits_longer_after_verified_bid(
    tmp_path, monkeypatch, verified
):
    from cloud_nte.game.modules.auction.vision import Sample, Screen

    session = supervised_session(tmp_path)
    board = Screen("bidding", "", round_no=3, field="标准对局")
    bid = {"round_no": 3, "bid": 682331, "verified": verified}
    dead = Sample(10, 1, "score", [])
    frozen = (Screen("unknown", ""), [dead, dead], None)
    fresh = [Sample(11, 2, "a", []), Sample(12, 3, "b", [])]
    end = Screen("settlement", "")
    read = AsyncMock(side_effect=[frozen] * 5 + [(end, fresh, None)])
    monkeypatch.setattr(live, "read_pair", read)
    monkeypatch.setattr(live.asyncio, "sleep", AsyncMock())
    result = session.next_board(board, bid, time.monotonic() + 20)
    if verified:
        assert await result is None
        assert session.end_panel == (end, fresh)
        assert read.await_count == 6
    else:
        with pytest.raises(TaskError, match="视频未连续推进"):
            await result
        assert read.await_count == 5
    session.game.tap.assert_not_awaited()


@pytest.mark.parametrize("case", ["resume", "frozen", "reset", "disconnect", "stale"])
async def test_lobby_loading_shares_poll_budget(tmp_path, monkeypatch, case):
    from cloud_nte.game.modules.auction.vision import Sample, Screen, classify_pair

    session = supervised_session(tmp_path)
    session.controls.last_input = 3
    loading = [hit("100%", 0.9, 0.9)]
    dead = [Sample(8, t, "load", loading) for t in (4, 5)]
    frozen = (classify_pair(*dead), dead, None)
    lobby = Screen("lobby", "", venue="真珠场", assets=7_000_000)
    fresh = (lobby, [Sample(9, 7, "a", []), Sample(10, 8, "b", [])], None)
    stream = [frozen, frozen]
    if case == "reset":
        stream.append((lobby, [Sample(6, 6, "c", []), Sample(7, 7, "d", [])], None))
    elif case == "disconnect":
        notice = [Sample(8, t, "error", [hit("网络异常", 0.5, 0.5)]) for t in (6, 7)]
        stream.append((classify_pair(*notice), notice, None))
    elif case == "stale":
        stream.append((lobby, [dead[-1], fresh[1][0]], None))
    else:
        stream.extend([frozen] * (2 if case == "frozen" else 1))
    read = AsyncMock(side_effect=[*stream, fresh])
    monkeypatch.setattr(live, "read_pair", read)
    monkeypatch.setattr(live.asyncio, "sleep", AsyncMock())
    result = session.lobby(venue="真珠场", assets=lobby.assets, attempts=4, after_exit=True)
    if case == "resume":
        assert await result == fresh[:2]
        assert session.controls.last_sample is fresh[1][-1]
    else:
        with pytest.raises(TaskError) as error:
            await result
        assert error.value.code == "auction_unconfirmed"
        assert session.controls.last_sample is None
    assert read.await_count == (3 if case in {"disconnect", "reset"} else 4)
    assert session.controls.last_input == 3
    session.game.tap.assert_not_awaited()


@pytest.mark.parametrize(
    "case",
    ["resume", "reset", "missing", "alert", "wallet", "venue", "frozen", "ordinary", "stale"],
)
async def test_warehouse_return_passively_waits_for_new_lobby_only(tmp_path, monkeypatch, case):
    from cloud_nte.game.modules.auction.vision import Sample, Screen

    session = supervised_session(tmp_path)
    session.controls.last_input = 35276
    session.controls.last_sample = Sample(35275, 1, "warehouse", [])
    frozen = (Screen("unknown", ""), [Sample(35277, t, "same", []) for t in (3, 4)], None)
    lobby = Screen(
        "lobby",
        "",
        venue="其他" if case == "venue" else "真珠场",
        assets=1 if case == "wallet" else 25087338,
    )
    fresh = (lobby, [Sample(35278, 8, "a", []), Sample(35279, 9, "b", [])], None)
    stream = [frozen] * 4
    if case in ("reset", "missing", "alert", "stale"):
        count = {"reset": 35276, "missing": None}.get(case, 35277)
        hits = [hit("网络异常", 0.5, 0.5)] if case == "alert" else []
        stream[1] = (
            Screen("unknown", ""),
            [Sample(count, 5, "c", hits), Sample(35278, 6, "d", [])],
            None,
        )
        if case == "stale":
            stream = [frozen, stream[1]]
            fresh = (lobby, [Sample(35279, 8, "a", []), Sample(35280, 9, "b", [])], None)
    if case == "frozen":
        stream.extend([frozen] * 2)
    read = AsyncMock(side_effect=[*stream, fresh])
    monkeypatch.setattr(live, "read_pair", read)
    sleep = AsyncMock()
    monkeypatch.setattr(live.asyncio, "sleep", sleep)
    action = session.lobby(venue="真珠场", assets=25087338, warehouse_return=case != "ordinary")
    if case in ("resume", "stale"):
        assert await action == fresh[:2]
        assert session.controls.last_sample == fresh[1][-1]
    else:
        with pytest.raises(TaskError, match="倒退|异常提示|资产|未连续推进"):
            await action
    expected = {"ordinary": 3, "frozen": 6, "alert": 2, "missing": 2, "reset": 2, "stale": 3}.get(
        case, 5
    )
    assert read.await_count == expected
    assert sleep.await_count == expected - 1
    if case != "ordinary":
        event = session.game.ctx.emit.call_args_list[0].args[0]
        assert event["details"]["warehouse_frames"] == [35277, 35277]
        assert event["details"]["frame_floor"] == 35276
        assert "双帧计数持平" in event["message"]
    assert session.controls.last_input == 35276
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


@pytest.mark.parametrize("problem", ["", "modal", "persistent", "wallet", "normal"])
async def test_after_exit_transient_controls_get_one_passive_read(tmp_path, monkeypatch, problem):
    from cloud_nte.game.modules.auction.vision import Screen

    session = supervised_session(tmp_path)
    monkeypatch.setattr(live.asyncio, "sleep", AsyncMock())
    reason = (
        "检测到网络提示或消费、确认弹窗，停止操作"
        if problem == "modal"
        else "存在额外交易控件，停止操作"
    )
    first = (Screen("blocked", reason), [])
    lobby = (Screen("lobby", "", venue="真珠场", assets=35_061_818), [])
    session.read = AsyncMock(side_effect=[first, first if problem == "persistent" else lobby])
    result = session.lobby(
        venue="真珠场", assets=35_061_818 - int(problem == "wallet"), after_exit=problem != "normal"
    )
    if problem:
        with pytest.raises(TaskError):
            await result
    else:
        assert await result == lobby
    assert session.read.await_count == (1 if problem in ("normal", "modal") else 2)
    session.game.tap.assert_not_awaited()


@pytest.mark.parametrize("bad", ["", "wallet", "wrong_page", "returned_balance"])
async def test_history_resume_only_from_verified_profile(tmp_path, monkeypatch, bad):
    from tests.test_auction_live import hall, history_rows, profile, scripted_game

    start = hall() if bad == "wrong_page" else profile()
    panels = (start, hall(), profile(), history_rows(), profile(), hall())
    game = scripted_game(tmp_path, monkeypatch, *panels)
    command = {"profile_assets": 1_200_000 - int(bad == "wallet"), "save_trace": True}
    if bad == "returned_balance":
        from dataclasses import replace

        panels[1][4] = replace(panels[1][4], text="1,199,999")
    if bad:
        with pytest.raises(TaskError):
            await auction.history(game, command)
        game.tap.assert_not_awaited()
        assert game.press.await_count == int(bad == "returned_balance")
    else:
        result = await auction.history(game, command)
        assert result["lobby_restored"] and result["assets"] == 1_200_000
        assert game.tap.await_count == 2
        assert [a.args for a in game.press.await_args_list] == [("Escape",)] * 3


@pytest.mark.parametrize(
    "problem",
    [
        "",
        "wrong",
        "extra",
        "old",
        "popup",
        "uncertain",
        "moved",
        "lobby",
        "single",
        "changed_bid",
        "duplicate",
        "strong",
        "foreign",
    ],
)
async def test_supervised_additional_credit_checks_pending_sale_and_only_dismisses_receipt(
    tmp_path, monkeypatch, problem
):
    from cloud_nte.game.modules.auction.ledger import SessionBook
    from tests.test_auction_live import hall, scripted_game

    run = "auction_live_123456"
    popup = [
        hit("2%.60.658", 0.734, 0.057, 0.58),
        hit("390.247", 0.171, 0.318, 0.90),
        hit("350.0", 0.157, 0.367, 0.74),
        hit("获得物品", 0.5, 0.435),
        hit("59440", 0.508, 0.581),
        hit("点击空白区域关闭", 0.50, 0.887),
    ]
    if problem == "duplicate":
        popup.append(popup[0])
    if problem == "strong":
        popup[0] = hit("29,440,638", 0.734, 0.057, 0.99)
    if problem == "foreign":
        popup[0] = hit("确认交易", 0.734, 0.057, 0.58)
    if problem == "extra":
        popup.append(hit("确认出售", 0.52, 0.6))
    if problem == "uncertain":
        popup[4] = hit("59440", 0.508, 0.581, 0.87)
    if problem == "moved":
        popup[4] = hit("59440", 0.408, 0.581)
    after = hall()
    after[5] = hit("当前：真珠场", 0.71, 0.57)
    after[4] = hit("31,199,857" if problem != "lobby" else "31,140,417", 0.73, 0.06)
    game = scripted_game(tmp_path / "proof", monkeypatch, popup, after)
    game.ctx.run_id, game.ctx.expected_uid = run, "test"
    book = SessionBook(game.ctx)
    book.begin()
    book.admit(1, 31_219_298, 20_000)
    book.action(1, "admission", 31_219_298, 20_000, venue="真珠场")
    book.reserve(1, 1, 480_000)
    book.action(1, "won", 31_199_298, 480_000)
    if problem != "popup":
        book.action(
            1,
            "sale",
            30_719_298,
            421_119,
            reds=1 if problem == "single" else 4,
            red_value=1_014_152,
            sale_policy="keep_red",
        )
    if problem == "changed_bid":
        book.reserve(1, 2, 480_001)
    game.ctx.run_id = "inspection"
    command = dict(
        previous_run=run if problem != "old" else "auction_live_1234",
        return_credit=59_441 if problem == "wrong" else 59_440,
    )
    mock = AsyncMock(return_value={"lobby_restored": True})
    monkeypatch.setattr(auction, "read_history", mock)
    if problem not in ("", "duplicate", "strong"):
        with pytest.raises(TaskError):
            await auction.history(game, command)
        mock.assert_not_awaited()
        assert game.tap.await_count == int(problem == "lobby")
    else:
        assert (await auction.history(game, command))["lobby_restored"]
        mock.assert_awaited_once()
        game.tap.assert_awaited_once()
        assert game.tap.await_args.args == (0.5, 0.76)
    game.press.assert_not_awaited()
    assert game.ctx.run_id == "inspection"
    with pytest.raises(TaskError, match="未核对的报价"):
        book.begin()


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


@pytest.mark.parametrize("fault", ["", "selected", "unknown", "sell", "price", "reward", "wallet"])
def test_loss_card_with_passive_sale_label_requires_verified_dividend(fault):
    from dataclasses import replace

    opening = 26_235_189
    reward = 0 if fault == "reward" else 17_947
    a, b = missed_price(opening + reward, reward)
    label = hit("出售价值", 0.722, 0.812)
    a, b = [replace(s, hits=[*s.hits, label], filters=(False,) * 6) for s in (a, b)]
    if fault == "selected":
        b = replace(b, filters=(True,) + (False,) * 5)
    elif fault == "unknown":
        b = replace(b, filters=None)
    elif fault == "sell":
        b.hits.append(hit("一键出售", 0.89, 0.84))
    elif fault == "price":
        b.hits.append(hit("1,000", 0.837, 0.813))
    elif fault == "wallet":
        b = replace(b, numbers={"wallet": 26_253_135})
    assert loss_wallet((a, b), opening) == (None if fault else 26_253_136)


@pytest.mark.parametrize("fault", ["none", "price", "value", "reward"])
async def test_unread_dividend_uses_exact_loss_history_after_three_pairs(
    tmp_path, monkeypatch, fault
):
    from cloud_nte.game.modules.auction.vision import Sample, Screen, classify_pair

    session = supervised_session(tmp_path)
    session.entered_at = time.time() - 125
    card = final_card(assets=6_010_240, price=502_400, value=400_000)
    card[-2:-1] = [hit("奖励金获取：！", 0.48, 0.937), hit("10,240", 0.54, 0.937)]
    pair = [Sample(i, i, str(i), card) for i in (1, 2)]
    end = classify_pair(*pair)
    assert end.reward is None and end.sale_price == 502_400
    assert loss_wallet(pair, 6_000_000) is None
    assert loss_wallet(pair, 6_010_240, for_history=True) is None
    assert loss_wallet(pair, 6_000_000, for_history=True) == 6_010_240
    session.read = AsyncMock(side_effect=[(end, pair)] * 3)
    session.controls.button = AsyncMock()
    session.lobby = AsyncMock(
        return_value=(Screen("lobby", "", venue="真珠场", assets=6_010_240), [])
    )
    records = history(time.time())
    row = records["observation"]["records"][0]
    if fault != "none":
        key = {"price": "highest_bid", "value": "actual_value", "reward": "reported_income"}[fault]
        row[key] += 1
    observed = AsyncMock(return_value=records)
    monkeypatch.setattr(live, "read_history", observed)
    result = session.settle(SimpleNamespace(assets=6_000_000))
    if fault == "none":
        settled = await result
        assert settled[2].reward == 10_240 and settled[-1]["history_verified"]
    else:
        with pytest.raises(TaskError):
            await result
    observed.assert_awaited_once()
    session.controls.button.assert_awaited_once()
    assert session.read.await_count == 3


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
    assert result[:2] == lobby
    if expired:
        assert result[-1]["history_verified"]
        assert result[2].sale_price == 502_400 and result[2].reward == 10_240
        assert session.lobby.await_count == 1
        observed.assert_awaited_once_with(session.game, confirmed=lobby)
        assert session.controls.button.await_count == 0
    else:
        # When loss_wallet already verified the exact dividend on the final card
        # and the lobby balance matches after Exit, settle directly without
        # navigating into the auction history screen.
        assert not result[-1].get("history_verified")
        assert result[2].sale_price is None and result[2].actual_value is None
        assert result[2].reward == 10_240 and result[2].assets == 6_010_240
        assert session.lobby.await_count == 1
        observed.assert_not_awaited()
        assert session.controls.button.await_count == 1
    session.game.tap.assert_not_awaited()


@pytest.mark.parametrize("wrong_record", [False, True])
async def test_low_wallet_loss_history_keeps_original_venue(tmp_path, monkeypatch, wrong_record):
    from cloud_nte.game.modules.auction.vision import Screen

    session = supervised_session(tmp_path)
    session.entered_at = time.time() - 90
    hall = Screen("lobby", "", venue="珊瑚场", assets=4_990_240)
    record = history(time.time())
    record.update(venue=hall.venue, assets=hall.assets)
    if wrong_record:
        record["observation"]["records"][0]["venue"] = hall.venue
    monkeypatch.setattr(live, "read_history", AsyncMock(return_value=record))
    session.lobby = AsyncMock(return_value=(hall, []))
    work = session.check_loss_history(SimpleNamespace(assets=4_980_000), hall, [])
    if wrong_record:
        with pytest.raises(TaskError, match="竞拍历史"):
            await work
        session.lobby.assert_not_awaited()
    else:
        result = await work
        assert result[2].reward == 10_240 and result[-1]["history_verified"]
        session.lobby.assert_awaited_once_with(venue="珊瑚场", assets=hall.assets)


@pytest.mark.parametrize("during_reveal", [True, False])
async def test_direct_lobby_after_bid_only_verifies_loss(tmp_path, monkeypatch, during_reveal):
    from cloud_nte.game.modules.auction.vision import Screen

    session = supervised_session(tmp_path)
    session.entered_at = time.time() - 375
    session.log.begin_match(2)
    bid = dict(round_no=5, bid=455_330, verified=False)
    session.log.rounds[5] = dict(bid)
    opening = Screen("bidding", "", round_no=5, assets=6_000_000, field="标准对局", lot="保险箱")
    lobby = (Screen("lobby", "", venue="真珠场", assets=6_010_240), [])
    session.read = AsyncMock(return_value=lobby)
    session.lobby = AsyncMock(return_value=lobby)
    session.controls.button = AsyncMock()
    session.book.close = Mock()
    observed = AsyncMock(return_value=history(time.time() - 120))
    monkeypatch.setattr(live, "read_history", observed)
    monkeypatch.setattr(live.asyncio, "sleep", AsyncMock())
    if during_reveal:
        assert await session.next_board(opening, bid, time.monotonic()) is None
    result = await session.settle(opening)
    session.close_match(2, 6_020_000, opening, [bid], result, time.monotonic())
    receipt = session.receipts[-1]
    assert receipt["history_verified"] and not receipt["won"]
    assert receipt["reward"] == 10_240 and receipt["cash_change"] == -9_760
    assert not receipt["rounds"][0]["verified"] and receipt["rounds"][0]["submission_unknown"]
    observed.assert_awaited_once_with(session.game, confirmed=lobby)
    session.read.assert_awaited_once()
    session.controls.button.assert_not_awaited()
    session.game.tap.assert_not_awaited()


@pytest.mark.parametrize(
    "rd, known, extra_read", [(2, False, False), (2, True, False), (5, False, True)]
)
async def test_verified_offer_only_waits_for_other_seats_for_ties(
    tmp_path, monkeypatch, rd, known, extra_read
):
    from cloud_nte.game.modules.auction.vision import Screen

    session = supervised_session(tmp_path)
    session.log.begin_match(1)
    if known:
        session.log.rounds[1] = dict(verified=True, targets=["永恒之心"], estimate=1_500_000)
    bid = dict(round_no=rd, bid=800_000, verified=False)
    session.log.rounds[rd] = dict(bid)
    common = dict(round_no=rd, seat_no=2, assets=6_000_000, field="标准对局")
    opening = Screen("bidding", "", **common)
    reveal = Screen("revealed", "", displayed_bid=bid["bid"], **common)
    lobby = Screen("lobby", "", venue="真珠场", assets=6_000_000)
    session.read = AsyncMock(side_effect=[(reveal, [None, None]), (lobby, [])])
    monkeypatch.setattr(live.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(live, "revealed_rivals", lambda *_: {"1": 650_000})
    watch = AsyncMock(return_value={"1": 650_000, "3": 0, "4": 0})
    monkeypatch.setattr(live, "watch_reveal", watch)
    assert await session.next_board(opening, bid, time.monotonic()) is None
    assert bid["verified"] and bid["rivals"]["1"] == 650_000
    assert watch.await_count == int(extra_read)
    session.game.tap.assert_not_awaited()


async def test_direct_lobby_after_sent_withdrawal_checks_loss_history(tmp_path):
    from cloud_nte.game.modules.auction.vision import Screen

    session = supervised_session(tmp_path)
    session.log.begin_match(1)
    session.log.rounds[1] = {"withdraw_sent": True}
    opening = SimpleNamespace(assets=6_000_000)
    hall = Screen("lobby", "", venue="真珠场", assets=6_000_000)
    session.read = AsyncMock(return_value=(hall, []))
    session.check_loss_history = AsyncMock(return_value="verified")
    assert await session.settle(opening) == "verified"
    session.check_loss_history.assert_awaited_once_with(opening, hall, [])
    session.game.tap.assert_not_awaited()


async def test_direct_lobby_does_not_reuse_an_earlier_match_bid(tmp_path, monkeypatch):
    from cloud_nte.game.modules.auction.vision import Screen

    session = supervised_session(tmp_path)
    session.submitted = True
    session.entered_at = time.time() - 60
    session.log.begin_match(2)
    session.log.rounds[1] = dict(planned=500_000)
    session.read = AsyncMock(
        return_value=(Screen("lobby", "", venue="真珠场", assets=6_000_000), [])
    )
    observed = AsyncMock()
    monkeypatch.setattr(live, "read_history", observed)
    with pytest.raises(TaskError, match="未读到本局结算"):
        await session.settle(SimpleNamespace(assets=6_000_000))
    observed.assert_not_awaited()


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


@pytest.mark.parametrize(
    "problem",
    [
        "no_video",
        "account_in_use",
        "no_history",
        "other_stop",
        "tool",
        "panel",
        "failure",
        "late",
        "future",
        "balance",
        "another_match",
        "different_venue",
    ],
)
async def test_paid_disconnect_before_first_board_requires_exact_exit(
    tmp_path, monkeypatch, problem
):
    run = "auction_live_123456"
    ctx = SimpleNamespace(
        expected_uid="test", artifact_dir=tmp_path / "artifacts", run_id=run, emit=Mock()
    )
    game = SimpleNamespace(ctx=ctx, browser=SimpleNamespace(input=AsyncMock()), tap=AsyncMock())
    settings = AuctionConfig(mode="red", instruments="refill")
    session = live.AuctionSession(game, settings)
    session.book.begin()
    session.log.write("start", settings=settings.model_dump())
    session.log.begin_match(1)
    session.book.action(1, "refill", 6030000, 10000, items=["超级鉴定仪器"])
    session.book.admit(1, 6020000, 20000)
    session.book.action(1, "admission", 6020000, 20000, venue="真珠场")
    started = int(time.time()) - (30 if problem == "future" else 700)
    with monkeypatch.context() as clock:
        clock.setattr(time, "time", lambda: started)
        session.log.write("refill", cost=10000)
        session.log.write("admission", venue="真珠场", assets=6020000, entry_fee=20000)
        if problem == "tool":
            session.log.write("instrument_intent", name="超级鉴定仪器")
        if problem == "panel":
            session.log.write("panel", phase="unknown")
        clock.setattr(time, "time", lambda: started + 13)
        code = {"account_in_use": "account_in_use", "other_stop": "auction_unconfirmed"}
        session.log.write("stopped", code=code.get(problem, "no_video"), committed=0)
    observed = history(started + (421 if problem == "late" else 81), "退出竞拍", 0)
    if problem == "failure":
        observed = history(started + 10, "竞拍失败", 0)
    if problem == "balance":
        observed["assets"] += 1
    if problem == "another_match":
        observed["observation"]["records"].append(history(started + 4)["observation"]["records"][0])
    if problem == "different_venue":
        observed["observation"]["records"][0]["venue"] = "海贝场"
    monkeypatch.setattr(auction, "history", AsyncMock(return_value=observed))
    lobby = SimpleNamespace(assets=observed["assets"])
    monkeypatch.setattr(live.AuctionSession, "lobby", AsyncMock(return_value=(lobby, ())))
    ctx.run_id = "inspection"
    command = dict(previous_run=run, from_history=problem != "no_history")
    if problem in {"no_video", "account_in_use"}:
        result = await auction.unbid_settlement(game, command, settings)
        assert result["reconciled"] and result["aborted"] and result["history_verified"]
        assert result["ended"] == started + 81
        assert result["net_income"] == -20000 and result["cash_change"] == -30000
        assert not result["rounds"] and not result["instruments"] and not result["paid"]
        with pytest.raises(TaskError):
            await auction.unbid_settlement(game, command, settings)
    else:
        with pytest.raises(TaskError):
            await auction.unbid_settlement(game, command, settings)
        assert session.book.pending_unbid()[0] == 1
    assert ctx.run_id == "inspection"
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


@pytest.mark.parametrize(
    "problem", ["", "refilled", "fee", "withdrawn", "wallet", "new_game", "reserved", "changed"]
)
async def test_confirm_still_on_screen_only_cancels_a_proven_unpaid_prompt(
    tmp_path, monkeypatch, problem
):
    from tests.test_auction_live import modal, sea_game
    from tests.test_auction_modes import coral

    settings = AuctionConfig(
        mode="profit", venue="珊瑚场", instruments="refill" if problem == "refilled" else "off"
    )
    fee = 5000
    run = "auction_live_123456"
    prompt = modal(f"匹配成功后将扣除入场费{fee:,}，是否继续？")
    other = modal("匹配成功后将扣除入场费20,000，是否继续？") if problem == "fee" else prompt
    if problem == "withdrawn":
        other = modal("放弃后将无法出价并被视为放弃本局游戏，是否确认放弃？")
    game = sea_game(
        tmp_path, monkeypatch, prompt, other, coral(1200000 if problem != "wallet" else 1195000)
    )
    game.ctx.run_id = run
    game.browser = SimpleNamespace(input=AsyncMock())
    session = live.AuctionSession(game, settings)
    session.book.begin()
    log = session.log
    log.write("start", settings=settings.model_dump())
    log.begin_match(1)
    if problem == "refilled":
        session.book.action(1, "refill", 1220000, 20000, items=["超级鉴定仪器", "超级品鉴仪器"])
        log.write("refill", cost=20000)
    session.book.admit(1, 1200000, fee)
    session.book.action(1, "admission", 1200000, fee, venue="珊瑚场")
    log.write("admission", assets=1200000, entry_fee=fee, venue="珊瑚场")
    log.write("paired_read", phase="admission", stage="board")
    log.write("stopped", code="auction_unconfirmed", committed=0)
    stamp = time.time() - (0 if problem == "new_game" else 65)
    previous = datetime.fromtimestamp(stamp, timezone(timedelta(hours=8))).strftime(
        "%Y-%m-%d %H:%M:%S"
    )
    if problem == "reserved":
        session.book.reserve(1, 1, 200000)

    async def history_match(*args, **kwargs):
        if problem == "changed":
            session.book.reserve(1, 1, 200000)
        return dict(
            lobby_restored=True,
            assets=1200000,
            venue="珊瑚场",
            observation={"records": [dict(record_time=previous)]},
        )

    monkeypatch.setattr(live, "read_history", history_match)
    game.ctx.run_id = "inspection"
    command = dict(previous_run=run, cancel_prompt=True)
    if problem not in {"", "refilled"}:
        with pytest.raises(TaskError):
            await auction.unbid_settlement(game, command, settings)
        assert account_analysis(session.book.path, "account", 0, time.time() + 10)["pending"]
    else:
        result = await auction.unbid_settlement(game, command, settings)
        assert result["cancelled"] and result["assets"] == 1200000
        assert not session.book.recent()
        report = account_analysis(session.book.path, "account", 0, time.time() + 10)
        assert report["pending"] is None and report["summary"]["matches"] == 0
        assert report["summary"]["cash"] == (-20000 if problem == "refilled" else 0)
        with pytest.raises(TaskError):
            session.book.admit(1, 1200000, fee)
        with pytest.raises(TaskError):
            await auction.unbid_settlement(game, command, settings)
    assert game.ctx.run_id == "inspection"
    assert game.tap.await_count == (0 if problem in {"fee", "withdrawn", "reserved"} else 1)
    assert all(c.args[:2] == (0.4, 0.66) for c in game.tap.await_args_list)


@pytest.mark.parametrize(
    "delay,age,seconds,prior,expected",
    [
        (3.5, 2.454, 39, 15, False),  # match 94: effect and keypad needed full OCR
        (1.5, 0.31, 38, 15, True),
        (1.9, 0.35, 38, 15, True),
        (1.9, 0.35, 40, 15, True),
        (1.7, 0.6, 42, 22, False),
        (1.5, 0.4, 37, 15, True),
        (1.5, 0.4, 35, 15, False),
        (2.147, 0.622, 40, 15, True),  # 15:29:09, previously missed by 0.21s
        (2.8, 0.3, 40, 15, True),
        (3.2, 0.8, 43, 15, True),
        (3.2, 0.8, 40, 15, False),
    ],
)
def test_optional_tool_yields_to_local_keyboard_budget(
    tmp_path, delay, age, seconds, prior, expected
):
    from cloud_nte.game.modules.auction.vision import Sample, Screen

    session = supervised_session(tmp_path)
    session.available = {"超级鉴定仪器"}
    session.bid_timing.submit = prior
    board = Screen("bidding", "", estimate=48082, round_no=1, seconds=seconds)
    now = time.monotonic()
    pair = [Sample(1, now - delay, "a", []), Sample(2, now - age, "b", [])]
    assert bool(session.timed_tool(board, pair, 1)) is expected


def test_verified_tool_and_keypad_timings_can_use_a_slow_opening(tmp_path):
    from cloud_nte.game.modules.auction.vision import Sample, Screen

    session = supervised_session(tmp_path)
    session.available = {"超级鉴定仪器"}
    board = Screen("bidding", "", estimate=6581, round_no=1, seconds=36)
    now = time.monotonic()
    pair = [Sample(1, now - 5.019, "a", []), Sample(2, now - 2.317, "b", [])]
    timing = session.bid_timing
    for delay in (0.885, 1.013, 2.076, 5.065):
        timing.observe_board(delay)
    timing.submit = 7.591
    timing.tools.append(10.07)
    assert session.timed_tool(board, pair, 1) is None
    timing.tools.append(12.021)
    assert session.timed_tool(board, pair, 1) == "超级鉴定仪器"
    assert timing.tool_need(5.019) == pytest.approx(33.228)
    timing.submit = 15
    assert session.timed_tool(board, pair, 1) is None
    timing.submit = 7.591
    timing.tools.append(15)
    assert session.timed_tool(board, pair, 1) is None
    timing.observe_board(5.1)
    assert timing.tool_need(5.1) > 49


@pytest.mark.parametrize(
    "problem",
    ["", "pending", "unverified", "empty", "target", "late", "repeat", "no_red", "valuable", "off"],
)
def test_second_instrument_requires_verified_first_use_and_bid(tmp_path, problem):
    from cloud_nte.game.modules.auction.vision import Sample, Screen

    s = supervised_session(tmp_path)
    s.settings = AuctionConfig(mode="red", red_scout=problem != "off")
    s.available = set() if problem == "empty" else {"超级品鉴仪器"}
    s.consumed = ["超级鉴定仪器"]
    if problem == "pending":
        s.pending_tool = ("超级鉴定仪器", 1)
    if problem == "repeat":
        s.consumed.append("超级品鉴仪器")
    s.log.rounds[1] = dict(
        bid=580_000,
        verified=problem != "unverified",
        targets=["永恒之心"] if problem == "target" else [],
    )
    board = Screen(
        "bidding",
        "",
        round_no=2,
        seconds=35 if problem == "late" else 46,
        estimate=1_000_000 if problem == "valuable" else 280_000,
    )
    now = time.monotonic()
    pair = [Sample(1, now - 0.5, "a", []), Sample(2, now, "b", [])]
    assert s.timed_tool(board, pair, 0 if problem == "no_red" else 1) == (
        None if problem else "超级品鉴仪器"
    )
    s.log.rounds[1].update(visible_red=2, scanned_rows=25)
    assert s.timed_tool(board, pair, 0) == ("超级品鉴仪器" if problem in ("", "no_red") else None)
    assert s.timed_tool(board, pair, None) is None
    s.log.rounds[1].pop("scanned_rows")
    assert s.timed_tool(board, pair, 0) is None


@pytest.mark.parametrize("rd,instrument", [(1, "超级鉴定仪器"), (2, "超级品鉴仪器")])
async def test_scan_after_low_value_instrument_uses_new_grid_for_bidding(
    tmp_path, monkeypatch, rd, instrument
):
    from dataclasses import replace

    from cloud_nte.game.modules.auction.vision import Sample, Screen

    session = supervised_session(tmp_path)
    session.settings = AuctionConfig(mode="red", red_scout=True)
    session.log.rounds[rd] = {"round_no": rd}
    session.timed_tool = Mock(return_value=instrument)
    session.book = Mock()
    session.controls.button = AsyncMock()
    session.next_board = AsyncMock(return_value=None)
    board = Screen(
        "bidding",
        "",
        round_no=rd,
        seconds=43,
        estimate=120000,
        assets=35000000,
        field="标准对局",
        lot="精工的保险箱",
        seat_no=2,
    )
    now = time.monotonic()
    pair = [Sample(i, now - 0.1 * (2 - i), str(i), [], red_origins=((0, 0),)) for i in (1, 2)]
    effect = replace(board, seconds=31, estimate=298632)
    found = [replace(s, red_origins=((0, 0), (1, 11))) for s in pair]
    current = replace(effect, seconds=25)
    used = AsyncMock(return_value=(effect, pair))
    scan = AsyncMock(return_value=(current, found))
    keys = AsyncMock(return_value=(None, found, now + 20))
    monkeypatch.setattr(live, "use_tool", used)
    monkeypatch.setattr(live, "inspect_bid", scan)
    monkeypatch.setattr(live, "fill_price", keys)
    bids = await session.play(1, board, pair, board.assets)
    used.assert_awaited_once_with(session, 1, board, pair, instrument)
    scan.assert_awaited_once_with(session, effect, pair, keepsakes=session.settings.xiaozhi_red)
    assert keys.await_args.args[2:4] == (current, found)
    assert session.log.rounds[rd]["after_tool_red"] == 1
    assert bids[0]["visible_red"] == 2
    session.book.reserve.assert_called_once()
    session.controls.button.assert_awaited_once()


async def test_slow_first_read_does_not_skip_post_animation_board(tmp_path, monkeypatch):
    from dataclasses import replace

    from cloud_nte.game.modules.auction.vision import Sample, Screen

    session = supervised_session(tmp_path)
    session.bid_timing.submit = 24
    panel = Screen(
        "bidding",
        "",
        round_no=3,
        seat_no=1,
        assets=32860286,
        field="标准对局",
        lot="拍品",
        estimate=400708,
        seconds=47,
    )
    now = time.monotonic()
    first = [Sample(1, now - 5.23, "a", []), Sample(2, now - 4.563, "b", [])]
    new = [Sample(3, now - 0.44, "c", []), Sample(4, now, "d", [])]
    stable = replace(panel, seconds=38, estimate=406676)
    session.read = AsyncMock(return_value=(stable, new))
    monkeypatch.setattr(live.asyncio, "sleep", AsyncMock())
    assert await session.wait_for_intel(panel, first) == (stable, new)
    session.read.assert_awaited_once_with(scene="board")
    session.game.tap.assert_not_awaited()


@pytest.mark.parametrize(
    "issue",
    [
        "",
        "credit",
        "stock",
        "sale",
        "round",
        "fee",
        "history",
        "balance",
        "invent",
        "red_total",
        "negative",
        "fraction",
        "instrument",
        "stale",
        "missing",
    ],
)
def test_supervised_mixed_lot_credit_never_replays_a_sale(tmp_path, issue):
    from cloud_nte.game.modules.auction.ledger import ExpiredLotCredit
    from cloud_nte.game.modules.auction.vision import HistoryRow

    session = supervised_session(tmp_path)
    book = session.book
    book.begin()
    session.log.begin_match(1)
    opening = 30_437_277
    bid = 996_000
    value = 1_122_217
    bonus = 29_361
    hall_balance = 29_440_638
    stamp = time.time()
    book.action(1, "refill", opening, 10000)
    book.admit(1, opening - 10000, 20000)
    book.action(1, "admission", opening - 10000, 20000 if issue != "fee" else 5000, venue="真珠场")
    book.action(
        1,
        "instrument_1",
        opening - 30000,
        50000 if issue == "instrument" else 10000,
        instrument="超级鉴定仪器",
    )
    book.reserve(1, 1, bid)
    if issue == "sale":
        book.action(1, "sale", opening - 30000 - bid, 806417)
    if issue == "round":
        book.reserve(1, 2, bid + 1)
    session.consumed = ["超级鉴定仪器"]
    session.refill = 10000
    session.log.rounds = {1: dict(round_no=1, bid=bid, estimate=172498, verified=True)}
    dt = datetime.fromtimestamp(
        stamp - (600 if issue == "stale" else 0), timezone(timedelta(hours=8))
    )
    record = HistoryRow(
        dt.strftime("%Y-%m-%d %H:%M:%S"),
        "真珠场",
        "竞拍成功",
        value,
        bid + (issue == "history"),
        value - bid,
    )
    offset = {"negative": -14_000_000, "fraction": 0.5}.get(issue, 0)
    proof = ExpiredLotCredit(
        record,
        bonus + (issue == "credit"),
        hall_balance + (issue == "balance"),
        13974736 + offset,
        15067592 + offset + (issue == "stock"),
    )
    hall = SimpleNamespace(assets=hall_balance)
    card = SimpleNamespace(assets=29411277, sale_price=bid, actual_value=value, reward=0)
    board = SimpleNamespace(assets=30407277, lot="锈蚀的保险箱", field="标准对局")
    sale = dict(
        sold=bonus,
        return_credit=bonus,
        red_acquired=4 if issue == "invent" else None,
        red_total=4 if issue == "red_total" else None,
        red_value=315800,
        sale_policy="mixed_credit",
        history_verified=True,
    )

    def close():
        session.close_match(
            1,
            opening,
            board,
            [dict(round_no=1, bid=bid, verified=True)],
            (hall, [], card, 4, sale),
            time.monotonic(),
            recovered_at=stamp + 190,
            recovery=None if issue == "missing" else proof,
        )

    if issue:
        with pytest.raises(TaskError):
            close()
        assert not book.recent()
    else:
        close()
        (receipt,) = book.recent()
        assert receipt["cash_change"] == -996639 and receipt["net_income"] == 96217
        assert receipt["red_acquired"] is None and receipt["inventory_value"] == 1092856
        summary = account_analysis(book.path, "test", stamp - 1, stamp + 400)
        assert not summary["pending"] and summary["storage_warning"]["credit"] == bonus
        assert (
            summary["summary"]["red_value"] == 0 and summary["summary"]["unknown_red_counts"] == 1
        )
        with pytest.raises(TaskError):
            close()
        assert book.recent() == [receipt]
    session.game.tap.assert_not_awaited()


@pytest.mark.parametrize(
    "case", ["ok", "offset", "strong", "duplicate", "action", "changed", "other"]
)
def test_return_credit_ignores_background_but_not_actions_or_conflicting_amounts(case):
    from cloud_nte.game.modules.auction.sale import return_credit
    from cloud_nte.game.modules.auction.vision import Sample

    def frame(i):
        hits = [
            hit("24.968.706", 0.733, 0.057, 0.658),
            hit(
                "7WL.354" if case != "other" else "7XL.354",
                0.171 if case != "offset" else 0.5,
                0.318,
                0.744 if case != "strong" else 0.95,
            ),
            hit("28.9", 0.161, 0.367, 0.721),
            hit("获得物品", 0.5, 0.435),
            hit("59441" if case == "changed" and i == 1 else "59440", 0.507, 0.581),
            hit("点击空白区域关闭", 0.501, 0.887),
        ]
        if case == "duplicate":
            hits.append(hits[1])
        if case == "action":
            hits.append(hit("确认出售", 0.17, 0.316, 0.65))
        return Sample(i, i, str(i), hits)

    assert return_credit([frame(1), frame(2)]) == (None if case in ("action", "changed") else 59440)


@pytest.mark.parametrize(
    "issue",
    [
        "",
        "popup",
        "duplicate",
        "stock",
        "wallet",
        "exhibit",
        "baseline",
        "protected",
        "unverified",
        "history",
        "stale",
        "bid",
        "fee",
        "exact",
        "amount",
        "red_count",
        "instrument",
        "round",
        "prior",
        "auto",
        "net",
    ],
)
def test_reviewed_partial_credit_requires_independent_asset_chain(tmp_path, issue):
    from cloud_nte.game.modules.auction.ledger import ReviewedPartialCredit
    from cloud_nte.game.modules.auction.vision import HistoryRow

    s = supervised_session(tmp_path)
    book = s.book
    book.begin()
    book.reserve_item(1, "red", 25256405, 25721631, 15504025, "储钱小哼", 500001, 700000)
    book.close_item(1, 25756406, 25221630, 15504025, "储钱小哼", 500001)
    book.admit(1, 25756406, 20000)
    book.close(
        1,
        dict(
            assets=25057338,
            cash_change=-699068 + (issue == "prior"),
            inventory_value=59440,
            ended=time.time(),
        ),
    )
    book.admit(2, 25057338, 20000)
    book.action(2, "admission", 25057338, 20000, venue="真珠场")
    book.action(2, "instrument_1", 25037338, 10000, instrument="超级鉴定仪器")
    book.reserve(2, 1, 570000)
    book.reserve(2, 2, 910110)
    book.action(2, "won", 25037338, 910110)
    book.action(
        2,
        "sale",
        24127228,
        776038,
        red_minimum=1,
        reds=1 if issue == "exact" else None,
        protected=issue == "protected",
        red_value=159440,
        red_policy="keep_all",
        sale_policy="keep_red",
    )
    stamp = time.time()
    dt = datetime.fromtimestamp(
        stamp - (600 if issue == "stale" else 0), timezone(timedelta(hours=8))
    )
    history = HistoryRow(
        dt.strftime("%Y-%m-%d %H:%M:%S"),
        "真珠场",
        "竞拍成功",
        935478 + (issue == "history"),
        910110 + (issue == "bid"),
        25368,
    )
    proof = ReviewedPartialCredit(
        history,
        (59440, 59440 + (issue == "popup")),
        ("a" * 64, ("a" if issue == "duplicate" else "b") * 64),
        24962706 + (issue == "wallet"),
        25381070 + (issue == "stock"),
        15504025 + (issue == "exhibit"),
        1 + (issue == "baseline"),
    )
    receipt = dict(
        ended=stamp,
        match_index=2,
        reconciled=True,
        history_verified=True,
        won=True,
        venue="真珠场",
        reward=0,
        sale_price=910110,
        paid=910110,
        ticket=20000 + (issue == "fee"),
        actual_value=935478,
        protected=False,
        spent=930110,
        winning_round=2,
        instrument_cost=10000 + (issue == "instrument"),
        refill=0,
        return_credit=59440,
        red_minimum=0,
        red_acquired=1 if issue == "red_count" else None,
        red_total=None,
        red_policy="keep_all",
        red_value=159440,
        sale_policy="partial_red",
        sold=835478 + (issue == "amount"),
        cash_change=-94632,
        inventory_value=100000,
        assets=24962706,
        net_income=-4632 + (issue == "net"),
        rounds=[
            dict(round_no=1, bid=570000 + (issue == "round"), verified=issue != "unverified"),
            dict(round_no=2, bid=910110, verified=True),
        ],
    )
    with pytest.raises(TaskError):
        book.pending_sale_balance("test", 59440, ordinal=2)
    if issue:
        with pytest.raises(TaskError):
            book.close(2, receipt, recovery=None if issue == "auto" else proof)
        assert len(book.recent()) == 1
        with pytest.raises(TaskError):
            book.begin()
    else:
        book.close(2, receipt, recovery=proof)
        assert book.recent()[0]["partial_credit_review"]["stock"] == 25381070
        with pytest.raises(TaskError):
            book.close(2, receipt, recovery=proof)
        with pytest.raises(TaskError, match="疑似藏品仓库已满"):
            book.begin(retaining=True)
    s.game.tap.assert_not_awaited()


@pytest.mark.parametrize("auto_exit", [False, True])
async def test_optional_loss_scan_failure_uses_fresh_exit_and_reconciles(
    tmp_path, monkeypatch, auto_exit
):
    from cloud_nte.game.modules.auction.vision import Screen, classify_pair
    from tests.test_auction_receipts import samples

    session = supervised_session(tmp_path)
    session.inspect_hidden = True
    initial = samples(final_card(value=1_500_000))
    hits = final_card(value=1_500_001)
    if auto_exit:
        hits[-1] = hit("退出(8s)", 0.91, 0.93)
    fresh = samples(hits)
    end = classify_pair(*initial)
    session.end_panel = end, initial
    session.read = AsyncMock(return_value=(classify_pair(*fresh), fresh))
    session.controls = AsyncMock()
    hall = Screen("lobby", "", venue=session.venue, assets=end.assets)
    session.lobby = AsyncMock(return_value=(hall, []))
    monkeypatch.setattr(
        live, "inspect_loss", AsyncMock(side_effect=TaskError("auction_unconfirmed", "翻页失败"))
    )
    result = await session.settle(hall)
    assert result[0] == hall and result[2] == end
    if auto_exit:
        session.controls.button.assert_not_awaited()
    else:
        assert session.controls.button.await_args.args[0] is fresh
    session.lobby.assert_awaited_once_with(
        venue=session.venue,
        assets=end.assets,
        attempts=10,
        after_exit=True,
        exit_card=None if auto_exit else end,
    )


@pytest.mark.parametrize("prior,revealed", [(302_234, 305_022), (11_050, 12_021)])
async def test_short_xiaozhi_third_round_reads_the_reveal_before_typing(
    tmp_path, monkeypatch, prior, revealed
):
    from dataclasses import replace

    from cloud_nte.game.modules.auction.vision import Sample, Screen

    session = supervised_session(tmp_path)
    session.settings = AuctionConfig(mode="red", assistant="小吱")
    session.book = Mock()
    session.next_board = AsyncMock(return_value=None)
    session.log.rounds = {2: dict(estimate=prior, verified=True), 3: {}}
    board = Screen(
        "bidding",
        "",
        round_no=3,
        lot="保险箱",
        field="紧迫危机",
        seat_no=3,
        assets=8_305_751,
        seconds=18,
        estimate=prior,
    )
    now = time.monotonic()
    pair = [Sample(i, now - age, str(i), [], cropped=True) for i, age in ((1, 0.71), (2, 0.10))]
    updated = replace(board, seconds=14, estimate=revealed)
    fresh = [replace(s, video_frames=s.video_frames + 2) for s in pair]
    session.read = AsyncMock(side_effect=[(Screen("unknown", ""), pair), (updated, fresh)])
    session.controls = SimpleNamespace(button=AsyncMock(), frame_rechecks=0)
    keys = AsyncMock(return_value=(None, fresh, now + 12))
    monkeypatch.setattr(live, "fill_price", keys)
    wait = AsyncMock()
    monkeypatch.setattr(live.asyncio, "sleep", wait)
    bids = await session.play(1, board, pair, board.assets)
    wait.assert_awaited_once()
    assert 2 <= wait.await_args.args[0] <= 3
    assert session.read.await_count == 2
    assert keys.await_args.args[2:4] == (updated, fresh)
    assert bids[0]["estimate"] == revealed
    session.book.reserve.assert_called_once()
    session.controls.button.assert_awaited_once()


@pytest.mark.parametrize(
    "case",
    ["other", "early", "changed", "unknown", "late", "budget", "slow", "full", "moved"],
)
async def test_short_reveal_only_on_fast_unchanged_third_round(tmp_path, monkeypatch, case):
    from dataclasses import replace

    from cloud_nte.game.modules.auction.vision import Sample, Screen

    session = supervised_session(tmp_path)
    if case != "other":
        session.settings = AuctionConfig(mode="red", assistant="小吱")
    session.log.rounds[2] = dict(
        verified=case != "unknown", late_verified=case == "late", estimate=11_050
    )
    board = Screen(
        "bidding",
        "",
        round_no=2 if case == "early" else 3,
        lot="保险箱",
        field="紧迫危机",
        seat_no=3,
        assets=8_305_751,
        seconds=17 if case == "budget" else 18,
        estimate=12_021 if case == "changed" else 11_050,
    )
    now = time.monotonic()
    pair = [
        Sample(1, now - (2.1 if case == "slow" else 0.7), "a", [], cropped=case != "full"),
        Sample(2, now - 0.1, "b", [], cropped=True),
    ]
    wait = AsyncMock()
    monkeypatch.setattr(live.asyncio, "sleep", wait)
    session.read = AsyncMock(return_value=(replace(board, assets=7_000_000), pair))
    if case == "moved":
        with pytest.raises(TaskError, match="等待情报时席位"):
            await session.wait_for_intel(board, pair)
    else:
        assert await session.wait_for_intel(board, pair) == (board, pair)
        wait.assert_not_awaited()
        session.read.assert_not_awaited()
    session.game.tap.assert_not_awaited()
