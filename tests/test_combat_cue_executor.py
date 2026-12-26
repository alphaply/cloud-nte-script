"""Timing, source epochs and single-slot audio execution independent of real cloud access."""

import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import numpy as np
import pytest

from cloud_nte.game.combat import audio_dodge, automatic_combat, continuous_combat
from cloud_nte.game.combat.audio_dodge import AudioCue, AudioDodge, CueExecutor, dodge_sample
from cloud_nte.game.combat.combat_trace import CombatTrace
from cloud_nte.game.combat.rotation import RotationPlanner
from cloud_nte.planning.routine import CombatConfig
from tests.test_automatic_combat import fake_observer, hud


def cue(t, kind="dodge"):
    return AudioCue(kind, t, .24, {kind: .24})


def fake_game(evaluate):
    return SimpleNamespace(
        ctx=SimpleNamespace(log=Mock(), emit=Mock(), combat_party=("测试", "队友")),
        browser=SimpleNamespace(page=SimpleNamespace(evaluate=evaluate),
                                input=SimpleNamespace(release=AsyncMock())),
        capture_evidence=AsyncMock(),
    )


@pytest.mark.parametrize(("auto_dodge", "receipt"), [(False, True), (True, None), (True, "false"), (True, True)])
async def test_only_explicit_receipt_enables_tracing_and_never_enables_dodge(monkeypatch, auto_dodge, receipt):
    monkeypatch.delenv("CLOUD_NTE_AUDIO_OBSERVE", raising=False)
    evaluate = AsyncMock(return_value=0)
    game = fake_game(evaluate)
    game.ctx.diagnostics = {"dodge_receipt": receipt}
    listen, trace = AsyncMock(), Mock(wraps=CombatTrace)
    monkeypatch.setattr(continuous_combat.AudioDodge, "listen", listen)
    monkeypatch.setattr(continuous_combat, "CombatTrace", trace)
    monkeypatch.setattr(continuous_combat, "close_reader", AsyncMock())
    result = await continuous_combat.fight(
        game, CombatConfig(auto_dodge=auto_dodge), evidence_prefix="receipt",
        observer=fake_observer(outcome="cleared"), progress_reader=AsyncMock(return_value=(0, 1)),
        advance=False,
    )
    assert listen.await_count == int(auto_dodge)
    assert trace.call_count == int(receipt is True)
    assert ("diagnostics" in result["performance"]) is (receipt is True)
    if auto_dodge and receipt is True:
        evaluate.assert_any_await(automatic_combat.DODGE_KEYS)
        evaluate.assert_any_await("() => performance.now()")
    else:
        evaluate.assert_not_awaited()


async def test_one_pending_slot_keeps_newest_dodge_and_never_runs_in_parallel():
    entered, resume = asyncio.Event(), asyncio.Event()
    sent = []

    async def respond(kind, at, *_):
        sent.append((kind, at))
        entered.set()
        await resume.wait()

    executor = CueExecutor(asyncio.Event(), respond, None)
    executor.offer(cue(1, "counter"))
    await entered.wait()
    for at, kind in ((2, "counter"), (3, "dodge"), (4, "counter"), (5, "dodge"), (6, "counter")):
        executor.offer(cue(at, kind))
    assert sent == [("counter", 1)] and executor.interrupt.is_set()
    resume.set()
    await executor.worker
    assert sent == [("counter", 1), ("dodge", 5)]
    assert executor.pending is None and not executor.interrupt.is_set()


async def test_stale_queued_cue_drops_and_new_cue_can_start(monkeypatch):
    monkeypatch.setattr(audio_dodge, "CUE_TTL", .025)
    entered, resume = asyncio.Event(), asyncio.Event()
    sent = []

    async def respond(at):
        sent.append(at)
        entered.set()
        await resume.wait()

    executor = CueExecutor(asyncio.Event(), None, respond)
    executor.offer(cue(1))
    await entered.wait()
    executor.offer(cue(2))
    await asyncio.sleep(.04)
    executor.check()
    assert executor.pending is None and executor.interrupt.is_set()
    resume.set()
    await executor.worker
    assert executor.expired == 1 and sent == [1]
    executor.offer(cue(3))
    await executor.worker
    assert sent == [1, 3]


async def test_pending_and_held_input_clear_together_and_error_is_propagated():
    entered, released = asyncio.Event(), asyncio.Event()

    async def respond(at):
        if at > 2:
            raise RuntimeError("callback failed")
        try:
            entered.set()
            await asyncio.Event().wait()
        finally:
            released.set()

    executor = CueExecutor(asyncio.Event(), None, respond)
    executor.offer(cue(1))
    await entered.wait()
    executor.offer(cue(2))
    await executor.clear()
    assert released.is_set() and not executor.interrupt.is_set() and executor.pending is None
    executor.offer(cue(3))
    await asyncio.wait({executor.worker})
    with pytest.raises(RuntimeError, match="callback failed"):
        executor.check()


