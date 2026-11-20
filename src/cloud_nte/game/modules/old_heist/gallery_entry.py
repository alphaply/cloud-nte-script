"""Clear the gallery entrance and return to the recorded route's start."""

import math
import time
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np

from cloud_nte.game.combat_hud import reference_frame, skill_reading
from cloud_nte.game.modules.old_heist.routes import vision, vision_lift
from cloud_nte.game.modules.old_heist.routes.base import AbortException
from cloud_nte.game.targets import turn as turn_camera


def entry_offset(reference, current):
    """Match static map walls. The player's arrow and sweeping cone are masked."""
    y, x = np.ogrid[-38:38, -38:38]
    ring = (x*x + y*y >= 19**2) & (x*x + y*y <= 35**2)

    def detail(tile):
        gray = cv2.cvtColor(tile, cv2.COLOR_BGR2GRAY).astype(np.float32)
        mask = (ring & (tile.max(axis=2) < 82)).astype(np.float32)
        return (gray - cv2.GaussianBlur(gray, (0, 0), 1.6)) * mask, mask

    ref, ref_mask = detail(reference)
    scene, scene_mask = detail(current)

    def correlate(image, kernel):
        padded = cv2.copyMakeBorder(image, 24, 24, 24, 24, cv2.BORDER_CONSTANT)
        return cv2.matchTemplate(padded, kernel, cv2.TM_CCORR)

    energy = correlate(scene*scene, ref_mask) * correlate(scene_mask, ref*ref)
    scores = correlate(scene, ref) / np.sqrt(np.maximum(1, energy))
    scores[correlate(scene_mask, ref_mask) < 680] = -1
    _, peak, _, (cx, cy) = cv2.minMaxLoc(scores)
    cv2.circle(scores, (cx, cy), 3, -1, -1)
    if peak < .62 or peak - cv2.minMaxLoc(scores)[1] < .07:
        return None
    # Map features have moved by this vector on screen. To return to the
    # reference position the player needs to move in the same map direction.
    return cx - 24, cy - 24


@lru_cache
def gallery_map(name):
    path = Path(__file__).with_name("assets") / f"gallery_map_{name}.png"
    image = cv2.imread(str(path))
    if image is None:
        raise FileNotFoundError(path)
    return image


async def gallery_map_offset(task, name):
    frame = await task.game.frame(fresh=True)
    mini, heading = vision_lift.lobby_camera_view(frame.pixels)
    offset = entry_offset(gallery_map(name), mini)
    task.event("gallery_map_checkpoint", landmark=name, offset=offset, heading=heading)
    return offset


async def fight_at_gallery_entry(task):
    anchor = gallery_map("landing")
    offset = await gallery_map_offset(task, "landing")
    if offset is None or max(abs(v) for v in offset) > 16:
        raise AbortException("小地图未确认到达电梯外的红毯起点，未开始战斗")
    # Both recordings face down the north-up minimap on the lobby carpet.
    heading = 180.
    task.log_round_info("LG2 电梯外红毯轮切战斗")
    task.event("gallery_entry_fight", heading=heading, fighters=task.roles["fighters"])
    deadline = time.monotonic() + 40
    while time.monotonic() < deadline:
        for slot in task.roles["fighters"]:
            if await task._begin_character_switch(task.ROLE_FIGHTER, [str(slot)], True) != str(slot):
                raise AbortException(f"藏品层入口未确认 {slot} 号战斗位")
            frame = await task.game.frame(fresh=True)
            ultimate = skill_reading(reference_frame(frame.pixels), (), 1813).ready
            if ultimate:
                await task.send_key("q", down_time=.08, after_sleep=.25)
                await task.wait_until(task.team_visible, time_out=6, settle_time=.20)
            await task.send_key("e", down_time=.08, after_sleep=.22)
            for _ in range(4):
                await task.click(down_time=.06, after_sleep=.12)
            task.event("gallery_fighter_rotation", slot=slot, ultimate_input=ultimate)

        async def quiet():
            frame = await task.game.frame(fresh=True)
            return (await task.team_visible() and not vision.enemy_bar(frame.pixels, 16)
                    and not vision_lift.lobby_guard_bar(frame.pixels))

        if await task.wait_until(quiet, time_out=2.5, settle_time=1.1):
            break
    else:
        raise AbortException("藏品层入口轮切战斗超时")
    await task.switch_to_runner(check_switched=True)
    await return_to_entry(task, anchor, heading)


async def return_to_entry(task, anchor, target):
    previous_ok = False
    deadline = time.monotonic() + 12
    while time.monotonic() < deadline:
        await task.sleep(.16)
        frame = await task.game.frame(fresh=True)
        mini, heading = vision_lift.lobby_camera_view(frame.pixels)
        if heading is None:
            previous_ok = False
            continue
        error = (target - heading + 180) % 360 - 180
        if abs(error) > 4:
            previous_ok = False
            await turn_camera(task.game, error * 2)
            await task.sleep(.20)
            continue
        offset = entry_offset(anchor, mini)
        if offset is None:
            previous_ok = False
            continue
        dx, dy = offset
        if max(abs(dx), abs(dy)) <= 2:
            if previous_ok:
                task.event("gallery_entry_aligned", offset=offset, heading=heading, target=target)
                task.game.ctx.log(f"粉爪 · 已回到电梯外红毯，小地图偏差 {dx}, {dy}，从左移接续路线")
                return
            previous_ok = True
            continue
        previous_ok = False
        angle = math.radians(heading)
        forward = dx * math.sin(angle) - dy * math.cos(angle)
        right = dx * math.cos(angle) + dy * math.sin(angle)
        if abs(forward) >= abs(right):
            key, distance = ("w" if forward > 0 else "s"), abs(forward)
        else:
            key, distance = ("d" if right > 0 else "a"), abs(right)
        await task.send_key(key, down_time=min(.45, max(.12, distance * .045)))
    raise AbortException("藏品层入口战斗后，小地图未连续确认起点位置和朝向")
