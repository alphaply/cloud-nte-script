"""Record delivered human inputs on a monotonic timeline, separate from camp routes."""

import asyncio
import json
import math
import time
from pathlib import Path

from .studio_tools import safe_name

MAX_EVENTS = 4096
DEMO_TYPES = {
    "key_down",
    "key_up",
    "hold",
    "down",
    "up",
    "point",
    "click",
    "drag",
    "relative",
    "wheel",
    "checkpoint",
}


class DemoRecorder:
    def __init__(self, data_dir, *, clock=time.monotonic):
        self.data_dir = Path(data_dir)
        self.clock = clock
        self.events = []
        self.pressed = set()
        self.pointer = (0.5, 0.5)
        self.started = self.clock()

    def append(self, event, stamp=None):
        kind = event["type"]
        stamp = self.clock() if stamp is None else stamp
        at = round((stamp - self.started) * 1000)
        previous = self.events[-1] if self.events else None
        if kind in ("key_down", "key_up"):
            item = {"type": kind, "key": event["key"]}
        elif kind in ("down", "point", "up"):
            if "x" in event:
                self.pointer = (round(event["x"], 6), round(event["y"], 6))
            if kind == "point" and not self.pressed:
                return
            item = {"type": kind, "x": self.pointer[0], "y": self.pointer[1]}
            if kind != "point":
                button = item["button"] = event["button"]
                if kind == "down":
                    self.pressed.add(button)
                else:
                    self.pressed.discard(button)
            elif previous and previous["type"] == "point" and at - previous["at_ms"] < 40:
                previous.update(item)
                return
        elif kind in ("move", "wheel"):
            item = {
                "type": "relative" if kind == "move" else kind,
                "dx": event["dx"],
                "dy": event["dy"],
            }
            if kind == "wheel":
                item.update(x=self.pointer[0], y=self.pointer[1])
            elif previous and previous["type"] == "relative" and at - previous["at_ms"] < 50:
                previous["dx"] += item["dx"]
                previous["dy"] += item["dy"]
                return
        elif kind == "checkpoint":
            item = {"type": kind, "label": str(event.get("label") or "核对画面")[:80]}
        else:
            return
        if len(self.events) >= MAX_EVENTS:
            raise ValueError("示范过长，请分段录制")
        self.events.append({"at_ms": at, **item})

    def checkpoint(self, label=""):
        self.append({"type": "checkpoint", "label": label})
        return len(self.events)

    def sequence(self):
        # Fold only contiguous pairs. Chords (e.g. Shift+W) retain precise edges.
        steps = []
        i = 0
        while i < len(self.events):
            start = self.events[i]
            j = i + 1
            if start["type"] == "down":
                while j < len(self.events) and self.events[j]["type"] == "point":
                    j += 1
            end = self.events[j] if j < len(self.events) else {}
            at = start["at_ms"]
            duration = (end.get("at_ms", at) - at) / 1000
            if (
                start["type"] == "key_down"
                and end.get("type") == "key_up"
                and start["key"] == end["key"]
            ):
                step = dict(start, type="hold", seconds=duration)
            elif (
                start["type"] == "down"
                and end.get("type") == "up"
                and start["button"] == end["button"]
            ):
                a, b = (start["x"], start["y"]), (end["x"], end["y"])
                if math.dist(a, b) < 0.003 and j == i + 1:
                    step = dict(start, type="click", seconds=duration)
                else:
                    step = dict(
                        type="drag",
                        start=a,
                        end=b,
                        button=start["button"],
                        seconds=duration,
                        at_ms=at,
                    )
            else:
                step = start.copy()
                j = i
            steps.append(step)
            i = j + 1
        if not steps:
            raise ValueError("请先录制输入或标记检查点")
        return {"type": "sequence", "demo": True, "steps": steps}

    def python(self):
        lines = [
            "import asyncio",
            "from cloud_nte.game.inspection.demo_recorder import play_demo_step",
            "",
            "async def run(game):",
            "    io = game.browser.input",
            "    try:",
        ]
        elapsed = 0
        for step in self.sequence()["steps"]:
            start = step["at_ms"] / 1000
            if start > elapsed + 0.001:
                lines.append(f"        await asyncio.sleep({start - elapsed:.3f})")
            elapsed = start + step.get("seconds", 0)
            if step["type"] == "hold":
                lines.append(f"        await io.hold({step['key']!r}, {step['seconds']!r})")
            elif step["type"] in ("key_down", "key_up"):
                lines.append(f"        await io.{step['type']}({step['key']!r})")
            elif step["type"] == "relative":
                lines.append(f"        await io.move_relative({step['dx']!r}, {step['dy']!r})")
            else:
                lines.append(f"        await play_demo_step(game, {step!r})")
        return "\n".join([*lines, "    finally:", "        await io.release()", ""])

    def export(self, name):
        path = self.data_dir / "agent-skills" / "macros" / f"{safe_name(name)}.json"
        sequence = self.sequence()
        macro = {"version": 1, "name": name, **sequence}
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(macro, ensure_ascii=False, indent=2), "utf-8")
        return {"sequence": sequence, "python": self.python(), "macro": str(path)}


async def play_demo_step(game, step):
    kind = step["type"]
    io = game.browser.input
    if kind not in DEMO_TYPES:
        raise ValueError("示范中有未知动作")
    if kind == "checkpoint":
        game.ctx.log(f"示范检查点 · {step['label']}")
        await game.capture_evidence(f"demo_{time.time_ns()}", fresh=True)
        return
    duration = float(step.get("seconds", 0))
    if not 0 <= duration <= 3600:
        raise ValueError("示范时长越界")
    if kind == "hold":
        return await io.hold(step["key"], duration)
    if kind == "key_down":
        return await io.key_down(step["key"])
    if kind == "key_up":
        return await io.key_up(step["key"])
    if kind == "relative":
        return await io.move_relative(step["dx"], step["dy"])
    page = game.browser.page
    bounds = await page.locator("#gameVideo video").first.bounding_box(timeout=1500)
    if not bounds:
        raise ValueError("游戏画面不可用")

    async def move(x, y):
        if not 0 <= x <= 1 or not 0 <= y <= 1:
            raise ValueError("鼠标位置超出游戏画面")
        await page.mouse.move(
            bounds["x"] + x * (bounds["width"] - 1), bounds["y"] + y * (bounds["height"] - 1)
        )

    if kind == "drag":
        await move(*step["start"])
    else:
        await move(step["x"], step["y"])
    if kind == "wheel":
        return await page.mouse.wheel(step["dx"], step["dy"])
    if kind == "point":
        return
    button = step["button"]
    if kind == "up":
        return await page.mouse.up(button=button)
    await page.mouse.down(button=button)
    if kind == "down":
        return
    try:
        if kind == "drag":
            ticks = max(1, min(120, round(duration * 30)))
            for i in range(1, ticks + 1):
                await asyncio.sleep(duration / ticks)
                await move(*(a + (b - a) * i / ticks for a, b in zip(step["start"], step["end"])))
        else:
            await asyncio.sleep(duration)
    finally:
        await page.mouse.up(button=button)


async def replay_demo(game, steps):
    if not 1 <= len(steps) <= MAX_EVENTS:
        raise ValueError("示范步骤数量越界")
    origin = time.monotonic()
    try:
        for step in steps:
            at = step["at_ms"] / 1000
            if not 0 <= at <= 3600:
                raise ValueError("示范时间戳越界")
            await asyncio.sleep(max(0, origin + at - time.monotonic()))
            await play_demo_step(game, step)
    finally:
        await game.browser.input.release()
