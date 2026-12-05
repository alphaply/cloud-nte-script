"""Use the game's level-based batch proposal only within the configured gift budget."""

from cloud_nte.game.common.parsing import integer_amount
from cloud_nte.runtime.browser import TaskError

TITLE = (0.4, 0.1, 0.2, 0.07)
DAILY = (0.43, 0.925, 0.2, 0.05)
LIST = (0.399, 0.48, 0.443, 0.197)
CARD = (778 / 1920, 584 / 1080, 110 / 1920, 110 / 1080)


def crop(frame, region):
    x, y, w, h = region
    return frame.pixels[
        round(y * frame.height) : round((y + h) * frame.height),
        round(x * frame.width) : round((x + w) * frame.width),
    ]


def daily_checked(frame):
    # The empty ring and the tick have distinct centers. The surrounding label
    # and batch title are verified separately before using this fixed control.
    pixels = crop(frame, (841 / 1920, 1015 / 1080, 18 / 1920, 18 / 1080)).astype("int16")
    b, g, r = (pixels[:, :, index] for index in range(3))
    return bool(((r > 150) & (g < 125) & (b > 80) & (r - g > 50)).mean() > 0.2)


def only_matching_item(frame, reference):
    import cv2

    # A proposal may silently include unlimited items or several kinds of gifts.
    # Support one verified ordinary kind; any other occupied/unclear slot causes
    # a return to individual giving. Never infer an unreadable slot is empty.
    rest = crop(frame, (900 / 1920, 580 / 1080, 700 / 1920, 145 / 1080))
    if rest.size == 0 or rest.std() > 6 or int(rest.max()) - int(rest.min()) > 24:
        return False
    card = cv2.resize(crop(frame, CARD), (96, 96), interpolation=cv2.INTER_AREA)
    template = cv2.cvtColor(reference[28:70, 10:86], cv2.COLOR_BGR2GRAY)
    if template.std() < 12:
        return False
    current = cv2.cvtColor(card[24:74, 6:90], cv2.COLOR_BGR2GRAY)
    return float(cv2.matchTemplate(current, template, cv2.TM_CCOEFF_NORMED).max()) >= 0.9


async def proposal_count(game, reference, limit):
    frame = await game.frame(fresh=True)
    if not daily_checked(frame) or not only_matching_item(frame, reference):
        return None
    counts = [
        value
        for hit in await game.texts(LIST)
        if hit.score >= 0.9
        and 0.41 < hit.x < 0.455
        and 0.64 < hit.y < 0.67
        and (value := integer_amount(hit.text)) is not None
    ]
    return counts[0] if len(counts) == 1 and 2 <= counts[0] <= limit else None


async def close_batch(game):
    if not await game.find("批量赠送", TITLE, fresh=True):
        raise TaskError("gift_batch_state_unknown", "批量赠送页面状态不明，停止发送")
    await game.tap(0.821, 0.137)
    await game.wait_text("角色喜爱", (0.6, 0.27, 0.25, 0.07), timeout=8)


async def try_batch(game, target, before, slot, quantity, pending):
    from cloud_nte.game.modules.gifts.gifts import (
        confirm_gift_debit,
        decline_rare_gift,
        icon_image,
        select_gift,
    )

    limit = min(pending, before["daily"], before["character"], quantity - target.inventory_reserve)
    if before["special"] or limit < 2:
        return None
    reference = icon_image(await game.frame(fresh=True), slot)
    await game.click_text("批量赠送", (0.72, 0.75, 0.15, 0.08))
    await game.wait_text("批量赠送", TITLE)
    label = await game.wait_text("使用每日赠送次数", DAILY)
    if not daily_checked(await game.frame(fresh=True)):
        await game.tap(label.x - label.width / 2 - 0.012, label.y)
    count = await proposal_count(game, reference, limit)
    if count is None:
        await close_batch(game)
        restored = await select_gift(game, slot, target.character)
        if restored != before:
            raise TaskError("gift_count_changed", "查看批量方案后赠礼次数变化，停止发送")
        game.ctx.log("批量方案未满足所选普通礼物、份数或保留量，改为逐份核对赠送")
        return None
    # Re-read after the first frame; a cloud-side recalculation may still be in
    # flight after enabling daily gifts. A changing proposal is never submitted.
    if await proposal_count(game, reference, limit) != count:
        raise TaskError("gift_batch_proposal_changed", "批量礼物方案仍在变化，停止发送")
    await game.click_text("赠送", (0.42, 0.81, 0.16, 0.07), settle=1)
    rare = await decline_rare_gift(game)
    # Some game versions keep this dialog after submission. Closing it only
    # reveals the original counters; the send itself is never repeated.
    if await game.find("批量赠送", TITLE, fresh=True):
        await close_batch(game)
    await game.wait_text("角色喜爱", (0.6, 0.27, 0.25, 0.07), timeout=12)
    restored = await select_gift(game, slot, target.character)
    if rare:
        if restored != before:
            raise TaskError("gift_count_changed", "取消稀有批量礼物后次数变化，已暂停赠礼")
        raise TaskError("gift_rare_prompt", "已取消稀有批量礼物，保留赠礼次数")
    receipt = await confirm_gift_debit(game, target, before, count)
    return {**receipt, "delivery": "batch"}
