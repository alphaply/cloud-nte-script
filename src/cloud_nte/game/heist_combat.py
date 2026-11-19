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


async def clear_door_combat(route, *, first_elevator=False, gallery=False):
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
    finished, cleared = False, False
    try:
        async with route.observation_lock:
            route.combat_mode = True
            route.frames.layout = {"scene": (0, 0, 1920, 1080, 0, 0)}
            route.frames.size = (1920, 1080)
            route.pixels = None
        # At the scripted first-lift fight enemies can be behind the camera.
        # Optional recovery fights elsewhere need a visible enemy to begin.
        rotate = first_elevator or gallery
        location = "藏品层" if gallery else "第一部电梯"
        engaged = rotate
        if not rotate:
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
        slot = route.combat_fighter = fighters[0]
        if rotate:
            order = " → ".join(str(fighter) for fighter in fighters)
            route.game.ctx.log(f"粉爪：{location}，配置战斗位 {order}，由 {slot} 号位开始轮换")
        else:
            route.game.ctx.log(f"粉爪：发现堵门敌人，切换 {slot} 号位清怪")
        await route._begin_character_switch(route.ROLE_FIGHTER, [slot], True)
        limit = 120 if gallery else 60
        deadline, quiet_since = time.monotonic()+limit, None
        served = set()
        basic_attacks = 0
        switched_at = time.monotonic()
        while time.monotonic() < deadline:
            await route.read_checkpoint()
            if rotate:
                if route.active_slot != route.combat_fighter:
                    quiet_since = None
                    await route.sleep(.15)
                    continue
                # Use the existing decoded combat frame. No OCR or extra frame
                # capture is needed to decide whether E or Q is available.
                for key, center in (("e", 1675), ("q", 1813)):
                    if key not in served and skill_reading(route.pixels, (), center).ready:
                        route.game.ctx.log(f"粉爪：{location}，{route.active_slot} 号位按 {key.upper()}")
                        await route.send_key(key, down_time=.1)
                        served.add(key)
                        await route.sleep(.35 if key == "e" else 1.0)
                        break
                else:
                    key = None
                if key is not None:
                    continue
            jump = not gallery or basic_attacks % 3 == 2
            if jump:
                await route.send_key_down("space")
                await route.sleep(.05)
            await route.mouse_down()
            await route.sleep(.05)
            if jump:
                await route.send_key_up("space")
                await route.sleep(.05)
            await route.mouse_up()
            basic_attacks += 1
            await route.sleep(.5 if jump else .22)
            await route.read_checkpoint()
            enemies = enemy_bars(route.pixels)
            if first_elevator and not enemies:
                from cloud_nte.game.heist_adapter import HeistVision

                # During Sakiri's E the guard's bar can leave the frame. A
                # visibly red door fan still means the guard has not fallen.
                enemies = HeistVision.cleared_lift_center(route.pixels, locked=True) is not None
            if gallery:
                from cloud_nte.game.heist_gallery import guard_bars

                enemies = enemies or guard_bars(cv2.resize(route.pixels, (640, 360), interpolation=cv2.INTER_AREA))
            if not rotate:
                await route.send_key(str(route.combat_fighter), down_time=.02)
            if not enemies and route.active_slot is not None:
                quiet_since = quiet_since or time.monotonic()
                if time.monotonic()-quiet_since >= 2:
                    cleared = True
                    route.game.ctx.log("粉爪：敌方血条已连续消失 2 秒，结束跳攻")
                    break
            else:
                quiet_since = None
                if rotate and enemies and time.monotonic()-switched_at >= 3:
                    current = route.combat_fighter
                    index = fighters.index(current)
                    order = fighters[index+1:] + fighters[:index]
                    next_slot = next((s for s in order if str(s) not in route._dead_fighter_keys), None)
                    if next_slot is not None:
                        route.combat_fighter = next_slot
                        await route._begin_character_switch(route.ROLE_FIGHTER, [next_slot], True)
                        route.game.ctx.log(f"粉爪：{location}，轮换到 {route.combat_fighter} 号位")
                    served.clear()
                    switched_at = time.monotonic()
        if not cleared:
            raise TaskError("heist_combat_timeout", f"{location if rotate else '门前'}战斗超过 {limit} 秒，停止本轮")
        route.combat_fighter = None
        await route.switch_to_runner(check_switched=True)
        finished = True
        return True
    finally:
        route.combat_fighter = None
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
