"""Read data-only console recordings, never arbitrary inspection actions or Python."""

import asyncio
import json
import time
from pathlib import Path
from typing import Literal

from pydantic import Field, TypeAdapter, field_validator

from cloud_nte.game.agent.model import Parameters
from cloud_nte.game.agent.perception import FrameWatchdog
from cloud_nte.game.inspection.demo_recorder import play_demo_step
from cloud_nte.game.inspection.presets import load_presets
from cloud_nte.game.inspection.studio_tools import safe_name

from .input_tools import Unit
from .registry import Preview, ToolResult


class RecordedSkill(Parameters):
    name: str

    @field_validator("name")
    @classmethod
    def validate_name(cls, value):
        return safe_name(value)


class Timed(Parameters):
    at_ms: int | None = Field(default=None, ge=0, le=120_000)
    seconds: float = Field(default=0, ge=0, le=5)


class KeyEvent(Timed):
    type: Literal["key", "hold", "key_down", "key_up"]
    key: Literal[
        "w",
        "a",
        "s",
        "d",
        "Shift",
        "Space",
        "Tab",
        "Escape",
        "e",
        "f",
        "q",
        "r",
        "m",
        "1",
        "2",
        "3",
        "4",
    ]

    @field_validator("key", mode="before")
    @classmethod
    def physical_key(cls, value):
        # GameStage records KeyboardEvent.code, while hand-written presets use Playwright keys.
        if not isinstance(value, str):
            raise ValueError("示范键名无效")
        if value in {"ShiftLeft", "ShiftRight"}:
            return "Shift"
        if value.startswith("Key") and len(value) == 4:
            return value[-1].lower()
        if value.startswith("Digit") and len(value) == 6:
            return value[-1]
        return value


class PointerEvent(Timed):
    type: Literal["click", "down", "point", "up"]
    x: Unit
    y: Unit
    button: Literal["left", "right", "middle"] = "left"


class Drag(Timed):
    type: Literal["drag"]
    start: list[Unit] = Field(min_length=2, max_length=2)
    end: list[Unit] = Field(min_length=2, max_length=2)
    button: Literal["left", "right", "middle"] = "left"


class Relative(Timed):
    type: Literal["relative"]
    dx: float = Field(ge=-1500, le=1500)
    dy: float = Field(ge=-1500, le=1500)


class Wheel(Relative):
    type: Literal["wheel"]
    x: Unit
    y: Unit


class Pause(Timed):
    type: Literal["wait", "checkpoint"]
    label: str = Field(default="检查点", max_length=80)


_EVENT = TypeAdapter(KeyEvent | PointerEvent | Drag | Relative | Wheel | Pause)


def _load(data_dir, name):
    root = Path(data_dir).resolve()
    for folder in ("agent-skills/macros", "demos"):
        path = root / folder / f"{safe_name(name)}.json"
        if path.resolve() != path:
            raise ValueError("禁止符号链接")
        if path.is_file():
            if path.stat().st_size > 256 * 1024:
                raise ValueError("示范过大")
            return json.loads(path.read_bytes())
    output = root / "game-inspection"
    path = output / "custom-presets.json"
    if path.resolve() != path:
        raise ValueError("禁止符号链接")
    return load_presets(output)["自定义"][name]


def _validated(data_dir, name):
    raw = _load(data_dir, name)
    if (
        isinstance(raw, list)
        and len(raw) == 1
        and isinstance(raw[0], dict)
        and raw[0].get("type") == "sequence"
    ):
        raw = raw[0]
    if isinstance(raw, dict) and raw.get("type", "sequence") == "sequence":
        raw = raw["steps"]
    if not isinstance(raw, list) or not 1 <= len(raw) <= 512:
        raise ValueError("示范长度无效")
    steps = []
    held = {}
    end = 0
    for item in raw:
        step = _EVENT.validate_python(item).model_dump()
        if step["type"] == "key":
            step.update(type="hold", seconds=0.08)
        if step["at_ms"] is None:
            step["at_ms"] = end
        if step["at_ms"] < end:
            raise ValueError("示范时间戳重叠")
        end = step["at_ms"] + round(1000 * step["seconds"])
        if end > 120_000:
            raise ValueError("示范时间过长")
        # Raw chord edges must be balanced and cannot bypass the five-second hold limit.
        button = step.get("key") or step.get("button")
        if step["type"] in {"up", "key_up"}:
            if button not in held or end - held.pop(button) > 5000:
                raise ValueError("示范松键不匹配或按住过久")
        elif step["type"] in {"down", "key_down", "click", "hold", "drag"}:
            if button in held:
                raise ValueError("示范按键重复")
            if step["type"] in {"down", "key_down"}:
                held[button] = step["at_ms"]
        steps.append(step)
    if held:
        raise ValueError("示范未释放全部按键")
    return steps


async def recording_preview(ctx, args):
    try:
        steps = await asyncio.to_thread(_validated, ctx.control.data_dir, args.name)
    except (OSError, ValueError, TypeError, KeyError, RecursionError, RuntimeError):
        return Preview(error="未找到安全有效的示范或预设，未执行")
    # Bind approval to every validated event. Never reopen a file after verification.
    return Preview(target=json.dumps(steps, sort_keys=True))


async def replay_recorded_skill(ctx, args, preview):
    steps = json.loads(preview.target)
    watchdog = FrameWatchdog(ctx)
    start = time.monotonic()
    try:
        for step in steps:
            await asyncio.sleep(max(0, start + step["at_ms"] / 1000 - time.monotonic()))
            watchdog.check_control()
            if step["type"] == "wait":
                await asyncio.sleep(step["seconds"])
            else:
                await play_demo_step(ctx.game, step)
    finally:
        await ctx.game.browser.input.release()
    return ToolResult(
        True, "示范输入已发送，请核对结果", dict(name=args.name, executed_count=len(steps))
    )
