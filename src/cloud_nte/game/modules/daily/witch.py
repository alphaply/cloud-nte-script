"""Observed Witch House shortcut, bounded approach, and one daily divination."""

import asyncio
import re
import time
from dataclasses import asdict

import cv2
import numpy as np

from cloud_nte.game.common.movement import DirectionHold
from cloud_nte.game.common.results import complete, skip
from cloud_nte.game.common.visual import normalized_text
from cloud_nte.game.modules.daily.fountain import recenter
from cloud_nte.runtime.browser import TaskError
from cloud_nte.web.account_activity import game_day

CHOICES = {"失传轶闻": (0, "佚闻"), "战斗祝福": (1, "赐福"), "寻宝线索": (2, "寻宝")}
CENTERS = (0.27, 0.5, 0.73)
INTERACTION = (0.625, 0.47, 0.19, 0.19)


def selected_card(pixels):
    """The selected card has a pink outline, distinct from all purple icons."""
    height, width = pixels.shape[:2]
    counts = []
    for center in CENTERS:
        roi = pixels[
            int(height * 0.60) : int(height * 0.71),
            int(width * (center - 0.076)) : int(width * (center - 0.069)),
        ]
        hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
        mask = cv2.inRange(hsv, np.array((157, 110, 120)), np.array((174, 255, 255)))
        counts.append(float(np.mean(mask > 0)))
    matches = [i for i, value in enumerate(counts) if value > 0.12]
    return matches[0] if len(matches) == 1 else None


async def alt_tap(game, x, y):
    await game.browser.input.key_down("Alt")
    try:
        await asyncio.sleep(0.2)
        await game.tap(x, y)
    finally:
        await game.browser.input.key_up("Alt")


async def open_witch(game, *, force_route=False):
    await game.ensure_map()
    nearby = [
        h
        for h in await game.texts(INTERACTION, fresh=True)
        if h.score >= 0.85 and normalized_text(h.text) == "黑羽"
    ]
    if len(nearby) == 1 and not force_route:
        await alt_tap(game, nearby[0].x, nearby[0].y)
        return await open_divination(game)
    await alt_tap(game, 0.08, 0.12)
    try:
        await game.wait_text("都市闲趣", (0, 0.8, 0.2, 0.18), timeout=3)
    except TaskError:
        game.current = None
        if not await game.map_ready():
            raise
        await game.press("m", settle=1)
        await game.wait_text("都市闲趣", (0, 0.8, 0.2, 0.18), timeout=6)
    await game.wait_text("异象委托", (0.85, 0.8, 0.15, 0.18))
    game.ctx.log("魔女之家：已打开地图，定位今日指引")
    await game.tap(0.132, 0.924)
    await game.wait_text("今日指引", (0.7, 0.02, 0.29, 0.15))
    await game.click_text("前往魔女之家进行占卜", (0.68, 0.15, 0.31, 0.2), contains=True)
    await game.wait_text("魔女之家", (0.72, 0.02, 0.27, 0.15))
    await game.click_text("传送", (0.72, 0.82, 0.27, 0.15))
    await game.wait_map()
    game.ctx.log("魔女之家：传送完成，持续前进寻找黑羽")
    await recenter(game)
    deadline = time.monotonic() + 60
    async with DirectionHold(game.browser.input, "w") as hold:
        while hold.moved < 9 and time.monotonic() < deadline:
            # Hold continuously for the entrance corridor; only settle briefly
            # in the final approach if the NPC prompt hasn't appeared yet.
            if hold.moved >= 5:
                await hold.stop()
                await asyncio.sleep(0.25)
            hits = [
                h
                for h in await game.texts(INTERACTION, fresh=True)
                if h.score >= 0.85 and normalized_text(h.text) == "黑羽"
            ]
            if len(hits) == 1:
                await hold.stop()
                await alt_tap(game, hits[0].x, hits[0].y)
                break
            if len(hits) > 1:
                raise TaskError("witch_interaction_ambiguous", "黑羽交互不唯一，已停步")
            await hold.renew(min(0.35 if hold.moved >= 5 else 0.65, 9 - hold.moved))
            await asyncio.sleep(0.3 if hold.moved >= 5 else 0.25)
        else:
            raise TaskError("witch_route_timeout", "未在有限距离内找到黑羽，已释放方向键")
    await open_divination(game)


async def open_divination(game):
    await game.click_text("卜运", (0.65, 0.54, 0.34, 0.27))
    await game.wait_text("黑羽", (0.38, 0.72, 0.24, 0.12))
    await game.tap(0.5, 0.941)
    await game.wait_text("魔女之家", (0, 0, 0.3, 0.13))


