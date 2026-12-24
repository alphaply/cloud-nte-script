"""Bounded L0 actions. Browser coordinates always come from the game video."""

import asyncio
import math
import time
from typing import Annotated, Literal

from pydantic import Field, field_validator, model_validator

from cloud_nte.game.agent.calibration import CameraCalibration, angle_to_deltas, split_deltas
from cloud_nte.game.agent.model import AgentError, Parameters
from cloud_nte.game.agent.perception import RISK, FrameWatchdog, check_notice, text, visual_delta
from cloud_nte.game.agent.world_map import is_new_pin, map_shift, map_surface
from cloud_nte.game.common.cloud_editor import dismiss_editor, editor_state

from .registry import AutonomyTier, Preview, RiskLevel, ToolResult, ToolSpec
from .sequence import sweep

Unit = Annotated[float, Field(ge=0, le=1)]


class Click(Parameters):
    x: Unit
    y: Unit
    button: Literal["left", "right", "middle"] = "left"
    hold_ms: int = Field(default=60, ge=20, le=1500)
    count: int = Field(default=1, ge=1, le=2)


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
    steps: int = Field(default=16, ge=2, le=48)

    @model_validator(mode="after")
    def distance(self):
        if math.hypot(self.end_x - self.start_x, self.end_y - self.start_y) < 0.025:
            raise ValueError("拖动距离过短，可能变成点击")
        return self


class MovePart(Parameters):
    direction: Literal["w", "a", "s", "d", "wa", "wd", "sa", "sd"]
    duration_ms: int = Field(ge=150, le=6000)
    sprint: bool = False
    jump: bool = Field(default=False, description="按住移动键起跑后短按空格一次，落地前保持移动")
    camera_dx: int = Field(default=0, ge=-240, le=240, description="水平微调像素，与 turn_deg 二选一")
    turn_deg: float = Field(default=0, ge=-90, le=90, description="边走边水平转弯，左负右正，单位度")

    @model_validator(mode="after")
    def one_turn_unit(self):
        if self.camera_dx and self.turn_deg:
            raise ValueError("转弯请只选角度或像素")
        return self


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


class WalkPoint(Parameters):
    x: Unit = Field(description="最近一处可走落脚点的全图横坐标，左0右1")
    y: Unit = Field(description="落脚点在地面上的全图纵坐标，上0下1。楼梯选最低一级中间")


def point_path(point: WalkPoint, aspect: float) -> Move | None:
    """Approximate one short ground displacement from the default third-person view.

    Keys are camera-relative. Keep that camera fixed so another observation can
    correct the estimate. Never extrapolate a distant ground plane through a wall.
    """
    feet, horizon = 0.84, 0.36
    dx = (point.x - 0.5) * aspect
    dz = (feet - point.y) / (feet - horizon)
    if math.hypot(dx, dz) < 0.065:
        return None
    # Foreshortening grows near the horizon. Cap the stride and re-observe.
    scale = 770 * (feet - horizon) / max(point.y - horizon, 0.29)
    lateral = abs(dx) * scale
    depth = min(abs(dz), 1.4) * scale
    side, forward = "a" if dx < 0 else "d", "s" if dz < 0 else "w"
    # Step clear of the side of a door or railing before advancing. Blend
    # through the diagonal so each key is pressed and released only once.
    shared = min(lateral, depth) * (0.6 if point.y >= 0.58 else 1)
    slices = [
        (side, lateral - shared),
        (forward + side, shared * math.sqrt(2)),
        (forward, depth - shared),
    ]
    keep = [(k, ms) for k, ms in slices if ms >= 125] or [max(slices, key=lambda p: p[1])]
    parts = [MovePart(direction=k, duration_ms=max(150, round(ms))) for k, ms in keep]
    return Move(**parts[0].model_dump(), follow=parts[1:])


async def walk_preview(ctx, args):
    target = crosshair(args.x, args.y)
    target["label"] = "落脚点"
    frame = ctx.hud.frame
    path = point_path(args, frame.width / frame.height)
    if not path:
        return Preview([target], error="落脚点就在脚下，未按键。请选下一处地面或台阶")
    return Preview([target], point=(args.x, args.y))


