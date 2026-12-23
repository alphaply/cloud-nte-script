"""Frame-local L1 observations; click_text is a gated mutation, not an OCR read."""

import asyncio
import re
from typing import Literal

import cv2
from pydantic import Field, field_validator

from cloud_nte.game.agent.model import Parameters
from cloud_nte.game.agent.perception import (
    DIALOGUE_BODY,
    DIALOGUE_OPTIONS,
    DIALOGUE_SKIP,
    INTERACTION,
    RISK,
    check_notice,
    encode_jpeg,
    mask_private,
    text,
    visual_delta,
    world_hud,
)
from cloud_nte.game.agent.som import MAX_MARKS, build_som_map, public_ocr
from cloud_nte.game.common.navigation import map_reward_cost, weekly_tracking_allowance
from cloud_nte.game.common.visual import GUIDE_TITLE, low_cpu, normalized_text
from cloud_nte.game.inspection.pause import PHONE_REGION

from .collab_tools import Highlight
from .input_tools import Click, Unit, click_point, crosshair
from .registry import Hud, Preview, RiskLevel, ToolResult, ToolSpec


def combat_visible(frame, center):
    from cloud_nte.game.combat.combat import domain_counter_tile
    from cloud_nte.game.combat.combat_observer import domain_heading_visible

    return bool(
        re.search(r"剩余敌人数|战斗中|[Ll][Vv][.·:]?\d{1,3}", center)
    ) or domain_heading_visible(domain_counter_tile(frame))


def guide_body(hits):
    """The weekly allowance is a status line, not a claim button.

    Match only that line in the guide's counter band. OCR sometimes splits the
    heading and the number. Keep all other text, including adjacent dialogs.
    """
    band = [h for h in hits if 0.405 <= h.x <= 0.69 and 0.205 <= h.y <= 0.255]
    label = text(sorted(band, key=lambda h: h.x))
    if re.fullmatch(r"本周可?领取奖励次数:?(?:[0-3Oo]/3)?", label):
        return text(h for h in hits if h not in band)
    return text(hits)


MAP_DETAIL = (0.72, 0.04, 0.27, 0.91)


def tracking_panel(hits):
    """Identify the selected map pin on both sides of a tracking action."""
    titles = [
        normalized_text(h.text)
        for h in hits
        if h.score >= 0.9 and h.x >= 0.8 and 0.065 <= h.y <= 0.115
    ]
    if (
        len(titles) == 1
        and map_reward_cost(hits) == 60
        and weekly_tracking_allowance(hits, titles[0], allow_tracked=True) is not None
    ):
        tracked = any(h.y >= 0.81 and normalized_text(h.text) == "取消追踪" for h in hits)
        return titles[0] + (" · 已追踪" if tracked else " · 可追踪")
    return ""


def map_status_label(hit):
    value = normalized_text(hit.text)
    # Crops can cut right through either row. A standalone 领取 still matters.
    return (
        hit.x >= 0.72
        and 0.23 <= hit.y <= 0.41
        and (
            len(value) >= 4
            and any(
                full.startswith(value)
                for full in ("收取奖励消耗", "本周领取奖励次数:", "本周可领取奖励次数:")
            )
            or re.fullmatch(r"本周可?领取奖励次数:?[0-3]/3", value)
        )
    )


def map_body(hits):
    # The center scan ends at x=.80. It can return a clipped prefix such as
    # 本周领取奖. This exemption only runs after reading the entire side panel.
    return text(h for h in hits if not map_status_label(h))


