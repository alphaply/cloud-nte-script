"""Courier settlement and dispatch on verified panels, with finite refreshes."""

import asyncio
import re
import time

import cv2
import numpy as np

from cloud_nte.game.common.results import complete, skip
from cloud_nte.game.common.visual import normalized_text
from cloud_nte.game.modules.daily.leisure import open_leisure
from cloud_nte.runtime.browser import TaskError

ORDERS = (0.065, 0.16, 0.19, 0.58)
ORDER_TITLE = (0.77, 0.11, 0.15, 0.05)
ACTION = (0.7, 0.835, 0.27, 0.07)
MANAGEMENT = (0.03, 0.86, 0.2, 0.06)
NOTICE = (0.22, 0.24, 0.56, 0.34)
STATUS_LABELS = {
    "dispatched": "已确认派遣中",
    "in_progress": "已有派遣，跳过",
    "completed": "订单已完成，跳过",
    "requires_personal_delivery": "需要亲自完成派送，跳过此单",
    "order_limit": "此类订单达到限制，继续其他单",
    "dispatch_limit": "派遣名额达到限制",
    "unrecognized": "结果未确认",
}


def order_name(text):
    # The decorative stars around 加急 are inconsistently retained by OCR.
    # Preserve every actual letter/digit, rather than fuzzy-matching order names.
    return normalized_text(text).replace("*", "").replace("＊", "")


def order_stars(frame, hit):
    """Read the fixed star strip below a complete order title from the same frame."""
    top = hit.y + 28 / 1080
    bottom = hit.y + 58 / 1080
    if top < 0.16 or bottom > 0.745:
        return None  # Partially clipped row: examine it after scrolling.
    roi = frame.pixels[
        int(top * frame.height) : int(bottom * frame.height),
        int(128 / 1920 * frame.width) : int(275 / 1920 * frame.width),
    ]
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(hsv, (15, 130, 140), (40, 255, 255))
    _, _, components, _ = cv2.connectedComponentsWithStats(mask)
    scale = frame.width / 1920
    stars = [
        c
        for c in components[1:]
        if 10 * scale <= c[2] <= 25 * scale
        and 10 * scale <= c[3] <= 25 * scale
        and c[4] >= 65 * scale * scale
    ]
    # Special pink orders have no star strip. Keep them as their own named
    # order, rather than silently omitting them from dispatch inspection.
    return len(stars) if len(stars) <= 5 else None


async def require_selected_order(game, name, *, timeout=8):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if any(
            h.score >= 0.85 and order_name(h.text) == order_name(name)
            for h in await game.texts(ORDER_TITLE, fresh=True)
        ):
            return
        await asyncio.sleep(0.3)
    raise TaskError("courier_order_unconfirmed", "右侧订单标题未与所选订单一致，停止派遣")


def dispatch_reason(text):
    value = normalized_text(text)
    if "亲自" in value and any(word in value for word in ("完成", "派送", "配送")):
        return "requires_personal_delivery"
    if any(word in value for word in ("上限", "已满", "不足")) and any(
        word in value for word in ("派遣", "司机", "名额", "次数")
    ):
        return (
            "order_limit"
            if any(word in value for word in ("同类", "该订单", "此类"))
            else "dispatch_limit"
        )
    return None


def refresh_allowance(text):
    match = re.fullmatch(r"刷新[:：](\d{1,2})/(\d{1,2})", normalized_text(text))
    if match and 0 <= int(match[1]) <= int(match[2]) <= 10:
        return int(match[1])
    return None


def management_enabled(frame):
    # This button is dimmed (133) with no dispatched jobs; active samples are
    # 213--214. Leave a gap for transitions instead of classifying every frame.
    roi = frame.pixels[
        int(frame.height * 950 / 1080) : int(frame.height * 975 / 1080),
        int(frame.width * 80 / 1920) : int(frame.width * 130 / 1920),
    ]
    brightness = float(np.median(roi))
    return True if brightness >= 185 else False if brightness <= 150 else None


async def require_orders(game, *, recover=True):
    try:
        await game.wait_text("今日派送", (0.02, 0.09, 0.2, 0.06), timeout=4)
        await game.wait_text("派遣管理", MANAGEMENT, timeout=4)
    except TaskError as exc:
        if not recover or exc.code != "game_page_not_recognized":
            raise
        if hasattr(getattr(game, "ctx", None), "log"):
            game.ctx.log("同城派送界面已关闭，尝试自动重新打开")
        await game.ensure_map()
        await open_leisure(game, "同城派送")
        await game.wait_text("今日派送", (0.02, 0.09, 0.2, 0.06))
        await game.wait_text("派遣管理", MANAGEMENT)


async def close_driver_picker(game):
    for _ in range(2):
        if await game.find("今日派送", (0.02, 0.09, 0.2, 0.06), fresh=True):
            await require_orders(game)
            return
        if not await game.find("司机列表", (0.09, 0.1, 0.13, 0.055)):
            break
        if not await game.find("本单预估", (0.4, 0.1, 0.15, 0.055)):
            raise TaskError("courier_driver_unknown", "司机面板未确认，停止关闭未知界面")
        await game.press("Escape")
        await asyncio.sleep(0.4)
    await require_orders(game)


