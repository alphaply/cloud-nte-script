"""Locate city roads and telephone booths using the game's own fixed-zoom map."""

import asyncio
import math
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np

from cloud_nte.browser import TaskError
from cloud_nte.game.map_icons import (
    cancel_pin_editor,
    landmark_icon,
    landmark_template,
    tap_landmark,
)
from cloud_nte.game.overworld_field import climbing, controls, field_hud, release_wall
from cloud_nte.game.overworld_navigation import BUTTON, PANEL, open_map, phone_state, reference
from cloud_nte.game.overworld_patrol import arrow, walk_vector
from cloud_nte.game.targets import turn


def features(gray):
    detector = cv2.SIFT_create(nfeatures=3500, contrastThreshold=0.016)
    return detector.detectAndCompute(
        cv2.normalize(np.minimum(gray, 66), None, 0, 255, cv2.NORM_MINMAX), None
    )


@lru_cache(maxsize=12)
def atlas(region="city"):
    path = Path(__file__).with_name("assets") / f"weekly_safes_{region}.png"
    points, descriptors = features(cv2.imread(str(path), cv2.IMREAD_GRAYSCALE))
    xy = np.float32([p.pt for p in points]) + crop_origin(region)
    # Fixed menu labels survive every zoom. Only register street geometry
    # from the interior, away from the common HUD at the screen edges.
    keep = (xy[:, 0] > 180) & (xy[:, 0] < 1730) & (xy[:, 1] > 160) & (xy[:, 1] < 875)
    return xy[keep], descriptors[keep]


def map_offset(pixels, region="city"):
    coords, ref = atlas(region)
    keypoints, descriptors = features(cv2.cvtColor(pixels, cv2.COLOR_BGR2GRAY))
    if descriptors is None or len(descriptors) < 2:
        return None
    pairs = cv2.BFMatcher().knnMatch(ref, descriptors, k=2)
    votes = [
        np.array(keypoints[m.trainIdx].pt) - coords[m.queryIdx]
        for m, n in pairs
        if m.distance < 0.73 * n.distance
    ]
    if len(votes) < 12:
        return None
    offsets = np.asarray(votes)
    bins, counts = np.unique(np.round(offsets / 5).astype(int), axis=0, return_counts=True)
    mode = bins[np.argmax(counts)] * 5
    agreed = offsets[np.linalg.norm(offsets - mode, axis=1) < 5]
    if len(agreed) < max(12, len(votes) * 0.22):
        return None
    return np.median(agreed, axis=0)


async def overview(game):
    # Opening from a known street is common during calibration. Avoid a full
    # dialogue/OCR recovery cycle for every road fix.
    pixels = reference(await game.frame(fresh=True))
    if city_map_visible(pixels):
        pass
    elif field_hud(pixels) and arrow(pixels, (156, 138)) is not None:
        if climbing(controls(pixels)):
            await release_wall(game)
        await game.press("m", settle=0.65)
    else:
        await open_map(game)
    for attempt in range(12):
        pixels = reference(await game.frame(fresh=True))
        if city_map_visible(pixels):
            break
        if attempt == 5:
            # Traffic or an interrupted stride can swallow M. Retry only from
            # the confirmed walking HUD, so an open panel never gets toggled.
            if (
                not field_hud(pixels)
                or arrow(pixels, (156, 138)) is None
                or climbing(controls(pixels))
            ):
                raise TaskError("safe_map_unknown", "未确认城市地图的缩放控件")
            await game.press("m", settle=0.55)
        await asyncio.sleep(0.2)
    else:
        raise TaskError("safe_map_unknown", "未确认城市地图的缩放控件")
    await game.tap(0.05, 0.66, settle=0.45)
    pixels = reference(await game.frame(fresh=True))
    offset = await asyncio.to_thread(map_offset, pixels)
    if offset is None:
        raise TaskError("safe_map_unknown", "城市路网未能与保险箱路线对齐")
    return pixels, offset


def city_map_visible(pixels):
    patch = pixels[247:296, 71:121]
    return (
        cv2.matchTemplate(patch, landmark_template("map_gear"), cv2.TM_CCOEFF_NORMED).max() >= 0.91
    )


