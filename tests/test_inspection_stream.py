import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from cloud_nte.game.inspection_stream import MonitorTiming


async def test_heartbeat_keeps_running_during_evaluate_wait_with_bounded_buffer():
    clock = SimpleNamespace(now=0.0)
    events = []

    async def sleep(seconds):
        clock.now += seconds
        await asyncio.sleep(0)

    timing = MonitorTiming(
        lambda kind, **data: events.append((kind, data)),
        clock=lambda: clock.now,
        sleep=sleep,
        buffer_size=4,
    )
    blocked = asyncio.Event()
    timing.start()
    pending = asyncio.create_task(timing.evaluate(blocked.wait))
    for _ in range(20):
        await asyncio.sleep(0)
    assert len(timing.samples) == 4 and timing.ticks > 4
    blocked.set()
    await pending
    heartbeat_task = timing.task
    await timing.close()
    assert heartbeat_task.done() and heartbeat_task.cancelled()
    end = next(data for kind, data in events if kind == "monitor_evaluate_end")
    assert end["duration_ms"] >= 5000 and end["heartbeat"]["max_lag_ms"] == 0
    assert end["heartbeat"]["ticks"] > 4 and end["heartbeat"]["retained_ticks"] == 4
    assert any(kind == "loop_heartbeat" for kind, _ in events)


async def test_heartbeat_close_cancels_pending_sleep_and_is_idempotent():
    waiting = asyncio.Event()
    sleeping = asyncio.Event()

    async def sleep(seconds):
        sleeping.set()
        await waiting.wait()

    events = []
    timing = MonitorTiming(lambda kind, **data: events.append(kind), sleep=sleep)
    timing.start()
    await sleeping.wait()
    task = timing.task
    await timing.close()
    await timing.close()
    assert task.done() and task.cancelled() and timing.task is None
    assert events == ["monitor_heartbeat_closed"]


def test_long_scheduler_pause_is_reported_separately_from_browser_wait():
    events = []
    timing = MonitorTiming(lambda kind, **data: events.append((kind, data)), origin=100)
    timing._record(100.5, 150.5)
    assert events == [
        (
            "loop_heartbeat",
            {
                "scheduled_seconds": 0.5,
                "actual_seconds": 50.5,
                "lag_ms": 50000.0,
            },
        )
    ]
    assert timing.drain()["max_lag_ms"] == 50000
    assert timing.drain()["ticks"] == 0


async def test_evaluate_calls_only_supplied_operation_and_never_logs_payload_or_exception():
    events = []
    timing = MonitorTiming(lambda kind, **data: events.append((kind, data)))
    payload = {"private_value": "do-not-log"}
    operation = AsyncMock(return_value=payload)
    assert await timing.evaluate(operation) is payload
    operation.assert_awaited_once_with()
    with pytest.raises(RuntimeError):
        await timing.evaluate(AsyncMock(side_effect=RuntimeError("private-exception")))
    serialized = json.dumps(events)
    assert "do-not-log" not in serialized and "private" not in serialized
    ends = [data for kind, data in events if kind == "monitor_evaluate_end"]
    assert [event["ok"] for event in ends] == [True, False]
    # The helper has no browser, image capture, OCR or input dependency.
    assert timing.task is None


async def test_cancelled_evaluate_preserves_cancellation_and_emits_timing():
    events = []
    timing = MonitorTiming(lambda kind, **data: events.append((kind, data)))
    entered = asyncio.Event()

    async def blocked():
        entered.set()
        await asyncio.Event().wait()

    task = asyncio.create_task(timing.evaluate(blocked))
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert events[-1][0] == "monitor_evaluate_end"
    assert events[-1][1]["cancelled"] and not events[-1][1]["ok"]