async def scan_hud(game, frame):
    notices = await check_notice(game)
    center_hits = await game.texts((0.20, 0.22, 0.60, 0.56))
    center = text(center_hits)
    prompt_hits = await game.texts(INTERACTION)
    prompt = text(prompt_hits)
    menu = ""
    line = ""
    risk = ""
    input_ready = bool(re.search("请输入|输入内容|输入文字|输入框", center))
    if input_ready:
        scene = "input"
    elif markers := await game.markers("dialog_skip", DIALOGUE_SKIP):
        speaker = text(await game.texts((0.42, 0.70, 0.16, 0.10)))
        body = text(await game.texts(DIALOGUE_BODY))
        line = speaker + "\n" + body
        choices = text(await game.texts(DIALOGUE_OPTIONS))
        scene = "dialogue" if len(markers) == 1 and speaker and body and not choices else "unknown"
        if choices:
            risk = "存在对白分支，请人工选择"
    elif combat_visible(frame, center):
        scene = "combat"
    elif (low_cpu(game) and await asyncio.to_thread(world_hud, game.vision, frame)) or (
        await game.map_ready()
    ):
        scene = "talk" if re.fullmatch(r"[Ff](?:对话|交谈)", prompt) else "world"
    else:
        panel = await game.texts(PHONE_REGION)
        labels = text(panel)
        if any(h.score >= 0.9 and normalized_text(h.text) == "环期赏令" for h in panel):
            scene, menu = "menu", "phone"
            # The right edge of INTERACTION overlaps the phone's 商城 and 活动 icons.
            prompt = text(h for h in prompt_hits if h.x < PHONE_REGION[0])
        elif "探索指南" in text(await game.texts(GUIDE_TITLE)):
            scene, menu = "menu", "guide"
            center = guide_body(center_hits)
        elif re.search("收取奖励消耗|本周可?领取奖励次数|异象巡礼", labels) and (
            title := tracking_panel(await game.texts(MAP_DETAIL))
        ):
            scene, menu = "menu", "map"
            center = map_body(center_hits) + map_body(prompt_hits)
            prompt = title
        else:
            scene = "menu" if re.search("环期赏令|设置|背包|探索指南|菜单", labels) else "unknown"
    match = RISK.search(center + line + prompt + text(notices))
    if match:
        risk = "画面含敏感操作：" + match.group()
    if menu == "guide":
        # Reward quantities and artwork in this strip fluctuate with hover.
        # They still participate in the risk check above.
        prompt = ""
    return Hud(
        scene, frame, line, risk=risk, prompt=prompt[:80], input_ready=input_ready, menu=menu
    )


class Query(Parameters):
    query: str = Field(min_length=1, max_length=60, pattern=r"\S")
    region: list[Unit] | None = Field(
        default=None, min_length=4, max_length=4, description="归一化 [x, y, 宽, 高]"
    )

    @field_validator("region")
    @classmethod
    def bounds(cls, region):
        if region:
            x, y, w, h = region
            if w < 0.005 or h < 0.005 or x + w > 1 or y + h > 1:
                raise ValueError("无效区域")
        return region


async def locate(ctx, args):
    region = tuple(args.region) if args.region else (0, 0, 1, 0.95)
    target = normalized_text(args.query)
    hits = await ctx.game.texts(region)
    # Do not turn OCR into a side channel around the image privacy masks.
    return [
        h
        for h in hits
        if h.score >= 0.8
        and target in normalized_text(h.text)
        and h.y + h.height / 2 < 0.95
        and (h.x - h.width / 2 > 0.23 or h.y + h.height / 2 < 0.79)
    ][:8]


def mark(hit):
    return dict(
        box=[hit.x - hit.width / 2, hit.y - hit.height / 2, hit.width, hit.height],
        label=hit.text[:60],
        score=hit.score,
    )


async def find_text(ctx, args, preview):
    hits = await locate(ctx, args)
    data = [dict(text=h.text[:80], x=h.x, y=h.y, score=h.score) for h in hits]
    return ToolResult(
        bool(data), f"找到 {len(data)} 处匹配", {"hits": data}, [mark(h) for h in hits]
    )


async def click_preview(ctx, args):
    hits = await locate(ctx, args)
    if len(hits) != 1:
        return Preview([mark(h) for h in hits], error="未定位到唯一文字，未点击")
    hit = hits[0]
    risk = "目标文字涉及敏感操作" if RISK.search(normalized_text(hit.text)) else ""
    return Preview(
        [mark(hit), crosshair(hit.x, hit.y)], risk, (hit.x, hit.y), target=normalized_text(hit.text)
    )


async def click_text(ctx, args, preview):
    x, y = preview.point
    return await click_point(ctx, Click(x=x, y=y), preview)


class ClickMark(Parameters):
    mark_id: int = Field(ge=1, le=MAX_MARKS)
    button: Literal["left", "right"] = "left"


