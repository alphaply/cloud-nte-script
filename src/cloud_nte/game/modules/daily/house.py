"""Daily furniture income and the weekly Mammon vault."""

import asyncio
import re
import time
from pathlib import Path

from cloud_nte.game.common.results import complete, skip
from cloud_nte.game.common.visual import TextHit, load_template, normalized_text, pixel_roi
from cloud_nte.game.modules.daily.daily import open_city
from cloud_nte.runtime.browser import TaskError


def cotton_allowance(text):
    value = normalized_text(text)
    if "绒绒棉花" not in value or "领取次数" not in value:
        return None
    matches = re.findall(r"(?<![\d+-])([0-7])/7(?!\d)", value)
    return int(matches[0]) if len(matches) == 1 else None


async def house_panel(game):
    await open_city(game)
    hit = await game.wait_text("房产", contains=True)
    await game.tap(hit.x, hit.y + 0.045, settle=2)
    await game.wait_text("房产", (0, 0, 0.2, 0.1))


async def cotton_house(game):
    await house_panel(game)
    seen = set()
    for _ in range(12):
        names = [
            hit
            for hit in await game.texts((0.01, 0.16, 0.15, 0.74), fresh=True)
            if hit.score >= 0.85 and re.fullmatch(r"[\u4e00-\u9fff]{2,16}", hit.text)
        ]
        fresh = [hit for hit in names if hit.text not in seen]
        if not fresh:
            break
        for hit in fresh:
            seen.add(hit.text)
            await game.tap(hit.x, hit.y)
            # Locked property cards have no 'visit' action; purchase controls
            # are never used to decide whether an owned house can be entered.
            visit = await game.find("回去看看", (0.78, 0.9, 0.2, 0.08), fresh=True)
            if not visit:
                continue
            await game.tap(visit.x, visit.y, settle=2)
            await game.wait_text("房产", (0.73, 0.12, 0.25, 0.07))
            text = "".join(h.text for h in await game.texts((0.73, 0.45, 0.26, 0.15)))
            count = cotton_allowance(text)
            if count is not None:
                return {"house": hit.text, "remaining": count}
            if "绒绒棉花" in text:
                return {"house": hit.text, "remaining": None}
            await house_panel(game)
        await game.scroll(600, x=0.09, y=0.7)
    raise TaskError("furniture_house_not_found", "未找到可确认棉花领取次数的已购房产")


async def pending_cotton(game):
    for attempt in range(4):
        if attempt:
            await asyncio.sleep(.3)
        hits = await game.texts((0.89, 0.29, 0.09, 0.05), fresh=True)
        values = [int(match[1]) for hit in hits if hit.score >= .85
                  and (match := re.fullmatch(r"可领数量[:：]([0-7])", normalized_text(hit.text)))]
        if len(values) == 1:
            return values[0]
    raise TaskError("furniture_count_unreadable", "未可靠读取棉棉的可领数量")


async def _try_claim_all(game) -> bool:
    button = await game.find(
        ["一键领取", "全部领取", "领取全部"], (0.0, 0.78, 1.0, 0.20), fresh=True
    )
    if not button:
        return False
    await game.tap(button.x, button.y, settle=0.5)
    try:
        await game.wait_text(
            ["获得物品", "获得道具", "获得奖励"], (0.2, 0.08, 0.6, 0.45), timeout=4
        )
    except TaskError as exc:
        if exc.code == "game_page_not_recognized":
            return False
        raise
    await game.capture_evidence("furniture_reward")
    await game.dismiss_reward()
    return True


