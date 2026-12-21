"""Weekly treasure vault. Check the record inside the challenge panel."""

import asyncio
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np

from cloud_nte.game.combat.automatic_combat import prepare
from cloud_nte.game.common.parsing import integer_amount
from cloud_nte.game.common.visual import normalized_text
from cloud_nte.runtime.browser import TaskError

PROMPTS = (0.56, 0.38, 0.27, 0.35)
TITLE = (0.43, 0.17, 0.14, 0.09)
RECORD = (0.56, 0.55, 0.21, 0.06)
START = (0.525, 0.716, 0.16, 0.10)
CANCEL = (0.32, 0.716, 0.16, 0.10)


def reference(frame):
    return cv2.resize(frame.pixels, (1920, 1080))


def highlighted(frame, y):
    row = round(y * 1080)
    strip = reference(frame)[row - 16 : row + 17, 1156:1210].astype(np.int16)
    b, g, r = cv2.split(strip)
    return np.mean((r - g > 60) & (r - b > 25) & (r > 150)) > 0.24


async def room_entry(game, *, walk):
    if walk:
        # Verified spawn at the apartment door, facing the window.
        await game.browser.input.hold("w", 0.95)
        await asyncio.sleep(0.35)
        await game.browser.input.hold("a", 1.26)
        await asyncio.sleep(0.65)
    for attempt in range(3):
        hits = await game.texts(PROMPTS, fresh=True)
        if walk and attempt == 0 and not hits:
            # Clear the dining chair towards the window before moving left.
            game.ctx.log("未见玛门交互，向窗边绕过餐椅后贴近电视柜")
            await game.browser.input.hold("w", 0.26)
            await game.browser.input.hold("a", 0.42)
            await asyncio.sleep(0.65)
            hits = await game.texts(PROMPTS, fresh=True)
        target = next(
            (h for h in hits if h.score >= 0.85 and normalized_text(h.text) == "进入贪世宝库"), None
        )
        if not target:
            # Beside the TV the switch alone can be in range. Step back
            # slightly once, then reread the interaction list before pressing F.
            if (
                walk
                and attempt == 0
                and any(h.score >= 0.85 and normalized_text(h.text) == "开关" for h in hits)
            ):
                await game.browser.input.hold("s", 0.16)
                await asyncio.sleep(0.7)
                continue
            break
        if highlighted(game.current, target.y):
            await game.press("f")
            await game.wait_text("玛门", TITLE, timeout=6)
            return
        active = [h for h in hits if 0.62 < h.x < 0.77 and highlighted(game.current, h.y)]
        if len(active) != 1:
            break
        distance = round((target.y - active[0].y) / 0.057)
        if not 1 <= abs(distance) <= 3:
            break
        await game.scroll(120 * distance, x=0.5, y=0.5)
    raise TaskError(
        "mammon_entry_missing", "未确认选中「进入贪世宝库」，请检查维纳公寓电视旁的玛门位置"
    )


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
            and await game.find("本期最高夺金记录", RECORD)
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


async def inspect_entry(game, config, *, walk):
    await prepare(game, config, force=True)
    await room_entry(game, walk=walk)
    return await panel_record(game)


async def panel_record(game):
    record = await read_record(game)
    await game.capture_evidence("mammon_record", fresh=False)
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
    button = await overview_button(game)
    if not button:
        tile = await game.find("玛门", (0.01, 0.16, 0.28, 0.68), fresh=True, score=0.85)
        if tile:
            await game.tap(tile.x, tile.y - 0.075)
            await game.click_text("赋能总览", (0.86, 0.14, 0.12, 0.06), timeout=4)
            button = await overview_button(game)
    # The list may open at the bottom and ignore wheel events in the cloud client.
    for _ in range(2):
        if button or not await game.find("一键领取", (0.75, 0.88, 0.22, 0.10)):
            break
        await game.drag((0.83, 0.32), (0.83, 0.83))
        button = await overview_button(game)
    if not button:
        raise TaskError("mammon_entry_missing", "未定位赋能总览中玛门的挑战按钮")
    y, dim = button
    await game.capture_evidence("mammon_overview", fresh=False)
    await game.tap(0.937, y)
    try:
        await game.wait_text("玛门", TITLE, timeout=6)
    except TaskError as error:
        if error.code != "game_page_not_recognized" or not dim:
            raise
        # Never treat a failed transition or an unreadable panel as permission to retry.
        for _ in range(2):
            current = await overview_button(game)
            if not current or not current[1] or abs(current[0] - y) > 0.01:
                raise
            if not await game.find("赋能总览", (0.86, 0.14, 0.12, 0.06)):
                raise
        game.ctx.log("赋能总览中的玛门挑战按钮置灰，保持在总览并跳过本周挑战")
        return False
    game.ctx.log("已从赋能总览直接打开玛门挑战框")
    return True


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
    arena = (0.017, 0.18, 0.19, 0.21)
    await game.wait_text("本次夺金记录", arena, timeout=45)
    if not await game.find("本期最高夺金记录", arena):
        raise TaskError("mammon_arena_unknown", "未同时识别两项夺金记录，未继续移动")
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
        return {"reason": f"{house} 暂无已验证的玛门室内路线"}
    direct = await overview_entry(game)
    if not direct:
        # The overview row is the authoritative entry.  A dim challenge
        # button means the weekly record cannot be challenged, so do not walk
        # to the TV interaction as a fallback and risk leaving the furniture
        # panel in an unexpected state.
        return {
            "previous": None,
            "reason": "赋能总览中的玛门挑战按钮不可用，跳过本周挑战",
        }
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
