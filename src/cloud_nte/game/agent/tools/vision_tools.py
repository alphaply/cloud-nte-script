"""Frame-local L1 observations; click_text is a gated mutation, not an OCR read."""

import re

from pydantic import Field, field_validator

from cloud_nte.game.agent.model import Parameters
from cloud_nte.game.agent.perception import (
    DIALOGUE_BODY,
    DIALOGUE_OPTIONS,
    INTERACTION,
    RISK,
    text,
    visual_delta,
)
from cloud_nte.game.common.account_guard import NOTICE_REGION, stop_if_account_in_use
from cloud_nte.game.common.visual import normalized_text

from .input_tools import Click, Unit, click_point, crosshair
from .registry import Hud, Preview, RiskLevel, ToolResult, ToolSpec


async def scan_hud(game, frame):
    notices = await game.texts(NOTICE_REGION)
    await stop_if_account_in_use(game, notices)
    center = text(await game.texts((0.20, 0.22, 0.60, 0.56)))
    prompt = text(await game.texts(INTERACTION))
    line = ""
    risk = ""
    input_ready = bool(re.search("请输入|输入内容|输入文字|输入框", center))
    if input_ready:
        scene = "input"
    elif markers := await game.markers("dialog_skip", (0.93, 0.02, 0.06, 0.075)):
        speaker = text(await game.texts((0.42, 0.70, 0.16, 0.10)))
        body = text(await game.texts(DIALOGUE_BODY))
        line = speaker + "\n" + body
        choices = text(await game.texts(DIALOGUE_OPTIONS))
        scene = "dialogue" if len(markers) == 1 and speaker and body and not choices else "unknown"
        if choices:
            risk = "存在对白分支，请人工选择"
    elif await game.map_ready():
        scene = "talk" if re.fullmatch(r"[Ff](?:对话|交谈)", prompt) else "world"
    else:
        menu = text(await game.texts((0.7, 0.2, 0.28, 0.5)))
        scene = "menu" if re.search("环期赏令|设置|背包|探索指南|菜单", menu) else "unknown"
    match = RISK.search(center + line + prompt + text(notices))
    if match:
        risk = "画面含敏感操作：" + match.group()
    return Hud(scene, frame, line, risk=risk, prompt=prompt[:80], input_ready=input_ready)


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


async def read_hud_state(ctx, args, preview):
    return ToolResult(True, "当前场景：" + ctx.hud.scene, ctx.hud.public())


async def check_frame_delta(ctx, args, preview):
    if ctx.previous is None:
        return ToolResult(False, "尚无上一帧，请等待下一步")
    delta = visual_delta(ctx.previous, ctx.hud.frame)
    label = "画面变化很小，可能卡住" if delta < 2 else "可能转场" if delta > 14 else "画面有变化"
    return ToolResult(True, label, {"visual_delta": round(delta, 3)})


def register(registry):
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
