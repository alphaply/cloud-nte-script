"""Configured gifts, with local preference, inventory and counter confirmation."""

import asyncio
import base64
import re
import time
from dataclasses import dataclass

from cloud_nte.game.common.parsing import integer_amount
from cloud_nte.game.common.results import complete, skip
from cloud_nte.game.common.visual import (
    REWARD_CLOSE_REGION,
    REWARD_TITLE_REGION,
    REWARD_TITLES,
    GameFrame,
    focus_details,
    low_cpu,
    normalized_text,
)
from cloud_nte.runtime.browser import TaskError

NAME = (0.51, 0.13, 0.27, 0.105)
# Keep the phone labels together, without the icons above them.
ENTRY = (0.72, 0.747, 0.24, 0.05)
SELECTED_INFO = (0.526, 0.669, 0.335, 0.04)
SEND = (0.59, 0.762, 0.13, 0.06)
LIKES = (0.6, 0.27, 0.25, 0.07)


def avatar_centers(frame):
    import cv2

    # Scrolling can leave half an avatar above the viewport. Fixed row
    # centers then hit every gap instead of every portrait. Detect only fully
    # visible portrait circles; the selected name is still checked by OCR.
    pixels = frame.pixels[
        round(frame.height * 120 / 1080) : round(frame.height * 930 / 1080),
        round(frame.width * 1750 / 1920) : round(frame.width * 1900 / 1920),
    ]
    strip = cv2.resize(pixels, (150, 810), interpolation=cv2.INTER_AREA)
    gray = cv2.GaussianBlur(cv2.cvtColor(strip, cv2.COLOR_BGR2GRAY), (5, 5), 1)
    circles = cv2.HoughCircles(
        gray,
        cv2.HOUGH_GRADIENT,
        1,
        105,
        param1=100,
        param2=28,
        minRadius=43,
        maxRadius=58,
    )
    if circles is None:
        return []
    return sorted(
        [
            ((1750 + float(x)) / 1920, (120 + float(y)) / 1080)
            for x, y, radius in circles[0]
            if 60 <= x <= 95 and radius <= y <= 810 - radius
        ],
        key=lambda point: point[1],
    )


def gift_region(slot):
    if slot not in range(10):
        raise ValueError("Gift slot outside the first page")
    row, column = divmod(slot, 5)
    return 0.5297 + column * 0.0651, 0.4444 + row * 0.1351, 0.0583, 0.1037


def icon_image(frame, slot):
    import cv2

    x, y, width, height = gift_region(slot)
    pixels = frame.pixels
    cropped = pixels[
        round(y * frame.height) : round((y + height) * frame.height),
        round(x * frame.width) : round((x + width) * frame.width),
    ]
    return cv2.resize(cropped, (96, 96), interpolation=cv2.INTER_AREA)


def selection_visible(frame, slot):
    # The selected card has a light pink top border, above its item artwork.
    card = icon_image(frame, slot)
    band = card[1:6, 20:76].astype("int16")
    blue, green, red = (band[:, :, index] for index in range(3))
    return (
        float(
            (
                (red > 200) & (green > 60) & (blue > 110) & (red - green > 25) & (blue - green > 15)
            ).mean()
        )
        > 0.12
    )


def match_gift(frame, encoded):
    import cv2
    import numpy as np

    template = cv2.imdecode(np.frombuffer(base64.b64decode(encoded), np.uint8), cv2.IMREAD_COLOR)
    # Exclude quantity, preference badges, rarity border and selection glow.
    template = cv2.cvtColor(template[28:70, 10:86], cv2.COLOR_BGR2GRAY)
    if template.std() < 12:
        raise TaskError("gift_template_unreadable", "所选礼物图标缺少清晰特征，请重新读取")
    scores = []
    for slot in range(10):
        current = cv2.cvtColor(icon_image(frame, slot)[26:72, 8:88], cv2.COLOR_BGR2GRAY)
        confidence = float(cv2.matchTemplate(current, template, cv2.TM_CCOEFF_NORMED).max())
        scores.append((confidence, slot))
    scores.sort(reverse=True)
    if scores[0][0] < 0.88 or scores[0][0] - scores[1][0] < 0.05:
        return None
    return scores[0][1]


