"""Fountain route using self-captured landmarks and confirmed daily allowance."""

import asyncio
import math
import re
import time

from cloud_nte.game.common.minimap import (
    LEGACY_MINIMAP_CENTER,
    MINIMAP_CENTER,
    MINIMAP_ROI,
    MINIMAP_SCALE,
    map_legacy_minimap_bounds,
)
from cloud_nte.game.common.navigation import goto_domain
from cloud_nte.game.common.results import complete, skip
from cloud_nte.game.common.visual import normalized_text
from cloud_nte.planning.routine import FarmTarget
from cloud_nte.runtime.browser import TaskError

MINIMAP = MINIMAP_ROI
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
            distance = math.dist((hit.x * 1920, hit.y * 1080), MINIMAP_CENTER)
            reached = distance <= arrival_radius * MINIMAP_SCALE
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


# A 1920x1080 reference frame. The original search windows enclose the
# whole icon. Account for the native glyph dimensions and subpixel rounding
# when testing centers from our independently captured cloud templates.
FOUNTAIN_APPROACH = map_legacy_minimap_bounds(80, 155, 175, 232)
# The circular border and the streets inside it use different scales.
# A sprint moves the bookshop by about 7.5px/s on the current 1080p HUD.
STREET_SCALE = .80


def street_bounds(left, top, right, bottom):
    cx, cy = MINIMAP_CENTER
    ox, oy = LEGACY_MINIMAP_CENTER
    return (cx + (left - ox) * STREET_SCALE, cy + (top - oy) * STREET_SCALE,
            cx + (right - ox) * STREET_SCALE, cy + (bottom - oy) * STREET_SCALE)


BOOKSHOP_FIRST = street_bounds(188, 196, 196, 204)
STREET_START = street_bounds(163, 205, 175, 216)
STREET_END = street_bounds(101, 65, 113, 76)
# In the clear lawn lane the first in-range y can coincide with x=154
# (legacy 136). Keep the independent diagonal pool-lane check on the next leg.
PARK_FRONT = street_bounds(124, 191, 137, 205)
PARK_AFTER_BENCH = street_bounds(123, 177, 134, 203)
BOOKSHOP_OCCLUSION = map_legacy_minimap_bounds(130, 115, 182, 172)
# At the pool a final W changes the minimap icon by about (+9, -4.5)
# reference pixels per second. The lane may start at different distances
# along that line after passing the park furniture.
PARK_LEFT = street_bounds(99, 156, 122, 181)


def on_pool_lane(position):
    x, y = position
    cx, cy = MINIMAP_CENTER
    return 4 * STREET_SCALE <= (y - cy) + .5 * (x - cx) <= 10 * STREET_SCALE


async def route_checkpoint(game, marker, bounds, key, *, sprint=False, limit, label):
    controls = game.browser.input
    started = time.monotonic()
    last = anchor = None
    progress_at = started
    park_entry = marker == "minimap_fountain" and key == "w"
    pool_lane = marker == "minimap_fountain" and key == "a"
    passed_bench = False
    try:
        await controls.key_down(key)
        if sprint:
            await asyncio.sleep(.4)
            await controls.hold("Shift", .08)
        while time.monotonic() - started < limit:
            async with asyncio.timeout(1.5):
                hits = await game.markers(marker, MINIMAP, fresh=True)
            if len(hits) > 1:
                raise TaskError("route_landmark_missing", f"{label}出现多个地标，已停步")
            if hits:
                last = (round(hits[0].x * 1920, 1), round(hits[0].y * 1080, 1))
                target = PARK_AFTER_BENCH if passed_bench else bounds
                if in_box(hits[0], target) and (not pool_lane or on_pool_lane(last)):
                    game.ctx.log(f"{label}：地标已对齐 {last}，耗时 {time.monotonic()-started:.1f} 秒")
                    return
                if pool_lane and last[1] < bounds[1] - 2:
                    break
                if park_entry and last[0] > target[2] + 2 and last[1] <= target[3]:
                    break
                if anchor is None or math.dist(last, anchor) >= 2:
                    anchor, progress_at = last, time.monotonic()
                elif park_entry and time.monotonic() - progress_at >= 2:
                    await controls.key_up(key)
                    bench = await game.find("坐下", INTERACTION, fresh=True)
                    if bench and not passed_bench:
                        game.ctx.log("公园入口：喷泉地标停滞且读到「坐下」，从长椅左侧绕行一次")
                        await controls.hold("a", 1)
                        await controls.key_down(key)
                        anchor, passed_bench = None, True
                    elif math.dist(last, MINIMAP_CENTER) < 94 * MINIMAP_SCALE or passed_bench:
                        raise TaskError("route_stalled", "公园入口移动受阻，已停步",
                                        details={"last_seen": last, "bench_prompt": bool(bench)})
                    else:
                        # A clipped icon can stay pinned to the minimap rim.
                        await controls.key_down(key)
                        progress_at = time.monotonic()
            await asyncio.sleep(.1)
    except TimeoutError as exc:
        raise TaskError("route_frame_timeout", f"{label}读取画面超时，已停步") from exc
    finally:
        await controls.key_up(key)
    raise TaskError("route_checkpoint_missed", f"{label}未到达指定位置，已停步",
                    details={"leg": label, "target": bounds, "last_seen": last})


