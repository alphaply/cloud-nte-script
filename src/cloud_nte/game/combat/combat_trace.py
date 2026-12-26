"""Opt-in combat receipts. No audio, account information or browser track IDs are saved."""

from __future__ import annotations

import time
from collections import Counter, defaultdict

import numpy as np


def distribution(values):
    if not values:
        return {"count": 0}
    p50, p95 = np.percentile(values, (50, 95))
    return {"count": len(values), "p50": round(float(p50), 2), "p95": round(float(p95), 2),
            "max": round(max(values), 2)}


class CombatTrace:
    """Only constructed for an explicit diagnostic run, never on the normal input path."""

    def __init__(self, start):
        self.start = self.since = start
        self.phase = "entry"
        self.durations = defaultdict(list)
        self.windows = Counter()
        self.silent = Counter()
        self.reader_changes = []
        self.last_window = self.last_clock = None
        self.intervals = []
        self.clock_intervals = []
        self.cues = {}
        self.offset_ms = self.uncertainty_ms = None
        self.switch_samples = []
        self.skill_samples = []

    def mark(self, phase):
        if phase != self.phase:
            now = time.monotonic()
            self.durations[self.phase].append((now - self.since) * 1000)
            self.since, self.phase = now, phase

    async def calibrate(self, page):
        # Both DOMHighResTimeStamp and performance.now() use this document's time origin.
        # The smallest request round trip bounds the uncertainty of the midpoint estimate.
        for _ in range(5):
            before = time.monotonic() * 1000
            browser = await page.evaluate("() => performance.now()")
            after = time.monotonic() * 1000
            error = (after - before) / 2
            if self.uncertainty_ms is None or error < self.uncertainty_ms:
                self.offset_ms = (before + after) / 2 - browser
                self.uncertainty_ms = error

    def window(self, row, reader, silent, at):
        source = row.get("path", row.get("source", "unknown"))
        self.windows[source] += 1
        if silent:
            self.silent[source] += 1
        if self.last_window is not None:
            self.intervals.append((at - self.last_window) * 1000)
        if not self.reader_changes or reader != self.reader_changes[-1]["reader"]:
            self.reader_changes.append({"reader": reader, "source": source,
                                        "at_ms": round(1000 * (at - self.start), 2),
                                        "reason": row.get("reason")})
        elif self.last_clock is not None and row.get("clock") is not None:
            self.clock_intervals.append(1000 * (row["clock"] - self.last_clock))
        self.last_window, self.last_clock = at, row.get("clock")

    def hit(self, kind, at, score, peak, onset_ms, status):
        self.cues[at] = {
            **self.reader_changes[-1], "cue": kind, "score": round(score, 4),
            "at_ms": round((at - self.start) * 1000, 2),
            "peak_sample": peak, "onset_ms": round(onset_ms, 2) if onset_ms is not None else None,
            "window_to_hit_ms": round((at - self.last_window) * 1000, 2), "result": status,
        }

    def update(self, at, result, **details):
        if at in self.cues:
            self.cues[at].update(result=result, **details)

    def switch(self, slot, at, cause):
        self.switch_samples.append({"slot": slot, "cause": cause, "at_ms": round((at - self.start) * 1000, 2)})

    def confirm_switch(self, slot, at):
        if self.switch_samples and self.switch_samples[-1]["slot"] == slot:
            row = self.switch_samples[-1]
            row["confirm_ms"] = round((at - self.start) * 1000 - row["at_ms"], 2)

    def skill(self, slot, key, at):
        at_ms = round((at - self.start) * 1000, 2)
        self.skill_samples.append({"slot": slot, "key": key, "at_ms": at_ms})
        if self.switch_samples:
            row = self.switch_samples[-1]
            if row["slot"] == slot and "confirm_ms" in row and "to_skill_ms" not in row:
                row["to_skill_ms"] = round(at_ms - row["at_ms"], 2)
                row["confirmed_to_skill_ms"] = round(row["to_skill_ms"] - row["confirm_ms"], 2)

    def cooldown(self, at):
        if self.skill_samples:
            row = self.skill_samples[-1]
            row["cooldown_ms"] = round((at - self.start) * 1000 - row["at_ms"], 2)

    def sent(self, detected, requested, locked, dispatched, completed, action, receipt):
        def ms(instant):
            return round((instant - detected) * 1000, 2)

        timing = {
            "hit_to_request_ms": ms(requested), "hit_to_lock_ms": ms(locked),
            "hit_to_dispatch_ms": ms(dispatched), "hit_to_completion_ms": ms(completed),
        }
        events = receipt.get("browser_events", ())
        if receipt.get("browser_sequence_verified") and self.offset_ms is not None:
            def delay(event):
                return round(event["at"] + self.offset_ms - detected * 1000, 2)

            timing["hit_to_key_ms"] = delay(events[0])
            if action.kind == "dodge":
                timing["hit_to_shift_ms"] = delay(events[1])
        self.update(detected, "sent", action=action.kind, key=action.key,
                    browser_sequence_verified=receipt.get("browser_sequence_verified", False), **timing)
        return timing

    def summary(self):
        self.mark("finished")
        return {
            "phases_ms": {phase: {**distribution(spans), "total": round(sum(spans), 2)}
                          for phase, spans in self.durations.items()},
            "switches": self.switch_samples,
            "skills": self.skill_samples,
            "audio": {
                "windows": dict(self.windows), "silent": dict(self.silent),
                "readers": self.reader_changes, "cues": list(self.cues.values()),
                "window_interval_ms": distribution(self.intervals),
                "gaps_over_200_ms": sum(delta > 200 for delta in self.intervals),
                "source_interval_ms": distribution(self.clock_intervals),
                "source_gaps_over_200_ms": sum(delta > 200 for delta in self.clock_intervals),
                "clock_half_rtt_ms": (round(self.uncertainty_ms, 3)
                                      if self.uncertainty_ms is not None else None),
            },
        }