def parse_counters(texts):
    normalized = [normalized_text(text) for text in texts]
    daily = {
        int(match[1])
        for text in normalized
        if (match := re.fullmatch(r"今日还能赠送(\d{1,2})次礼物", text))
    }
    character = {
        int(match[1]) for text in normalized if (match := re.fullmatch(r"赠送([0-3])/3", text))
    }
    special = any("不进入每日赠礼次数限制" in text for text in normalized)
    if special:
        return {"special": True, "daily": None, "character": None}
    if len(daily) != 1 or len(character) != 1 or next(iter(daily)) > 10:
        raise TaskError("gift_count_unreadable", "未可靠读取今日和角色剩余赠礼次数，停止赠送")
    return {"special": False, "daily": next(iter(daily)), "character": next(iter(character))}


async def current_character(game, *, fresh=True):
    names = [hit.text for hit in await game.texts(NAME, fresh=fresh) if hit.score >= 0.80]
    if len(names) != 1:
        raise TaskError("gift_character_unreadable", "未可靠识别当前羁遇角色")
    return names[0]


async def read_portrait(game, wanted, previous=None):
    previous = normalized_text(previous or "")
    for attempt in range(4):
        if attempt:
            await asyncio.sleep(.35)
        try:
            name = await current_character(game)
        except TaskError as error:
            if error.code != "gift_character_unreadable":
                raise
            continue
        value = normalized_text(name)
        if not wanted or value == normalized_text(wanted) or value != previous or attempt == 3:
            return name
    return None


def phone_entry(hits):
    """Read one label row after phone() has confirmed the menu."""
    exact = [h for h in hits if normalized_text(h.text) == "羁遇" and h.score >= .75]
    if exact:
        return exact[0] if len(exact) == 1 else None

    # On the NAS stream 羁 was read as 霸. Check both neighbours in this capture.
    candidates = [h for h in hits if normalized_text(h.text) == "霸遇"]
    if len(candidates) != 1:
        return None
    entry = candidates[0]
    if not (.78 <= entry.x <= .84 and entry.score >= .75):
        return None
    row = [h for h in hits if entry.y - .015 <= h.y <= entry.y + .015]
    left = max((h for h in row if h.x < entry.x), key=lambda h: h.x, default=None)
    right = min((h for h in row if h.x > entry.x), key=lambda h: h.x, default=None)
    if (left and right and min(left.score, right.score) >= .75
            and normalized_text(left.text) == "集市" and normalized_text(right.text) == "编队"):
        return entry
    return None


def entry_summary(hits):
    return [
        {"text": normalized_text(h.text), "score": round(h.score, 3),
         "x": round(h.x, 4), "y": round(h.y, 4)}
        for h in hits if normalized_text(h.text) in {"集市", "羁遇", "霸遇", "编队"}
        or (.78 <= h.x <= .84 and len(h.text) <= 4)
    ][:6]


async def wait_phone_entry(game):
    timeout = 35 if low_cpu(game) else 20
    deadline = time.monotonic() + timeout
    misses = 0
    hits = []
    while time.monotonic() < deadline:
        hits = await game.texts(ENTRY, fresh=True)
        if entry := phone_entry(hits):
            return entry
        misses += 1
        await asyncio.sleep(min(.6, max(0, deadline - time.monotonic())))
    raise TaskError(
        "game_page_not_recognized", "未识别到手机页的羁遇入口，已停止该步骤",
        details={"expected_text": "羁遇", "region": ENTRY, "timeout_seconds": timeout,
                 "focus": await focus_details(game), "ocr_misses": misses,
                 "entry_row": entry_summary(hits)},
    )


