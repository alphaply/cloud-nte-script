"""Bounded browser combat; no Windows hooks, background global keys or blind success."""

import asyncio
import time

import cv2

from cloud_nte.game.combat.basic_attack import basic_attack
from cloud_nte.game.combat.combat_capture import TILES
from cloud_nte.game.combat.combat_observer import (
    counter_progress,
    domain_heading_visible,
    read_counter_pixels,
)
from cloud_nte.game.common.targets import engage_visible_enemy
from cloud_nte.game.common.visual import VisualGame
from cloud_nte.planning.routine import CombatConfig
from cloud_nte.runtime.browser import TaskError


def domain_counter_tile(frame):
    pixels = frame.pixels
    if pixels.shape[:2] != (1080, 1920):
        pixels = cv2.resize(pixels, (1920, 1080), interpolation=cv2.INTER_AREA)
    x, y, width, height, _, _ = TILES["counter"]
    return pixels[y : y + height, x : x + width]


async def encounter_progress(game: VisualGame) -> tuple[int, int] | None:
    counter = domain_counter_tile(await game.frame(fresh=True))

    async def read_pixels(crop):
        return await asyncio.to_thread(game.vision.text, crop)

    game.domain_combat_heading = domain_heading_visible(counter)
    result = await read_counter_pixels(counter, read_pixels)
    return counter_progress(result)[0]


def battle_active(game, progress, progress_reader):
    if progress is not None:
        return progress[0] < progress[1]
    return progress_reader is None and getattr(game, "domain_combat_heading", False)


async def fight(
    game: VisualGame,
    config: CombatConfig,
    *,
    evidence_prefix="combat",
    progress_reader=None,
    advance=True,
) -> dict:
    if config.mode == "automatic":
        from cloud_nte.game.combat.automatic_combat import fight as automatic_fight

        return await automatic_fight(
            game,
            config,
            evidence_prefix=evidence_prefix,
            progress_reader=progress_reader,
            advance=advance,
        )
    read = progress_reader or encounter_progress
    progress = await read(game)
    # The arena heading can render before its numeric counter during the fade-in.
    for _ in range(6):
        if progress is not None or battle_active(game, progress, progress_reader):
            break
        await asyncio.sleep(0.5)
        progress = await read(game)
    if progress is None and not battle_active(game, progress, progress_reader):
        raise TaskError("combat_not_confirmed", "未确认异象界域的敌人计数，未发送战斗输入")
    start = time.monotonic()
    cycles = 0
    missing_since = None
    last_progress = progress
    last_change = start
    try:
        # Domain spawn points face their arena. Advance in a bounded burst before
        # starting skills; no unbounded movement while image recognition is slow.
        if advance and (progress is None or progress[0] == 0):
            await engage_visible_enemy(game, initial=True)
        game.current = None
        while time.monotonic() - start < config.timeout_seconds:
            progress = await read(game)
            if await game.find(
                ["挑战失败", "全员倒下", "重新挑战", "队伍全灭"],
                (0.2, 0.15, 0.6, 0.7),
                contains=True,
            ):
                raise TaskError("combat_defeat", "已识别战败状态，已释放战斗按键")
            if await game.find(["挑战成功", "挑战完成"], (0.2, 0.1, 0.6, 0.55), contains=True):
                await game.capture_evidence(evidence_prefix + "_cleared")
                return {
                    "cleared": True,
                    "cycles": cycles,
                    "elapsed_seconds": round(time.monotonic() - start, 1),
                }
            if not battle_active(game, progress, progress_reader):
                missing_since = missing_since or time.monotonic()
                if time.monotonic() - missing_since > 10:
                    raise TaskError(
                        "combat_result_unconfirmed",
                        "战斗计数已满或持续不可见，但未确认胜利，停止发送输入",
                    )
                await asyncio.sleep(0.5)
                continue
            missing_since = None
            if progress != last_progress:
                last_progress, last_change = progress, time.monotonic()
            elif time.monotonic() - last_change > 20:
                await engage_visible_enemy(game)
                last_change = time.monotonic()
            for action in config.actions:
                observed = await read(game)
                if not battle_active(game, observed, progress_reader):
                    break
                await game.checkpoint()
                if action.key == "attack":
                    await basic_attack(game, action.hold_seconds)
                else:
                    await game.browser.input.hold(action.key, action.hold_seconds)
                game.current = None
                await asyncio.sleep(action.wait_seconds)
            cycles += 1
            if cycles % 5 == 0:
                count = f"{progress[0]}/{progress[1]}" if progress else "数字暂不可读"
                game.ctx.log(f"战斗进行中：计数 {count}，动作循环 {cycles}")
        await game.capture_evidence(evidence_prefix + "_timeout")
        raise TaskError("combat_timeout", "达到单场战斗超时，停止当前挑战")
    finally:
        await game.browser.input.release()
