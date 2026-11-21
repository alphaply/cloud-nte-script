"""Timing-only developer diagnostics, independent of video/OCR and browser input."""

import asyncio
import time
from collections import deque


class MonitorTiming:
    def __init__(self, emit, *, origin=None, interval=0.5, buffer_size=64, clock=None, sleep=None):
        if interval <= 0 or buffer_size < 1:
            raise ValueError("Timing interval and buffer size must be positive")
        self.emit = emit
        self.clock = clock or time.monotonic
        self.sleep = sleep or asyncio.sleep
        self.origin = self.clock() if origin is None else origin
        self.interval = interval
        self.samples = deque(maxlen=buffer_size)
        self.task = None
        self.sequence = 0
        self.ticks = 0
        self.maximum_lag = 0.0
        self.last_emitted = self.origin

    def start(self):
        if self.task is None:
            self.task = asyncio.create_task(self._heartbeat(), name="inspection-loop-heartbeat")

    def _record(self, scheduled, actual):
        lag_ms = max(0.0, (actual - scheduled) * 1000)
        sample = {
            "scheduled_seconds": round(scheduled - self.origin, 3),
            "actual_seconds": round(actual - self.origin, 3),
            "lag_ms": round(lag_ms, 1),
        }
        self.samples.append(sample)
        self.ticks += 1
        self.maximum_lag = max(self.maximum_lag, lag_ms)
        # Independent of page.evaluate, but avoid a disk write every 0.5 s.
        if lag_ms >= 250 or actual - self.last_emitted >= 5:
            self.emit("loop_heartbeat", **sample)
            self.last_emitted = actual

    async def _heartbeat(self):
        while True:
            scheduled = self.clock() + self.interval
            await self.sleep(self.interval)
            self._record(scheduled, self.clock())

    def drain(self):
        result = {
            "ticks": self.ticks,
            "retained_ticks": len(self.samples),
            "max_lag_ms": round(self.maximum_lag, 1),
            "recent": list(self.samples)[-4:],
        }
        self.samples.clear()
        self.ticks, self.maximum_lag = 0, 0.0
        return result

    async def evaluate(self, operation):
        """Measure one existing browser call without logging its arguments/result."""
        self.sequence += 1
        sequence = self.sequence
        self.emit("monitor_evaluate_start", sequence=sequence)
        started = self.clock()
        ok, cancelled = False, False
        try:
            result = await operation()
            ok = True
            return result
        except asyncio.CancelledError:
            cancelled = True
            raise
        finally:
            ended = self.clock()
            self.emit(
                "monitor_evaluate_end",
                sequence=sequence,
                started_seconds=round(started - self.origin, 3),
                ended_seconds=round(ended - self.origin, 3),
                duration_ms=round((ended - started) * 1000, 1),
                ok=ok,
                cancelled=cancelled,
                heartbeat=self.drain(),
            )

    async def close(self):
        task, self.task = self.task, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            self.emit("monitor_heartbeat_closed", heartbeat=self.drain())