async def open_gifts(game):
    if not await game.find("好感度", (0.77, 0.13, 0.08, 0.04), fresh=True):
        await game.phone()
        entry = await wait_phone_entry(game)
        for attempt in range(3):
            await game.tap(entry.x, entry.y, settle=1.5)
            try:
                await game.wait_text("好感度", (0.77, 0.13, 0.08, 0.04), timeout=5)
                break
            except TaskError as exc:
                if exc.code != "game_page_not_recognized":
                    raise
                hits = await game.texts(ENTRY, fresh=True)
                entry = phone_entry(hits)
                if not entry or attempt == 2:
                    exc.details["entry_row"] = entry_summary(hits)
                    raise
    await game.click_text("赠礼", (0.74, 0.06, 0.12, 0.09))
    await game.wait_text("角色喜爱", LIKES)


async def select_character(game, wanted):
    current = await read_portrait(game, wanted)
    if current:
        if not wanted or normalized_text(current) == normalized_text(wanted):
            return current
    elif not wanted:
        raise TaskError("gift_character_unreadable", "未可靠识别当前羁遇角色")
    for _ in range(3):
        await game.drag((0.952, 0.22), (0.952, 0.8), settle=0.5)
    seen, unchanged = set(), 0
    for _ in range(22):
        names = []
        # A drag may stop between rows. Recheck the whole visible column so a
        # target between old and new bottom slots is kept.
        portraits = avatar_centers(await game.frame(fresh=True))
        if not portraits:
            raise TaskError("gift_character_list_unreadable", "未识别到完整角色头像，停止列表操作")
        for x, y in portraits:
            await game.tap(x, y, settle=0.6)
            name = await read_portrait(game, wanted, current)
            current = name or current
            if not name:
                continue
            names.append(name)
            if normalized_text(name) == normalized_text(wanted):
                return name
        new = set(names) - seen
        unchanged = 0 if new else unchanged + 1
        seen.update(names)
        if unchanged >= 3:
            break
        await game.drag((0.952, 0.78), (0.952, 0.25), settle=0.5)
    raise TaskError(
        "gift_character_missing",
        "未在羁遇列表找到配置角色",
        details={"character": wanted, "observed_characters": sorted(seen)},
    )


async def affection_level(game):
    for attempt in range(4):
        if attempt:
            await asyncio.sleep(.3)
        hits = await game.texts((0.776, 0.16, 0.069, 0.093), fresh=True)
        levels = [int(hit.text) for hit in hits
                  if hit.score >= .85 and re.fullmatch(r"(?:[1-9]|10)", hit.text)]
        if len(levels) == 1:
            return levels[0]
    return None


async def reset_inventory(game):
    # The gift list retains its offset when switching characters. Normalize it
    # before using first-page card coordinates or reading cropped quantities.
    import cv2
    import numpy as np

    def sample(frame):
        pixels = frame.pixels[int(frame.height * .445):int(frame.height * .65),
                              int(frame.width * .53):int(frame.width * .845)]
        return cv2.resize(pixels, (80, 48)).astype(np.int16)

    previous = sample(await game.frame(fresh=True))
    stable = 0
    for _ in range(8):
        await game.drag((0.72, 0.49), (0.72, 0.655), settle=0.2)
        current = sample(await game.frame(fresh=True))
        stable = stable + 1 if np.mean(np.abs(previous - current)) < 6 else 0
        if stable >= 2:
            return
        previous = current


async def inventory_quantity(game, slot):
    # The bottom row's quantity is partly covered by the selected-gift caption.
    # Do not turn a clipped '20' into a confidently recognized '2'.
    if slot >= 5:
        return None
    x, y, width, height = gift_region(slot)
    hits = await game.texts((x + width * 0.48, y + height * 0.72, width * 0.49, height * 0.28))
    if len(hits) == 1 and hits[0].score >= 0.8:
        return integer_amount(hits[0].text)
    return None


async def liked_gift(game, slot):
    x, y, width, height = gift_region(slot)
    hits = await game.markers("gift_liked", (x + width * 0.65, y, width * 0.35, height * 0.3))
    return len(hits) == 1


