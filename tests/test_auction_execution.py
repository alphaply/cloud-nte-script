"""Adversarial, offline UI timelines. No live driver, account, browser or money."""

import asyncio
import multiprocessing
import time
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from cloud_nte.game.common.visual import GameFrame, TextHit
from cloud_nte.game.modules.auction.config import HALLS, VERSION
from cloud_nte.game.modules.auction.driver import Panel, VisualBidIO
from cloud_nte.game.modules.auction.ledger import Entry, Ledger, Settlement
from cloud_nte.game.modules.auction.strategy import History, Instrument, Match, Snapshot, decide
from cloud_nte.game.modules.auction.submission import Executor, Permission
from cloud_nte.game.modules.auction.task import auction
from cloud_nte.planning.routine import RoutineConfig
from cloud_nte.runtime.browser import TaskError

MATCH = Match("acct", "m", "lot", 0, "真珠场", "标准对局", "九原", VERSION, "金贝铢")
ENTRY = Entry(MATCH, "run", 500000, 5500000, 5500000, 5480000, 20000, True)
ALLOW = Permission(True, VERSION, 0.5, True, False)


def board(n=1, *, match=MATCH, **changes):
    stamp = time.monotonic() - 1 + n / 7
    view = Snapshot(match, n, 10 * n, stamp, 20, True, 5480000, 1, 2000000, 1, 0, 200000, True)
    return replace(view, **changes)


def response(view, step, phase, amount=None, **changes):
    return replace(
        view,
        frame_id=view.frame_id + step,
        captured_at=view.captured_at + step / 50,
        phase=phase,
        amount=amount,
        **changes,
    )


def inputs(view, bid, *, confirmation=False):
    rows = [
        response(view, 1, "cleared"),
        response(view, 2, "editing", bid),
        response(view, 3, "editing", bid),
    ]
    if confirmation:
        rows.append(response(view, 4, "confirmation", bid))
    return [*rows, response(view, 5, "locked", bid)]


def result(n, *, match=MATCH, **changes):
    return replace(Settlement(match, n, 0, 180000, 200000, 0, 0, 0, 5300000, True), **changes)


class FakeIO:
    def __init__(self, *frames):
        self.frames = iter(frames)
        self.actions = []
        self.released = 0
        self.stopped = False

    async def checkpoint(self):
        if self.stopped:
            raise asyncio.CancelledError

    async def read(self):
        frame = next(self.frames)
        if isinstance(frame, BaseException):
            raise frame
        if callable(frame):
            frame = frame()
        return frame

    async def clear(self):
        self.actions.append("clear")

    async def enter(self, amount):
        self.actions.append(amount)

    async def submit(self):
        self.actions.append("submit")

    async def confirm(self):
        self.actions.append("confirm")

    async def withdraw(self):
        self.actions.append("withdraw")

    async def use_instrument(self):
        self.actions.append("instrument")

    async def release(self):
        self.released += 1


def session(tmp_path, io, *, permission=ALLOW, entry=ENTRY):
    return Executor(Ledger(tmp_path / "ledger.db", entry), io, permission)


@pytest.mark.parametrize("venue", HALLS)
def test_assets_ticket_and_available_cash_are_separate(venue):
    rule = HALLS[venue]
    entry = replace(
        ENTRY,
        match=replace(MATCH, venue=venue),
        assets=rule.minimum_assets,
        ticket=rule.entry_fee,
        balance=ENTRY.starting - rule.entry_fee,
    )
    assert entry.funds().spent == rule.entry_fee
    assert (
        replace(entry, assets=rule.minimum_assets + 1).funds().available()
        == entry.limit - rule.entry_fee
    )
    for bad in (
        replace(entry, assets=rule.minimum_assets - 1),
        replace(entry, ticket=entry.ticket + 1),
        replace(entry, balance=entry.balance + 1),
        replace(entry, verified=False),
    ):
        with pytest.raises(TaskError):
            bad.funds()
    if rule.entry_fee:
        assert replace(entry, limit=rule.entry_fee).funds().available() == 0
        with pytest.raises(TaskError):
            replace(entry, limit=rule.entry_fee - 1).funds()
        joined = replace(entry, joined_before_run=True, starting=entry.balance)
        assert joined.funds().spent == 0
    with pytest.raises(TaskError):
        replace(entry, limit=0).funds()