# Similarities fitted to intersections shared by the street and city maps.
# Each row stores scale, signed rotation component and the city-map origin.
STREET_MAPS = {
    "vienna": (0.1111459, -0.0000733, 11.964, 490.8704),
    "depot": (0.110994, 0.000143, 808.518024, 135.376069),
    "construction": (0.111183, 0.000066, 801.343617, 220.614361),
    "rail": (0.111184, 0.000091, 481.927392, 23.927005),
    "rail_phone": (0.111184, 0.000091, 383.509950, 54.422485),
    "roadside": (0.111070, 0.000169, 249.490061, 124.454806),
    "market": (0.111131, 0.000037, 226.236652, 327.374156),
    "market_north": (0.1111311, -0.0000688, 218.330233, 245.664314),
    "market_highway": (0.1111006, 0.0000501, 215.617465, 178.497710),
    "eastern_phone": (0.1112012, 0.0000984, 733.211531, 176.166406),
    "rail_station": (0.1112372, -0.0000212, 535.845162, 55.657968),
}


def crop_origin(region):
    if region == "city":
        return (111, 26)
    return (450, 225) if region == "vienna" else (114, 78)


def world_point(region, xy):
    a, b, x, y = STREET_MAPS[region]
    return np.array((a * xy[0] - b * xy[1] + x, b * xy[0] + a * xy[1] + y))


def nearby_regions(at):
    candidates = []
    for region, (a, _, x, y) in STREET_MAPS.items():
        origin = crop_origin(region)
        width, height = (1250, 725) if region == "vienna" else (1692, 912)
        u, v = (at - np.array((x, y))) / a - origin
        if 0 <= u < width and 0 <= v < height:
            candidates.append((min(u, width - u, v, height - v), region))
    return [region for _, region in sorted(candidates, reverse=True)]


@lru_cache(maxsize=12)
def minimap_atlas(region):
    path = Path(__file__).with_name("assets") / f"weekly_safes_{region}.png"
    return cv2.resize(
        cv2.imread(str(path), cv2.IMREAD_GRAYSCALE),
        None,
        fx=0.146,
        fy=0.146,
        interpolation=cv2.INTER_AREA,
    )


def street_minimap(pixels, region):
    mini = cv2.resize(pixels[26:251, 44:269], (75, 75), interpolation=cv2.INTER_AREA)
    gray = cv2.cvtColor(mini, cv2.COLOR_BGR2GRAY)
    y, x = np.indices(gray.shape)
    distance = (x - 37) ** 2 + (y - 37) ** 2
    mask = (
        (distance < 32**2)
        & (distance > 5**2)
        & ~((x > 62) & (y < 48))
        & ~((x < 12) & (y > 52))
        & (cv2.cvtColor(mini, cv2.COLOR_BGR2HSV)[:, :, 1] < 105)
        & (gray < 95)
    )
    if mask.sum() < 580:
        return None
    chart = minimap_atlas(region)
    road = np.clip(gray, 9, 65)
    # At a chart boundary the complete 75 px minimap cannot lie inside the
    # atlas. Use its centre there only when the road pattern remains unique.
    for inset, minimum, margin in ((0, 0.79, 0.055), (11, 0.84, 0.10)):
        span = slice(inset, 75 - inset)
        visible = mask[span, span]
        if visible.sum() < 580:
            continue
        scores = cv2.matchTemplate(
            chart, road[span, span], cv2.TM_CCOEFF_NORMED, mask=visible.astype(np.uint8)
        )
        scores[~np.isfinite(scores) | (scores > 1.001)] = -1
        _, score, _, (u, v) = cv2.minMaxLoc(scores)
        scores[max(0, v - 5) : v + 6, max(0, u - 5) : u + 6] = -1
        if score < minimum or score - scores.max() < margin:
            continue
        x, y = u + 37 - inset, v + 37 - inset
        if inset and min(x, y, chart.shape[1] - 1 - x, chart.shape[0] - 1 - y) >= 37:
            continue
        return world_point(region, np.array((x, y)) / 0.146 + crop_origin(region))
    return None


