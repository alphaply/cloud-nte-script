"""The six independent weekly safe sites in Hethereau's city-map coordinates."""

import asyncio
import math
from contextlib import suppress
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np

from cloud_nte.browser import TaskError
from cloud_nte.game.overworld_combat import fight_field, watch_walk
from cloud_nte.game.overworld_field import climbing, controls, field_hud, release_wall, vault_fence
from cloud_nte.game.overworld_navigation import reference
from cloud_nte.game.overworld_patrol import walk_vector
from cloud_nte.game.overworld_progress import LootFeed
from cloud_nte.game.targets import turn
from cloud_nte.game.weekly_safes_map import position, teleport, walk_point, walking_heading

Point = tuple[float, float]


@dataclass(frozen=True)
class Site:
    entry: Point
    roads: tuple[Point, ...]
    title: str = "电话亭"
    icon: str = "phone"


@dataclass(frozen=True)
class Box:
    id: str
    name: str
    site: str
    kind: str
    floor: str
    center: Point
    approach: tuple[Point, ...]


# The center is the physical safe on the registered city atlas. The approach
# ends on walkable ground in front of it. Neither coordinate is clicked on the
# game map. Several construction floors overlap in this projection.
MARKET_ROADS = (
    (398.2, 408.1),
    (394, 418),
    (378, 417.3),
    (358, 414.5),
    (339, 411),
    (341, 400),
    (343, 388),
    (346.8, 370),
    (346.0, 362.0),
    (347.2, 355.0),
    (349.2, 348.0),
    (351, 332),
)

SITES = {
    "vienna": Site(
        (155, 549),
        ((134.9, 546.4), (119.3, 554.7), (122.4, 560.8), (124.7, 568.9)),
        "维特海默塔",
        "spire",
    ),
    "depot": Site(
        (821, 238),
        (
            (829.1, 237.9),
            (831, 231),
            (832, 223),
            (839, 214),
            (846, 203),
            (851, 195),
            (851, 186),
            (848, 171),
            (849, 168),
            (865, 171),
            (874, 168),
            (892, 159),
            (901, 157),
            (947, 157),
        ),
    ),
    "construction": Site(
        (821, 238),
        (
            (828, 239),
            (830, 258),
            (835, 263),
            (851, 262.7),
            (867, 262.7),
            (883, 262.7),
            (899, 262.7),
            (914, 263),
            (917, 263),
        ),
    ),
    "rail": Site(
        (479, 108),
        (
            (479, 116.5),
            (480.6, 122.3),
            (482.4, 128.7),
            (488, 125.2),
            (495, 120.2),
            (499, 117.8),
            (500.4, 112),
            (502.5, 106),
            (507.9, 99),
            (527, 82),
            (541, 74),
            (553, 59),
            (566, 55),
            (575, 57),
            (598, 66),
            (614, 73),
        ),
    ),
    "market": Site((402, 404), MARKET_ROADS),
    "roadside": Site(
        (402, 404),
        (
            *MARKET_ROADS,
            (347, 308),
            (341, 286),
            (330, 256),
            (320, 239),
            (321, 228),
            (327, 220),
            (338, 208),
        ),
    ),
}