async def walk_to_point(ctx, args, preview):
    frame = ctx.hud.frame
    path = point_path(args, frame.width / frame.height)
    if not path:
        return ToolResult(False, "落脚点就在脚下，未按键")
    result = await move_direction(ctx, path, preview)
    result.data.update(x=args.x, y=args.y)
    result.summary += "。按新画面核对落脚位置"
    return result


class Camera(Parameters):
    dx: int = Field(ge=-500, le=500)
    dy: int = Field(default=0, ge=-180, le=180)


class CameraAngle(Parameters):
    yaw_deg: float = Field(ge=-180, le=180)
    pitch_deg: float = Field(default=0, ge=-45, le=45)


class Key(Parameters):
    key: Literal[
        "w", "a", "s", "d", "f", "e", "q", "r", "Space", "Tab", "m", "j", "v", "Escape", "F1", "1", "2", "3", "4", "Shift", "Alt"
    ]
    hold_ms: int = Field(default=80, ge=20, le=500)
    modifier: Literal["Shift"] | None = None

    @model_validator(mode="after")
    def check_chord(self):
        if self.modifier and self.key not in {"w", "a", "s", "d", "Space", "e", "q", "r", "f"}:
            raise ValueError("仅可组合游戏内动作键")
        return self


class Wait(Parameters):
    ms: int = Field(ge=200, le=120000)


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
    if (
        ctx.mode == AutonomyTier.AUTO_PLAY and (not ctx.batch_watchdog or ctx.hud.scene == "visual")
    ) or (ctx.hud.scene == "visual" and map_surface(ctx.hud.frame.pixels) == "pin"):
        if map_surface(ctx.hud.frame.pixels) == "pin":
            cancel = .28 <= x <= .45 and .665 <= y <= .72
            close = .73 <= x <= .76 and .21 <= y <= .26
            if not (cancel or close) or args.button != "left" or args.count != 1:
                return Preview(error="创建图钉请点左下取消 (0.365, 0.69)，不要点备注框或确认")
            return Preview([crosshair(x, y)], point=(x, y), cancel_pin=True)
        return Preview([crosshair(x, y)], point=(x, y))
    roi = (min(0.76, max(0, x - 0.12)), min(0.90, max(0, y - 0.05)), 0.24, 0.10)
    target = text(await ctx.game.texts(roi))
    risk = "目标附近检测到敏感操作" if RISK.search(target) else ""
    return Preview([crosshair(x, y)], risk, (x, y), target=target)


async def click_point(ctx, args, preview):
    browser = ctx.game.browser
    if preview.cancel_pin and not await asyncio.to_thread(
        is_new_pin, ctx.game.vision, ctx.hud.frame.pixels
    ):
        return ToolResult(False, "未核实「创建图钉」标题，已保留现有图钉，未点击")
    editor = await editor_state(browser.page)
    if editor:
        if editor != "empty" or not preview.cancel_pin or not await dismiss_editor(browser):
            return ToolResult(False, "云端输入框挡住了游戏，请在画面上方处理，未点击游戏")
        if ctx.on_progress:
            ctx.on_progress("已关闭挡住地图的云端空输入框，正在核对图钉窗口。")
        current = await ctx.next_frame()
        await check_notice(ctx.game)
        FrameWatchdog(ctx).check_control()
        if map_surface(current.pixels) != "pin":
            return ToolResult(True, "已关闭空输入框，图钉窗口已消失，未追加点击", mutated=True)
        if not await asyncio.to_thread(is_new_pin, ctx.game.vision, current.pixels):
            return ToolResult(False, "图钉窗口已变化，未追加点击", mutated=True)
    video = browser.page.locator("#gameVideo video").first
    bounds = await video.bounding_box(timeout=1500)
    if not bounds or bounds["width"] < 2 or bounds["height"] < 2:
        raise AgentError("游戏画面位置无效，未点击")
    browser.input.require_fresh_frame()
    FrameWatchdog(ctx).check_control()
    x = bounds["x"] + args.x * (bounds["width"] - 1)
    y = bounds["y"] + args.y * (bounds["height"] - 1)
    mouse = browser.page.mouse
    await mouse.move(x, y)
    for index in range(args.count):
        if index:
            await asyncio.sleep(0.05)
            FrameWatchdog(ctx).check_control()
            browser.input.require_fresh_frame()
            if await editor_state(browser.page):
                raise AgentError("云端输入框已打开，已中止双击")
        options = {"button": args.button}
        if index:
            options["click_count"] = 2
        try:
            await mouse.down(**options)
            await asyncio.sleep(args.hold_ms / 1000)
        finally:
            await mouse.up(**options)
    data = {"x": args.x, "y": args.y}
    if preview.cancel_pin:
        await asyncio.sleep(.4)
        after = await ctx.next_frame()
        await check_notice(ctx.game)
        data["verified"] = map_surface(after.pixels) == "map"
        if not data["verified"]:
            return ToolResult(False, "已点取消，尚未核实返回地图，勿重复点击", data, mutated=True)
        return ToolResult(True, "已取消创建图钉，已返回大地图。请拖动地图，不要再点原处", data)
    if map_surface(ctx.hud.frame.pixels) == "map":
        data.update(map_click=True, verified=False)
    return ToolResult(True, "已发送点击，请核对新画面", data)


