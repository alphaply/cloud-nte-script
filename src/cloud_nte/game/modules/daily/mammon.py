"""Weekly treasure vault. Check the record inside the challenge panel."""

import asyncio
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np

from cloud_nte.game.common.parsing import integer_amount
from cloud_nte.game.common.visual import normalized_text
from cloud_nte.runtime.browser import TaskError

TITLE = (0.43, 0.17, 0.14, 0.09)
RECORD = (0.56, 0.55, 0.21, 0.06)
START = (0.525, 0.716, 0.16, 0.10)
CANCEL = (0.32, 0.716, 0.16, 0.10)


def reference(frame):
    return cv2.resize(frame.pixels, (1920, 1080))


@lru_cache(maxsize=1)
def zero_template():
    asset = Path(__file__).resolve().parents[2] / "assets/mammon_zero.png"
    return cv2.imdecode(np.frombuffer(asset.read_bytes(), np.uint8), cv2.IMREAD_GRAYSCALE)


def single_zero(frame):
    # Never mistake the final digit of 56,500 for a zero record.
    gray = cv2.cvtColor(reference(frame)[664:718, 1230:1450], cv2.COLOR_BGR2GRAY)
    if gray[3:-3, 3:174].std() > 6 or gray[3:-3, 3:174].min() < 165:
        return False
    return cv2.matchTemplate(gray[:, 174:], zero_template(), cv2.TM_CCOEFF_NORMED).max() >= 0.92


async def read_record(game):
    values = []
    for _ in range(2):
        if not (
            await game.find("玛门", TITLE, fresh=True)
            and await game.find(["本期最高夺金记录", "本周最高夺金记录"], RECORD, fresh=True, contains=True)
            and await game.find("开始挑战", START)
        ):
            raise TaskError("mammon_panel_unknown", "未确认玛门挑战框和本期最高夺金记录")
        if single_zero(game.current):
            values.append(0)
        else:
            amounts = [
                v
                for h in await game.texts((0.64, 0.606, 0.113, 0.067))
                if h.score >= 0.85 and (v := integer_amount(h.text)) and v > 0
            ]
            if len(amounts) == 1:
                values.append(amounts[0])
    if len(values) != 2 or values[0] != values[1]:
        raise TaskError("mammon_record_unreadable", "本期最高夺金记录未读清，不发起挑战")
    return values[0]


async def panel_record(game):
    record = await read_record(game)
    await game.capture_evidence("mammon_record", fresh=False, required=True)
    game.ctx.log(f"玛门本期最高夺金记录 {record:,} 方斯")
    return record


async def overview_button(game):
    card = await game.find("玛门", (0.74, 0.24, 0.15, 0.58), fresh=True, score=0.85)
    if not card:
        return None
    # The detector often misses the dim label. Read the button on this row only.
    row = round(card.y * 1080)
    crop = reference(game.current)[row - 13 : row + 14, 1772:1826]
    label, score = await asyncio.to_thread(game.vision.text_line, crop)
    if score >= 0.85 and normalized_text(label) == "挑战":
        return card.y, np.median(crop[:, :, 2]) < 140
    return None


async def overview_entry(game):
    """Refresh the selected card without leaving the overview or moving the list."""
    click = dict(focus_game=False, hover_settle=.10, press_ms=80)
    for cycle in range(1, 4):
        await game.tap(.068, .356, settle=1.5, **click)
        game.ctx.log(f"玛门家具切换第 {cycle} 轮，已点击左侧咕咕警报")
        await game.tap(.242, .356, settle=1.8, **click)
        game.ctx.log(f"玛门家具切换第 {cycle} 轮，已点击左侧玛门")
        button = await overview_button(game)
        if not button:
            if cycle == 3 or not await game.find("赋能总览", (.85, .13, .14, .09), fresh=True):
                raise TaskError("mammon_entry_missing", "未定位赋能总览中玛门的挑战按钮")
            continue
        y, dim = button
        await game.capture_evidence("mammon_overview", fresh=False, required=True)
        # The dim and yellow versions can both open the record panel. Keep
        # the click on the verified row even if full-frame OCR misses it.
        hit = await game.find("挑战", (.89, y - .036, .1, .072))
        x, y = (hit.x, hit.y) if hit else (.937, y)
        game.ctx.log(f"点击玛门挑战，按钮{'偏暗' if dim else '明亮'}，坐标 {x:.3f},{y:.3f}")
        await game.tap(x, y, settle=.4, **click)
        try:
            await game.wait_text("玛门", TITLE, timeout=18)
        except TaskError as error:
            if error.code != "game_page_not_recognized":
                raise
            if not await game.find(["本期最高夺金记录", "本周最高夺金记录"],
                                   RECORD, fresh=True, contains=True):
                # Only retry the reversible entry when we can still see the
                # overview. Do not issue input into an unknown dialog.
                if cycle == 3 or not await game.find("一键领取", (.74, .88, .25, .11), fresh=True):
                    raise TaskError("mammon_panel_unknown", "点击玛门挑战后未确认挑战弹窗") from error
                game.ctx.log("等待弹窗超时，仍在赋能总览，重新切换左侧卡片")
                continue
        game.ctx.log("已从赋能总览直接打开玛门挑战框")
        return


