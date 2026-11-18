# SPDX-License-Identifier: GPL-3.0-only
"""Bounded door combat, adapted from OK-NTE's clear_current_combat.

Reference: BnanZ0/ok-nte e684d80fbbc360fc6bde7a5d7747b209432a362a.
Read the decoded video only while stopped at a door; resume the route's small
HUD capture after combat. Combat adds no direction keys or camera rotation.
"""

import time

import cv2
import numpy as np

from cloud_nte.browser import TaskError
from cloud_nte.game.combat_hud import skill_reading


def enemy_bars(pixels, *, minimum_width=8):
    """Thin saturated red rectangles in the scene, excluding the player's HUD."""
    roi = pixels[:960, 190:1720]
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    b, g, r = cv2.split(roi)
    mask = ((hsv[..., 1] >= 190) & (hsv[..., 2] >= 175)
            & (r >= 210) & (g >= 20) & (g <= 80) & (b >= 20) & (b <= 100))
    contours, _ = cv2.findContours(mask.astype(np.uint8), cv2.RETR_EXTERNAL,
                                   cv2.CHAIN_APPROX_SIMPLE)
    bars = []
    for contour in contours:
        x, y, w, h = cv2.boundingRect(contour)
        if minimum_width <= w <= 155 and 3 <= h <= 10 and w >= h*3:
            if mask[y:y+h, x:x+w].mean() >= .7:
                bars.append((190+x, y, w, h))
    return bars


async def rotation_turn(route, slot, last_cast):
    """The user-requested second-elevator rotation: Q/E and grounded attacks."""
    await route._begin_character_switch(route.ROLE_FIGHTER, [slot], True)
    for key, center, settle, debounce in (("q", 1813, 1.8, 8), ("e", 1675, .8, 4)):
        await route.read_checkpoint()
        ready = skill_reading(route.pixels, [], center).ready
        if (ready and route.active_slot == slot
                and time.monotonic()-last_cast.get((slot, key), -100) >= debounce):
            route.game.ctx.log(f"粉爪第二部电梯：{slot} 号位释放 {key.upper()}")
            await route.send_key(key, down_time=.08)
            last_cast[slot, key] = time.monotonic()
            await route.sleep(settle)
    for _ in range(3):
        await route.read_checkpoint()
        # During Q the portrait highlight can briefly move or disappear.
        # Wait for the selected fighter before sending a grounded attack.
        if route.active_slot != slot and not await route.wait_until(
                lambda: route.active_slot == slot, time_out=2.5, settle_time=.15):
            return
        await route.mouse_down()
        try:
            await route.sleep(.08)
        finally:
            await route.mouse_up()
        await route.sleep(.3)


async def clear_door_combat(route, *, rotation=False):
    fighters = list(route.roles.get("fighters", []))
    if not fighters:
        raise TaskError("heist_fighter_missing", "未配置战斗角色，不能处理堵门敌人")
    held, picking = set(route.held), route.pick
    route.pick = False
    async with route.f_lock:
        await route.controls.release()
    route.held.clear()
    route.mouse_held.clear()
    layout, size = route.frames.layout, route.frames.size
    finished, cleared, engaged = False, False, False
    try:
        async with route.observation_lock:
            route.combat_mode = True
            route.frames.layout = {"scene": (0, 0, 1920, 1080, 0, 0)}
            route.frames.size = (1920, 1080)
            route.pixels = None
        # Do not attack without observing an enemy. A missed/absent enemy is
        # not reported as a confirmed kill; the caller still verifies the door.
        for _ in range(3):
            await route.read_checkpoint()
            if enemy_bars(route.pixels, minimum_width=30):
                engaged = True
                break
            await route.sleep(.2)
        if not engaged:
            finished = True
            return False
        # A low/red portrait arc must not exclude a living fighter. Switching
        # a fallen configured fighter is handled by the heist revival flow.
        slot = fighters[0]
        route.game.ctx.log(f"粉爪：发现堵门敌人，切换 {slot} 号位清怪")
        await route._begin_character_switch(route.ROLE_FIGHTER, [slot], True)
        deadline, quiet_since = time.monotonic()+60, None
        turn, last_cast = 0, {}
        while time.monotonic() < deadline:
            await route.read_checkpoint()
            if rotation:
                await rotation_turn(route, fighters[turn % len(fighters)], last_cast)
                turn += 1
            else:
                # Other upstream fallback branches retain their original inputs.
                await route.send_key_down("space")
                await route.sleep(.05)
                await route.mouse_down()
                await route.sleep(.05)
                await route.send_key_up("space")
                await route.sleep(.05)
                await route.mouse_up()
                await route.sleep(.5)
                await route.send_key(str(slot), down_time=.02)
            await route.read_checkpoint()
            if not enemy_bars(route.pixels) and route.active_slot is not None:
                quiet_since = quiet_since or time.monotonic()
                if time.monotonic()-quiet_since >= 2:
                    cleared = True
                    route.game.ctx.log("粉爪：清怪分支结束，切回跑图角色并核对电梯")
                    break
            else:
                quiet_since = None
        if not cleared:
            raise TaskError("heist_combat_timeout", "门前战斗超过 60 秒，停止本轮")
        await route.switch_to_runner(check_switched=True)
        finished = True
        return True
    finally:
        await route.controls.release()
        route.held.clear()
        route.mouse_held.clear()
        async with route.observation_lock:
            route.frames.layout, route.frames.size = layout, size
            route.combat_mode = False
            route.pixels = None
        if finished:
            route.pick = picking
            for key in held:
                await route.send_key_down(key)
