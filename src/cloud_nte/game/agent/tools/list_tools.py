"""Local list traversal. Finding a row never activates its button."""

import asyncio
import re
from typing import Literal

import cv2
from pydantic import Field, field_validator

from cloud_nte.game.agent.model import Parameters
from cloud_nte.game.agent.perception import RISK, FrameWatchdog, check_notice, strip_texts, text
from cloud_nte.game.agent.world_map import map_surface
from cloud_nte.game.common.visual import GUIDE_TITLE, normalized_text, pixel_roi
from cloud_nte.game.modules.stamina.catalog import DESTINATIONS, target_labels

from .input_tools import Unit, pointer
from .registry import Preview, RiskLevel, ToolResult, ToolSpec
from .vision_tools import Query, guide_body, locate, mark, scan_hud

WEEKLY_NAMES = tuple(label for label, _ in DESTINATIONS["weekly"].values())
WEEKLY_TAB = (0.10, 0.724, 0.28, 0.083)
WEEKLY_NAMES_AREA = (0.415, 0.25, 0.19, 0.54)
WEEKLY_BUTTONS = (0.86, 0.25, 0.13, 0.54)
MAP_HINT = "当前是大地图，滚轮只缩放。请用 drag 拖动空白区域，再选电话亭或塔查看传送详情"


class WeeklyList(Parameters):
    target: str = Field(default="", max_length=32, description="可选周本名称，找到后停在列表")

    @field_validator("target")
    @classmethod
    def supported(cls, value):
        if value and value not in WEEKLY_NAMES:
            raise ValueError("请使用异象巡礼内的周本名称")
        return value


class ScrollToText(Query):
    direction: Literal["up", "down"] = "down"
    x: Unit = 0.53
    y: Unit = 0.59


async def weekly_rows(game, query):
    names = await strip_texts(game, WEEKLY_NAMES_AREA)
    labels = target_labels(query)
    hits = [h for h in names if h.score >= 0.85 and normalized_text(h.text) in labels]
    button = None
    if len(hits) == 1:
        # Never attach the next row's action to a half-visible name.
        candidates = [
            h
            for h in await strip_texts(game, WEEKLY_BUTTONS)
            if h.score >= 0.85
            and normalized_text(h.text) == "前往"
            and abs(h.y - hits[0].y) < 0.055
        ]
        if len(candidates) == 1:
            button = candidates[0]
    return hits, button


async def on_weekly_tab(game):
    hits = await strip_texts(game, WEEKLY_TAB)
    if any(h.score >= 0.85 and normalized_text(h.text) == "异象巡礼" for h in hits):
        return True
    return bool(await game.find("异象巡礼", WEEKLY_TAB, score=0.85))


async def check_weekly_page(game):
    """The guide is already open. Verify its anchors and dialogs, not the world HUD."""
    notices = await check_notice(game)
    center = guide_body(await game.texts((0.20, 0.22, 0.60, 0.56)))
    if match := RISK.search(center + text(notices)):
        return "画面含敏感操作：" + match.group()
    if re.search("请输入|输入内容|输入文字|输入框", center):
        return "出现输入框，停止翻页"
    if "探索指南" not in text(await strip_texts(game, GUIDE_TITLE)) or not await on_weekly_tab(
        game
    ):
        return "未确认异象巡礼列表，已停止翻页"
    return ""


async def search_list(ctx, args, *, weekly=False):
    """Observe each new page. A stationary list gets one delayed read, not repeated clicks."""
    game = ctx.game
    watch = FrameWatchdog(ctx)
    gestures = 0
    previous = None
    rechecked = dragged = False
    direction = args.direction
    # A weekly list has few rows and can start halfway down. Search the
    # opposite side once if the first boundary was reached without a match.
    reversed_once = False

    def stopped(reason):
        return ToolResult(
            False, reason, dict(verified=False, gestures=gestures), mutated=gestures > 0
        )

    while True:
        watch.check_control()
        frame = await ctx.next_frame()
        if not weekly and map_surface(frame.pixels):
            return stopped(MAP_HINT)
        if weekly:
            if reason := await check_weekly_page(game):
                return stopped(reason)
            hits, button = await weekly_rows(game, args.query)
        else:
            hud = await scan_hud(game, frame)
            if hud.risk or hud.input_ready:
                return stopped(hud.risk or "出现输入框，停止翻页")
            if (hud.scene, hud.menu) != (ctx.hud.scene, ctx.hud.menu):
                return stopped("列表已切换，已停止翻页")
            hits, button = await locate(ctx, args), None
        if len(hits) > 1:
            return stopped("同屏有多个匹配项，未点击，请缩小查找区域")
        if hits:
            hit = hits[0]
            data = dict(target=args.query, verified=True, gestures=gestures, x=hit.x, y=hit.y)
            if button:
                data["travel_button"] = dict(x=button.x, y=button.y)
            return ToolResult(
                True,
                f"已找到「{args.query}」，停在列表，未点击。",
                data,
                [mark(hit)],
                mutated=gestures > 0,
            )
        if gestures >= 8:
            return stopped(f"翻页后未找到「{args.query}」，未点击")
        # Compare only the list body, not the clock, UID or other page animations.
        area = WEEKLY_NAMES_AREA if weekly else args.region or (0.05, 0.18, 0.90, 0.60)
        x, y, w, h = pixel_roi(area, frame.width, frame.height)
        current = cv2.resize(
            frame.pixels[y : y + h, x : x + w], (96, 54), interpolation=cv2.INTER_AREA
        )
        if previous is not None and cv2.absdiff(previous, current).mean() < 2:
            if not rechecked:
                rechecked = True
                await asyncio.sleep(0.45)
                continue
            if not weekly:
                return stopped(f"列表未继续移动，未找到「{args.query}」")
            if not dragged:
                # The cloud client can swallow wheel events over reward cards.
                watch.check_control()
                if ctx.on_progress:
                    ctx.on_progress("滚轮后列表未动，改用鼠标拖动列表。")
                y1, y2 = (0.68, 0.34) if direction == "down" else (0.34, 0.68)
                await game.drag((0.54, y1), (0.54, y2))
                gestures += 1
                dragged, rechecked = True, False
                continue
            if reversed_once:
                return stopped(f"已检查列表两端，未找到「{args.query}」")
            direction = "up" if direction == "down" else "down"
            reversed_once = True
        rechecked = False
        previous = current
        if ctx.on_progress:
            ctx.on_progress(f"正在向{'下' if direction == 'down' else '上'}翻找「{args.query}」。")
        watch.check_control()
        scroll_x, scroll_y = pointer(ctx, args.x, args.y)
        await game.scroll(360 if direction == "down" else -360, x=scroll_x, y=scroll_y)
        gestures += 1


async def scroll_to_text(ctx, args, preview):
    return await search_list(ctx, args)


async def list_preview(ctx, args):
    if ctx.hud.menu == "map" or map_surface(ctx.hud.frame.pixels):
        return Preview(error=MAP_HINT)
    return Preview()


def register(registry):
    registry.register(
        ToolSpec(
            "scroll_to_text",
            "L2",
            "限可翻页列表，滚动查找文字并标出，不点击。不可用于大地图找传送点",
            ScrollToText,
            scroll_to_text,
            RiskLevel.MODERATE,
            True,
            ("menu", "unknown"),
            preview=list_preview,
        )
    )