async def select_liked_normal(game, target, *, excluded_slots=()):
    # The lower row's quantity can be clipped by the selected-item caption.
    # Automatic selection requires a readable stock count, unlike an explicitly
    # chosen icon, and never guesses that a partly visible number is sufficient.
    await game.frame(fresh=True)
    candidates = []
    for slot in range(5):
        if slot in excluded_slots:
            continue
        quantity = await inventory_quantity(game, slot)
        if quantity is not None and quantity > target.inventory_reserve:
            candidates.append((await liked_gift(game, slot), quantity, slot))
    # Preserve the game's displayed preference order. Stock determines whether
    # a gift is available; a larger stack must not outrank an earlier liked gift.
    for liked, quantity, slot in sorted(candidates, key=lambda item: (not item[0], item[2])):
        counters = await select_gift(game, slot)
        if counters["special"]:
            continue
        if getattr(game, "ctx", None):
            preference = "喜爱" if liked else "普通备选"
            game.ctx.log(f"{target.character}：选中槽位 {slot}（{preference}），库存 {quantity}")
        return slot, counters, quantity
    return None


async def reuse_selection(game, target, previous):
    slot, before, expected = previous
    if expected <= target.inventory_reserve:
        return None
    frame = await game.frame(fresh=True)
    if not selection_visible(frame, slot):
        return None
    return slot, before, expected


async def selected_counters(game, *, fresh=True):
    hits = await game.texts(SELECTED_INFO, fresh=fresh)
    if getattr(getattr(game, "current", None), "stale", False):
        raise TaskError("gift_count_unreadable", "取帧回退到了旧画面，等待新赠礼次数")
    hits = hits + await game.texts(SEND)
    return parse_counters([hit.text for hit in hits if hit.score >= 0.85])


async def select_gift(game, slot):
    x, y, width, height = gift_region(slot)
    if selection_visible(await game.frame(), slot):
        return await selected_counters(game)
    for _ in range(2):
        await game.tap(x + width / 2, y + height / 2, settle=0.25)
        bounds = await game.browser.page.locator("#gameVideo video").bounding_box()
        if not bounds:
            raise TaskError("no_video", "游戏画面不可见，停止赠礼")
        await game.browser.page.mouse.move(
            bounds["x"] + bounds["width"] * 0.46,
            bounds["y"] + bounds["height"] * 0.85,
        )
        await asyncio.sleep(0.15)
        if selection_visible(await game.frame(fresh=True), slot):
            return await selected_counters(game)
    raise TaskError("gift_selection_unconfirmed", "所选礼物未出现选中标记，停止赠送")


async def capture_gifts(game, character=""):
    import cv2

    await open_gifts(game)
    name = await select_character(game, character)
    level = await affection_level(game)
    await reset_inventory(game)
    items = []
    for slot in range(10):
        frame = await game.frame(fresh=True)
        count = await inventory_quantity(game, slot)
        picture = icon_image(frame, slot)
        if count == 0 or (count is None and slot < 5) or picture[28:70, 10:86].std() < 12:
            continue
        counters = await select_gift(game, slot)
        _, encoded = cv2.imencode(".png", picture)
        items.append(
            {
                "slot": slot,
                "quantity": count,
                "special": counters["special"],
                "liked": await liked_gift(game, slot),
                "template_png": base64.b64encode(encoded.tobytes()).decode(),
                "daily_remaining": counters["daily"],
                "character_remaining": counters["character"],
            }
        )
    if not items:
        raise TaskError("gift_inventory_unreadable", "未读取到可确认的礼物库存")
    return {
        "status": "succeeded",
        "message": f"已读取 {name} 的首屏礼物，未进行赠送",
        "character": name,
        "affection_level": level,
        "gifts": items,
    }


async def gift_scan(game, config):
    return await capture_gifts(game, config.gifts[0].character if config.gifts else "")