BOXES = (
    Box("vienna_forklift", "维纳公寓西北院 · 叉车旁", "vienna", "灰", "地面",
        (129.25, 568.07), ((128.2, 568.5),)),
    Box(
        "depot_shed",
        "东北据点 · 铁皮棚",
        "depot",
        "灰",
        "地面",
        (947.59, 189.74),
        ((948.3, 194.9), (950.2, 191.0), (949.6, 187.9)),
    ),
    Box(
        "depot_billiards",
        "东北据点 · 台球桌旁",
        "depot",
        "灰",
        "仓库",
        (973.67, 214.69),
        (
            (950.2, 194.9),
            (950.6, 206.3),
            (962.0, 207.8),
            (965.5, 208.9),
            (969.3, 208.9),
            (970.8, 208.0),
            (971.0, 214.0),
            (973.0, 215.1),
        ),
    ),
    Box("depot_workbench", "东北据点 · 仓内工作台", "depot", "金", "仓库",
        (968.98, 216.15), ((970.4, 215.3),)),
    Box(
        "site_upper_table",
        "索雷伊路工地 · 三楼平台",
        "construction",
        "灰",
        "三楼",
        (930.85, 290.48),
        ((931.8, 290.0),),
    ),
    Box(
        "site_upper_cage",
        "索雷伊路工地 · 三楼铁笼",
        "construction",
        "金",
        "三楼",
        (930.40, 292.97),
        ((931.4, 293.0),),
    ),
    Box(
        "site_lower_room",
        "索雷伊路工地 · 下层房间",
        "construction",
        "灰",
        "二层半",
        (932.63, 284.01),
        ((932.2, 285.3),),
    ),
    Box(
        "rail_warehouse",
        "轨外之境北仓 · 货架旁",
        "rail",
        "灰",
        "地面",
        (630.13, 69.87),
        (
            (618.2, 72.8), (620.5, 65.2), (625.1, 65.2),
            (627.2, 65.0), (626.4, 66.9), (630.6, 67.2), (630.8, 69.0),
        ),
    ),
    Box(
        "market_yard",
        "折千市场治安所北侧 · 院内",
        "market",
        "灰",
        "地面",
        (320.63, 334.07),
        ((335.6, 331.6), (320.3, 330.1), (319.5, 334.2)),
    ),
    Box(
        "roadside_warehouse",
        "公路仓库 · 室内货架",
        "roadside",
        "灰",
        "地面",
        (335.89, 184.58),
        (
            (342.7, 202.5), (339.3, 193.9), (336.7, 190.5), (333.8, 189.4),
            (333.4, 185.7), (334.6, 184.7),
        ),
    ),
)


@lru_cache(maxsize=1)
def scene_library():
    # Sparse game-world features from the ten identified locations; the HUD,
    # guide labels, player portraits and the interact button are excluded.
    path = Path(__file__).with_name("assets") / "weekly_safes_scenes.npz"
    with np.load(path, allow_pickle=False) as data:
        return {key: data[key] for key in data.files}


def matches_box(pixels, box_id):
    library = scene_library()
    pts, descriptors = library[box_id + "_points"], library[box_id + "_desc"]
    gray = cv2.resize(cv2.cvtColor(pixels[153:910, 210:1720], cv2.COLOR_BGR2GRAY), (720, 361))
    found, live = cv2.SIFT_create(nfeatures=1400, contrastThreshold=0.022).detectAndCompute(
        gray, None
    )
    if live is None or len(live) < 2:
        return False
    matches = [
        a
        for a, b in cv2.BFMatcher().knnMatch(descriptors.astype(np.float32), live, k=2)
        if a.distance < 0.72 * b.distance
    ]
    if len(matches) < 9:
        return False
    src = np.float32([pts[m.queryIdx] for m in matches])
    dst = np.float32([found[m.trainIdx].pt for m in matches])
    transform, inliers = cv2.estimateAffinePartial2D(src, dst, ransacReprojThreshold=3)
    if transform is None:
        return False
    consistent = src[inliers.ravel() != 0]
    return len(consistent) >= max(8, len(matches) * 0.55) and np.ptp(consistent, axis=0).min() >= 24


async def observe_guards(game, config, movement):
    async def ignore_drops():
        pass

    walk = asyncio.create_task(movement)
    try:
        encountered = await watch_walk(game, walk)
    finally:
        walk.cancel()
        with suppress(asyncio.CancelledError):
            await walk
    if encountered is False:
        return False
    if encountered is True:
        game.ctx.log("保险箱附近发现守卫，使用当前队伍清场")
        await fight_field(
            game, config.combat, LootFeed({"materials": {}, "unread": []}), ignore_drops
        )
        return True
    if encountered == "climbing":
        await release_wall(game)
    raise TaskError("safe_walk_blocked", "接近箱点的道路受阻")


async def check_yard_guards(game, config):
    async def look():
        await asyncio.sleep(0.35)
        for _ in range(3):
            await turn(game, 110, bursts=5)
            await asyncio.sleep(0.25)

    return await observe_guards(game, config, look())