async def divination_button(game):
    region = (.82, .88, .17, .10)
    for attempt in range(3):
        hit = await game.find("占卜", region, fresh=True)
        if hit:
            return hit.x, hit.y
        # The narrow button crop can read its two verified glyphs separately.
        glyphs = sorted((h for h in await game.texts((.876, .902, .065, .055)) if h.score >= .85),
                        key=lambda h: h.x)
        if (glyphs and "".join(normalized_text(h.text) for h in glyphs) == "占卜"
            and max(h.y for h in glyphs) - min(h.y for h in glyphs) <= .02):
            return ((glyphs[0].x + glyphs[-1].x) / 2, (glyphs[0].y + glyphs[-1].y) / 2)
        if attempt < 2:
            await asyncio.sleep(.25)
    raise TaskError("witch_button_unconfirmed", "未核对占卜按钮，已停止提交")


async def read_counts(game):
    await game.wait_text("魔女之家", (0, 0, 0.3, 0.13), timeout=8)
    values = []
    for index, label in enumerate(("佚闻", "赐福", "寻宝")):
        center = CENTERS[index]
        labels = [label, "侠闻"] if index == 0 else label
        await game.wait_text(labels, (center - 0.06, 0.71, 0.12, 0.07), timeout=5)
        hits = await game.texts((center - 0.04, 0.833, 0.08, 0.052))
        numbers = [
            int(h.text.strip())
            for h in hits
            if h.score >= 0.85 and re.fullmatch(r"[0-9]{1,2}", h.text.strip())
        ]
        if len(numbers) != 1:
            raise TaskError("witch_count_unreadable", "未确认魔女之家剩余次数，不提交占卜")
        values.append(numbers[0])
    return values


def verify_decrement(before, after, index):
    expected = list(before)
    expected[index] -= 1
    return before[index] > 0 and after == expected


def publish(game, key, result):
    state = game.ctx.account_state
    if state is None:
        state = game.ctx.account_state = {}
    state.setdefault("witch_claims", {})[key] = asdict(result)
    game.ctx.emit(
        {
            "type": "step_result",
            "message": result.message,
            "details": {"step": "witch_divination", **asdict(result)},
        }
    )


async def witch(game, config):
    choice = config.witch.choice
    date = game_day(time.time(), config).isoformat()
    key = f"{date}:{choice}"
    prior = (game.ctx.account_state or {}).get("witch_claims", {}).get(key)
    if prior:
        if prior.get("verified"):
            return skip("今天已完成此项占卜，沿用已核对的回执", verified=True, choice=choice)
        raise TaskError("witch_claim_unconfirmed", "今天的占卜存在未确认提交，停止重复消耗次数")
    await open_witch(game)
    index, label = CHOICES[choice]
    before = await read_counts(game)
    if before[index] == 0:
        await game.press("Escape")
        await game.wait_map()
        return skip("此项占卜次数已用完", verified=True, choice=choice)
    await game.tap(CENTERS[index], 0.65, settle=0.4)
    frame = await game.frame(fresh=True)
    if selected_card(frame.pixels) != index:
        raise TaskError("witch_selection_unconfirmed", "未确认占卜选项的高亮边框，停止提交")
    button = await divination_button(game)
    pending = skip(
        "占卜即将提交，等待结果与次数核对",
        choice=choice,
        game_date=date,
        before=before,
        claim_state="pending",
    )
    publish(game, key, pending)
    try:
        # Exactly one submission. Pending receipt survives an ambiguous result.
        await game.tap(*button)
        await game.wait_text(
            [label, "佚闻", "侠闻"] if index == 0 else label, (0.34, 0.38, 0.32, 0.2), timeout=15
        )
        text = [h.text for h in await game.texts((0.18, 0.55, 0.64, 0.2)) if h.score >= 0.85]
        if not text:
            raise TaskError("witch_result_unreadable", "占卜结果内容未确认")
        await game.capture_evidence("witch_divination_result")
        await game.press("Escape")
        game.current = None
        after = await read_counts(game)
        if not verify_decrement(before, after, index):
            raise TaskError("witch_count_mismatch", "占卜前后次数未对应减少一次")
    except TaskError as error:
        raise TaskError(
            "witch_claim_unconfirmed",
            "已提交占卜，但结果未完整核对；停止重复提交",
            details={"before": before, "choice": choice, "cause": error.code},
        ) from error
    result = complete(
        "已完成魔女之家占卜并核对次数",
        choice=choice,
        game_date=date,
        before=before,
        after=after,
        result_text=text,
        claim_state="confirmed",
    )
    publish(game, key, result)
    await game.press("Escape")
    await game.wait_map()
    return result
