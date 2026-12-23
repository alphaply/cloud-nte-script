"""Bounded L0 actions. Browser coordinates always come from the game video."""

import asyncio
import math
import time
from typing import Annotated, Literal

from pydantic import Field, field_validator, model_validator

from cloud_nte.game.agent.calibration import CameraCalibration, angle_to_deltas, split_deltas
from cloud_nte.game.agent.model import AgentError, Parameters
from cloud_nte.game.agent.perception import RISK, check_notice, text, visual_delta

from .registry import AutonomyTier, Preview, RiskLevel, ToolResult, ToolSpec

Unit = Annotated[float, Field(ge=0, le=1)]


class Click(Parameters):
    x: Unit
    y: Unit
    button: Literal["left", "right", "middle"] = "left"
    hold_ms: int = Field(default=60, ge=20, le=500)


class Scroll(Parameters):
    direction: Literal["up", "down"]
    notches: int = Field(default=3, ge=1, le=8)
    x: Unit = 0.53
    y: Unit = 0.59


class Drag(Parameters):
    start_x: Unit
    start_y: Unit
    end_x: Unit
    end_y: Unit

    @model_validator(mode="after")
    def distance(self):
        if math.hypot(self.end_x - self.start_x, self.end_y - self.start_y) < 0.025:
            raise ValueError("拖动距离过短，可能变成点击")
        return self


class MovePart(Parameters):
    direction: Literal["w", "a", "s", "d", "wa", "wd", "sa", "sd"]
    duration_ms: int = Field(ge=150, le=3000)
    sprint: bool = False
    camera_dx: int = Field(default=0, ge=-240, le=240, description="行进中水平转镜头，向右为正")


class Move(MovePart):
    follow: list[MovePart] = Field(
        default_factory=list,
        max_length=3,
        description="可见短路线的后续路段，最多共 6 秒。相邻路段保持共同按键",
    )

    @model_validator(mode="after")
    def path_duration(self):
        if self.duration_ms + sum(part.duration_ms for part in self.follow) > 6000:
            raise ValueError("一次连续路线最长 6 秒")
        return self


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
    if ctx.mode == AutonomyTier.AUTO_PLAY and (not ctx.batch_watchdog or ctx.hud.scene == "visual"):
        return Preview([crosshair(x, y)], point=(x, y))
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


async def scroll_preview(ctx, args):
    shape = crosshair(args.x, args.y)
    shape["label"] = "向下滚动" if args.direction == "down" else "向上滚动"
    return Preview([shape], point=(args.x, args.y))


async def drag_preview(ctx, args):
    start = await click_preview(ctx, Click(x=args.start_x, y=args.start_y))
    end = await click_preview(ctx, Click(x=args.end_x, y=args.end_y))
    start.shapes[0]["label"] = "拖动起点"
    end.shapes[0]["label"] = "拖动终点"
    return Preview(
        start.shapes + end.shapes,
        start.risk or end.risk,
        start.point,
        target=start.target + "\n" + end.target,
    )


async def gesture_result(ctx, summary):
    # Scroll and drag intentionally change the list under the pointer. Do not
    # classify that as a surprise transition halfway through a gesture.
    after = await ctx.next_frame()
    await check_notice(ctx.game)
    delta = round(visual_delta(ctx.hud.frame, after), 3)
    hint = "画面已变化，请核对新图" if delta >= 1 else "画面变化很小，请检查是否到达边界或换用拖动"
    return ToolResult(True, f"{summary}，{hint}", {"visual_delta": delta})


def pointer(ctx, x, y):
    # VisualGame multiplies positions by the full width and height.
    frame = ctx.hud.frame
    return min(x, 1 - 1 / frame.width), min(y, 1 - 1 / frame.height)


async def scroll(ctx, args, preview):
    dy = args.notches * (120 if args.direction == "down" else -120)
    x, y = pointer(ctx, args.x, args.y)
    await ctx.game.scroll(dy, x=x, y=y, settle=0.42)
    return await gesture_result(ctx, f"{preview.shapes[0]['label']} {args.notches} 格")


async def drag(ctx, args, preview):
    start = pointer(ctx, args.start_x, args.start_y)
    end = pointer(ctx, args.end_x, args.end_y)
    await ctx.game.drag(start, end, settle=0.42)
    return await gesture_result(ctx, "已拖动并松开鼠标")


async def move_direction(ctx, args, preview):
    io = ctx.game.browser.input
    parts = [args, *args.follow]
    held = []
    total_dx = 0
    try:
        for part in parts:
            # Keep shared keys down across bends. Changing W→WD→W sends
            # one W press and release, even when turning the camera.
            wanted = (["Shift"] if part.sprint else []) + list(part.direction)
            for key in held:
                if key not in wanted:
                    await io.key_up(key)
            for key in wanted:
                if key not in held:
                    await io.key_down(key)
            held = wanted
            duration = part.duration_ms / 1000
            if not part.camera_dx:
                await asyncio.sleep(duration)
                continue
            # Keep the movement keys down across the turn. Use absolute time
            # so page latency cannot add a full delay to every mouse event.
            start = time.monotonic()
            sent = 0
            count = min(abs(part.camera_dx), math.ceil(duration * 40))
            for i in range(1, count + 1):
                if time.monotonic() >= start + duration:
                    break
                target = round(i * part.camera_dx / count)
                await io.move_relative(target - sent, 0)
                sent = target
                await asyncio.sleep(max(0, start + duration * i / count - time.monotonic()))
            total_dx += sent
    finally:
        await io.release()
    turn = f"，镜头水平位移 {total_dx:+d}" if total_dx else ""
    route = " → ".join(p.direction.upper() for p in parts)
    elapsed = sum(p.duration_ms for p in parts)
    return ToolResult(
        True,
        f"已按 {route} {elapsed} ms{turn}，按键已释放",
        dict(
            direction=args.direction, duration_ms=elapsed, camera_dx=total_dx, segments=len(parts)
        ),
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
    navigation = ("world", "talk", "visual")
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
            "scroll",
            "L0",
            "在列表内容区或地图上滚动鼠标滚轮。down 向下翻页，up 向上。不要点击滚动条",
            Scroll,
            scroll,
            RiskLevel.MODERATE,
            True,
            ("menu", "unknown", "world", "visual"),
            preview=scroll_preview,
        )
    )
    registry.register(
        ToolSpec(
            "drag",
            "L0",
            "在列表或地图空白处按住左键连续拖动。向上拖看下方内容，避开按钮",
            Drag,
            drag,
            RiskLevel.MODERATE,
            True,
            ("menu", "unknown", "visual"),
            preview=drag_preview,
        )
    )
    registry.register(
        ToolSpec(
            "move_direction",
            "L0",
            "每段移动 150–3000 毫秒，可同时转镜头、冲刺。用 follow 连贯经过小弯道，到路口停下看图",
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
            "短按游戏键。F1 探索指南、Escape 手机、m 地图、f 交互、Space 跳跃或对白，支持 1–4、e/q/r、Shift、Tab、Alt",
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
            "在明确的输入框插入单行文字，不提交",
            TypeText,
            type_text,
            RiskLevel.CONFIRM,
            True,
            ("input",),
        )
    )
