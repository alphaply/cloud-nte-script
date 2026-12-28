"""Observed Owner Selection staff UI: bounded scanning, selection and verification."""

import asyncio
import json
import re
from dataclasses import dataclass
from pathlib import Path

from cloud_nte.game.modules.city.city_party import (
    PortraitScope,
    StaffPortraitCatalog,
    StaffScanBudget,
    choose_staff,
    staff_name,
)
from cloud_nte.runtime.browser import TaskError

# Exclude the white logo ending at x=699. OCR can join its tail to “辅助雇员”.
TITLE = (701 / 1920, 0.15, 0.095, 0.065)
LIST = (380 / 1920, 434 / 1080, 1160 / 1920, 344 / 1080)
CONFIRM = (0.42, 0.75, 0.16, 0.07)
# Keep the name strips, excluding the portraits that interfere with short names.
STAFF_ROW = (1010 / 1920, 877 / 1080, 640 / 1920, 62 / 1080)
REPLACE = (0.53, 0.89, 0.15, 0.08)
BLOCKED = ("未获得", "未拥有", "未解锁", "不可用", "无法使用", "需要解锁")


@dataclass
class StaffCard:
    name: str | None
    name_score: float
    # Coordinates are in the observed 1920 x 1080 layout, scaled at capture.
    left: int
    top: int
    selected: bool | None
    available: bool
    portrait: object


@dataclass
class StaffPage:
    cards: list[StaffCard]
    frame: object

    @property
    def signature(self):
        return "|".join(f"{card.name or '?'}:{card.left}:{card.top // 5}" for card in self.cards)


def selected_preview_count(frame):
    """Empty plus slots are flat and grey; portrait identities come from cards."""
    import cv2
    import numpy as np

    pixels = cv2.resize(frame.pixels, (1920, 1080), interpolation=cv2.INTER_AREA)
    count = 0
    for left in (702, 896, 1088):
        crop = pixels[280:382, left + 20 : left + 120]
        spread = float(np.std(cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)))
        color = float((cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)[:, :, 1] > 40).mean())
        if spread <= 8 and color < 0.02:
            continue
        if spread < 16 or color <= 0.03:
            return None
        count += 1
    return count


def detect_staff_cards(frame, catalog, hits=(), *, cache_fallback=True):
    """Locate name pills, retaining only complete cards in the scrolling viewport.

    Pink card hover outlines are not selection: the numbered circle has a much
    fuller ring. The gap between thresholds is deliberately left unknown.
    """
    import cv2
    import numpy as np

    pixels = cv2.resize(frame.pixels, (1920, 1080), interpolation=cv2.INTER_AREA)
    gray = cv2.cvtColor(pixels, cv2.COLOR_BGR2GRAY)
    # Keep the dark name pill separate from compressed grey card edges.
    mask = cv2.inRange(gray, 0, 70)
    mask[:434] = mask[778:] = 0
    mask[:, :380] = mask[:, 1540:] = 0
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    cards = []
    for contour in contours:
        x, y, width, height = cv2.boundingRect(contour)
        if not (
            18 <= height <= 45
            and 45 <= width <= 180
            and any(abs(x - anchor) < 12 for anchor in (522, 911, 1298))
        ):
            continue
        left = min((389, 778, 1165), key=lambda value: abs(x - 133 - value))
        top = y - 14
        if top < 434 or top + 134 > 778:
            continue
        portrait = pixels[top : top + 132, left : left + 120].copy()
        hsv = cv2.cvtColor(portrait, cv2.COLOR_BGR2HSV)
        yy, xx = np.ogrid[:132, :120]
        radius = (xx - 14) ** 2 + (yy - 14) ** 2
        ring = (radius >= 13**2) & (radius <= 19**2)
        pink = (hsv[:, :, 0] >= 140) & (hsv[:, :, 0] <= 175) & (hsv[:, :, 1] >= 120)
        coverage = float(pink[ring].mean())
        selected = True if coverage >= 0.5 else False if coverage <= 0.4 else None
        colored = float((hsv[25:120, 15:110, 1] > 40).mean()) > 0.07
        labels = [
            hit
            for hit in hits
            if hit.score >= 0.9
            and x - 3 <= hit.x * 1920 <= x + width + 3
            and y - 3 <= hit.y * 1080 <= y + height + 3
            and re.fullmatch(r"[\u3400-\u9fff]{1,8}", staff_name(hit.text))
        ]
        cached = catalog.match(portrait)
        name, score = (
            (staff_name(labels[0].text), labels[0].score)
            if len(labels) == 1
            else (cached.name, cached.confidence)
            if cache_fallback
            else (None, 0)
        )
        # Locked portraits are still colourful. The description is dimmed
        # (91 vs 234 on the live panel), even when OCR misses the pink button.
        dimmed = np.median(gray[top + 12 : top + 40, left + 260 : left + 350]) < 150
        blocked = dimmed or any(
            left <= hit.x * 1920 <= left + 370
            and top <= hit.y * 1080 <= top + 134
            and (
                staff_name(hit.text) in {"激活", "未激活"}
                or any(word in staff_name(hit.text) for word in BLOCKED)
            )
            for hit in hits
        )
        cards.append(
            StaffCard(
                name,
                score,
                left,
                top,
                selected,
                (colored or selected is True) and not blocked,
                portrait,
            )
        )
    return sorted(cards, key=lambda card: (card.top, card.left))