async def run_bookshop_street(game):
    """Cross the player arrow on the straight street from the second bookshop alignment."""
    hits = await game.markers("minimap_bookshop", MINIMAP, fresh=True)
    if len(hits) != 1 or not in_box(hits[0], STREET_START, tolerance=1):
        raise TaskError("fountain_street_start", "书店直路起点未确认，已停止移动")
    controls = game.browser.input
    started = time.monotonic()
    hit = hits[0]
    last = (hit.x * 1920, hit.y * 1080)
    progress_y = last[1]
    progress_at = last_seen_at = started
    code, reason = "route_timeout", "在时限内未到达书店转弯点"
    game.ctx.log("喷泉路线：书店直路起点已确认，向前冲刺")
    try:
        await controls.key_down("w")
        await asyncio.sleep(.4)
        await controls.hold("Shift", .08)
        # At sprint speed the bookshop can already be behind the arrow by
        # 5.5 s. Observe its approach first, without releasing W. Keep the
        # original 12.5 s outer limit for crossing the initial occlusion.
        await asyncio.sleep(3.25)
        while time.monotonic() - started < 26:
            async with asyncio.timeout(1.5):
                hits = await game.markers("minimap_bookshop", MINIMAP, fresh=True)
            if len(hits) > 1:
                code, reason = "route_landmark_missing", "发现多个书店地标"
                break
            now = time.monotonic()
            if hits:
                hit = hits[0]
                last = (round(hit.x * 1920, 1), round(hit.y * 1080, 1))
                if in_box(hit, STREET_END):
                    game.ctx.log(f"喷泉路线：书店转弯点已确认 {last}，直路耗时 {time.monotonic()-started:.1f} 秒")
                    return
                if last[1] < STREET_END[1] or last[1] > STREET_START[3] + 5:
                    code, reason = "fountain_street_deviation", "书店地标偏离直路范围"
                    break
                if last[1] < progress_y - 2:
                    progress_y, progress_at = last[1], now
                elif now - progress_at > 3:
                    code, reason = "route_stalled", "书店地标连续三秒没有向转弯点移动"
                    break
                last_seen_at = now
            # On the cloud client the bookshop passes behind the arrow and
            # nearby overlapping icons for several seconds at walking speed.
            elif not in_box(hit, BOOKSHOP_OCCLUSION) or now > max(started + 12.5, last_seen_at + 7):
                code, reason = "route_landmark_missing", "书店地标丢失，未能确认处于箭头短暂遮挡范围"
                break
            await asyncio.sleep(.25)
    except TimeoutError as exc:
        raise TaskError("route_frame_timeout", "书店直路画面超时，已停止移动") from exc
    finally:
        await controls.key_up("w")
    raise TaskError(code, f"书店直路：{reason}，已停止移动",
                    details={"leg": "bookshop_street", "last_seen": last, "matches": len(hits),
                             "seconds": round(time.monotonic()-started, 1)})


async def district_phone(game):
    await game.press("m")
    await game.wait_text("都市闲趣", (0, .8, .2, .18), timeout=6)
    await game.tap(.05, .59, settle=1)
    names = [h for h in await game.texts((.09, .10, .82, .76), fresh=True)
             if h.score >= .85 and normalized_text(h.text) == "绘空町"]
    if len(names) != 1:
        return None
    # Offset from the district label at this zoom, independent of map center.
    x, y = names[0].x - .047, names[0].y + .092
    phones = await game.markers("map_phone", (x - .024, y - .039, .048, .078))
    return phones[0] if len(phones) == 1 else None


async def fountain_open(game, config=None):
    started = time.monotonic()
    await game.ensure_map()
    phone = await district_phone(game)
    if phone is None:
        game.ctx.log("喷泉路线：当前地图未定位到绘空町电话亭，先传送至墨菲克斯定位")
        await game.press("Escape")
        await game.wait_map()
        await goto_domain(game, FarmTarget(category="weekly", target_name="墨菲克斯"))
        phone = await district_phone(game)
    if phone is None:
        raise TaskError("fountain_teleport_missing", "未确认绘空町和对应的电话亭，停止导航")
    await game.tap(phone.x, phone.y)
    await game.wait_text("ReroRero电话亭", (0.72, 0.04, 0.27, 0.2))
    await game.click_text("传送", (0.72, 0.81, 0.27, 0.13))
    await game.wait_map()
    await asyncio.sleep(1)
    await recenter(game)
    game.ctx.log(f"喷泉路线：电话亭已到达，定位耗时 {time.monotonic()-started:.1f} 秒")
    await route_checkpoint(game, "minimap_bookshop", BOOKSHOP_FIRST, "a",
                           sprint=True, limit=15, label="电话亭至路口")
    await recenter(game)
    await route_checkpoint(game, "minimap_bookshop", STREET_START, "a",
                           limit=15, label="路口横移")
    await run_bookshop_street(game)
    await game.browser.input.hold("d", .4)
    await recenter(game)
    await route_checkpoint(game, "minimap_fountain", PARK_FRONT, "w",
                           sprint=True, limit=35, label="公园入口")
    await route_checkpoint(game, "minimap_fountain", PARK_LEFT, "a",
                           sprint=True, limit=10, label="池边横移")
    result = await reach_pool(game)
    game.ctx.log(f"喷泉路线：池边次数已确认，导航共 {time.monotonic()-started:.1f} 秒")
    return result


