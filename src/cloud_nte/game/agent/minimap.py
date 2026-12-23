"""On-foot navigation cues from the game's top-left minimap, without OCR or extra uploads."""

import math
from dataclasses import dataclass

import cv2
import numpy as np

from cloud_nte.game.common.minimap import MINIMAP_ARROW_CENTER, MINIMAP_CONE_CENTER

RADIUS = 120
_CENTER = (RADIUS, RADIUS)
_ORIGIN = tuple(c - RADIUS for c in MINIMAP_ARROW_CENTER)
TILE_REGION = (*_ORIGIN, 2 * RADIUS, 2 * RADIUS)


def tile_for(pixels):
    """Keep 1080p reference units even with a 720p stream or a half-size viewer frame."""
    height, width = pixels.shape[:2]
    x, y = _ORIGIN
    left, right = (round(v * width / 1920) for v in (x, x + 2 * RADIUS))
    top, bottom = (round(v * height / 1080) for v in (y, y + 2 * RADIUS))
    tile = pixels[top:bottom, left:right]
    if tile.shape[:2] != (2 * RADIUS, 2 * RADIUS):
        tile = cv2.resize(tile, (2 * RADIUS, 2 * RADIUS))
    return tile


def _triangle_samples():
    """Rotate one set of probes around the fixed pivot, independent of nearby gold icons."""
    points = np.array(
        [(x, y) for y in range(-16, 1, 2) for x in range(-9, 10, 2) if abs(x) <= (y + 22) * 0.4]
    )
    edge = [(side * (5 + (y + 16) * 0.48), y) for y in range(-16, 1, 2) for side in (-1, 1)]
    edge += [(x, y) for y in (6, 9) for x in (-9, -6, 6, 9)]
    tail = [(x, y) for x in (-1, 0, 1) for y in (7, 8, 9, 10)]
    x, y = np.vstack((points, edge, tail)).T
    # 52 px crop around the pivot. Angles clockwise from screen up.
    angles = np.deg2rad(np.arange(0, 360, 3))[:, None]
    xx = 25.5 + np.cos(angles) * x - np.sin(angles) * y
    yy = 25.5 + np.sin(angles) * x + np.cos(angles) * y
    return (xx.astype(np.float32), yy.astype(np.float32)), (len(points), len(points) + len(edge))


_TRIANGLE, _SPLIT = _triangle_samples()


def player_heading(tile):
    from cloud_nte.game.modules.overworld.overworld_patrol import arrow

    # The usual detached-tail reading is precise on a clean marker. A nearby
    # objective can masquerade as the tail, or subsampling can erase it.
    angle = arrow(tile, _CENTER)
    x, y = (round(c - o) for c, o in zip(MINIMAP_CONE_CENTER, _ORIGIN))
    hsv = cv2.cvtColor(tile[y - 26:y + 26, x - 26:x + 26], cv2.COLOR_BGR2HSV)
    gold = cv2.inRange(hsv, (11, 30, 180), (44, 220, 255))
    if not 78 <= cv2.countNonZero(gold) <= 1500:
        return None
    probes = cv2.remap(gold, *_TRIANGLE, cv2.INTER_LINEAR)
    body, edge, tail = (part.mean(axis=1) / 255 for part in np.split(probes, _SPLIT, axis=1))
    scores = body - 0.58 * edge + 0.2 * tail
    best = int(scores.argmax())
    others = np.abs((np.arange(len(scores)) - best + 60) % 120 - 60) > 10
    if body[best] < 0.69 or scores[best] < 0.58 or scores[best] - scores[others].max() < 0.085:
        return angle
    centered = math.radians(best * 3)
    if angle is None:
        return centered
    if abs(relative(angle, centered)) < 9:
        return angle
    # Other HUD scales shift the pivot slightly. Without an overlapping
    # objective, prefer the actual tip and detached tail over the fixed pivot.
    marker = task_marker(tile)
    return centered if marker and marker.radius < 44 else angle


def _rays(center, step, radii):
    angles = np.deg2rad(np.arange(0, 360, step))[:, None]
    x = center[0] + np.sin(angles) * radii
    y = center[1] - np.cos(angles) * radii
    return x.astype(np.float32), y.astype(np.float32)


