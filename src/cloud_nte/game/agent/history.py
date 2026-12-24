"""Round-local visual memory. Keep only masked, reduced JPEGs between decisions."""

import base64
import json
from collections import deque
from dataclasses import dataclass, field, replace

import cv2

from .perception import encode_jpeg, mask_private

MAX_THUMBNAILS = 12


def thumbnail(frame):
    pixels = mask_private(frame.pixels)
    if frame.width > 640:
        pixels = cv2.resize(
            pixels, (640, round(640 * frame.height / frame.width)), interpolation=cv2.INTER_AREA
        )
    return base64.b64encode(encode_jpeg(pixels, quality=68)).decode("ascii")


@dataclass(frozen=True)
class Turn:
    step: int
    name: str
    args: dict
    receipt: str
    label: str
    preview: str = field(default="", repr=False)
    call_id: str = ""
    signature: str = field(default="", repr=False)
    source: tuple = field(default=(), repr=False)


@dataclass(frozen=True)
class VisualContext:
    system: str
    initial: str = field(default="", repr=False)
    turns: tuple[Turn, ...] = ()

    @property
    def history_size(self):
        return int(bool(self.initial)) + sum(bool(t.preview) for t in self.turns[:-1])


class VisualWindow:
    def __init__(self, size):
        self.size = size
        self.initial = ""
        self.turns = []
        self.older = deque(maxlen=12)
        self.pending_frame = None
        self.started = None

    def context(self, system):
        return VisualContext(system, self.initial, tuple(self.turns))

    def record(self, step, decision, result, after, preview):
        data = result["tool_result"]
        duration = data["duration_ms"]
        delta = data["data"]["visual_delta"]
        status = "已执行" if data["ok"] else "失败或拒绝"
        warning = "，疑似未变化" if data["data"]["unchanged"] else ""
        receipt = f"{status} · {result['text'][:120]} · {duration} ms · Δ={delta}{warning}"
        name, args = result["tool_name"], result["tool_args"]
        params = json.dumps(args, ensure_ascii=False, separators=(",", ":"))
        elapsed = after.captured_at - self.started
        label = f"[第 {step} 步 {name} {params[:96]} 后 · +{elapsed:.1f}s · Δ={delta}]"
        ids = {t.call_id for t in self.turns}
        call_id = decision.call_id
        if not call_id or call_id in ids:
            call_id = f"call_step_{step}"
            while call_id in ids:
                call_id += "_"
        self.turns.append(
            Turn(
                step,
                name,
                args,
                receipt,
                label,
                preview,
                call_id,
                decision.signature,
                decision.source,
            )
        )
        if len(self.turns) >= self.size:
            self.initial = ""
        if len(self.turns) > self.size:
            old = self.turns[-self.size - 1]
            self.turns[-self.size - 1] = replace(old, preview="")
        if len(self.turns) > 6:
            old = self.turns.pop(0)
            self.older.append(f"{old.step}. {old.name} → {old.receipt[:100]}")
        self.pending_frame = after