async def test_whole_task_with_fake_driver_commits_once_per_round_and_settles(tmp_path):
    a = board()
    b = board(2, history=History(1, 180000, True), estimate=320000)
    close = result(2, price=288000, value=500000, balance=5192000)
    io = FakeIO(a, *inputs(a, 180000, confirmation=True), b, *inputs(b, 288000)[:-1], close)
    game = SimpleNamespace(
        ctx=SimpleNamespace(
            expected_uid="acct", run_id="run", artifact_dir=tmp_path / "artifacts", emit=Mock()
        )
    )
    config = RoutineConfig(auction={"spend_limit": 500000})
    final = await auction(game, config, entry=ENTRY, io=io, permission=ALLOW)
    assert final.verified and final.details == {
        "matches": 1,
        "net_income": 192000,
        "spent": 308000,
        "cash_change": -308000,
        "inventory_value": 500000,
    }
    assert io.actions == ["clear", 180000, "submit", "confirm", "clear", 288000, "submit"]
    assert game.ctx.emit.call_count == 2
    restored = await auction(game, config, entry=ENTRY, io=FakeIO(), permission=ALLOW)
    assert restored == final


async def test_pending_survives_restart_blocks_next_round_until_own_history(tmp_path):
    a, b = board(), board(2, history=History(1, 180000, True))
    original = FakeIO(
        *inputs(a, 180000), *inputs(b, 180000)[:-1], TaskError("network_offline", "断线")
    )
    first = session(tmp_path, original)
    await first.handle(a)
    with pytest.raises(TaskError, match="断线"):
        await first.handle(b)
    assert original.actions.count("submit") == 2
    assert first.ledger.frozen == 180000
    c = board(3, history=None)
    io = FakeIO(*inputs(c, 180000))
    restarted = session(tmp_path, io)
    with pytest.raises(TaskError, match="占用"):
        await restarted.handle(b)
    assert (await restarted.handle(c)).action == "pause"
    with pytest.raises(TaskError):
        await restarted.handle(response(c, 1, "timeout"))
    with pytest.raises(TaskError):
        restarted.ledger.record(replace(b, phase="timeout"))
    assert not io.actions and restarted.ledger.frozen == 180000
    with pytest.raises(TaskError):
        session(
            tmp_path,
            FakeIO(),
            entry=replace(ENTRY, run_id="new", match=replace(MATCH, match_id="new")),
        )
    # A new frame shows an old receipt. Only round two is acknowledged.
    late = replace(b, frame_id=32, captured_at=c.captured_at + 0.04, phase="locked", amount=180000)
    await restarted.handle(late)
    assert restarted.ledger.state()["2"]["status"] == "accepted"
    assert restarted.ledger.frozen == 180000 and not io.actions
    bad = replace(c, frame_id=33, captured_at=c.captured_at + 0.06, history=History(2, 18000, True))
    with pytest.raises(TaskError):
        await restarted.handle(bad)
    next_view = replace(
        c, frame_id=34, captured_at=c.captured_at + 0.08, history=History(2, 180000, True)
    )
    io.frames = iter(inputs(next_view, 180000))
    await restarted.handle(next_view)
    assert io.actions == ["clear", 180000, "submit"]
    assert restarted.ledger.state()["2"]["held"] == 0
    await restarted.handle(replace(late, frame_id=41, captured_at=c.captured_at + 0.2))
    assert restarted.ledger.state()["3"]["status"] == "accepted"
    assert restarted.ledger.frozen == 180000


@pytest.mark.parametrize(
    ("idx", "change"),
    [
        (0, {"phase": "editing", "amount": 0}),
        (1, {"amount": 1800000}),
        (2, {"amount": 18000}),
        (2, {"phase": "settlement"}),
        (2, {"verified": False}),
        (2, {"round_no": 2}),
        (2, {"match": replace(MATCH, seat=1)}),
        (2, {"match": replace(MATCH, lot="other")}),
        (2, {"match": replace(MATCH, account="other")}),
        (2, {"match": replace(MATCH, match_id="next")}),
        (2, {"balance": 4800000}),
        (2, {"eligible": False}),
        (2, {"seconds": 1}),
        (2, {"winner_fee": 500}),
        (2, {"maximum": 5000}),
        (2, {"frame_id": 12}),
        (2, {"captured_at": 0}),
        (2, {"estimate": 20000}),
    ],
)
async def test_no_submit_with_ambiguous_or_stale_echo(tmp_path, idx, change):
    a = board()
    frames = inputs(a, 180000)
    frames[idx] = replace(frames[idx], **change)
    io = FakeIO(*frames)
    runner = session(tmp_path, io)
    with pytest.raises(TaskError):
        await runner.handle(a)
    assert "submit" not in io.actions and io.released == 1
    with pytest.raises(TaskError):
        await session(tmp_path, io).handle(a)
    assert io.actions.count("clear") == 1