@pytest.mark.parametrize(("kind", "interval"), [("dodge", .35), ("dodge", .50), ("counter", 1.20)])
def test_peak_origin_groups_a_single_recording_but_keeps_close_new_cues(monkeypatch, kind, interval):
    sample = dodge_sample(kind).ravel()
    pcm = np.zeros(round((interval + 1.4) * 16000), np.float32)
    for at in (.2, .2 + interval):
        origin = round(at * 16000)
        pcm[origin:origin+len(sample)] += sample
    listener = AudioDodge()
    monkeypatch.setattr(audio_dodge, "time", SimpleNamespace(monotonic=lambda: 10 + clock))
    hits = []
    for offset in range(0, len(pcm)-3199, 400):
        clock = (offset + 3200) / 16000
        event = listener._match(pcm[offset:offset+3200], clock)
        if event:
            hits.append((event.kind, listener.last_onset[event.kind]))
    assert [k for k, _ in hits] == [kind, kind]
    assert [t for _, t in hits] == pytest.approx([200, 200 + interval * 1000], abs=1)
    assert listener.duplicates > 0


@pytest.mark.parametrize("loss", ["no_live_audio", "changed", "rewind", "cancel", "takeover"])
async def test_listening_advances_while_action_blocks_and_loss_aborts_it(loss):
    listener = AudioDodge()
    entered, released = asyncio.Event(), asyncio.Event()
    stopped = False
    listener.blocked = lambda: stopped and loss == "takeover"
    sample = dodge_sample().ravel()[:3200]
    trace = listener.trace = CombatTrace(time.monotonic())

    async def evaluate(_):
        nonlocal stopped
        count = listener.windows
        if count == 9:
            assert entered.is_set() and not released.is_set()
            stopped = True
            if loss == "no_live_audio":
                return {"status": "no_live_audio"}
        if count > 9 or released.is_set():
            await asyncio.Event().wait()
        return {"status": "reading", "id": "b" if stopped and loss == "changed" else "a",
                "clock": .02 if stopped and loss == "rewind" else 2 + count * .025,
                "source": "media_stream", "pcm": sample if count == 0 else np.zeros(3200)}

    async def respond(*_):
        try:
            entered.set()
            await asyncio.Event().wait()
        finally:
            released.set()

    game = fake_game(evaluate)
    game.ctx.cancel_requested = lambda: stopped and loss == "cancel"
    worker = asyncio.create_task(listener.listen(game, on_cue=respond))
    try:
        await asyncio.wait_for(released.wait(), 2)
        assert listener.windows >= 9
        assert not listener.interrupt.is_set() and listener.executor.pending is None
        assert trace.summary()["audio"]["gaps_over_200_ms"] == 0
    finally:
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)


async def test_held_input_lock_expires_without_interrupting_owner():
    lock = asyncio.Lock()
    async with lock:
        async with continuous_combat.cue_lock(lock, time.monotonic() - .22) as acquired:
            assert not acquired and lock.locked()
    assert not lock.locked()


@pytest.mark.parametrize("change", ["end", "gate", "death", "old", "stop", "switch", "unknown"])
async def test_cue_rechecks_after_lock_and_never_casts_on_unconfirmed_slot(monkeypatch, change):
    lock = asyncio.Lock()
    observer = fake_observer(input_lock=lock, hud=hud(e=True))
    observer.check = Mock()
    game = fake_game(AsyncMock())
    planner = RotationPlanner(game.ctx.combat_party, CombatConfig(auto_dodge=True))
    send = AsyncMock()
    monkeypatch.setattr(automatic_combat, "execute_input", send)
    monkeypatch.setattr(continuous_combat, "close_reader", AsyncMock())

    async def listen(self, game, *, on_cue):
        async with lock:
            action = asyncio.create_task(on_cue("counter", time.monotonic(), .3, {}))
            await asyncio.sleep(0)
            assert not action.done()
            if change == "end":
                observer.outcome = "cleared"
            elif change == "gate":
                observer.gate = False
            elif change == "death":
                observer.hud = hud(health=0)
            elif change == "old":
                observer.latest.captured_at -= 3
            elif change == "stop":
                requested.set()
            elif change == "switch":
                planner.pending_switch = 2
            elif change == "unknown":
                observer.hud = hud(slot=None)
        await action
        requested.clear()
        observer.outcome = "cleared"
        await asyncio.Event().wait()

    requested = asyncio.Event()
    game.ctx.cancel_requested = requested.is_set
    # acceptance.run reloads the combat modules between probes. Patch the class
    # currently bound by fight(), even after those probes have run in this process.
    monkeypatch.setattr(continuous_combat.AudioDodge, "listen", listen)
    async with asyncio.timeout(2):
        await continuous_combat.fight(
            game, planner.config, evidence_prefix="guard", observer=observer,
            planner=planner, progress_reader=AsyncMock(return_value=(0, 1)), advance=False,
        )
    if change in {"switch", "unknown"}:
        assert send.await_count == 1 and send.await_args.args[1].kind == "dodge"
    else:
        send.assert_not_awaited()