async def reach_wall(game, direction):
    """Contact the measured face and verify the two climbing controls."""
    ctl = game.browser.input
    target = math.atan2(direction[0], -direction[1])
    for _ in range(5):
        if climbing(controls(reference(await game.frame(fresh=True)))):
            return
        bearing = await walking_heading(game)
        delta = math.degrees(math.atan2(math.sin(target - bearing), math.cos(target - bearing)))
        if abs(delta) <= 16:
            break
        await turn(game, math.copysign(110, delta), bursts=min(9, max(1, round(abs(delta) / 12))))
        await asyncio.sleep(0.18)
    else:
        raise TaskError("safe_floor_unconfirmed", "未能将视角对准指定外墙")
    for _ in range(2):
        if climbing(controls(reference(await game.frame(fresh=True)))):
            return
        bearing = await walking_heading(game)
        move = asyncio.create_task(walk_vector(game, (0, 0), direction, bearing, speed=2.7))
        try:
            await asyncio.sleep(0.22)
            await ctl.hold("Space", 0.12)
            await move
        finally:
            move.cancel()
            with suppress(asyncio.CancelledError):
                await move
        await asyncio.sleep(0.25)
    if not climbing(controls(reference(await game.frame(fresh=True)))):
        raise TaskError("safe_floor_unconfirmed", "未能在工地指定外墙确认攀爬动作")


async def climb_to_landing(game, direction):
    await reach_wall(game, direction)
    ctl = game.browser.input
    grounded = 0
    await ctl.key_down("w")
    try:
        for pulse in range(20):
            await asyncio.sleep(0.43)
            pixels = reference(await game.frame(fresh=True))
            if climbing(controls(pixels)):
                grounded = 0
                if pulse % 3 == 0:
                    await ctl.hold("Space", 1.35)
            else:
                grounded = grounded + 1 if field_hud(pixels) else 0
                if grounded == 2:
                    await asyncio.sleep(0.38)
                    return
    finally:
        await ctl.key_up("w")
    await game.capture_evidence("safe_wall_landing_missing", fresh=True)
    # These walls are several storeys high. Descend the face while attached
    # if the ledge was missed; a blind dismount can drop a party member.
    await ctl.key_down("s")
    try:
        for _ in range(26):
            await asyncio.sleep(0.4)
            pixels = reference(await game.frame(fresh=True))
            if field_hud(pixels) and not climbing(controls(pixels)):
                break
    finally:
        await ctl.key_up("s")
    raise TaskError("safe_floor_unconfirmed", "未从工地外墙确认到达上层平台")


async def construction_floor(game, box, previous, guarded, start):
    if previous is None or previous.site != box.site or previous.floor == "二层半":
        for point in ((914.8, 264.9), (909.5, 271.7), (906.4, 283.9)):
            start = await walk_point(game, point, speed=2.7, radius=1.4, start=start, guard=guarded)
        await climb_to_landing(game, (-3.8, 0))
        start = await walk_point(game, (907.9, 284.6), speed=2.7, radius=1.5)
        start = await walk_point(game, (921.4, 283.9), speed=2.7, radius=1.4, start=start)
        await climb_to_landing(game, (3.8, 0))
        start = await walk_point(game, (927.7, 283.9), speed=2.7, radius=1.6, guard=guarded)
    if box.id == "site_lower_room":
        start = await walk_point(game, (928.5, 283.9), speed=2.7, radius=1.4, start=start)
        await walk_point(game, (928.5, 281.6), speed=2.7, radius=1.2, start=start)
        await reach_wall(game, (0, 2.7))
        await game.browser.input.hold("s", 1.0)
        await game.press("x", settle=0.35)
        if climbing(controls(reference(await game.frame(fresh=True)))):
            raise TaskError("safe_floor_unconfirmed", "未从工地外墙脱离到下层入口")
        start = None
    return start