async def test_unconfirmed_secondary_dialog_and_cancel_do_not_retry(tmp_path):
    a = board()
    io = FakeIO(*inputs(a, 180000)[:-1], response(a, 4, "confirmation", 180001))
    runner = session(tmp_path, io)
    with pytest.raises(TaskError, match="弹窗"):
        await runner.handle(a)
    assert io.actions == ["clear", 180000, "submit"] and runner.ledger.frozen == 180000
    with pytest.raises(TaskError):
        await session(tmp_path, io).handle(a)
    assert "confirm" not in io.actions


@pytest.mark.parametrize("stop", ["pause", "cancel", "timeout"])
async def test_stop_during_input_does_not_send_confirmation(tmp_path, stop):
    a = board()
    io = FakeIO()
    runner = session(tmp_path, io)

    def halt():
        if stop == "cancel":
            io.stopped = True
        elif stop == "pause":
            runner.paused = True
        else:
            raise TimeoutError
        return response(a, 3, "editing", 180000)

    io.frames = iter([*inputs(a, 180000)[:2], halt])
    with pytest.raises((TaskError, asyncio.CancelledError)):
        await runner.handle(a)
    assert io.released == 1 and "submit" not in io.actions


@pytest.mark.parametrize(
    "permission",
    [
        Permission(),
        replace(ALLOW, authorized=False),
        replace(ALLOW, calibrated_version="old"),
        replace(ALLOW, latency_p99=None),
        replace(ALLOW, latency_p99=-0.1),
        replace(ALLOW, latency_p99=float("inf")),
    ],
)
async def test_authorization_and_calibrated_timing_are_both_required(tmp_path, permission):
    io = FakeIO()
    runner = session(tmp_path, io, permission=permission)
    assert (await runner.handle(board())).action == "observe"
    assert not io.actions


@pytest.mark.parametrize(
    ("condition", "verified", "eligible", "allowed"),
    [
        ("标准对局", True, True, False),
        ("紧迫危机", False, True, False),
        ("紧迫危机", True, False, False),
        ("紧迫危机", True, True, True),
    ],
)
async def test_confirmed_timeout_is_not_a_free_pass(
    tmp_path, condition, verified, eligible, allowed
):
    match = replace(MATCH, field=condition)
    a = board(match=match, phase="timeout", seconds=0)
    b = board(2, match=match, eligible=eligible, history=History(1, 0, True))
    io = FakeIO(*inputs(b, 180000))
    runner = session(
        tmp_path,
        io,
        permission=replace(ALLOW, timeout_exception_verified=verified),
        entry=replace(ENTRY, match=match),
    )
    await runner.handle(a)
    if eligible and not allowed:
        with pytest.raises(TaskError):
            await runner.handle(b)
    else:
        await runner.handle(b)
    assert io.actions.count("submit") == int(allowed)


@pytest.mark.parametrize("verified", [False, True])
async def test_withdrawal_locks_match_and_never_types_zero(tmp_path, verified):
    a = board(estimate=0)
    io = FakeIO(response(a, 1, "out"))
    runner = session(tmp_path, io, permission=replace(ALLOW, withdrawal_verified=verified))
    await runner.handle(a)
    assert io.actions == (["withdraw"] if verified else [])
    with pytest.raises(TaskError):
        await runner.handle(board(2, history=History(1, 0, True)))
    settled = await runner.handle(result(2, winner=None, price=0, balance=5480000))
    assert settled["net_income"] == -20000


async def test_manual_bid_locks_round_but_receipt_can_settle_even_when_paused(tmp_path):
    io = FakeIO()
    runner = session(tmp_path, io)
    manual = board(phase="locked", amount=203000)
    await runner.handle(manual)
    with pytest.raises(TaskError):
        await runner.handle(response(manual, 1, "bidding"))
    assert not io.actions and runner.ledger.frozen == 203000
    runner.paused = True
    lost = result(1, winner=1, price=440000, value=400000, reward=4000, balance=5484000)
    with pytest.raises(TaskError, match="成交价"):
        await runner.handle(replace(lost, price=406000))
    assert runner.ledger.frozen == 203000
    first = await runner.handle(lost)
    assert first["net_income"] == -16000 and first["spent"] == 20000
    assert await runner.handle(lost) == first
    assert runner.ledger.frozen == 0
    with pytest.raises(TaskError):
        await runner.handle(replace(lost, reward=0))