async def mark_preview(ctx, args):
    original = ctx.som and ctx.som.lookup(args.mark_id)
    if not original:
        return Preview(error="当前帧没有该视觉编号，未点击")
    target = original
    if ctx.hud.frame is not ctx.som_frame:
        # Never resolve an old id against a different menu after approval or a batch step.
        latest = await asyncio.to_thread(
            build_som_map, ctx.hud.frame.pixels, getattr(ctx.game, "vision", None)
        )
        target = latest.lookup(args.mark_id)
        if (
            not target
            or target.text != original.text
            or target.kind != original.kind
            or any(abs(a - b) > 0.002 for a, b in zip(target.center, original.center))
        ):
            return Preview(error="视觉编号目标已变化，未点击")
    sensitive = RISK.search(target.text) or RISK.search(normalized_text(target.text))
    risk = "编号目标涉及敏感操作" if sensitive else ""
    return Preview(
        [
            dict(box=list(target.box), label=f"[{target.id}] {target.text}"),
            crosshair(*target.center),
        ],
        risk,
        target.center,
        target=target.text,
    )


async def click_mark(ctx, args, preview):
    x, y = preview.point
    return await click_point(ctx, Click(x=x, y=y, button=args.button), preview)


class Zoom(Highlight):
    label: str = Field(default="", max_length=60)


def _inspect(pixels, vision, args):
    masked = mask_private(pixels)
    height, width = masked.shape[:2]
    x, y = round(args.x * width), round(args.y * height)
    w, h = round(args.w * width), round(args.h * height)
    crop = masked[y : y + h, x : x + w].copy()
    if not crop.size:
        return None
    h, w = crop.shape[:2]
    reading = vision.text(crop, keep_scale=True)
    texts = [s[:100] for s, _, _ in public_ocr(reading, width, height, left=x, top=y)][:32]
    if max(w, h) > 768:
        scale = 768 / max(w, h)
        crop = cv2.resize(
            crop, (max(1, round(w * scale)), max(1, round(h * scale))), interpolation=cv2.INTER_AREA
        )
    return encode_jpeg(crop, quality=94), texts, [w, h]


async def zoom_inspect(ctx, args, preview):
    inspected = await asyncio.to_thread(_inspect, ctx.hud.frame.pixels, ctx.game.vision, args)
    if not inspected:
        return ToolResult(False, "放大区域小于一个像素")
    jpeg, texts, size = inspected
    ctx.extra_images.append(jpeg)
    box = [args.x, args.y, args.w, args.h]
    return ToolResult(
        True,
        f"局部高清图供下一步参考，识别 {len(texts)} 处文字",
        dict(box=box, texts=texts, native_size=size),
        [dict(box=box, label=args.label or "高清局部")],
    )


async def read_hud_state(ctx, args, preview):
    if ctx.hud.menu == "map":
        return ToolResult(True, "当前场景：地图 · " + ctx.hud.prompt, ctx.hud.public())
    if ctx.hud.scene == "unknown":
        return ToolResult(True, "本地未识别场景，请以当前画面为准", ctx.hud.public())
    return ToolResult(True, "当前场景：" + ctx.hud.scene, ctx.hud.public())


async def check_frame_delta(ctx, args, preview):
    if ctx.previous is None:
        return ToolResult(False, "尚无上一帧，请等待下一步")
    delta = visual_delta(ctx.previous, ctx.hud.frame)
    label = "画面变化很小，可能卡住" if delta < 2 else "可能转场" if delta > 14 else "画面有变化"
    return ToolResult(True, label, {"visual_delta": round(delta, 3)})


def register(registry):
    registry.register(
        ToolSpec(
            "click_mark",
            "L1",
            "点击当前画面中唯一的 [编号] 中心，不沿用旧编号",
            ClickMark,
            click_mark,
            RiskLevel.MODERATE,
            True,
            preview=mark_preview,
        )
    )
    registry.register(
        ToolSpec(
            "zoom_inspect",
            "L1",
            "归一化 x,y,w,h 裁取原生像素做 OCR，下一步附加高清局部图",
            Zoom,
            zoom_inspect,
        )
    )
    registry.register(
        ToolSpec("find_text", "L1", "定位文字并高亮，返回中心坐标与置信度", Query, find_text)
    )
    registry.register(
        ToolSpec(
            "click_text",
            "L1",
            "仅点击唯一匹配的文字中心",
            Query,
            click_text,
            RiskLevel.MODERATE,
            True,
            preview=click_preview,
        )
    )
    registry.register(
        ToolSpec(
            "read_hud_state", "L1", "读取场景、交互提示、风险与帧号", Parameters, read_hud_state
        )
    )
    registry.register(
        ToolSpec(
            "check_frame_delta", "L1", "检查最近两次决策画面变化", Parameters, check_frame_delta
        )
    )
