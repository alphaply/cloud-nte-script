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


async def _select_neutral_furniture(game):
    """Keep the list on a non-Mammon tile before opening its challenge dialog.

    Selecting Mammon changes the row button to a dim selected-state pill. The
    game still displays the word "挑战", but that selected-state control does
    not open the challenge dialog on the cloud client. The normal furniture
    tile is only a display reset and does not change any reward state.
    """
    await _tap_furniture_tile(game, 0.068, 0.356, settle=1.5)
    game.ctx.log("已点击左侧咕咕警报卡片，保持玛门挑战按钮可交互")


async def _tap_furniture_tile(game, x, y, *, settle=1.5):
    """Click a left furniture card without refocusing the cloud video."""
    bounds = await game.browser.page.locator("#gameVideo video").bounding_box()
    if not bounds:
        raise TaskError("no_video", "游戏画面不可见，已停止输入")
    px = bounds["x"] + x * bounds["width"]
    py = bounds["y"] + y * bounds["height"]
    await game.browser.page.mouse.move(px, py)
    await asyncio.sleep(0.10)
    await game.browser.page.mouse.click(px, py, delay=80, button="left")
    game.current = None
    await asyncio.sleep(settle)


async def _refresh_mammon_selection(game):
    """Toggle Mammon and a neutral card until the challenge pill refreshes.

    After reopening the overview, the cloud client can keep the previous
    selection state in the right-hand list.  In that state the Mammon pill is
    rendered gray and ignores clicks.  Selecting Mammon and then an ordinary
    activated furniture card forces the client to rebuild the row, after which
    the same challenge control is rendered yellow and accepts the click.
    """
    button = None
    for cycle in range(1, 4):
        await _tap_furniture_tile(game, 0.242, 0.356, settle=1.8)
        game.ctx.log(f"玛门家具切换第 {cycle} 轮：已点击左侧玛门卡片")
        button = await overview_button(game)
        if button and not button[1]:
            return button
        await _tap_furniture_tile(game, 0.068, 0.356, settle=2.0)
        game.ctx.log(f"玛门家具切换第 {cycle} 轮：已点击左侧咕咕警报卡片")
        button = await overview_button(game)
        game.ctx.log(
            f"玛门家具切换第 {cycle} 轮：切回咕咕警报后按钮为"
            f"{'灰态' if button and button[1] else '黄色或未读'}"
        )
        if button and not button[1]:
            return button
    return button


async def _tap_challenge(game, x, y):
    """Send the same short browser click as the diagnostic console.

    Focusing the video immediately before this particular overlay click can
    consume the first cloud-side pointer event. The page is already focused by
    the preceding OCR read, so move, settle briefly, and click directly.
    """
    bounds = await game.browser.page.locator("#gameVideo video").bounding_box()
    if not bounds:
        raise TaskError("no_video", "游戏画面不可见，已停止输入")
    px = bounds["x"] + x * bounds["width"]
    py = bounds["y"] + y * bounds["height"]
    await game.browser.page.mouse.move(px, py)
    await asyncio.sleep(0.10)
    await game.browser.page.mouse.click(px, py, delay=80, button="left")
    game.current = None
    await asyncio.sleep(0.40)


async def _locate_overview_button(game):
    """Read the visible Mammon row after a left-card selection."""
    return await overview_button(game)


async def overview_entry(game):
    button = await overview_button(game)
    if not button:
        await _tap_furniture_tile(game, 0.242, 0.356, settle=1.8)
        button = await overview_button(game)
    await _select_neutral_furniture(game)
    # The previous lookup may have described the selected Mammon row. Read the
    # row again after resetting the left tile so its current button state and
    # y-coordinate drive the click.
    button = await overview_button(game)
    # A freshly reopened overview can expose a gray selected-state pill.  It
    # is not a reliable disabled signal.  Toggle the left cards once, then
    # locate the row again because selecting a card resets the list scroll.
    # Always perform the explicit left-card toggle.  The right-hand row can be
    # outside the visible list after reopening, so a missing OCR hit cannot
    # skip the refresh cycle.
    button = await _refresh_mammon_selection(game)
    if not button:
        raise TaskError("mammon_entry_missing", "未定位赋能总览中玛门的挑战按钮")
    y, _dim = button
    await game.capture_evidence("mammon_overview", fresh=False)
    # The challenge label remains clickable when its pill is rendered gray.
    # Prefer the OCR hit over a fixed x coordinate so the click lands on the
    # text control at every client scale.
    challenge_hit = await game.find(
        "挑战",
        (0.84, max(0, y - 0.07), 0.16, 0.14),
        fresh=True,
        contains=True,
    )
    game.ctx.log(
        f"玛门挑战按钮点击：OCR={'已定位' if challenge_hit else '未定位'}，"
        f"坐标 {challenge_hit.x if challenge_hit else 0.937:.3f},"
        f"{challenge_hit.y if challenge_hit else y:.3f}"
    )
    points = [(challenge_hit.x, challenge_hit.y)] if challenge_hit else []
    points.extend(((0.937, y), (0.937, min(1, y + 0.018)), (0.937, max(0, y - 0.018))))
    opened = False
    for index, (x, point_y) in enumerate(points):
        # Match the diagnostic console's short click. A long hover/press can
        # leave the cloud-side pill in its dim hover state without opening the
        # dialog even though the same coordinate works with a short click.
        await _tap_challenge(game, x, point_y)
        try:
            await game.wait_text("玛门", TITLE, timeout=18)
        except TaskError as error:
            if error.code != "game_page_not_recognized":
                raise
            try:
                # The challenge row can remain gray while still accepting the
                # click. The popup record is the only source of truth.
                await game.wait_text(
                    ["本期最高夺金记录", "本周最高夺金记录"],
                    RECORD,
                    timeout=12,
                    contains=True,
                )
            except TaskError:
                if index == len(points) - 1:
                    raise
                game.ctx.log(f"玛门挑战点击后仍在总览，尝试第 {index + 2} 个按钮落点")
                continue
        opened = True
        break
    if not opened:
        raise TaskError("mammon_panel_unknown", "点击玛门挑战后未打开挑战弹窗")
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
    # The two record labels animate independently when the arena opens.  The
    # current-record label is enough to prove that the challenge panel has
    # transitioned into the arena.  The weekly label can be missed by OCR on
    # the first burst frame even though it is visibly present, so do not turn a
    # successful challenge into a failure on that transient read.
    await game.wait_text("本次夺金记录", arena, timeout=45)
    if not await game.find(["本期最高夺金记录", "本周最高夺金记录"], arena, contains=True):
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
        return {"reason": f"{house} 暂无已验证的玛门室内路线"}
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