async def test_verified_settlement_does_not_double_charge_ticket_or_prepaid_units(tmp_path):
    a = board(estimate=1363555, maximum=1227199, minimum=1)
    io = FakeIO(*inputs(a, 1227199))
    entry = replace(ENTRY, limit=2000000, instrument_cost=5000)
    runner = session(tmp_path, io, entry=entry)
    await runner.handle(a)
    receipt = result(1, value=1397809, price=1227199, balance=5480000 - 1227199)
    for bad in (
        replace(receipt, balance=1),
        replace(receipt, winner_fee=1),
        replace(receipt, verified=False),
    ):
        with pytest.raises(TaskError):
            await runner.handle(bad)
        assert runner.ledger.frozen == 1227199
    confirmed = await runner.handle(receipt)
    assert confirmed["net_income"] == 145610
    assert confirmed["spent"] == 1247199
    assert confirmed["inventory_value"] == 1397809


def test_ledger_key_ignores_price_frame_and_process(tmp_path):
    a = board()
    first, second = (Ledger(tmp_path / "one.sqlite", ENTRY) for _ in range(2))
    plan = decide(a, first.funds, now=time.monotonic(), latency=0.5)
    first.reserve(a, plan)
    with pytest.raises(TaskError):
        second.reserve(replace(a, frame_id=99), replace(plan, bid=190000))
    assert first.frozen == second.frozen == 180000


def try_claim(path, entry, barrier, results):
    a = board()
    ledger = Ledger(path, entry)
    plan = decide(a, ledger.funds, now=time.monotonic(), latency=0.2)
    barrier.wait(timeout=20)
    try:
        ledger.reserve(a, plan)
        results.put("writer")
    except TaskError as exc:
        results.put(exc.code)


def test_independent_processes_have_one_winner(tmp_path):
    ctx = multiprocessing.get_context("spawn")
    barrier, results = ctx.Barrier(2), ctx.Queue()
    path = tmp_path / "two.sqlite"
    processes = [
        ctx.Process(target=try_claim, args=(path, ENTRY, barrier, results)) for _ in range(2)
    ]
    try:
        for proc in processes:
            proc.start()
        assert sorted(results.get(timeout=25) for _ in processes) == [
            "auction_unconfirmed",
            "writer",
        ]
        for proc in processes:
            proc.join(5)
            assert proc.exitcode == 0
        assert Ledger(path, ENTRY).frozen == 180000
    finally:
        for proc in processes:
            if proc.is_alive():
                proc.terminate()
                proc.join(5)
        results.close()


async def test_new_button_before_late_lock_waits_for_receipt_and_history(tmp_path):
    a = board()
    b = board(2, history=History(1, 180000, True))
    early = board(3)

    def late():
        assert io.actions.count("submit") == 2
        return replace(
            b, phase="locked", amount=180000, frame_id=32, captured_at=early.captured_at + 0.04
        )

    c = replace(
        early, history=History(2, 180000, True), frame_id=33, captured_at=early.captured_at + 0.06
    )
    io = FakeIO(
        a,
        *inputs(a, 180000),
        b,
        *inputs(b, 180000)[:-1],
        early,
        response(early, 1, "bidding"),
        late,
        c,
        *inputs(c, 180000),
        result(3),
    )
    game = SimpleNamespace(
        ctx=SimpleNamespace(
            expected_uid="acct", run_id="run", artifact_dir=tmp_path / "artifacts", emit=Mock()
        )
    )
    final = await auction(
        game, RoutineConfig(auction={"spend_limit": 500000}), entry=ENTRY, io=io, permission=ALLOW
    )
    assert final.verified and final.details["spent"] == 200000
    assert io.actions == ["clear", 180000, "submit"] * 3