async def resume_from_box(game, journal, next_box):
    game.safe_approach_index = None
    neighbors = [b for b in BOXES if b.site == next_box.site and journal.confirmed(b)]
    if not neighbors:
        return None
    try:
        current = await position(game)
    except TaskError as error:
        if not error.code.startswith("safe_"):
            raise
        await game.ensure_map()
        return None
    last = min(neighbors, key=lambda b: np.linalg.norm(np.subtract(current, b.approach[-1])))
    if (
        getattr(game, "safe_region", None)
        and np.linalg.norm(np.subtract(current, last.approach[-1])) < 5
    ):
        game.ctx.log(f"已核对上次箱点 {last.name}，在本区域接着走")
        return last
    if next_box.site == "depot" and getattr(game, "safe_region", None) == "depot":
        distances = [np.linalg.norm(np.subtract(current, p)) for p in next_box.approach]
        nearest = int(np.argmin(distances))
        if distances[nearest] < 2:
            game.safe_approach_index = (next_box.id, nearest)
            game.ctx.log(f"已核对仓库通道，从第 {nearest + 1} 段续走")
            return last
    return None


async def follow_site_roads(game, box):
    site = SITES[box.site]
    start, first = None, 0
    stopped = getattr(game, "safe_street_stop", None)
    game.safe_street_stop = None
    if stopped and stopped[0] == box.site:
        current = await position(game)
        if (
            getattr(game, "safe_region", None)
            and np.linalg.norm(np.subtract(current, stopped[2])) < 3
        ):
            start, first = current, stopped[1]
            game.ctx.log(f"已核对上次停下的街口，接着走第 {first + 1} 段")
    if start is None:
        await teleport(game, site.entry, site.title, kind=site.icon)
    for index, point in enumerate(site.roads[first:], first):
        try:
            start = await walk_point(game, point, speed=2.7, radius=1.6, start=start, avoid=True)
        except TaskError:
            last = getattr(game, "safe_map_position", None)
            if last is not None:
                game.safe_street_stop = (box.site, index, tuple(last))
            raise
    return start


async def jump_towards(game, vector):
    ctl = game.browser.input
    bearing = await walking_heading(game)
    move = asyncio.create_task(walk_vector(game, (0, 0), vector, bearing, speed=2.7))
    try:
        await asyncio.sleep(0.16)
        await ctl.hold("Space", 0.16)
        await move
    finally:
        move.cancel()
        with suppress(asyncio.CancelledError):
            await move
    await asyncio.sleep(0.32)
    pixels = reference(await game.frame(fresh=True))
    if climbing(controls(pixels)):
        await vault_fence(game)
    elif not field_hud(pixels):
        raise TaskError("safe_site_unconfirmed", "跨越围栏后未确认普通行动界面")


async def enter_market_yard(game, start, destination):
    # The path ends on a raised bank. Its green fence separates the bank
    # from the lower yard, although the two share one road on the minimap.
    start = await position(game) if start is None else start
    if (
        getattr(game, "safe_region", None) not in {"market", "market_north"}
        or math.dist(start, destination) > 5.2
    ):
        raise TaskError("safe_site_unconfirmed", "未定位到折千市场院子的北侧围栏")
    if start[1] >= 332.0:
        return start
    for _ in range(2):
        await jump_towards(game, (0, 4.2))
        start = await position(game)
        if start[1] >= 332.0 and math.dist(start, destination) <= 3.5:
            game.ctx.log("已越过市场北侧围栏，进入院内")
            return start
        if math.dist(start, destination) > 5.2:
            break
    raise TaskError("safe_walk_blocked", "仍在市场围栏外，未确认进入院内")


async def walk_roadside_shelf(game, start, point, guard):
    try:
        return await walk_point(game, point, speed=2.7, radius=0.65, guard=guard, start=start)
    except TaskError as error:
        if error.code != "safe_walk_blocked":
            raise
        at = await position(game)
        delta = np.subtract(point, at)
        distance = np.linalg.norm(delta)
        if getattr(game, "safe_region", None) != "roadside" or not 0.7 < distance <= 3.5:
            raise
    # The yellow waist-high partition can deflect the walk along its face.
    # Hop once inside this room and measure the landing before trying again.
    await jump_towards(game, delta * max(1.0, 2.3 / distance))
    landing = await position(game)
    return await walk_point(game, point, speed=2.7, radius=0.65, guard=guard, start=landing)