async def fight_vault(game, config):
    from cloud_nte.game.combat.continuous_combat import fight
    from cloud_nte.game.modules.stamina.hunter_combat import HunterObserver, identify_boss_plate

    deadline = asyncio.get_running_loop().time() + 45
    try:
        while asyncio.get_running_loop().time() < deadline:
            frame = await game.frame(fresh=True)
            plate = await identify_boss_plate(game, frame, "玛门")
            if plate:
                await game.capture_evidence("mammon_arena", fresh=False, required=True)
                observer = HunterObserver(game, "玛门", weekly=True)
                observer.plate = plate
                game.ctx.log("已确认玛门，开始贪世宝库战斗")
                return await fight(
                    game,
                    config,
                    evidence_prefix="mammon",
                    progress_reader=observer.read_encounter,
                    advance=True,
                    observer=observer,
                )
            await asyncio.sleep(0.45)
        raise TaskError("mammon_arena_unknown", "未确认玛门战斗状态，未重复发起挑战")
    finally:
        await game.browser.input.release()


async def challenge(game, config):
    if not game.ctx.combat_party:
        raise TaskError("mammon_party_unknown", "未核对出战队伍，未发起挑战")
    if await read_record(game):
        raise TaskError("mammon_record_changed", "夺金记录已变化，未重复挑战")
    await game.click_text("开始挑战", START, timeout=3)
    game.ctx.log("已提交一次玛门挑战，等待贪世宝库")
    await game.wait_text("本次夺金记录", (.017, .18, .19, .21), timeout=45)
    # The weekly label animates independently, below the current-run label.
    if not await game.find(["本期最高夺金记录", "本周最高夺金记录"],
                           (.017, .29, .19, .18), contains=True):
        game.ctx.log("已进入贪世宝库，最高夺金记录标签暂未被 OCR 复核，继续确认玛门战斗")
    await game.capture_evidence("mammon_spawn", fresh=False)
    await game.browser.input.hold("w", 2.35)
    return await fight_vault(game, config)


def reward_amount(hits):
    def amount(x, y):
        values = [
            n
            for h in hits
            if h.score >= 0.85
            and abs(h.x - x) < 0.045
            and abs(h.y - y) < 0.02
            and (n := integer_amount(h.text)) is not None
        ]
        return values[0] if len(values) == 1 else None

    labels = {normalized_text(h.text) for h in hits if h.score >= 0.85}
    reward = amount(0.5, 0.508)
    if {"新奖励", "本次夺金记录"} <= labels and reward and reward == amount(0.67, 0.61):
        return reward
    return None


async def settle(game):
    await game.wait_text("获得道具", (0.36, 0.2, 0.28, 0.11), timeout=12)
    for _ in range(3):
        amount = reward_amount(await game.texts((0.27, 0.33, 0.55, 0.34), fresh=True))
        if amount:
            break
    evidence = await game.capture_evidence("mammon_payment", required=True, fresh=False)
    if not amount:
        raise TaskError(
            "mammon_payment_unknown",
            "已领取纪念品，未核对新奖励和本次夺金记录，请勿重领",
            details={"evidence": evidence},
        )
    game.ctx.log(f"玛门新奖励和本次夺金记录一致，确认 {amount:,} 方斯")
    await game.click_text("退出", (0.29, 0.81, 0.18, 0.10), contains=True, timeout=6)
    await game.wait_map()
    return {"claimed": amount, "evidence": evidence}


async def collect(game):
    from cloud_nte.game.modules.stamina.reward_navigation import approach_treasure, confirm_prompt

    await game.wait_text("挑战成功", (0.3, 0.1, 0.4, 0.22), timeout=6)
    await approach_treasure(game, timeout=75)
    prompt = await confirm_prompt(game)
    if not (
        prompt
        and normalized_text(prompt.text) == "领取纪念品"
        and await game.find("挑战成功", (0.3, 0.1, 0.4, 0.22))
    ):
        raise TaskError("mammon_reward_unknown", "未同时确认挑战成功和领取纪念品，未提交领取")
    await game.press("f")
    return await settle(game)


async def weekly_vault(game, config, house):
    if house != "维纳公寓":
        return {"reason": f"{house} 暂未验证玛门家具入口"}
    # collect_daily leaves the furniture overview open.  Switch the fixed
    # left-side cards directly instead of closing and reopening the overlay.
    await overview_entry(game)
    previous = await panel_record(game)
    if previous:
        await game.click_text("取消", CANCEL, timeout=5)
        if await game.find("异象家具", (0, 0, 0.22, 0.1), fresh=True):
            await game.press("Escape")
        await game.wait_map()
        return {"previous": previous, "reason": f"玛门本期已有 {previous:,} 方斯记录，跳过挑战"}
    combat = await challenge(game, config)
    if not combat.get("cleared"):
        raise TaskError("mammon_not_cleared", "玛门未确认通关，未领取纪念品")
    receipt = await collect(game)
    return {"previous": 0, "combat": combat, **receipt}
