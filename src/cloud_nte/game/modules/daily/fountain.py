"""Fountain route using self-captured landmarks and confirmed daily allowance."""

import asyncio
import math
import re
import time

from cloud_nte.game.common.navigation import goto_domain
from cloud_nte.game.common.results import complete, skip
from cloud_nte.game.common.visual import normalized_text
from cloud_nte.planning.routine import FarmTarget
from cloud_nte.runtime.browser import TaskError

MINIMAP = (0.022, 0.025, 0.112, 0.205)
# Exclude the fountain glyph: OCR can prepend a spurious Chinese character to
# the name when the icon is included, hiding an otherwise readable 0/1 count.
INTERACTION = (0.625, 0.48, 0.175, 0.17)
COUNTER = (0.697, 0.48, 0.065, 0.17)


def parse_allowance(text):
    value = normalized_text(text)
    match = re.fullmatch(r"纳库佩达之池\(([01])/1\)", value)
    return int(match[1]) if match else None


async def allowance(game):
    texts = await game.texts(INTERACTION, fresh=True)
    hits = [
        (count, hit)
        for hit in texts
        if hit.score >= 0.85 and (count := parse_allowance(hit.text)) is not None
    ]
    if hits:
        return hits[0] if len(hits) == 1 else None
    # OCR can split the name and counter into two boxes. Read the counter in
    # its own crop from the same frame, requiring exactly one aligned name.
    names = [
        hit for hit in texts if hit.score >= 0.85 and normalized_text(hit.text) == "纳库佩达之池"
    ]
    if len(names) != 1:
        return None
    counters = [
        int(match[1])
        for hit in await game.texts(COUNTER)
        if hit.score >= 0.85
        and abs(hit.y - names[0].y) <= 0.012
        and (match := re.fullmatch(r"\(([01])/1\)", normalized_text(hit.text)))
    ]
    return (counters[0], names[0]) if len(counters) == 1 else None


async def recenter(game):
    for _ in range(3):
        await game.tap(0.5, 0.5, button="middle", settle=0.3)
    await asyncio.sleep(0.7)


def in_box(hit, bounds, *, tolerance=0):
    x1, y1, x2, y2 = bounds
    return (x1 - tolerance) / 1920 <= hit.x <= (x2 + tolerance) / 1920 and (
        y1 - tolerance
    ) / 1080 <= hit.y <= (y2 + tolerance) / 1080


async def walk_to(
    game,
    marker,
    bounds,
    key,
    *,
    motion_limit=35,
    missing_limit=12,
    route_label="喷泉路线",
    arrival_radius=76,
    arrival_tolerance=0,
    fine_distance=0,
    fine_step_seconds=0.2,
    continuous=True,
):
    """Observe while holding; retain short-step mode for diagnostic comparisons."""
    if continuous:
        from cloud_nte.game.common.movement import walk_landmark

        return await walk_landmark(
            game, marker, bounds, key, motion_limit=motion_limit, missing_limit=missing_limit,
            route_label=route_label, arrival_radius=arrival_radius,
            arrival_tolerance=arrival_tolerance, fine_distance=fine_distance,
            fine_step_seconds=fine_step_seconds,
        )
    label = {"minimap_bookshop": "书店", "minimap_fountain": "喷泉", "minimap_tower": "海默塔"}[
        marker
    ]
    game.ctx.log(f"{route_label}：开始观察{label}地标")
    deadline = time.monotonic() + max(150, motion_limit * 8)
    moved = missing = stagnant = 0.0
    previous = None
    checks = 0
    fine_started = False
    last_pulse = 0.0
    while moved < motion_limit and time.monotonic() < deadline:
        hits = await game.markers(marker, MINIMAP, fresh=True)
        hit = max(hits, key=lambda item: item.score) if hits else None
        reached = hit and in_box(hit, bounds, tolerance=arrival_tolerance)
        if reached and marker == "minimap_fountain":
            reached = math.dist((hit.x * 1920, hit.y * 1080), (156, 139)) <= arrival_radius
        if reached:
            game.ctx.log(f"{route_label}：已到达路段目标，累计移动 {moved:.1f} 秒")
            prefix = "owner" if marker == "minimap_tower" else "fountain"
            await game.capture_evidence(f"{prefix}_route_{marker}_{key}_{bounds[0]}")
            return
        if hit:
            position = (hit.x * 1920, hit.y * 1080)
            if previous and math.dist(position, previous) < 1.5:
                # Keep the progress anchor until several small steps accumulate
                # enough displacement; per-frame deltas misclassify microsteps.
                stagnant = round(stagnant + last_pulse, 6)
            else:
                stagnant = 0
                previous = position
            missing = 0
            if fine_distance > 0:
                x1, y1, x2, y2 = bounds
                dx = max(x1 - position[0], 0, position[0] - x2)
                dy = max(y1 - position[1], 0, position[1] - y2)
                fine_started = fine_started or math.hypot(dx, dy) <= fine_distance
            if stagnant >= 3:
                raise TaskError("route_stalled", f"{route_label}地标停止移动，已停步并保留画面")
        else:
            missing = round(missing + last_pulse, 6)
            if missing >= missing_limit:
                raise TaskError(
                    "route_landmark_missing", f"{route_label}地标未出现或丢失，已停止移动"
                )
        last_pulse = 0.0
        # Landmarks use one small frame crop each pulse. Recheck the HUD every
        # four pulses instead of OCR on every 0.5-second movement.
        if checks % 4 == 0 and not await game.map_ready():
            if await game.dismiss_reward():
                game.current = None
                continue
            # A streamed motion frame can blur one HUD reading. Keep all keys
            # released while checking fresh frames before declaring a page exit.
            try:
                await game.wait_map(timeout=3)
            except TaskError as exc:
                if exc.code != "map_not_ready":
                    raise
                raise TaskError(
                    "unexpected_game_page", f"{route_label}期间离开大世界，已停止移动"
                ) from exc
            continue
        pulse = min(fine_step_seconds if fine_started else 0.5, motion_limit - moved)
        await game.browser.input.hold(key, pulse)
        moved = round(moved + pulse, 6)
        last_pulse = pulse
        checks += 1
        game.current = None
        await asyncio.sleep(0.15)
    raise TaskError("route_timeout", f"{route_label}达到移动上限，已释放按键")