async def scroll_preview(ctx, args):
    shape = crosshair(args.x, args.y)
    shape["label"] = "向下滚动" if args.direction == "down" else "向上滚动"
    return Preview([shape], point=(args.x, args.y))


async def drag_preview(ctx, args):
    start = await click_preview(ctx, Click(x=args.start_x, y=args.start_y))
    end = await click_preview(ctx, Click(x=args.end_x, y=args.end_y))
    if start.error or end.error or start.cancel_pin:
        return Preview(error=start.error or end.error or "请先取消创建图钉，再拖动地图")
    start.shapes[0]["label"] = "拖动起点"
    end.shapes[0]["label"] = "拖动终点"
    return Preview(
        start.shapes + end.shapes,
        start.risk or end.risk,
        start.point,
        target=start.target + "\n" + end.target,
    )


async def gesture_result(ctx, summary, *, panning=False):
    # Scroll and drag intentionally change the list under the pointer. Do not
    # classify that as a surprise transition halfway through a gesture.
    after = await ctx.next_frame()
    await check_notice(ctx.game)
    delta = round(visual_delta(ctx.hud.frame, after), 3)
    if panning and map_surface(after.pixels) == "map":
        shift = await asyncio.to_thread(map_shift, ctx.hud.frame.pixels, after.pixels)
        if shift is not None:
            dx, dy = shift
            moved = max(abs(dx), abs(dy)) >= .008
            hint = (
                f"地图内容横移 {dx:+.1%}，纵移 {dy:+.1%}（右、下为正），请按新图定位"
                if moved else "地图基本未动，请换到空白处起拖或检查地图边界"
            )
            return ToolResult(
                True, hint, dict(visual_delta=delta, map_shift=shift, verified=moved)
            )
        return ToolResult(
            True, "已拖动地图，未找到足够的共同地标，按新图核对位置",
            dict(visual_delta=delta, verified=False),
        )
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
    if args.steps == 16:
        await ctx.game.drag(start, end, settle=0.42)
    else:
        browser = ctx.game.browser
        bounds = await browser.page.locator("#gameVideo video").first.bounding_box(timeout=1500)
        if not bounds or min(bounds["width"], bounds["height"]) < 2:
            raise AgentError("游戏画面位置无效，未拖动")
        browser.input.require_fresh_frame()
        mouse = browser.page.mouse
        await mouse.move(bounds["x"] + bounds["width"] * start[0],
                         bounds["y"] + bounds["height"] * start[1])
        try:
            await mouse.down()
            await mouse.move(bounds["x"] + bounds["width"] * end[0],
                             bounds["y"] + bounds["height"] * end[1], steps=args.steps)
            await asyncio.sleep(0.1)
        finally:
            await mouse.up()
        await asyncio.sleep(0.2)
    return await gesture_result(
        ctx, "已拖动并松开鼠标", panning=map_surface(ctx.hud.frame.pixels) == "map"
    )


