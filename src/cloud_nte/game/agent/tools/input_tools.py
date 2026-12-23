"""Bounded L0 actions. Browser coordinates always come from the game video."""

import asyncio
import math
import time
from typing import Annotated, Literal

from pydantic import Field, field_validator

from cloud_nte.game.agent.calibration import CameraCalibration, angle_to_deltas, split_deltas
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
    camera_dx: int = Field(default=0, ge=-240, le=240, description="行进中水平转镜头，向右为正")


class Camera(Parameters):
    dx: int = Field(ge=-500, le=500)
    dy: int = Field(ge=-180, le=180)


class CameraAngle(Parameters):
    yaw_deg: float = Field(ge=-180, le=180)
    pitch_deg: float = Field(default=0, ge=-45, le=45)


class Key(Parameters):
    key: Literal[
        "f", "e", "q", "r", "Space", "Tab", "m", "Escape", "F1", "1", "2", "3", "4", "Shift", "Alt"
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
    sent = 0
    try:
        if args.sprint:
            await io.key_down("Shift")
        for key in args.direction:
            await io.key_down(key)
        duration = args.duration_ms / 1000
        if args.camera_dx:
            # Keep the movement keys down across the turn. Use absolute time
            # so page latency cannot add a full delay to every mouse event.
            start = time.monotonic()
            count = min(abs(args.camera_dx), math.ceil(duration * 40))
            for i in range(1, count + 1):
                if time.monotonic() >= start + duration:
                    break
                target = round(i * args.camera_dx / count)
                await io.move_relative(target - sent, 0)
                sent = target
                await asyncio.sleep(max(0, start + duration * i / count - time.monotonic()))
        else:
            await asyncio.sleep(duration)
    finally:
        await io.release()
    turn = f"，镜头水平位移 {sent:+d}" if sent else ""
    return ToolResult(
        True,
        f"已按 {args.direction.upper()} {args.duration_ms} ms{turn}，按键已释放",
        dict(direction=args.direction, duration_ms=args.duration_ms, camera_dx=sent),
    )


async def _turn(ctx, deltas):
    x = y = 0
    for i, (dx, dy) in enumerate(deltas):
        if i:
            await asyncio.sleep(0.024)
        await ctx.game.browser.input.move_relative(dx, dy)
        x += dx
        y += dy
    return ToolResult(
        True,
        f"已发送镜头位移（水平 {x:+d}，垂直 {y:+d}），请核对朝向",
        dict(segments=len(deltas), dx=x, dy=y),
    )


async def turn_camera(ctx, args, preview):
    return await _turn(ctx, split_deltas(args.dx, args.dy, 15))


async def turn_camera_angle(ctx, args, preview):
    calibration = CameraCalibration.load(getattr(ctx.control, "data_dir", None))
    deltas = angle_to_deltas(args.yaw_deg, args.pitch_deg, calibration, max_step_px=24)
    return await _turn(ctx, deltas)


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
            "一次连续移动 150–3000 毫秒，可同时用 camera_dx 微调方向。直路优先走完整一段",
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
            "微调镜头。dx、dy 为鼠标相对位移，右下为正。没有标注角度时用此工具",
            Camera,
            turn_camera,
            mutated=True,
            scenes=navigation,
        )
    )
    registry.register(
        ToolSpec(
            "turn_camera_angle",
            "L0",
            "仅用于指定角度（度、°）的转向。按本机校准分段转动，右转、下俯为正",
            CameraAngle,
            turn_camera_angle,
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