async def test_same_match_reaches_only_one_legal_overtime_step(tmp_path):
    history = None
    views = []
    io = FakeIO()
    runner = session(tmp_path, io)
    for n in range(1, 7):
        view = board(n, history=history, overtime=n == 6)
        offer = 180001 if n == 6 else 180000
        io.frames = iter(inputs(view, offer))
        views.append(await runner.handle(view))
        history = History(n, offer, True, (offer,), complete=True, tied_highest=n == 5)
    assert [p.bid for p in views] == [180000] * 5 + [180001]
    assert (await runner.handle(board(7, history=history))).action == "pause"
    draw = await runner.handle(result(6, winner=None, price=0, balance=5480000))
    assert draw["net_income"] == -20000 and io.actions.count("submit") == 6


async def test_withdrawal_without_receipt_keeps_one_shared_slot(tmp_path):
    view = board(estimate=0)
    io = FakeIO(TimeoutError())
    with pytest.raises(TaskError):
        await session(tmp_path, io).handle(view)
    runner = session(tmp_path, io)
    with pytest.raises(TaskError):
        await runner.handle(board())
    with pytest.raises(TaskError):
        await runner.handle(board(2, history=History(1, 0, True)))
    assert io.actions == ["withdraw"]


@pytest.mark.parametrize(
    "fault", [None, "echo", "focus", "stall", "anchor", "overlay", "account", "dialogue"]
)
async def test_visualgame_inputs_require_current_anchors_and_exact_digits(tmp_path, fault):
    # These OCR boxes belong only to a synthetic tape. Production has no layout.
    a = board()
    views = [a, *inputs(a, 180000, confirmation=True), result(1)]
    frames, panels, texts = [], [], []
    for i, view in enumerate(views):
        for j in range(2):
            number = 2 * i + j + 1
            frame_id = number - 1 if (fault == "stall" and i == 3 and j) else number
            frame = GameFrame(
                None,
                bytes([number]),
                1920,
                1080,
                a.captured_at + number / 100,
                video_frames=frame_id,
            )
            frames.append(frame)
            phase = getattr(view, "phase", "settlement")
            targets = {"bidding": "clear", "editing": "submit", "confirmation": "confirm"}
            key = targets.get(phase)
            controls = {key: TextHit(key, 0.99, 0.1 * i + 0.1, 0.2, 0.04, 0.03)} if key else {}
            echo = None
            if getattr(view, "amount", None):
                raw = "18万" if i == 3 and fault == "echo" else "180,000"
                if fault == "dialogue" and phase == "confirmation":
                    raw = "1,800,000"
                echo = TextHit(raw, 0.99, 0.5, 0.4, 0.16, 0.03)
            hits = list(controls.values())
            if fault == "anchor" and i == 3 and j:
                hits = []
            if echo:
                hits.append(echo)
            if i == 3 and fault in ("overlay", "account"):
                text = (
                    "出售价值" if fault == "overlay" else "账号已在其他设备登录，此客户端被强制下线"
                )
                hits.append(TextHit(text, 0.99, 0.5, 0.5, 0.17, 0.03))
            texts.append(hits)
            panels.append(
                Panel(view, controls, echo, phase in {"cleared", "editing"} and fault != "focus")
            )
    game = SimpleNamespace(
        ctx=SimpleNamespace(
            expected_uid="acct", run_id="run", artifact_dir=tmp_path / "artifacts", emit=Mock()
        ),
        frame=AsyncMock(side_effect=frames),
        texts=AsyncMock(side_effect=texts),
        tap=AsyncMock(),
        press=AsyncMock(),
        checkpoint=AsyncMock(),
        browser=SimpleNamespace(input=SimpleNamespace(release=AsyncMock())),
    )
    adapter = VisualBidIO(game, Mock(side_effect=panels))
    run = auction(
        game,
        RoutineConfig(auction={"spend_limit": 500000}),
        entry=ENTRY,
        io=adapter,
        permission=ALLOW,
    )
    if fault:
        with pytest.raises(TaskError):
            await run
        assert game.tap.await_count == (2 if fault == "dialogue" else 1)
        if fault == "focus":
            game.press.assert_not_awaited()
    else:
        final = await run
        assert final.verified and final.details["spent"] == 200000
        assert "".join(c.args[0] for c in game.press.await_args_list) == "180000"
        assert [c.args[0] for c in game.tap.await_args_list] == pytest.approx([0.1, 0.4, 0.5])
    game.browser.input.release.assert_awaited()


UNIT = Instrument("合成仪器", 1, 3, 5000, 5000, True, True, 6000)
ALLOW_UNIT = replace(ALLOW, owned_instrument_authorized=True)