async def settle_all(game):
    await require_orders(game)
    enabled = management_enabled(await game.frame(fresh=True))
    if enabled is False:
        return 0
    if enabled is None:
        raise TaskError("courier_management_unknown", "派遣管理按钮状态不明，未点击结算")
    await game.click_text("派遣管理", MANAGEMENT)
    await game.wait_text("派遣管理", (0.11, 0.12, 0.25, 0.1))
    rows = [
        h
        for h in await game.texts((0.69, 0.27, 0.18, 0.5), fresh=True)
        if h.score >= 0.85 and normalized_text(h.text) == "结算"
    ]
    if not rows:
        await game.press("Escape")
        await require_orders(game)
        return 0
    game.ctx.log(f"派遣管理可见 {len(rows)} 笔待结算订单，点击全部结算")
    await game.click_text("全部结算", (0.73, 0.82, 0.16, 0.075))
    await game.wait_text("订单完成", (0.4, 0.16, 0.23, 0.08))
    await game.wait_text("派送奖励", (0.19, 0.57, 0.17, 0.07))
    await game.capture_evidence("courier_settlement")
    await game.click_text("确认", (0.48, 0.79, 0.14, 0.08), settle=2)
    await require_orders(game)
    # All-settle presents a carousel but one confirmation submits the batch.
    # Confirm that no pending settlement remains, instead of counting popups.
    enabled = management_enabled(await game.frame(fresh=True))
    if enabled is True:
        await game.click_text("派遣管理", MANAGEMENT)
        await game.wait_text("派遣管理", (0.11, 0.12, 0.25, 0.1))
        pending = await game.find("结算", (0.69, 0.27, 0.18, 0.5), fresh=True)
        await game.press("Escape")
        await require_orders(game)
        if pending:
            raise TaskError("courier_settlement_unconfirmed", "确认后仍有待结算订单，停止重复结算")
    elif enabled is None:
        raise TaskError("courier_settlement_unconfirmed", "结算后管理按钮状态不明")
    game.ctx.log(f"已确认派送批量结算（可见 {len(rows)} 笔），管理列表无剩余待结算订单")
    return len(rows)


async def selected_order(game, name):
    await require_selected_order(game, name)
    # The right-hand action list can already prove the order is not actionable.
    # Read it once before opening a driver picker or switching tabs again.
    labels = {normalized_text(hit.text) for hit in await game.texts(ACTION) if hit.score >= .9}
    if "派遣中" in labels:
        return "in_progress"
    if "已完成" in labels:
        return "completed"
    await game.click_text("派遣司机", (0.84, 0.04, 0.11, 0.06), settle=0.3)
    # Switching tabs can display a short rejection notice. Inspect it before
    # longer OCR reads, and never click the personal-delivery tracking button.
    reason = dispatch_reason("".join(h.text for h in await game.texts(NOTICE, fresh=True)))
    if reason:
        return reason
    await require_selected_order(game, name)
    if await game.find("派遣中", ACTION):
        return "in_progress"
    if await game.find("已完成", ACTION, score=0.9):
        return "completed"
    if not await game.find("派遣", ACTION, score=0.9):
        await game.capture_evidence("courier_dispatch_unconfirmed")
        return "unrecognized"
    await game.tap(0.944, 0.155)
    await game.wait_text("司机列表", (0.09, 0.1, 0.13, 0.055), timeout=8)
    await game.wait_text("本单预估", (0.4, 0.1, 0.15, 0.055))
    # The game chooses the first available recommended driver. Require the
    # selected driver's estimate and exact dispatch button before submission.
    await game.wait_text("预估用时", (0.34, 0.37, 0.12, 0.05))
    await game.click_text("派遣", ACTION, settle=0.3)
    low_cpu = getattr(getattr(game, "ctx", None), "ocr_profile", "balanced") == "low_cpu"
    deadline = time.monotonic() + (15 if low_cpu else 12)
    checks = 0
    while checks < 2 or time.monotonic() < deadline:
        checks += 1
        reason = dispatch_reason("".join(h.text for h in await game.texts(NOTICE, fresh=True)))
        if reason:
            if reason == "dispatch_limit":
                return reason
            await close_driver_picker(game)
            return reason
        if await game.find("派遣中", ACTION, score=0.9):
            if any(
                h.score >= 0.85 and order_name(h.text) == order_name(name)
                for h in await game.texts(ORDER_TITLE)
            ):
                if await game.find("司机列表", (0.09, 0.1, 0.13, 0.055), fresh=True):
                    await game.press("Escape", settle=0.5)
                return "dispatched"
        if checks >= 2 and time.monotonic() >= deadline:
            break
        await asyncio.sleep(0.2)
    await game.capture_evidence("courier_dispatch_unconfirmed")
    return "unrecognized"