async def direct_fountain_approach(game):
    """Follow OK-NTE's direct fountain alignment (a -> w) before axis calibration."""
    from cloud_nte.game.common.movement import DirectionHold

    if current := await allowance(game):
        return {"remaining": current[0]}
    hits = await game.markers("minimap_fountain", MINIMAP, fresh=True)
    if len(hits) == 1 and hits[0].x * 1920 > 130:
        await walk_to(
            game,
            "minimap_fountain",
            (92, 140, 128, 195),
            "a",
            motion_limit=8,
            missing_limit=6,
            arrival_radius=95,
        )
    deadline = time.monotonic() + 25
    async with DirectionHold(game.browser.input, "w") as hold:
        while hold.moved < 8 and time.monotonic() < deadline:
            if current := await allowance(game):
                await hold.stop()
                await game.capture_evidence("fountain_arrived")
                return {"remaining": current[0]}
            await hold.renew(min(0.55, 8 - hold.moved))
            await asyncio.sleep(0.25)
    return None


async def fountain_open(game, config=None):
    await goto_domain(game, FarmTarget(category="weekly", target_name="墨菲克斯"))
    await game.browser.input.key_down("Alt")
    try:
        await game.tap(0.082, 0.125)
    finally:
        await game.browser.input.key_up("Alt")
    await game.wait_text("桥间地", (0.04, 0.02, 0.17, 0.11))
    await game.tap(0.05, 0.59)
    await game.wait_text("绘空町", (0.3, 0.31, 0.22, 0.2))
    phones = await game.markers("map_phone", (0.348, 0.426, 0.089, 0.148))
    if len(phones) != 1:
        raise TaskError("fountain_teleport_missing", "未确认喷泉路线的电话亭，停止导航")
    await game.tap(phones[0].x, phones[0].y)
    await game.wait_text("ReroRero电话亭", (0.72, 0.04, 0.27, 0.2))
    await game.click_text("传送", (0.72, 0.81, 0.27, 0.13))
    await game.wait_map()
    await asyncio.sleep(1)
    await recenter(game)
    await walk_to(game, "minimap_bookshop", (178, 185, 205, 215), "a", motion_limit=20, missing_limit=15)
    await recenter(game)
    await walk_to(game, "minimap_bookshop", (153, 194, 185, 235), "a", motion_limit=10, missing_limit=10)
    await walk_to(game, "minimap_bookshop", (80, 55, 121, 86), "w", motion_limit=40, missing_limit=15)
    await game.browser.input.hold("d", 1.2)
    await recenter(game)
    await walk_to(
        game, "minimap_fountain", (80, 155, 175, 232), "w", motion_limit=35, missing_limit=20, arrival_radius=108
    )
    if direct := await direct_fountain_approach(game):
        return direct
    return await approach_fountain(game)