async def decline_rare_gift(game, *, fresh=True):
    if not await game.find("是否赠送稀有礼物", (.34, .45, .32, .10), contains=True, fresh=fresh, score=.85):
        return False
    await game.capture_evidence("gift_rare_prompt")
    await game.click_text("取消", (.28, .61, .22, .10), timeout=5)
    return True


async def settle_gift_transition(game, *, fresh=True):
    # Only dismiss a passive acknowledgement with both anchors. Do not
    # invoke generic reward handling (it may claim a mining pass).
    if not hasattr(game, "find"):
        return
    hint = await game.find("点击空白区域关闭", REWARD_CLOSE_REGION, contains=True, fresh=fresh)
    if hint:
        title = await game.find([*REWARD_TITLES, "好感度提升", "好感度升级"], REWARD_TITLE_REGION)
        if not title:
            raise TaskError("gift_overlay_unknown", "赠礼后出现未知弹窗，已停止赠送")
        await game.tap(.36, hint.y - .06, settle=.65)
        for delay in (0., .4, .8):
            if delay:
                await asyncio.sleep(delay)
            if not await game.find("点击空白区域关闭", REWARD_CLOSE_REGION, contains=True, fresh=True):
                break
        else:
            raise TaskError("gift_overlay_unknown", "赠礼后弹窗尚未关闭，已停止赠送")
        await game.wait_text("角色喜爱", LIKES, timeout=6)
        return True


async def check_rare_prompt(game, before, *, fresh=True):
    if await decline_rare_gift(game, fresh=fresh):
        await game.wait_text("角色喜爱", LIKES, timeout=8)
        if await selected_counters(game) != before:
            raise TaskError("gift_count_changed", "取消稀有礼物后次数变化，已暂停赠礼")
        raise TaskError("gift_rare_prompt", "已取消稀有礼物，保留赠礼次数")


@dataclass
class _SingleGift:
    """Bind a possible retry to the original selection and advancing video."""

    slot: int
    quantity: int
    original: GameFrame
    last_video: int = -1

    async def unchanged_button(self, game, target, before):
        import cv2

        frame = game.current
        if frame.stale or frame.video_frames is None or frame.video_frames <= self.last_video:
            return None
        self.last_video = frame.video_frames
        if [i for i in range(10) if selection_visible(frame, i)] != [self.slot]:
            return None
        # Same slot and stock can survive a list refresh with different artwork.
        original = icon_image(self.original, self.slot)[28:70, 10:86]
        current = icon_image(frame, self.slot)[28:70, 10:86]
        if cv2.cvtColor(original, cv2.COLOR_BGR2GRAY).std() < 12:
            return None
        if cv2.absdiff(original, current).mean() > 10:
            return None
        # All reads use the same capture as the two counters. Do not wait for
        # a missing anchor to return, even if a later frame looks normal again.
        buttons = await game.texts(SEND)
        x, y, w, h = SEND
        label = frame.pixels[
            round(y * frame.height) : round((y + h) * frame.height),
            round(x * frame.width) : round((x + w) * frame.width),
        ]
        if (
            len(buttons) != 1
            or normalized_text(buttons[0].text) != f"赠送{before['character']}/3"
            or buttons[0].score < 0.85
            or (label.min(axis=2) > 180).mean() < 0.01
            or len(await game.texts(SELECTED_INFO)) != 1
            or await inventory_quantity(game, self.slot) != self.quantity
            or not await game.find("角色喜爱", LIKES, score=0.85)
        ):
            return None
        names = await game.texts(NAME)
        if (
            len(names) != 1
            or names[0].score < 0.80
            or normalized_text(names[0].text) != normalized_text(target.character)
        ):
            return None
        # Dialog text can cover the character while the counters remain visible.
        if await game.texts((0.36, 0.34, 0.15, 0.31)):
            return None
        return buttons[0]


async def _send_gift(game, button, before):
    await game.tap(button.x, button.y, hover_settle=.5, press_ms=220, settle=1.0)
    await check_rare_prompt(game, before)