async def street_map(game, at=None):
    if at is None:
        pixels, _ = await overview(game)
        at = player_center(pixels)
    if at is None:
        raise TaskError("safe_position_unknown", "未在地图中确认角色箭头")
    await game.tap(0.05, 0.38, settle=0.65)
    # The map zooms around its viewport, even when the coast prevents the
    # player from being centered. A continuous map drag brings them back.
    # At this zoom the game scrolls ~1.7 map pixels per pointer pixel.
    shift = (np.array((960, 540)) - at) * 5.3
    for _ in range(2):
        if np.linalg.norm(shift) < 75:
            break
        dx, dy = np.clip(shift, (-1270, -580), (1270, 580))
        start = (0.5 - dx / 3840, 0.5 - dy / 2160)
        end = (0.5 + dx / 3840, 0.5 + dy / 2160)
        await game.drag(start, end, settle=0.4)
        shift -= (dx, dy)
    return reference(await game.frame(fresh=True))


def player_center(pixels):
    # The city map clamps near the coast. The rounded triangular arrow has a
    # separate, short tail; blonde portrait icons may have a similar colour.
    mask = cv2.inRange(cv2.cvtColor(pixels, cv2.COLOR_BGR2HSV), (14, 36, 217), (37, 180, 255))
    contours = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]
    tails = [c for c in contours if 12 <= cv2.contourArea(c) <= 82]
    positions = []
    for body in contours:
        area = cv2.contourArea(body)
        if (
            not 170 <= area <= 420
            or len(cv2.approxPolyDP(body, 2.2, True)) > 8
            or area < 0.86 * cv2.contourArea(cv2.convexHull(body))
        ):
            continue
        xy = np.array(cv2.minEnclosingCircle(body)[0])
        x, y = np.round(xy).astype(int)
        if not (108 < x < 1800 and 94 < y < 980) or arrow(pixels, (x, y)) is None:
            continue
        neighbors = [c for c in tails if 7 < np.linalg.norm(xy - cv2.minEnclosingCircle(c)[0]) < 22]
        if len(neighbors) == 1:
            # The world coordinate is at the middle of the whole glyph.
            a, b, w, h = cv2.boundingRect(np.concatenate([body, neighbors[0]]))
            positions.append((a + (w - 1) / 2, b + (h - 1) / 2))
    return positions[0] if len(positions) == 1 else None


async def position(game):
    last = getattr(game, "safe_map_position", None)
    regions = nearby_regions(np.asarray(last)) if last is not None else []
    region = getattr(game, "safe_region", None)
    if region is not None:
        regions = [region] + [other for other in regions if other != region]
    field = reference(await game.frame(fresh=True))
    if not field_hud(field):
        regions = []
    for region in regions:
        first = street_minimap(field, region)
        if first is not None:
            await asyncio.sleep(0.12)
            second = street_minimap(reference(await game.frame(fresh=True)), region)
            if (
                second is not None
                and math.dist(first, second) < 1.6
                and (last is None or math.dist(last, second) < 42)
            ):
                game.safe_region = region
                game.safe_map_position = tuple(second)
                return tuple(second)
    pixels, offset = await overview(game)
    center = player_center(pixels)
    if center is None:
        raise TaskError("safe_position_unknown", "城市地图未确认唯一的角色箭头")
    point = np.asarray(center) - offset
    regions = nearby_regions(point)
    game.safe_region = None
    if regions:
        detail = await street_map(game, center)
        for attempt in range(4):
            glyph = player_center(detail)
            for region in regions:
                if glyph is None:
                    break
                shift = await asyncio.to_thread(map_offset, detail, region)
                if shift is not None:
                    fine = world_point(region, np.asarray(glyph) - shift)
                    if math.dist(point, fine) < 13:
                        point = fine
                        game.safe_region = region
                        break
            if game.safe_region is not None or attempt == 3:
                break
            # The zoom slider reaches its stop before new street tiles arrive.
            await asyncio.sleep(0.25)
            detail = reference(await game.frame(fresh=True))
        if game.safe_region is None:
            await game.capture_evidence("safe_street_unknown", fresh=False)
            raise TaskError("safe_position_unknown", "未在街道放大图确认当前角色和路网")
    await game.press("Escape", settle=0.35)
    if not field_hud(reference(await game.frame(fresh=True))):
        await game.wait_map(timeout=6)
    game.safe_map_position = tuple(point)
    return tuple(point)