async def move_direction(ctx, args, preview):
    io = ctx.game.browser.input
    parts = [args, *args.follow]
    held = []
    total_dx = 0
    jumps = 0
    calibration = CameraCalibration.load(getattr(ctx.control, "data_dir", None))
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
            if part.jump:
                start = time.monotonic()
                await asyncio.sleep(min(0.13, duration / 3))
                await io.hold("Space", 0.06)
                jumps += 1
                duration = max(0, duration - (time.monotonic() - start))
            dx = part.camera_dx or round(part.turn_deg * calibration.px_per_deg_yaw)
            if not dx:
                await asyncio.sleep(duration)
                continue
            sent, _ = await sweep(io, dx, 0, max(duration, 0.01))
            total_dx += sent
    finally:
        await io.release()
    turn = f"，鼠标水平位移 {total_dx:+d} 像素" if total_dx else ""
    jumped = f"，移动中按空格 {jumps} 次" if jumps else ""
    route = " → ".join(p.direction.upper() for p in parts)
    elapsed = sum(p.duration_ms for p in parts)
    return ToolResult(
        True,
        f"已按 {route} {elapsed} ms{jumped}{turn}，按键已释放",
        dict(
            direction=args.direction, duration_ms=elapsed, camera_dx=total_dx, segments=len(parts),
            **({"jumps": jumps} if jumps else {}),
        ),
    )


async def _turn(ctx, deltas):
    x = y = 0
    start = time.monotonic()
    for i, (dx, dy) in enumerate(deltas):
        if i:
            await asyncio.sleep(max(0, start + i * 0.024 - time.monotonic()))
        await ctx.game.browser.input.move_relative(dx, dy)
        x += dx
        y += dy
    return ToolResult(
        True,
        f"已移动鼠标（水平 {x:+d} 像素，垂直 {y:+d} 像素），实际朝向请看新画面",
        dict(segments=len(deltas), dx=x, dy=y),
    )


async def turn_camera(ctx, args, preview):
    return await _turn(ctx, split_deltas(args.dx, args.dy, 15))


async def turn_camera_angle(ctx, args, preview):
    calibration = CameraCalibration.load(getattr(ctx.control, "data_dir", None))
    deltas = angle_to_deltas(args.yaw_deg, args.pitch_deg, calibration, max_step_px=24)
    return await _turn(ctx, deltas)


async def key_preview(ctx, args):
    safe = not args.modifier and (ctx.hud.scene, args.key) in {("dialogue", "Space"), ("talk", "f"), ("world", "m")}
    return Preview(safe=safe)


async def press_key(ctx, args, preview):
    io = ctx.game.browser.input
    if not args.modifier:
        await io.hold(args.key, args.hold_ms / 1000)
        return ToolResult(True, "已短按 " + args.key)
    try:
        await io.key_down(args.modifier)
        await io.hold(args.key, args.hold_ms / 1000)
    finally:
        await io.release()
    return ToolResult(True, f"已短按 {args.modifier}+{args.key}")


async def wait_ms(ctx, args, preview):
    await FrameWatchdog(ctx).guard(lambda: asyncio.sleep(args.ms / 1000))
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
            "列表 down 下翻、up 上翻。大地图滚轮只缩放，平移请用 drag",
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
            "大地图平移首选，按住左键从空白处拖动，看右上方就向左下拖。也可拖列表翻页",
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
            "walk_to_point",
            "L0",
            "仅近距离最后一步微调。用全图地面坐标估算短按方向键，不点击。连续行走用 move_direction 或 follow_route",
            WalkPoint,
            walk_to_point,
            mutated=True,
            scenes=navigation,
            preview=walk_preview,
        )
    )
    registry.register(
        ToolSpec(
            "move_direction",
            "L0",
            "连续走完可见路段，直路通常 3000–6000 毫秒。turn_deg 边走边转，jump 边走边跳。follow 连走多段保持共同按键，总长最多6秒",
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
            "微调镜头。dx、dy 单位为像素，向右、向下为正。按新画面判断实际转角",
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
            "按角度（度）大幅转向、转身。按本机校准分段转动，右转、下俯为正",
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
            "短按游戏键。F1 探索指南、Escape 手机、m 地图、j 任务、v 按任务提示、f 交互、Space 跳跃或对白，支持 1–4、e/q/r、Shift、Tab、Alt",
            Key,
            press_key,
            RiskLevel.MODERATE,
            True,
            preview=key_preview,
        )
    )
    registry.register(ToolSpec("wait_ms", "L0", "原地等待 200–120000 毫秒，等待期间不调用模型", Wait, wait_ms))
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