async def fountain_position(game):
    # The first streamed frame after a pulse can briefly fail the strict rim
    # match. Observe fresh frames with every key released; never lower confidence
    # or send another movement to compensate for a missing observation.
    for attempt in range(3):
        hits = await game.markers("minimap_fountain", MINIMAP, fresh=True)
        if len(hits) == 1:
            return hits[0].x * 1920, hits[0].y * 1080
        if len(hits) > 1:
            break
        if attempt < 2:
            await asyncio.sleep(0.4)
    raise TaskError("route_landmark_missing", "接近喷泉时地标丢失，已停止移动")


def direction_for(position, vectors, *, exclude_axis=None):
    delta = (156 - position[0], 139 - position[1])
    blocked = {"a", "d"} if exclude_axis in {"a", "d"} else {"w", "s"} if exclude_axis else set()
    return max(
        (key for key in vectors if key not in blocked),
        key=lambda key: sum(a * b for a, b in zip(delta, vectors[key])),
    )


async def measure_axis(game, key, inverse):
    attempts = []
    for probe, sign in ((key, 1), (inverse, -1)):
        if not await game.map_ready():
            raise TaskError("unexpected_game_page", "喷泉方向校准时离开大世界")
        before = await fountain_position(game)
        await game.browser.input.hold(probe, 1)
        # Keep the key released while a delayed stream catches up. A single
        # early frame is not enough to conclude that this direction is blocked.
        for sample in range(3):
            await asyncio.sleep(0.2 if sample == 0 else 0.4)
            after = await fountain_position(game)
            vector = tuple((b - a) * sign for a, b in zip(before, after))
            distance = math.hypot(*vector)
            if distance >= 2:
                game.ctx.log(f"喷泉方向校准：{probe} 方向位移 {distance:.1f} 像素已确认")
                return vector
        attempts.append({"key": probe, "before": before, "after": after, "distance": distance})
        if probe == key:
            # The live route can end next to a curb/bush. Measure the opposite
            # direction once, then invert its vector; do not push into the same
            # stationary direction or continue without a measured axis.
            game.ctx.log("喷泉方向校准：该方向暂未发生位移，反方向短移一次重新测量")
    raise TaskError(
        "route_stalled",
        "喷泉方向校准未检测到位移，已停止移动",
        details={"axis": key, "calibration_attempts": attempts},
    )


async def approach_fountain(game):
    """Measure this camera's minimap displacement, then approach by short pulses."""
    current = await allowance(game)
    if current:
        return {"remaining": current[0]}
    if not await game.map_ready():
        raise TaskError("unexpected_game_page", "接近喷泉时离开大世界")
    vectors = {}
    displacements = {}
    for key, inverse in (("a", "d"), ("s", "w")):
        vector = await measure_axis(game, key, inverse)
        length = math.hypot(*vector)
        vectors[key] = tuple(value / length for value in vector)
        vectors[inverse] = tuple(-value / length for value in vector)
        displacements[key] = vector
        displacements[inverse] = tuple(-value for value in vector)
    if abs(vectors["a"][0] * vectors["w"][1] - vectors["a"][1] * vectors["w"][0]) < 0.5:
        raise TaskError("route_heading_unconfirmed", "喷泉方向校准不可靠，已停止移动")
    game.ctx.log("喷泉路线：已测量当前视角的移动方向，开始接近交互点")
    moved, stationary, occluded, detours = 0, 0, 0, 0
    last_key = None
    predicted = None
    previous = None
    deadline = time.monotonic() + 180
    while moved < 25 and time.monotonic() < deadline:
        current = await allowance(game)
        if current:
            await game.capture_evidence("fountain_arrived")
            return {"remaining": current[0]}
        if not await game.map_ready():
            raise TaskError("unexpected_game_page", "接近喷泉时离开大世界")
        try:
            position = await fountain_position(game)
        except TaskError as exc:
            # At the fountain the player arrow covers its minimap icon before
            # the interaction appears. Continue only a very short, previously
            # measured approach; never reacquire an arbitrary distant icon.
            if exc.code != "route_landmark_missing" or previous is None or last_key is None:
                raise
            if math.dist(previous, (156, 139)) >= 35 or occluded >= 3:
                raise
            last_key = direction_for(predicted, vectors)
            await game.browser.input.hold(last_key, 0.5)
            predicted = tuple(p + d * 0.5 for p, d in zip(predicted, displacements[last_key]))
            occluded += 0.5
            moved += 0.5
            game.current = None
            continue
        occluded = 0
        stationary = stationary + 1 if previous and math.dist(previous, position) < 1.5 else 0
        if stationary >= 3:
            if detours == 0 and last_key is not None and moved + 1 < 25:
                side = direction_for(position, vectors, exclude_axis=last_key)
                game.ctx.log(f"喷泉路线：前进方向受阻，按已测量方向短移 {side} 一次绕开")
                await game.browser.input.hold(side, 1)
                moved += 1
                detours += 1
                previous, stationary = None, 0
                game.current = None
                continue
            raise TaskError("route_stalled", "接近喷泉时位置停止变化，已释放按键")
        distance = math.dist(position, (156, 139))
        duration = 0.5 if distance < 30 else 1
        last_key = direction_for(position, vectors)
        await game.browser.input.hold(last_key, duration)
        predicted = tuple(p + d * duration for p, d in zip(position, displacements[last_key]))
        moved += duration
        previous = position
        game.current = None
    raise TaskError("fountain_interaction_missing", "未在有限距离内识别喷泉交互，已停止移动")


