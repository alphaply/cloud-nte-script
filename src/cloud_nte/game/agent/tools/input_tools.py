"""Bounded L0 actions. Browser coordinates always come from the game video."""

import asyncio
import math
from typing import Annotated, Literal

from pydantic import Field, field_validator

from cloud_nte.game.agent.model import AgentError, Parameters
from cloud_nte.game.agent.perception import RISK, text

from .registry import Preview, RiskLevel, ToolResult, ToolSpec

Unit = Annotated[float, Field(ge=0, le=1)]


class Click(Parameters):
    x: Unit
    y: Unit
    button: Literal["left", "right", "middle"] = "left"
    hold_ms: int = Field(default=60, ge=20, le=500)


class Move(Parameters):
    direction: Literal["w", "a", "s", "d", "wa", "wd", "sa", "sd"]
    duration_ms: int = Field(ge=150, le=3000)
    sprint: bool = False


class Camera(Parameters):
    dx: int = Field(ge=-500, le=500)
    dy: int = Field(ge=-180, le=180)


class Key(Parameters):
    key: Literal[
        "f", "e", "q", "r", "Space", "Tab", "m", "Escape", "1", "2", "3", "4", "Shift", "Alt"
    ]
    hold_ms: int = Field(default=80, ge=20, le=500)


class Wait(Parameters):
    ms: int = Field(ge=200, le=5000)


class TypeText(Parameters):
    text: str = Field(min_length=1, max_length=120, pattern=r"\S")

    @field_validator("text")
    @classmethod
    def printable(cls, value):
        if not value.isprintable():
            raise ValueError("只接受单行普通文本")
        return value


def crosshair(x, y):
    return {"box": [x - 0.012, y - 0.021, 0.024, 0.042], "label": "点击", "crosshair": True}


async def click_preview(ctx, args):
    x, y = args.x, args.y
    roi = (min(0.76, max(0, x - 0.12)), min(0.90, max(0, y - 0.05)), 0.24, 0.10)
    target = text(await ctx.game.texts(roi))
    risk = "目标附近检测到敏感操作" if RISK.search(target) else ""
    return Preview([crosshair(x, y)], risk, (x, y), target=target)


async def click_point(ctx, args, preview):
    browser = ctx.game.browser
    video = browser.page.locator("#gameVideo video").first
    bounds = await video.bounding_box(timeout=1500)
    if not bounds or bounds["width"] < 2 or bounds["height"] < 2:
        raise AgentError("游戏画面位置无效，未点击")
    ctx.check_age()
    browser.input.require_fresh_frame()
    x = bounds["x"] + args.x * (bounds["width"] - 1)
    y = bounds["y"] + args.y * (bounds["height"] - 1)
    mouse = browser.page.mouse
    await mouse.move(x, y)
    try:
        await mouse.down(button=args.button)
        await asyncio.sleep(args.hold_ms / 1000)
    finally:
        await mouse.up(button=args.button)
    return ToolResult(True, "已发送点击，请核对新画面", {"x": args.x, "y": args.y})


async def move_direction(ctx, args, preview):
    io = ctx.game.browser.input
    try:
        if args.sprint:
            await io.key_down("Shift")
        for key in args.direction:
            await io.key_down(key)
        await asyncio.sleep(args.duration_ms / 1000)
    finally:
        await io.release()
    return ToolResult(True, "已结束连续移动并释放按键")


async def turn_camera(ctx, args, preview):
    count = max(1, math.ceil(max(abs(args.dx), abs(args.dy)) / 60))
    x = y = 0
    for step in range(1, count + 1):
        nx, ny = round(args.dx * step / count), round(args.dy * step / count)
        await ctx.game.browser.input.move_relative(nx - x, ny - y)
        x, y = nx, ny
        if step < count:
            await asyncio.sleep(0.024)
    return ToolResult(True, "镜头位移已发送", {"segments": count})


async def key_preview(ctx, args):
    safe = (ctx.hud.scene, args.key) in {("dialogue", "Space"), ("talk", "f"), ("world", "m")}
    return Preview(safe=safe)


async def press_key(ctx, args, preview):
    await ctx.game.browser.input.hold(args.key, args.hold_ms / 1000)
    return ToolResult(True, "已短按 " + args.key)


async def wait_ms(ctx, args, preview):
    await asyncio.sleep(args.ms / 1000)
    return ToolResult(True, "等待结束")


async def type_text(ctx, args, preview):
    if not ctx.hud.input_ready:
        return ToolResult(False, "没有可核对的输入框")
    await ctx.game.browser.input.command({"type": "text", "text": args.text})
    return ToolResult(True, "已插入文字，未提交")


def register(registry):
    navigation = ("world", "talk")
    registry.register(
        ToolSpec(
            "click_point",
            "L0",
            "归一化坐标点击游戏画面",
            Click,
            click_point,
            RiskLevel.MODERATE,
            True,
            preview=click_preview,
        )
    )
    registry.register(
        ToolSpec(
            "move_direction",
            "L0",
            "按方向连续移动一段，可疾跑",
            Move,
            move_direction,
            mutated=True,
            scenes=navigation,
        )
    )
    registry.register(
        ToolSpec(
            "turn_camera",
            "L0",
            "分段转镜头，右下为正",
            Camera,
            turn_camera,
            mutated=True,
            scenes=navigation,
        )
    )
    registry.register(
        ToolSpec(
            "press_key",
            "L0",
            "短按游戏键；对话提示按 f，普通对白按 Space",
            Key,
            press_key,
            RiskLevel.MODERATE,
            True,
            preview=key_preview,
        )
    )
    registry.register(ToolSpec("wait_ms", "L0", "原地等待，不发送输入", Wait, wait_ms))
    registry.register(
        ToolSpec(
            "type_text",
            "L0",
            "经批准在明确的输入框插入单行文字",
            TypeText,
            type_text,
            RiskLevel.CONFIRM,
            True,
            ("input",),
        )
    )