@pytest.mark.parametrize(
    "item",
    [
        None,
        replace(UNIT, stock=0),
        replace(UNIT, verified=False),
        replace(UNIT, fills_gap=False),
        replace(UNIT, validated_gain=None),
        replace(UNIT, validated_gain=5000),
        replace(UNIT, observed_cost=6000),
    ],
)
async def test_no_consumption_without_useful_verified_owned_stock(tmp_path, item):
    a = board(instrument=item)
    io = FakeIO(*inputs(a, 180000))
    runner = session(tmp_path, io, permission=ALLOW_UNIT)
    await runner.handle(a)
    assert io.actions == ["clear", 180000, "submit"]


async def test_synthetic_prepaid_instrument_separate_slot_and_cost(tmp_path):
    a = board(instrument=UNIT)
    receipt = response(a, 1, "instrument_used", instrument=replace(UNIT, stock=2))
    fresh = response(a, 2, "bidding", estimate=300000)
    b = board(2, history=History(1, 270000, True), estimate=300000, instrument=UNIT)
    io = FakeIO(receipt, *inputs(fresh, 270000), *inputs(b, 270000))
    runner = session(tmp_path, io, permission=ALLOW_UNIT)
    assert (await runner.handle(a)).action == "use_instrument"
    assert (await runner.handle(fresh)).bid == 270000
    assert (await runner.handle(b)).bid == 270000
    assert io.actions == ["instrument", "clear", 270000, "submit", "clear", 270000, "submit"]
    closed = await runner.handle(result(2, winner=1, price=500000, reward=0, balance=5480000))
    assert closed["net_income"] == -25000 and closed["spent"] == 20000


@pytest.mark.parametrize("fault", ["cross", "price", "inventory", "balance"])
async def test_bad_instrument_receipt_persists_and_blocks_further_actions(tmp_path, fault):
    a = board(instrument=UNIT)
    unit = replace(UNIT, stock=2)
    receipt = response(a, 1, "instrument_used", instrument=unit)
    receipt = replace(
        receipt,
        **{
            "cross": {"round_no": 2},
            "price": {"instrument": replace(unit, unit_cost=5001)},
            "inventory": {"instrument": UNIT},
            "balance": {"balance": 5000000},
        }[fault],
    )
    io = FakeIO(receipt)
    with pytest.raises(TaskError):
        await session(tmp_path, io, permission=ALLOW_UNIT).handle(a)
    restarted = session(tmp_path, io, permission=ALLOW_UNIT)
    with pytest.raises(TaskError, match="待核对"):
        await restarted.handle(response(a, 2, "bidding"))
    assert io.actions == ["instrument"]


async def test_costs_in_cash_and_economic_results_reconcile_once(tmp_path):
    entry = replace(
        ENTRY, instrument_cost=5000, instrument_debit=5000, balance=5475000, committed=10000
    )
    a = board(balance=entry.balance, estimate=520000)
    io = FakeIO(*inputs(a, 465000))
    runner = session(tmp_path, io, entry=entry)
    assert (await runner.handle(a)).bid == 465000
    receipt = result(1, value=600000, price=465000, other_fee=10000, balance=5000000)
    with pytest.raises(TaskError):
        await runner.handle(replace(receipt, other_fee=0))
    final = await runner.handle(receipt)
    assert final["net_income"] == 100000 and final["spent"] == 500000


async def test_default_no_instrument_and_manual_early_admission_stays_sunk(tmp_path):
    a = board(instrument=UNIT)
    io = FakeIO(*inputs(a, 180000))
    entry = replace(ENTRY, starting=5480000, joined_before_run=True)
    runner = session(tmp_path, io, entry=entry)
    await runner.handle(a)
    assert io.actions == ["clear", 180000, "submit"]
    closed = await runner.handle(result(1))
    assert closed["net_income"] == 0 and closed["spent"] == 180000


async def test_later_timeout_closes_an_accepted_round_without_input(tmp_path):
    a = board()
    io = FakeIO(*inputs(a, 180000))
    runner = session(tmp_path, io)
    await runner.handle(a)
    expired = board(2, history=History(1, 180000, True), phase="timeout", seconds=0, eligible=False)
    await runner.handle(expired)
    assert runner.ledger.frozen == 0
    with pytest.raises(TaskError):
        await runner.handle(board(3, history=History(2, 0, True)))
    closed = await runner.handle(result(3, winner=1, price=200000, balance=5480000))
    assert closed["net_income"] == -20000
    assert io.actions.count("submit") == 1