# The character can keep facing the same way throughout a camera turn. The
# camera brightens a ~90 degree wedge centred just above the map centre.
_CONE = _rays(
    tuple(c - o - 0.5 for c, o in zip(MINIMAP_CONE_CENTER, _ORIGIN)),
    2, np.arange(18, 43),
)
_RING = _rays((0, 0), 12, np.array([3, 9, 13]))


def camera_heading(tile):
    """Look for both edges of the light sector. Mask coloured route lines and icons."""
    samples = cv2.remap(tile, *_CONE, cv2.INTER_LINEAR).astype(np.float32)
    light = samples.mean(axis=2)
    valid = (np.ptp(samples, axis=2) < 26) & (light < 152)

    def contrast(step):
        delta = np.roll(light, -step, axis=0) - np.roll(light, step, axis=0)
        both = np.roll(valid, -step, axis=0) & np.roll(valid, step, axis=0)
        return np.clip(delta, -35, 35) * both

    edges = (0.65 * contrast(3) + 0.35 * contrast(6)).mean(axis=1)
    left, right = np.roll(edges, 22), -np.roll(edges, -22)
    scores = left + right
    best = int(scores.argmax())
    if min(left[best], right[best]) < 12:
        return None
    distance = np.abs((np.arange(len(scores)) - best + 90) % 180 - 90)
    if scores[distance > 10].max() + 6 >= scores[best]:
        return None
    # A ring crossing the probes can mimic both edges. A real fan also
    # brightens the intervening sector relative to the local map.
    sector = light[valid & (distance[:, None] < 18)]
    if sector.size < 100 or np.median(sector) < np.percentile(light[valid], 25) + 8:
        return None
    return math.radians(best * 2)


@dataclass(frozen=True)
class Marker:
    bearing: float
    radius: float
    above: bool = False

    @property
    def rim(self):
        return self.radius >= 99


def gold_discs(tile, *, world_map=False):
    """A tracked objective has a gold disc, dark gap and gold rim. Ignore the pulsing halo."""
    hsv = cv2.cvtColor(tile, cv2.COLOR_BGR2HSV)
    lower = (14, 32, 195) if world_map else (14, 36, 217)
    max_area, max_radius = (190, 8.6) if world_map else (145, 8)
    discs = cv2.inRange(hsv, lower, (37, 180, 255))
    contours, _ = cv2.findContours(discs, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    for contour in contours:
        if not 42 <= cv2.contourArea(contour) <= max_area:
            continue
        (x, y), radius = cv2.minEnclosingCircle(contour)
        if not 4.2 <= radius <= max_radius:
            continue
        samples = cv2.remap(tile, x + _RING[0], y + _RING[1], cv2.INTER_LINEAR)
        red = samples[:, :, 2].astype(np.int16)
        gold = red - samples[:, :, 0]
        clear = (
            (red[:, 0] >= 210) & (red[:, 1] < 144)
            & (red[:, 2] > red[:, 1] + 38) & (gold[:, 2] > 18)
        )
        if clear.mean() < 0.6:
            continue
        yield x, y


def task_marker(tile) -> Marker | None:
    marker = None
    for x, y in gold_discs(tile):
        dx, dy = x - RADIUS, y - RADIUS
        distance = math.hypot(dx, dy)
        if not 15 <= distance <= 111:
            continue
        if marker is not None:
            return None
        # Small white upward chevron. Leave floor unknown when it is occluded.
        cx, cy = round(x), round(y)
        region = tile[max(0, cy - 28):max(0, cy - 17), cx - 5:cx + 6]
        above = bool(np.count_nonzero(region.min(axis=2) > 205) >= 12)
        marker = Marker(math.atan2(dx, -dy), distance, above)
    return marker


def relative(target, facing):
    """Clockwise turn in degrees, with wraparound at the top of the minimap."""
    return (math.degrees(target - facing) + 180) % 360 - 180


def clock_label(angle):
    half_hours = round(math.degrees(angle) / 15) % 24
    return f"{half_hours // 2 or 12}点" + ("半" if half_hours % 2 else "")


def facing_hint(target, camera):
    delta = relative(target, camera)
    if abs(delta) <= 15:
        return "镜头前方"
    if abs(delta) >= 165:
        return "镜头正后方"
    side = "右" if delta > 0 else "左"
    return f"镜头{side}侧约{round(abs(delta) / 5) * 5}°"
