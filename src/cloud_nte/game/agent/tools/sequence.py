"""Timed keyboard/mouse events with a single, cancellable owner for held keys."""

import asyncio
import math
import re
import time
from typing import Literal

from pydantic import Field, model_validator

from cloud_nte.game.agent.model import Parameters
from cloud_nte.game.agent.perception import FrameWatchdog

from .registry import RiskLevel, ToolResult, ToolSpec


class KeyChange(Parameters):
    action: Literal["key_down", "key_up"]
    key: Literal["w", "a", "s", "d", "Shift", "Space"]


class Tap(Parameters):
    action: Literal["press_key"]
    key: Literal["Space", "f", "e", "q", "r", "1", "2", "3", "4"]
    ms: int = Field(default=80, ge=20, le=500)


class Sleep(Parameters):
    action: Literal["sleep", "wait"]
    ms: int = Field(ge=10, le=12000)


class Sweep(Parameters):
    action: Literal["turn_camera"]
    dx: int = Field(ge=-1000, le=1000, description="水平位移像素，右为正")
    dy: int = Field(default=0, ge=-180, le=180, description="垂直位移像素，下为正")
    ms: int = Field(ge=100, le=6000)


class Sequence(Parameters):
    events: list[KeyChange | Tap | Sleep | Sweep] = Field(min_length=2, max_length=24)

    @model_validator(mode="after")
    def check_timeline(self):
        held = set()
        total = 0
        for step in self.events:
            if isinstance(step, Tap) and step.key in held:
                raise ValueError("不能短按已按住的键")
            if not isinstance(step, KeyChange):
                total += step.ms
            elif step.action == "key_up":
                if step.key not in held:
                    raise ValueError("不能松开未按下的键")
                held.remove(step.key)
            else:
                if step.key in held:
                    raise ValueError("按键已按住")
                held.add(step.key)
                if {"a", "d"} <= held or {"w", "s"} <= held:
                    raise ValueError("不能同时向相反方向移动")
        if not 10 <= total <= 12000:
            raise ValueError("连续操作的等待和转向时间合计须在 10–12000 毫秒之间")
        return self


async def sweep(io, dx, dy, duration):
    """Interpolate on a monotonic clock so late browser frames don't stack delays."""
    start = time.monotonic()
    count = max(1, min(math.ceil(duration * 40), max(abs(dx), abs(dy))))
    sent_x = sent_y = i = 0
    while i < count:
        i = min(count, max(i + 1, int((time.monotonic() - start) * count / duration) + 1))
        x, y = round(dx * i / count), round(dy * i / count)
        if (x, y) != (sent_x, sent_y):
            await io.move_relative(x - sent_x, y - sent_y)
            sent_x, sent_y = x, y
        await asyncio.sleep(max(0, start + duration * i / count - time.monotonic()))
    return sent_x, sent_y


async def run_sequence(ctx, args, preview):
    io = ctx.game.browser.input
    guard = FrameWatchdog(ctx)
    start = time.monotonic()
    try:
        for step in args.events:
            guard.check_control()
            if isinstance(step, Sleep):
                await asyncio.sleep(step.ms / 1000)
            elif isinstance(step, Tap):
                await io.hold(step.key, step.ms / 1000)
            elif isinstance(step, Sweep):
                await sweep(io, step.dx, step.dy, step.ms / 1000)
            elif step.action == "key_down":
                await io.key_down(step.key)
            else:
                await io.key_up(step.key)
    finally:
        await io.release()
    elapsed = round((time.monotonic() - start) * 1000)
    return ToolResult(
        True, f"已连续执行 {len(args.events)} 个键鼠事件，共 {elapsed} ms，已松键",
        dict(duration_ms=elapsed, events=len(args.events)),
    )


_HOLD = re.compile(
    r"(?:请|帮我)?(?:一直|持续)?(?:按住|长按)(shift\+?)?(wa|wd|sa|sd|w|a|s|d)(?:键)?"
    r"(?:不松(?:开|手)?|别松开|直到我(?:说|叫|喊)?停(?:止)?|等我(?:说|叫|喊)停)?"
)


def held_keys(goal):
    """Only a complete operator command can request an unbounded key hold."""
    match = _HOLD.fullmatch(re.sub(r"[\s，,。！!]+", "", goal.lower()))
    if not match:
        return ()
    return (("Shift",) if match[1] else ()) + tuple(match[2])


def stop_command(text):
    return bool(re.fullmatch(
        r"(?:请)?(?:停|停下|停止|停止移动|松手|松开(?:全部按键|按键|方向键|[wasd]+键?)?|stop)[！!。]?",
        "".join(text.lower().split()),
    ))


def register(registry):
    registry.register(
        ToolSpec(
            "run_input_sequence", "L0",
            "本地执行 key_down、sleep 或 wait、turn_camera、key_up。方向键可和 Shift、Space 组合，等待与转向时保持按键，最多12秒，结束松键",
            Sequence, run_sequence, RiskLevel.MODERATE, True, ("world", "visual"),
        )
    )