async def approach(game, config, box, previous, *, from_road=False):
    async def guarded(movement):
        return await observe_guards(game, config, movement)

    site = SITES[box.site]
    game.safe_reached_box = None
    start = None
    if previous is None or previous.site != box.site:
        if from_road:
            start = await position(game)
            if np.linalg.norm(np.subtract(start, site.roads[-1])) > 3:
                raise TaskError("safe_site_unconfirmed", "尚未在本区域街道路口确认到达")
        else:
            start = await follow_site_roads(game, box)
        if box.site == "depot":
            roads = ((947, 172),)
            if box.id == "depot_workbench":
                # A restart can leave just the indoor gold safe unfinished.
                roads += next(b.approach[:-1] for b in BOXES if b.id == "depot_billiards")
            for point in roads:
                start = await walk_point(
                    game, point, speed=2.7, radius=1.4, guard=guarded, start=start, avoid=True
                )
    if box.site == "construction":
        start = await construction_floor(game, box, previous, guarded, start)
    resume = getattr(game, "safe_approach_index", None)
    first = resume[1] if resume and resume[0] == box.id else 0
    game.safe_approach_index = None
    await follow_box_path(game, config, box, start, first=first)


async def follow_box_path(game, config, box, start, *, first=0):
    async def guarded(movement):
        return await observe_guards(game, config, movement)

    for index, point in enumerate(box.approach[first:], first):
        radius = 0.95 if box.site == "depot" and index >= len(box.approach) - 2 else 1.65
        if box.id == "market_yard" and index == len(box.approach) - 1:
            start = await enter_market_yard(game, start, point)
            if await check_yard_guards(game, config):
                start = await position(game)
            # The loading bay has a second, low masonry wall on its north side.
            if start[1] <= point[1] - 0.85 and math.dist(start, point) < 5.2:
                await jump_towards(game, (point[0] - start[0], max(2.6, point[1] - start[1])))
                start = await position(game)
            radius = 0.8
        elif box.id == "rail_warehouse" and index >= len(box.approach) - 3:
            # Pass the brick pillar before turning down the aisle. A diagonal
            # shortcut ends on the trolley on the far side of the partition.
            radius = 0.85
        elif box.id == "roadside_warehouse" and index >= len(box.approach) - 2:
            # The northbound aisle opens to the east at its far end. Cutting
            # this corner puts the avatar on the back side of the yellow rail.
            if index == len(box.approach) - 2:
                radius = 0.85
            else:
                start = await walk_roadside_shelf(game, start, point, guarded)
                continue
        start = await walk_point(
            game,
            point,
            speed=2.7,
            radius=radius,
            guard=guarded,
            start=start,
            avoid=box.floor == "仓库",
        )
    game.safe_reached_box = box.id
    await verify_box(game, box, start)


async def verify_box(game, box, point):
    from cloud_nte.game.weekly_safes import PROMPT, action_state, opened_box

    if np.linalg.norm(np.asarray(point) - box.approach[-1]) > 2:
        raise TaskError("safe_site_unconfirmed", f"尚未到达{box.name}")
    if box.id == "depot_shed" and getattr(game, "safe_region", None) == "depot":
        await approach_shed_crates(game)
    if box.floor == "仓库" or box.id in {"roadside_warehouse", "rail_warehouse"}:
        if not await warehouse_interaction(game, box, point):
            await game.capture_evidence("safe_aisle_" + box.id, fresh=True, required=True)
            raise TaskError("safe_site_unconfirmed", f"{box.name}未确认箱门或开箱提示")
        return
    for view in range(4):
        pixels = reference(await game.frame(fresh=True))
        # At these ground-level stops the nearest other safe is in a separate
        # building. A unique box action at a fine street fix identifies it.
        region = getattr(game, "safe_region", None)
        unique = {
            "vienna_forklift": {"vienna"},
            "depot_shed": {"depot"},
            "market_yard": {"market", "market_north"},
        }
        if region in unique.get(box.id, ()):
            if action_state(await game.texts(PROMPT)) in {"ready", "opened"} or opened_box(
                pixels, box.kind
            ):
                return
        if await asyncio.to_thread(matches_box, pixels, box.id):
            return
        if view < 3:
            await turn(game, 100, bursts=3)
    raise TaskError("safe_site_unconfirmed", f"未确认{box.name}的{box.floor}现场")