async def give_once(game, target, before, *, slot=None, quantity=None):
    # Selection glow can precede the new item's caption. Recheck the daily
    # label and exact button on the same fresh frame after the animation.
    for attempt in range(3):
        await asyncio.sleep(.35)
        button = await game.wait_text(f"赠送{before['character']}/3", SEND)
        try:
            current = await selected_counters(game, fresh=False)
        except TaskError as exc:
            if exc.code != "gift_count_unreadable" or attempt == 2:
                raise
            continue
        if current != before:
            raise TaskError("gift_count_changed", "赠送前次数或礼物类型已变化，已停止赠送")
        if slot is None or selection_visible(game.current, slot):
            break
    else:
        raise TaskError("gift_selection_unconfirmed", "赠送前未确认原槽位选中，已停止赠送")
    retry = None
    if (
        attempt == 0
        and slot in range(5)
        and quantity is not None
        and quantity > target.inventory_reserve
        and getattr(game.current, "video_frames", None) is not None
    ):
        candidate = _SingleGift(slot, quantity, game.current)
        if await candidate.unchanged_button(game, target, before):
            retry = candidate
    await _send_gift(game, button, before)
    return await confirm_gift_debit(game, target, before, 1, retry=retry)


async def confirm_gift_debit(game, target, before, count, *, retry=None):
    timeout = 25 if low_cpu(game) else 18
    deadline = time.monotonic() + timeout
    after = None
    reads = unreadable = retries = 0
    changed = False
    while True:
        expired = time.monotonic() >= deadline
        # One final *fresh* read after the full debit window. A late receipt
        # must win over a retry, and a batch can never be sent a second time.
        if expired and (not retry or count != 1 or reads < 2):
            break
        reads += 1
        try:
            # The initial rare-prompt check has already captured a new frame.
            after = await selected_counters(game, fresh=not (retry and reads == 1))
        except TaskError as exc:
            if exc.code != "gift_count_unreadable":
                raise
            unreadable += 1
            retry = None
        else:
            if (
                not after["special"]
                and after["daily"] == before["daily"] - count
                and after["character"] == before["character"] - count
            ):
                return {
                    "character": target.character,
                    "gift": target.gift,
                    "count": count,
                    "daily_before": before["daily"],
                    "daily_after": after["daily"],
                    "character_before": before["character"],
                    "character_after": after["character"],
                    "verified": True,
                    "send_retries": retries,
                }
            if after != before:
                changed = True
                retry = None
            if retry:
                button = await retry.unchanged_button(game, target, before)
                if not button:
                    retry = None
        # A prompt may arrive several frames after the click. Inspect this
        # capture again at bounded intervals, without sending another gift.
        frame = getattr(game, "current", None)
        if (reads % 2 or retry) and not getattr(frame, "stale", False):
            if reads > 1 and count == 1 and hasattr(game, "find"):
                await check_rare_prompt(game, before, fresh=False)
            if await settle_gift_transition(game, fresh=False):
                retry = None
        if expired:
            if not retry:
                break
            retry = None
            retries = 1
            game.ctx.log(f"{target.character}：赠礼次数、选中礼物及库存持续未变，补点一次赠送")
            await _send_gift(game, button, before)
            deadline = time.monotonic() + timeout
            continue
        await asyncio.sleep(0.5)
    capture = getattr(game, "capture_evidence", None)
    shot = await capture("gift_debit_unconfirmed", fresh=False, required=True) if capture else None
    raise TaskError(
        "gift_debit_unconfirmed",
        "赠送后的次数变化未确认，停止重复赠送",
        details={
            "character": target.character,
            "gift": target.gift,
            "before": before,
            "expected_count": count,
            "last_read": after,
            "unchanged": after == before and not changed,
            "counter_reads": reads,
            "unreadable_reads": unreadable,
            "send_retries": retries,
            "focus": await focus_details(game),
            "debit_screenshot": shot,
        },
    )