async def reach_pool(game):
    # The last two alignments establish the heading and the lane past the rim.
    # Keep W held between observations until the named pool prompt appears.
    controls = game.browser.input
    try:
        await controls.key_down("w")
        async with asyncio.timeout(12):
            while True:
                current = await allowance(game)
                if current:
                    break
                await asyncio.sleep(.25)
    except TimeoutError as exc:
        raise TaskError("fountain_interaction_missing", "池边直行未出现具名交互，已停步") from exc
    finally:
        await controls.key_up("w")
    await game.capture_evidence("fountain_arrived")
    return {"remaining": current[0]}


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
    delta = (MINIMAP_CENTER[0] - position[0], MINIMAP_CENTER[1] - position[1])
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
            if math.dist(previous, MINIMAP_CENTER) >= 35 * MINIMAP_SCALE or occluded >= 3:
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
        distance = math.dist(position, MINIMAP_CENTER)
        duration = 0.5 if distance < 30 * MINIMAP_SCALE else 1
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
        return True
    deadline = time.monotonic() + 1.5
    tapped = False
    while True:
        checked = skip_today_checked((await game.frame(fresh=True)).pixels)
        if checked is True:
            if tapped:
                game.ctx.log("跳过剧情：已勾选今日不再提示")
                await game.capture_evidence("dialog_skip_remember_today")
            return True
        if checked is None and not await game.find("是否跳过剧情", (.30, .32, .42, .22), contains=True):
            return False
        if time.monotonic() >= deadline:
            raise TaskError("dialog_skip_preference_unconfirmed", "未确认勾选今日不再提示，停止跳过剧情")
        if checked is False and not tapped:
            tapped = True
            await game.tap(.451, .52, settle=.15)
        else:
            await asyncio.sleep(.12)


async def confirm_story_skip(game, region, *, settle):
    if not await remember_skip_today(game):
        return
    # A short NPC line can finish while the checkbox or button is being read.
    if await game.find("是否跳过剧情", (.30, .32, .42, .22), fresh=True, contains=True):
        button = await game.find("确认", region)
        if button:
            await game.tap(button.x, button.y, settle=settle)


async def advance_dialog(game, *, fresh=True):
    icons = await game.markers("dialog_skip", (0.93, 0.02, 0.06, 0.075), fresh=fresh)
    if len(icons) == 1:
        await game.tap(icons[0].x, icons[0].y, settle=.4)
        game.ctx.log("剧情：已点击右上角跳过")
        return True
    if await game.find("是否跳过剧情", (0.33, 0.37, 0.34, 0.1), contains=True):
        await confirm_story_skip(game, (0.55, 0.57, 0.18, 0.09), settle=1)
        return True
    return False


async def signed_result(game):
    current = await allowance(game)
    if current and current[0] == 0 and await game.map_ready():
        await game.capture_evidence("fountain_signed")
        return complete("喷泉签到已确认，剩余次数由 1/1 变为 0/1", before=1, after=0)
    # After the cinematic the actor can stand outside the prompt radius.
    # Require the named blessing and matching inventory credit on one HUD
    # frame. Never infer the remaining counter from a missing prompt alone.
    if current is None and getattr(game, "current", None) is not None:
        banner = [normalized_text(h.text) for h in await game.texts((.425, .21, .15, .10)) if h.score >= .85]
        if "纳库佩达的眷顾" in banner:
            def coins(lines):
                return [int(m[1]) for text in lines if (m := re.fullmatch(r"甲硬币[xX×]([1-9]\d*)", text))]

            amounts = coins(banner)
            inventory = [normalized_text(h.text) for h in await game.texts((0, .4, .17, .14)) if h.score >= .85]
            if len(amounts) == 1 and coins(inventory) == amounts and await game.map_ready():
                await game.capture_evidence("fountain_signed", fresh=False, required=True)
                return complete("喷泉许愿已确认，眷顾奖励与到账金额一致", before=1,
                                blessing="纳库佩达的眷顾", coins=amounts[0])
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