def skip_today_checked(pixels):
    """Read the center of the observed circular skip-dialog checkbox."""
    import cv2
    import numpy as np

    height, width = pixels.shape[:2]
    cx, cy, radius = round(.451*width), round(.52*height), max(8, round(18*height/1080))
    crop = pixels[cy-radius:cy+radius+1, cx-radius:cx+radius+1]
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    pink = (hsv[..., 0] >= 140) & (hsv[..., 1] > 90) & (hsv[..., 2] > 130)
    white = (hsv[..., 1] < 70) & (hsv[..., 2] > 200)
    y, x = np.ogrid[-radius:radius+1, -radius:radius+1]
    distance = x*x+y*y
    center = distance <= (radius*.32)**2
    ring = (distance >= (radius*.55)**2) & (distance <= radius**2)
    if pink[ring].mean() < .08:
        return None
    return bool(pink[center].mean() > .3 or white[center].mean() > .2)


async def remember_skip_today(game):
    if not await game.find("今日不再提示", (.4, .47, .22, .1), contains=True):
        return
    if skip_today_checked((await game.frame()).pixels) is True:
        return
    await game.tap(.451, .52, settle=.25)
    if skip_today_checked((await game.frame(fresh=True)).pixels) is not True:
        raise TaskError("dialog_skip_preference_unconfirmed", "未确认勾选今日不再提示，停止跳过剧情")
    game.ctx.log("跳过剧情：已勾选今日不再提示")
    await game.capture_evidence("dialog_skip_remember_today")


async def advance_dialog(game, *, fresh=True):
    icons = await game.markers("dialog_skip", (0.93, 0.02, 0.06, 0.075), fresh=fresh)
    if len(icons) == 1:
        await game.tap(icons[0].x, icons[0].y, settle=.4)
        game.ctx.log("剧情：已点击右上角跳过")
        return True
    if await game.find("是否跳过剧情", (0.33, 0.37, 0.34, 0.1), contains=True):
        await remember_skip_today(game)
        await game.click_text("确认", (0.55, 0.57, 0.18, 0.09), settle=1)
        return True
    return False


async def signed_result(game):
    current = await allowance(game)
    if current and current[0] == 0 and await game.map_ready():
        await game.capture_evidence("fountain_signed")
        return complete("喷泉签到已确认，剩余次数由 1/1 变为 0/1", before=1, after=0)
    return None


async def fountain(game, config=None):
    current = await allowance(game)
    if not current:
        await fountain_open(game, config)
        current = await allowance(game)
    if not current:
        raise TaskError("fountain_count_unreadable", "无法可靠读取喷泉签到次数")
    before, hit = current
    if before == 0:
        return skip("今日喷泉签到已完成", verified=True, remaining=0)
    await game.browser.input.key_down("Alt")
    try:
        await game.tap(hit.x, hit.y)
    finally:
        await game.browser.input.key_up("Alt")
    # Exact observed option; the coin-fishing option is never selected.
    await game.click_text("虔诚许愿", (0.68, 0.57, 0.22, 0.08), timeout=30, settle=2)
    await game.capture_evidence("fountain_wish_submitted")
    deadline = time.monotonic() + 25
    while time.monotonic() < deadline:
        if result := await signed_result(game):
            return result
        if await game.dismiss_reward():
            continue
        await advance_dialog(game)
        await asyncio.sleep(1)
    # The last dialogue-close action may finish at the deadline. Observe its
    # result once more without submitting another wish or advancing dialogue.
    if result := await signed_result(game):
        return result
    raise TaskError(
        "fountain_sign_unconfirmed",
        "已选择许愿，但未确认次数减少，停止重复签到",
        details={"before": before, "wish_submitted": True},
    )