async def map_landmark(game, booth, title, kind):
    pixels, offset = await overview(game)
    for attempt in range(3):
        x, y = np.asarray(booth) + offset
        if 135 < x < 1780 and 90 < y < 970:
            break
        if attempt == 2:
            raise TaskError("safe_booth_offscreen", "电话亭未进入可选择的地图区域")
        dx, dy = np.clip((960 - x, 540 - y), (-650, -390), (650, 390))
        await game.drag((0.5, 0.5), (0.5 + dx / 1920, 0.5 + dy / 1080))
        pixels = reference(await game.frame(fresh=True))
        offset = await asyncio.to_thread(map_offset, pixels)
        if offset is None:
            raise TaskError("safe_map_unknown", "移动地图后未能确认地区")
    # Check the actual POI twice after the zoom/pan animation. Never use an
    # atlas coordinate alone as a click target. Empty map clicks open a pin.
    point = landmark_icon(pixels, (x, y), kind)
    for _ in range(3):
        await asyncio.sleep(0.18)
        latest = reference(await game.frame(fresh=True))
        found = landmark_icon(latest, (x, y), kind)
        if found is not None and point is not None and math.dist(found, point) <= 2:
            return found
        point = found
    await game.capture_evidence("safe_landmark_unknown", fresh=False, required=True)
    raise TaskError("safe_landmark_unknown", f"未定位到{title}图标")


async def teleport(game, booth, title="电话亭", *, kind="phone"):
    point = await map_landmark(game, booth, title, kind)
    if not await tap_landmark(game, point, kind, settle=0.55):
        raise TaskError("safe_landmark_unknown", f"需重新定位{title}图标")
    try:
        await game.wait_text(title, PANEL, contains=True, timeout=3)
    except TaskError as error:
        await cancel_pin_editor(game)
        raise TaskError("safe_landmark_unknown", f"地图上未确认{title}") from error
    frame = await game.frame(fresh=True)
    button = await game.find("传送", BUTTON, score=0.85)
    enabled = False
    if button:
        px, py = int(button.x * frame.width), int(button.y * frame.height)
        fill = frame.pixels[
            py - 3 : py + 4, px + int(0.035 * frame.width) : px + int(0.055 * frame.width)
        ]
        enabled = bool(fill.size and np.mean(fill) > 145)
    labels = await game.texts((0.715, 0.16, 0.277, 0.77))
    state = (
        phone_state([h.text for h in labels if h.score >= 0.78], enabled)
        if title == "电话亭"
        else "active"
        if enabled
        else "unknown"
    )
    if state != "active":
        await game.ensure_map()
        raise TaskError(
            "safe_booth_" + state,
            "请先激活本区域电话亭" if state == "locked" else "电话亭状态未确认",
        )
    await game.tap(button.x, button.y)
    await game.wait_map()
    game.safe_map_position = tuple(booth)
    game.safe_street_yaw = 0.0
    candidates = nearby_regions(np.asarray(booth))
    game.safe_region = candidates[0] if candidates else None


async def walking_heading(game):
    await game.browser.input.hold("w", 0.18)
    for _ in range(3):
        await asyncio.sleep(0.16)
        bearing = arrow(reference(await game.frame(fresh=True)), (156, 138))
        if bearing is not None:
            return bearing
    raise TaskError("safe_heading_unknown", "小地图未确认步行朝向")


async def align_street(game, delta, bearing):
    target = math.atan2(delta[0], -delta[1])
    previous = math.inf
    for _ in range(2):
        error = math.degrees(math.remainder(target - bearing, 2 * math.pi))
        if abs(error) < 42 or previous - abs(error) < 8:
            break
        previous = abs(error)
        await turn(game, math.copysign(110, error), bursts=min(9, max(1, round(abs(error) / 12))))
        bearing = await walking_heading(game)
        game.safe_street_yaw = 0.0
    return bearing