def row_list_status(frame, hit, all_hits):
    """Detect already completed or active rows directly from the left order list."""
    for other in all_hits:
        if other.x >= 0.18 and 0.015 <= other.y - hit.y <= 0.075:
            text = normalized_text(other.text)
            if any(word in text for word in ("派遣中", "分钟", "秒")):
                return "in_progress"
            if any(word in text for word in ("已完成", "已完")):
                return "completed"
    pixels = getattr(frame, "pixels", None)
    if isinstance(pixels, np.ndarray) and pixels.ndim == 3:
        top = int((hit.y + 0.038) * frame.height)
        bottom = int((hit.y + 0.068) * frame.height)
        left = int(0.195 * frame.width)
        right = int(0.236 * frame.width)
        if 0 <= top < bottom <= frame.height and 0 <= left < right <= frame.width:
            badge = pixels[top:bottom, left:right]
            hsv = cv2.cvtColor(badge, cv2.COLOR_BGR2HSV)
            teal = cv2.inRange(hsv, (65, 70, 100), (105, 255, 255))
            if float(np.mean(teal > 0)) >= 0.045:
                return "completed"
    return None


async def dispatch_page(game, seen):
    results = []
    for _ in range(40):
        await require_orders(game)
        raw_hits = await game.texts(ORDERS, fresh=True)
        hits = [
            h
            for h in raw_hits
            if h.score >= 0.85
            and re.search(r"[\u4e00-\u9fff]{2}", h.text)
            and not any(v in h.text for v in ("分钟", "派遣中", "秒", "刷新", "已完成", "已完"))
        ]
        frame = await game.frame()
        candidates = []
        for h in hits:
            stars = order_stars(frame, h)
            if stars is None:
                continue
            key = (order_name(h.text), stars)
            if key in seen:
                continue
            list_status = row_list_status(frame, h, raw_hits)
            if list_status is not None:
                left_key = ("left", key[0], stars, list_status)
                if left_key not in seen:
                    seen.add(left_key)
                    results.append({"order": key[0], "stars": stars, "status": list_status})
                    game.ctx.log(f"同城派送：{key[0]}（{stars} 星）→ 左侧列表{STATUS_LABELS[list_status]}")
                continue
            candidates.append((h, stars))
        if not candidates:
            return results
        hit, stars = candidates[0]
        name = order_name(hit.text)
        seen.add((name, stars))
        await game.tap(hit.x, hit.y, settle=0.6)
        try:
            reason = await selected_order(game, name)
        except TaskError as error:
            error.details.update(order=name, stars=stars, completed_orders=results)
            if error.status != "waiting_login":
                await game.capture_evidence("courier_order_error")
            raise
        results.append({"order": name, "stars": stars, "status": reason})
        game.ctx.log(f"同城派送：{name}（{stars} 星）→ {STATUS_LABELS[reason]}")
        if reason in {"dispatch_limit", "unrecognized"}:
            return results
    raise TaskError("courier_dispatch_limit", "订单处理达到本次上限，停止重复尝试")


async def courier(game):
    try:
        return await run_courier(game)
    except TaskError as error:
        if error.status != "waiting_login":
            await game.capture_evidence("courier_failed")
        raise


async def run_courier(game):
    await open_leisure(game, "同城派送")
    await require_orders(game)
    settled = await settle_all(game)
    results, refreshed = [], 0
    for generation in range(2):
        seen, previous = set(), None
        await game.scroll(-1200, x=0.15, y=0.5)
        for _ in range(8):
            batch = await dispatch_page(game, seen)
            results.extend(batch)
            if any(r["status"] in {"dispatch_limit", "unrecognized"} for r in batch):
                break
            current = frozenset(seen)
            if current == previous:
                break
            previous = current
            await game.scroll(480, x=0.15, y=0.5)
        if any(r["status"] in {"dispatch_limit", "unrecognized"} for r in results):
            break
        # Refresh only after every visible page was examined and no job can be
        # started from the current list. Never refresh merely because one fails.
        if generation:
            break
        refresh = await game.find("刷新", (0.03, 0.76, 0.2, 0.075), contains=True, fresh=True)
        allowance = refresh_allowance(refresh.text) if refresh else None
        if allowance is None or allowance == 0:
            break
        await game.tap(refresh.x, refresh.y)
        # Confirmation semantics must be observed before being automated.
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline:
            after = await game.find("刷新", (0.03, 0.76, 0.2, 0.075), contains=True, fresh=True)
            if after and refresh_allowance(after.text) == allowance - 1:
                break
            await asyncio.sleep(0.3)
        else:
            raise TaskError("courier_refresh_unconfirmed", "刷新次数未确认减少，停止重复刷新")
        refreshed += 1
        game.ctx.log("已用一次免费刷新，重新检查订单")
    if any(r["status"] == "unrecognized" for r in results):
        raise TaskError(
            "courier_dispatch_unconfirmed",
            "订单派遣结果不明，保留现场并停止此步骤",
            details={"settled_visible": settled, "orders": results, "refreshed": refreshed},
        )
    details = {
        "settled_visible": settled,
        "settlement_batches": int(settled > 0),
        "orders": results,
        "refreshed": refreshed,
        "dispatched": sum(r["status"] == "dispatched" for r in results),
    }
    if settled or details["dispatched"]:
        return complete("已处理同城派送结算与派遣", **details)
    return skip("当前无可结算或继续派遣的订单", verified=True, **details)