async def furniture_icons(game):
    toolbar = (0.38, 0.01, 0.22, 0.10)
    icons = await game.markers("house_furniture", toolbar, fresh=True)
    frame = getattr(game, "current", None)
    # Prefer the dedicated couch template whenever a frame is available.  The
    # generic marker detector can return a single false match when the room
    # toolbar is bright, which sends Alt-click to the wrong icon.
    if frame is None:
        return icons

    # The translucent toolbar changes brightness with the room. The generic
    # squared-difference score can miss the same glyph even after it settles.
    import cv2

    path = Path(__file__).resolve().parents[2] / "assets" / "house_furniture.png"
    template = load_template(path)
    scale = frame.width / 1920
    template = cv2.resize(template, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    h, w = template.shape[:2]
    x, y, width, height = pixel_roi(toolbar, frame.width, frame.height)
    roi = frame.pixels[y : y + height, x : x + width]
    if h > height or w > width:
        return []
    scores = cv2.matchTemplate(roi, template, cv2.TM_CCOEFF_NORMED)
    _, score, _, (px, py) = cv2.minMaxLoc(scores)
    if score >= 0.93:
        scores[max(0, py - h // 2) : py + h // 2 + 1, max(0, px - w // 2) : px + w // 2 + 1] = -1
        if cv2.minMaxLoc(scores)[1] < 0.88:
            return [
                TextHit(
                    "house_furniture",
                    score,
                    (x + px + w / 2) / frame.width,
                    (y + py + h / 2) / frame.height,
                    w / frame.width,
                    h / frame.height,
                )
            ]
    if len(icons) == 1:
        return icons
    return []


async def open_furniture(game, config=None):
    location = await cotton_house(game)
    await game.click_text("传送", (0.73, 0.85, 0.25, 0.08))
    await game.wait_map()
    if config and location["house"] == "维纳公寓":
        # The overview shortcut opens the vault without returning to the room.
        from cloud_nte.game.combat.automatic_combat import prepare

        await prepare(game, config, force=True)
    # Preparing a party may change the visible HUD. Locate the toolbar only
    # after returning to the room and refresh the target on a missed click.
    deadline = time.monotonic() + 9
    while True:
        icons = await furniture_icons(game)
        if len(icons) == 1 or time.monotonic() >= deadline:
            break
        await asyncio.sleep(.4)
    for attempt in (1, 2):
        if len(icons) == 1:
            x, y = icons[0].x, icons[0].y
        elif not icons and location["house"] == "维纳公寓":
            x, y = .465, .06
        else:
            raise TaskError("furniture_entry_unconfirmed", "未确认房屋内唯一的异象家具入口")
        game.ctx.log(f"尝试打开异象家具入口（第 {attempt} 次，坐标 {x:.3f},{y:.3f}）")
        await game.browser.input.key_down("Alt")
        try:
            await asyncio.sleep(.2)
            await game.tap(x, y, focus_game=False, hover_settle=.10, press_ms=80)
        finally:
            await game.browser.input.key_up("Alt")
        try:
            await game.wait_text("异象家具", (0, 0, .22, .1), timeout=6)
            return location
        except TaskError as error:
            if error.code != "game_page_not_recognized" or attempt == 2:
                raise
            icons = await furniture_icons(game)
            if not icons and location["house"] != "维纳公寓":
                raise
            game.ctx.log("首次未确认异象家具页面，已重新检查房屋工具栏")


async def collect_daily(game, location):
    await game.click_text("赋能总览", (0.86, 0.14, 0.12, 0.06))
    claimed_all = await _try_claim_all(game)
    if not claimed_all and location["remaining"] != 0:
        await game.click_text("棉棉", (0.01, 0.2, 0.28, 0.6))
        await game.wait_text("棉棉", (0.79, 0.26, 0.07, 0.05))
        before = await pending_cotton(game)
        if before > 0:
            await game.click_text("领取", (0.9, 0.265, 0.07, 0.04), settle=0.5)
            await game.wait_text(["获得物品", "获得道具", "获得奖励"], (0.2, 0.08, 0.6, 0.45))
            await game.capture_evidence("furniture_reward")
            await game.dismiss_reward()
            return complete(
                "已确认绒绒棉花奖励",
                **location,
                before=before,
                claimed_all=claimed_all,
            )
    if claimed_all:
        return complete("已完成房屋内异象家具一键领取", **location, claimed_all=True)
    await game.capture_evidence("furniture_empty")
    return skip("房屋内异象家具当前无可领取奖励", verified=True, **location)


async def furniture(game, config=None):
    from cloud_nte.game.modules.daily.mammon import weekly_vault
    from cloud_nte.planning.routine import CombatConfig

    config = config or CombatConfig()
    location = await open_furniture(game, config)
    daily = await collect_daily(game, location)
    for region in ((0.01, 0.16, 0.28, 0.68), (0.74, 0.23, 0.23, 0.61)):
        found = await game.find("玛门", region, fresh=True)
        if found and normalized_text(found.text) == "玛门":
            break
    else:
        daily.message += "。当前家具列表未识别到玛门"
        return daily
    try:
        vault = await weekly_vault(game, config, location["house"])
    except TaskError as error:
        error.details.update(furniture_daily=daily.details, daily_message=daily.message)
        raise
    daily.details["mammon"] = vault
    if vault.get("claimed"):
        return complete(
            f"{daily.message}。玛门挑战成功，已领取 {vault['claimed']:,} 方斯", **daily.details
        )
    daily.message += "。" + vault["reason"]
    return daily