async def walk_point(game, destination, *, speed, radius=2.2, guard=None, start=None, avoid=False):
    start = np.array(await position(game) if start is None else start)
    target = np.asarray(destination)
    street = avoid and guard is None
    overshoot_retry = True
    # A single movement lasts at most eleven seconds. Long arterials can
    # legitimately need several full movements before the final corrections.
    steps = 5 + math.ceil(np.linalg.norm(target - start) / (11 * speed))
    for _ in range(steps):
        delta = target - start
        distance = np.linalg.norm(delta)
        if distance <= radius:
            return start
        bearing = await walking_heading(game)
        if street:
            if distance >= 8:
                bearing = await align_street(game, delta, bearing)
            bearing += getattr(game, "safe_street_yaw", 0.0)
        end = start + delta * min(1, 11 * speed / distance)
        movement = walk_vector(game, start, end, bearing, speed=speed)
        if guard is None:
            await movement
        elif await guard(movement):
            # Combat can displace the avatar. Start the next leg from the
            # observed street position, without applying the old speed sample.
            start = np.array(await position(game))
            continue
        if climbing(controls(reference(await game.frame(fresh=True)))):
            game.safe_street_yaw = 0.0
            await release_wall(game)
            if not avoid:
                raise TaskError("safe_walk_blocked", "已脱离沿街外墙，本段需要改走街口")
            avoid = False
            if street:
                # The forward pulse used to read yaw can immediately reattach
                # at a shutter. Back into the roadway first and measure again.
                await game.browser.input.hold("s", 1.1)
                start = np.array(await position(game))
                continue
            after = np.array(await position(game))
            side = np.array((-delta[1], delta[0])) / distance
            await walk_vector(
                game, after, after + side * 2.1, await walking_heading(game), speed=speed
            )
            start = np.array(await position(game))
            continue
        after = np.array(await position(game))
        game.ctx.log(
            f"路段定位 ({start[0]:.1f}, {start[1]:.1f}) → ({after[0]:.1f}, {after[1]:.1f})"
        )
        remaining = math.dist(after, target)
        actual = after - start
        intended = end - start
        if (
            street
            and np.linalg.norm(intended) >= 5
            and np.linalg.norm(actual) >= 3
            and remaining < distance
        ):
            # The camera continues to follow a sideways-moving character even
            # after the minimap arrow settles. Use the observed street motion
            # to correct the next leg; collisions supply no steering sample.
            cross = intended[0] * actual[1] - intended[1] * actual[0]
            drift = math.atan2(cross, np.dot(intended, actual))
            if abs(drift) < math.radians(42):
                game.safe_street_yaw = float(
                    np.clip(
                        getattr(game, "safe_street_yaw", 0.0) + 0.6 * drift,
                        -math.radians(32),
                        math.radians(32),
                    )
                )
        if remaining <= radius:
            return after
        if remaining >= distance - 0.25:
            # Map fixes just after a menu transition can straddle the street
            # when the camera recovers. Recheck the stationary minimap first.
            await asyncio.sleep(0.25)
            after = np.array(await position(game))
            remaining = math.dist(after, target)
            if remaining <= radius:
                return after
            if remaining >= distance - 0.25:
                # At the bottom of a slope one short input can carry us past
                # the marker. Correct from the observed position before using
                # obstacle recovery, and still require an in-radius fix.
                travel = after - start
                length = np.linalg.norm(travel)
                if overshoot_retry and distance < 8 and distance < length <= 3.5 * distance:
                    along = np.dot(delta, travel) / length
                    lateral = np.linalg.norm(delta - along * travel / length)
                    if 0 < along < length and lateral <= radius:
                        overshoot_retry = False
                        speed *= min(2.5, length / distance)
                        start = after
                        continue
                if avoid:
                    avoid = False
                    side = np.array((-delta[1], delta[0])) / distance
                    await walk_vector(
                        game, after, after + side * 2.1, await walking_heading(game), speed=speed
                    )
                    shifted = np.array(await position(game))
                    if np.linalg.norm(shifted - after) >= 0.7:
                        game.ctx.log("已侧移绕开障碍，重新核对道路")
                        start = shifted
                        continue
                raise TaskError(
                    "safe_walk_blocked",
                    "本段步行未接近路点，保存现场",
                    details={
                        "start": start.tolist(),
                        "after": after.tolist(),
                        "target": target.tolist(),
                    },
                )
        elapsed = np.linalg.norm(end - start) / speed
        if elapsed > 1:
            speed = min(speed * 1.45, max(speed * 0.72, np.linalg.norm(after - start) / elapsed))
        start = after
    raise TaskError("safe_walk_unconfirmed", "路段结束后未能确认到点")