async def gift_targets(game, config, automatic):
    seen = set()
    for target in config.gifts:
        await select_character(game, target.character)
        seen.add(normalized_text(target.character))
        yield target
    if not automatic:
        return

    from cloud_nte.planning.routine import GiftTarget

    for _ in range(3):
        await game.drag((0.952, 0.22), (0.952, 0.8), settle=0.5)
    reserve = max((target.inventory_reserve for target in config.gifts), default=0)
    previous_page = None
    for _ in range(22):
        page = []
        portraits = avatar_centers(await game.frame(fresh=True))
        if not portraits:
            raise TaskError("gift_character_list_unreadable", "未识别到完整角色头像")
        for x, y in portraits:
            await game.tap(x, y, settle=0.6)
            name = await read_portrait(game, "")
            if not name:
                continue
            page.append(name)
            key = normalized_text(name)
            if key not in seen:
                seen.add(key)
                yield GiftTarget(character=name, count=3, prefer_batch=False, inventory_reserve=reserve)
        if page == previous_page:
            return
        previous_page = page
        await game.drag((0.952, 0.78), (0.952, 0.25), settle=0.5)
    raise TaskError("gift_character_list_unreadable", "角色列表翻页后仍未确认末页")


async def gifts(game, config):
    automatic = config.auto_gift_recipients
    if not config.gifts and not automatic:
        return skip("未配置赠礼目标，按配置跳过")
    receipts, skipped, goals = [], [], {}
    remaining = None
    stop_reason = ""
    inventory_unconfirmed = False
    await open_gifts(game)
    try:
        async for target in gift_targets(game, config, automatic):
            # Legacy explicit-icon configurations remain loadable, but daily
            # automation now chooses from the current screen for every run.
            target = target.model_copy(
                update={"selection": "liked_normal", "template_png": None, "gift": "有限次数普通礼物"}
            )
            goals[target.character] = goals.get(target.character, 0) + target.count
            goal = goals[target.character]
            sent_for_target, goal_initialized = 0, False
            if await affection_level(game) == 10:
                skipped.append({"character": target.character, "reason": "好感度已满级"})
                continue
            await reset_inventory(game)
            excluded_slots = set()
            reselected = False
            previous = None
            batch_declined = set()
            while sent_for_target < target.count:
                if sent_for_target:
                    await settle_gift_transition(game)
                if sent_for_target and await affection_level(game) == 10:
                    skipped.append({"character": target.character, "reason": "好感度已满级"})
                    break
                try:
                    cached, previous = previous, None
                    selected = await reuse_selection(game, target, cached) if cached else None
                    if selected is None:
                        selected = await select_liked_normal(game, target, excluded_slots=excluded_slots)
                except TaskError as exc:
                    if exc.code != "gift_character_changed" or reselected:
                        raise
                    # Only reselect during inventory browsing, before any send.
                    game.ctx.log(f"{exc.message}，重新定位一次")
                    reselected = True
                    await select_character(game, target.character)
                    if await affection_level(game) == 10:
                        skipped.append({"character": target.character, "reason": "好感度已满级"})
                        break
                    await reset_inventory(game)
                    continue
                if selected is None:
                    inventory_unconfirmed = True
                    stop_reason = "当前列表没有可确认库存的有限次数普通礼物，已停止赠送"
                    if excluded_slots:
                        stop_reason = "已排除稀有礼物，没有其他可用普通礼物，已停止赠送"
                    elif target.inventory_reserve:
                        stop_reason = f"没有可确认超过保留量（{target.inventory_reserve} 份）的普通礼物，已停止赠送"
                    skipped.append({"character": target.character, "reason": stop_reason})
                    break
                slot, before, quantity = selected
                if getattr(config, "execution_style", "legacy") == "checklist" and not goal_initialized:
                    goal = min(3, 3 - before["character"] + target.count)
                    goal_initialized = True
                if before["special"]:
                    raise TaskError("gift_special_blocked", "所选物品为特殊礼物，未进行赠送")
                if remaining is not None and remaining != before["daily"]:
                    raise TaskError("gift_count_changed", "今日剩余赠礼次数变化，停止赠送")
                remaining = before["daily"]
                if remaining == 0:
                    stop_reason = "今日赠礼次数已用完（10/10）"
                    break
                if 3 - before["character"] >= goal:
                    skipped.append(
                        {"character": target.character, "reason": "今日次数或配置目标已完成"}
                    )
                    break
                if quantity == 0 or (quantity is None and slot < 5):
                    raise TaskError("gift_inventory_unreadable", "未确认礼物库存，停止赠送")
                if target.inventory_reserve and quantity is None:
                    raise TaskError(
                        "gift_inventory_unreadable", "未读取完整库存，无法保证礼物保留量"
                    )
                if quantity is not None and quantity <= target.inventory_reserve:
                    skipped.append({"character": target.character, "reason": "礼物库存已达保留量"})
                    break
                pending = min(before["daily"], goal - (3 - before["character"]))
                try:
                    receipt = None
                    if (not automatic and target.prefer_batch and slot not in batch_declined
                            and pending > 1 and quantity is not None):
                        from cloud_nte.game.modules.gifts.gift_batch import try_batch

                        receipt = await try_batch(game, target, before, slot, quantity, pending)
                        if receipt is None:
                            batch_declined.add(slot)
                            # Closing the dialog can reset selection. Rebind the
                            # ordinary slot and counters before any single send.
                            restored = await select_gift(game, slot)
                            if restored != before:
                                skipped.append({"character": target.character, "reason": "批量关闭后赠礼状态已变化"})
                                break
                    if receipt is None:
                        receipt = await give_once(game, target, before, slot=slot, quantity=quantity)
                except TaskError as error:
                    if error.code != "gift_rare_prompt":
                        raise
                    excluded_slots.add(slot)
                    game.ctx.log(f"{target.character}：{error.message}，继续选择普通礼物")
                    continue
                receipt.update(
                    selection=target.selection, gift_slot=slot, inventory_before=quantity
                )
                receipts.append(receipt)
                sent_for_target += receipt["count"]
                game.ctx.emit(
                    {
                        "type": "step_result",
                        "message": f"已确认向 {target.character} 赠送 {receipt['count']} 份 {target.gift}",
                        "details": {
                            "step": "gift_claim",
                            "status": "succeeded",
                            "verified": True,
                            "details": receipt,
                        },
                    }
                )
                remaining = receipt["daily_after"]
                if quantity is not None and receipt.get("character_after"):
                    # Only a confirmed debit supplies counters for the next send.
                    counters = {"special": False, "daily": remaining,
                                "character": receipt["character_after"]}
                    previous = slot, counters, quantity - receipt["count"]
                if remaining == 0:
                    stop_reason = "今日赠礼次数已用完（10/10）"
                    break
                if receipt.get("character_after") == 0:
                    break
            if stop_reason:
                break
        await game.capture_evidence("gifts_result")
    except TaskError as exc:
        exc.details.update(gifts_sent=receipts, skipped_gifts=skipped)
        raise
    if not stop_reason and automatic:
        stop_reason = "已遍历角色，没有其他可赠送的未满级角色"
    full = list(dict.fromkeys(item["character"] for item in skipped if item["reason"] == "好感度已满级"))
    summary = [f"本次已确认赠送 {sum(item['count'] for item in receipts)} 份" if receipts else "未新增赠礼"]
    if remaining:
        summary.append(f"今日已用 {10 - remaining}/10 次")
    if full:
        summary.append(f"{'、'.join(full)} 已满级，跳过")
    if stop_reason:
        summary.append(stop_reason)
    elif not receipts and skipped and not full:
        summary.append(skipped[-1]["reason"])
    details = dict(gifts_sent=receipts, skipped_gifts=skipped, daily_remaining=remaining, stop_reason=stop_reason)
    if not receipts:
        return skip("，".join(summary), verified=not inventory_unconfirmed, **details)
    return complete("，".join(summary), **details)