async def ensure_staff_panel(game):
    if not await game.find("辅助雇员", TITLE, fresh=True, score=0.85):
        raise TaskError("owner_staff_panel_missing", "未确认辅助雇员界面，停止选人")


async def read_staff_page(game, catalog, *, force_ocr=False):
    await ensure_staff_panel(game)
    frame = await game.frame()
    cards = detect_staff_cards(frame, catalog)
    if force_ocr or any(card.name is None for card in cards):
        cards = detect_staff_cards(
            frame, catalog, await game.texts(LIST), cache_fallback=not force_ocr
        )
    if not cards:
        raise TaskError("owner_staff_cards_missing", "没有识别到完整雇员卡片，停止选人")
    return StaffPage(cards, frame)


async def read_staff_row(game, *, fresh=True):
    hits = await game.texts(STAFF_ROW, fresh=fresh)
    names = [
        staff_name(hit.text)
        for hit in hits
        if hit.score >= 0.85 and re.fullmatch(r"[\u3400-\u9fff]{1,8}", staff_name(hit.text))
    ]
    return names if len(names) == len(set(names)) == 3 else []


def learn_page(catalog, before, after):
    for card in before.cards:
        confirmed = next(
            (
                item
                for item in after.cards
                if item.left == card.left
                and abs(item.top - card.top) <= 2
                and item.name == card.name
            ),
            None,
        )
        if card.name and confirmed:
            catalog.remember(
                card.name,
                confirmed.name,
                card.portrait,
                name_score=card.name_score,
                confirmation_score=confirmed.name_score,
            )


def cache_path(game):
    profile = getattr(game.browser, "profile", None)
    return Path(profile) / "cloud-nte-owner-staff.json" if profile else None


