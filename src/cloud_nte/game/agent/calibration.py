"""Local browser sensitivity, independent of desktop mouse or OS settings."""

import json
import math
from dataclasses import asdict, dataclass
from pathlib import Path


@dataclass(frozen=True)
class CameraCalibration:
    # At 1920 px, CameraSweep measured 0.016 viewport widths per 2.41°.
    px_per_deg_yaw: float = 12.75
    px_per_deg_pitch: float = 5.0

    def __post_init__(self):
        for value in (self.px_per_deg_yaw, self.px_per_deg_pitch):
            if type(value) not in (float, int) or not 0.5 <= value <= 30:
                raise ValueError("镜头灵敏度应为每度 0.5 至 30 像素")

    @classmethod
    def load(cls, data_dir):
        if not data_dir:
            return cls()
        try:
            return cls(**json.loads((Path(data_dir) / "agent_calibration.json").read_bytes()))
        except (OSError, ValueError, TypeError, RecursionError):
            return cls()

    def save(self, data_dir):
        path = Path(data_dir) / "agent_calibration.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(asdict(self)), encoding="utf-8")


def split_deltas(dx: int, dy: int, max_step_px: int) -> list[tuple[int, int]]:
    if type(max_step_px) is not int or max_step_px < 1:
        raise ValueError("无效的转向步长")
    count = math.ceil(max(abs(dx), abs(dy)) / max_step_px)
    x = y = 0
    steps = []
    for step in range(1, count + 1):
        nx, ny = round(dx * step / count), round(dy * step / count)
        steps.append((nx - x, ny - y))
        x, y = nx, ny
    return steps


def angle_to_deltas(
    yaw_deg, pitch_deg, calibration: CameraCalibration, max_step_px=120
) -> list[tuple[int, int]]:
    if not (-180 <= yaw_deg <= 180 and -45 <= pitch_deg <= 45):
        raise ValueError("镜头转角越界")
    return split_deltas(
        round(yaw_deg * calibration.px_per_deg_yaw),
        round(pitch_deg * calibration.px_per_deg_pitch),
        max_step_px,
    )