async def warehouse_interaction(game, box, point):
    from cloud_nte.game.weekly_safes import PROMPT, action_state, opened_box

    regions = {"depot": {"depot"}, "rail": {"rail", "rail_station"}, "roadside": {"roadside"}}
    others = [b for b in BOXES if b.site == box.site and b.floor == box.floor and b.id != box.id]
    for attempt in range(3):
        distance = math.dist(point, box.center)
        if getattr(game, "safe_region", None) not in regions[box.site] or distance > 3.2:
            return False
        if any(math.dist(point, other.center) < distance + 0.65 for other in others):
            return False
        first = action_state(await game.texts(PROMPT, fresh=True))
        if first in {"ready", "opened"}:
            await asyncio.sleep(0.18)
            if action_state(await game.texts(PROMPT, fresh=True)) == first:
                return True
        pixels = reference(await game.frame(fresh=True))
        if opened_box(pixels, box.kind):
            return True
        if attempt == 2 or not field_hud(pixels) or climbing(controls(pixels)):
            return False
        # Approach the registered case from the open aisle. The last step
        # often ends against the object itself; a named F prompt is enough.
        origin = point if distance >= 0.4 else box.approach[-1]
        goal = math.atan2(box.center[0] - origin[0], origin[1] - box.center[1])
        for _ in range(3):
            bearing = await walking_heading(game)
            error = math.degrees(math.remainder(goal - bearing, 2 * math.pi))
            if abs(error) <= 20:
                break
            await turn(game, math.copysign(110, error), bursts=min(9, max(1, round(abs(error) / 12))))
        else:
            return False
        await game.browser.input.hold("w", min(0.75, max(0.2, distance / 2.7)))
        await asyncio.sleep(0.25)
        point = await position(game)
    return False


@lru_cache(maxsize=1)
def shed_template():
    return cv2.imread(str(Path(__file__).with_name("assets") / "weekly_safes_shed_box.png"))


def visible_shed_box(pixels):
    scene = cv2.resize(pixels, (640, 360), interpolation=cv2.INTER_AREA)[55:305, 24:574]
    best = None
    for scale in (0.73, 0.9, 1.0, 1.15, 1.35, 1.65, 2.0, 2.45):
        template = cv2.resize(shed_template(), None, fx=scale, fy=scale)
        _, score, _, (x, y) = cv2.minMaxLoc(
            cv2.matchTemplate(scene, template, cv2.TM_CCOEFF_NORMED)
        )
        if score >= 0.77 and (best is None or score > best[0]):
            best = (score, x + 24 + template.shape[1] / 2, template.shape[1])
    return best


async def approach_shed_crates(game):
    from cloud_nte.game.weekly_safes import PROMPT, action_state

    ctl = game.browser.input
    for _ in range(6):
        if action_state(await game.texts(PROMPT, fresh=True)) in {"ready", "opened"}:
            return
        pixels = reference(await game.frame(fresh=True))
        if not field_hud(pixels) or climbing(controls(pixels)):
            return
        target = visible_shed_box(pixels)
        if target is None:
            return
        _, x, width = target
        if abs(x - 320) > 62:
            await ctl.hold("a" if x < 320 else "d", min(0.60, abs(x - 320) / 250))
        await ctl.key_down("w")
        try:
            await asyncio.sleep(0.16)
            if width > 48:
                await ctl.hold("Space", 0.13)
            await asyncio.sleep(0.72 if width < 100 else 0.39)
        finally:
            await ctl.key_up("w")
        await asyncio.sleep(0.25)