def load_catalog(game, frame):
    scope = PortraitScope(
        str(game.ctx.expected_uid or getattr(game.browser, "profile", "local")),
        frame.width,
        frame.height,
    )
    path = cache_path(game)
    try:
        if path and path.is_file() and path.stat().st_size < 2_000_000:
            return StaffPortraitCatalog.restore(scope, json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        pass
    return StaffPortraitCatalog(scope)


def save_catalog(game, catalog):
    path = cache_path(game)
    if path:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = path.with_suffix(".tmp")
            temporary.write_text(
                json.dumps(catalog.snapshot(), ensure_ascii=False), encoding="utf-8"
            )
            temporary.replace(path)
        except OSError:
            game.ctx.log("雇员头像缓存暂时无法保存，本次继续使用已核对的画面")


async def scan_staff(game, catalog, *, require_full=False):
    found = {}
    budget = StaffScanBudget()
    for attempt in range(2):
        await ensure_staff_panel(game)
        await game.scroll(-1400, x=0.73, y=0.59)
        while True:
            page = await read_staff_page(game, catalog, force_ocr=True)
            if not budget.visit(page.signature):
                break
            await asyncio.sleep(0.15)
            confirmed = await read_staff_page(game, catalog, force_ocr=True)
            learn_page(catalog, page, confirmed)
            for card in confirmed.cards:
                if card.name and card.available:
                    found[card.name] = card
            if choose_staff(found) and not require_full:
                save_catalog(game, catalog)
                return found
            await game.scroll(240, x=0.73, y=0.59)
        if choose_staff(found):
            break
        if attempt == 0 and budget.rescan():
            game.ctx.log("雇员列表尚未找到完整组合，返回顶部复核一次")
            continue
        break
    save_catalog(game, catalog)
    return found


async def locate_staff(game, catalog, name):
    await ensure_staff_panel(game)
    await game.scroll(-1400, x=0.73, y=0.59)
    budget = StaffScanBudget()
    while True:
        page = await read_staff_page(game, catalog)
        if not budget.visit(page.signature):
            break
        target = next((card for card in page.cards if card.name == name), None)
        if target:
            # Confirm the actual current name and any lock message immediately
            # before input, even when the cached portrait found it first.
            verified = await read_staff_page(game, catalog, force_ocr=True)
            target = next(
                (
                    card
                    for card in verified.cards
                    if card.name == name
                    and card.left == target.left
                    and abs(card.top - target.top) <= 2
                ),
                None,
            )
            if target:
                return target
        await game.scroll(240, x=0.73, y=0.59)
    raise TaskError("owner_staff_target_missing", f"当前列表未确认雇员 {name}，停止选人")


async def set_staff_selected(game, catalog, name, selected):
    card = await locate_staff(game, catalog, name)
    if card.selected == selected:
        return
    if card.selected is None or (selected and not card.available):
        raise TaskError("owner_staff_unavailable", f"雇员 {name} 状态不明确或不可用，未点击")
    await game.tap((card.left + 65) / 1920, (card.top + 65) / 1080)
    for _ in range(3):
        page = await read_staff_page(game, catalog, force_ocr=True)
        current = next((item for item in page.cards if item.name == name), None)
        if current and current.selected == selected:
            game.ctx.log(f"已确认{'选用' if selected else '移除'}雇员：{name}")
            return
        await asyncio.sleep(0.25)
    catalog.portraits.pop(name, None)
    save_catalog(game, catalog)
    raise TaskError("owner_staff_change_unconfirmed", f"未确认雇员 {name} 的选择变化，未重复点击")


async def ensure_afk_staff(game, *, prefer_fast=False):
    current = await read_staff_row(game)
    # Fast-team priority applies when assembling a team. Keep a working trio.
    if choose_staff(current):
        return sorted(current)
    try:
        async with asyncio.timeout(120):
            game.ctx.emit(
                {
                    "type": "task_phase",
                    "message": "店长特供：正在选择挂机雇员",
                    "details": {"phase": "owner_staff", "step": "city_vitality"},
                }
            )
            await game.click_text("替换雇员", REPLACE)
            await game.wait_text("辅助雇员", TITLE)
            catalog = load_catalog(game, await game.frame())
            available = await scan_staff(game, catalog, require_full=prefer_fast or not current)
            desired = choose_staff(available, current, prefer_fast=prefer_fast)
            if desired is None:
                raise TaskError(
                    "owner_staff_missing",
                    "未找到完整且可用的挂机雇员组合，未开始营业",
                    details={"available_staff": sorted(available)},
                )
            if not current:
                # A missing name row does not prove empty slots. The selected
                # badge names must account for every occupied preview slot.
                current = [name for name, card in available.items() if card.selected is True]
                occupied = selected_preview_count(await game.frame())
                if occupied is None or occupied != len(current):
                    raise TaskError(
                        "owner_staff_current_unknown", "现有雇员未可靠读出，保留队伍并停止本轮"
                    )
            for name in current:
                if name not in desired:
                    await set_staff_selected(game, catalog, name, False)
            for name in desired:
                await set_staff_selected(game, catalog, name, True)
            await game.click_text("确认", CONFIRM)
            await game.wait_text("替换雇员", REPLACE)
            observed = await read_staff_row(game)
            await asyncio.sleep(0.2)
            confirmed = await read_staff_row(game)
            if set(observed) != set(desired) or set(confirmed) != set(desired):
                raise TaskError(
                    "owner_staff_final_unconfirmed", "返回选关页后雇员姓名与目标不符，未开始营业"
                )
            save_catalog(game, catalog)
            game.ctx.log("店长挂机雇员已核对：" + "、".join(confirmed))
            return sorted(confirmed)
    except TimeoutError as error:
        await game.capture_evidence("owner_staff_timeout")
        raise TaskError("owner_staff_timeout", "自动选人超过 120 秒，已停止本轮") from error
    except TaskError:
        await game.capture_evidence("owner_staff_unconfirmed")
        raise
