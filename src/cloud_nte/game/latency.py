"""Monotonic five-stage latency attribution shared across automation loops."""

from dataclasses import dataclass, field

import numpy as np


def _stage_stats(values: list[float]) -> dict | None:
    if not values:
        return None
    arr = np.asarray(values, dtype=np.float64)
    return {
        "count": int(arr.size),
        "p50": round(float(np.percentile(arr, 50)), 2),
        "p95": round(float(np.percentile(arr, 95)), 2),
        "max": round(float(arr.max()), 2),
    }


@dataclass
class StageLatencyTracker:
    """Measure frame -> detect -> decide -> input_sent -> state_changed on one clock."""

    frame_ms: list[float] = field(default_factory=list)
    detect_ms: list[float] = field(default_factory=list)
    decide_ms: list[float] = field(default_factory=list)
    input_ms: list[float] = field(default_factory=list)
    effect_ms: list[float] = field(default_factory=list)
    _pending_input_at: float | None = None

    def record_cycle(
        self,
        *,
        t_frame: float,
        t_detect: float,
        t_decide: float,
        t_input_sent: float,
        frame_ms: float | None = None,
        expect_effect: bool = False,
    ) -> None:
        if frame_ms is not None and frame_ms >= 0:
            self.frame_ms.append(float(frame_ms))
        self.detect_ms.append(max(0.0, (t_detect - t_frame) * 1000))
        self.decide_ms.append(max(0.0, (t_decide - t_detect) * 1000))
        self.input_ms.append(max(0.0, (t_input_sent - t_decide) * 1000))
        if expect_effect and self._pending_input_at is None:
            self._pending_input_at = t_input_sent

    def confirm_effect(self, t_state_changed: float) -> float | None:
        if self._pending_input_at is None:
            return None
        elapsed = max(0.0, (t_state_changed - self._pending_input_at) * 1000)
        self.effect_ms.append(elapsed)
        self._pending_input_at = None
        return elapsed

    def clear_pending(self) -> None:
        self._pending_input_at = None

    def record_effect(self, t_input_sent: float, t_state_changed: float) -> float:
        elapsed = max(0.0, (t_state_changed - t_input_sent) * 1000)
        self.effect_ms.append(elapsed)
        return elapsed

    def summary(self) -> dict[str, dict | None]:
        return {
            "frame_ms": _stage_stats(self.frame_ms),
            "detect_ms": _stage_stats(self.detect_ms),
            "decide_ms": _stage_stats(self.decide_ms),
            "input_ms": _stage_stats(self.input_ms),
            "effect_ms": _stage_stats(self.effect_ms),
        }
