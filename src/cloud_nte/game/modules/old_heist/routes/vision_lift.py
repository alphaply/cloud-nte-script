"""Visual landmarks at the lobby security gate and the LG1 elevator."""

from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np

from cloud_nte.game import overworld_field
from cloud_nte.game.combat_hud import portrait_state, reference_frame
from cloud_nte.game.modules.old_heist.routes import vision

ASSETS = Path(__file__).resolve().parents[1] / "assets"
PROMPT_REGION = (1100, 465, 395, 250)


@lru_cache(maxsize=1)
def first_gate_emblems():
    crest = cv2.imread(str(vision.ROOT / "first_gate_emblem.png"), cv2.IMREAD_GRAYSCALE)
    return [cv2.resize(crest, (width, round(width * aspect)))
            for width in (10, 12, 14, 16, 18, 20, 22, 24, 26, 28, 32, 36, 42, 48, 56)
            for aspect in (.88, 1.05)]


def first_gate_pose(pixels):
    """Find the bank's red emblem above the right-hand lattice door at the first turn."""
    scene = cv2.resize(pixels, (480, 270), interpolation=cv2.INTER_AREA)
    _, g, r = cv2.split(scene.astype(np.int16))
    plane = np.uint8(np.clip((r - g) * 2, 0, 255))[:163, 117:478]
    best, pose = .77, None
    for stamp in first_gate_emblems():
        scores = cv2.matchTemplate(plane, stamp, cv2.TM_CCOEFF_NORMED)
        _, score, _, (x, y) = cv2.minMaxLoc(scores)
        height, width = stamp.shape
        if score > best and plane[y:y+height, x:x+width].std() > 11:
            best, pose = score, ((117 + x + width/2) / 480, width)
    return pose


def lobby_camera_view(pixels):
    # The lobby minimap has a dark floor behind the bright camera cone.
    mini = overworld_field.minimap(reference_frame(pixels))
    # The yellow player marker anchors the cone at the centre of the map.
    # Its arrow can turn independently of the camera during a skill.
    blue, green, red = cv2.split(mini[30:46, 30:46].astype(np.int16))
    yellow = (red >= 164) & (green >= 140) & (red-blue > 36) & (green-blue > 21)
    if not 15 <= np.count_nonzero(yellow) <= 150:
        return mini, None
    # The rectangular landing below the stairs is also bright. Read the
    # fan close to the arrow before its outer edge overlaps the landing.
    y, x = np.ogrid[-38:38, -38:38]
    radius = np.hypot(x, y)
    directions = np.exp(1j * np.arctan2(x, -y))
    gray = cv2.cvtColor(mini, cv2.COLOR_BGR2GRAY).astype(np.int16)
    inner_angle = None
    for lower, upper in ((9, 12), (12, 15), (7, 10)):
        band = (radius >= lower) & (radius < upper)
        values = gray[band]
        light = np.clip(values - np.median(values) - 3, 0, 37)
        vector = light @ directions[band]
        if light.sum() >= 500 and abs(vector) >= .75 * light.sum():
            angle = float(np.angle(vector, deg=True))
            if lower == 9:
                inner_angle = angle
            elif inner_angle is not None and abs((angle - inner_angle + 180) % 360 - 180) <= 10:
                return mini, inner_angle
    ring = overworld_field.cone_ring(mini)
    bearing = overworld_field.cone_bearing(ring, np.full_like(ring, round(np.median(ring))))
    return mini, bearing


def lobby_guard_bar(pixels):
    """Look for a guard's red HP fill over its narrower silver gauge, outside the player HUD."""
    scene = cv2.resize(pixels, (960, 540), interpolation=cv2.INTER_AREA)[:480, 35:900]
    return guard_bar_in(scene)


def guard_bar_in(scene):
    blue, green, red = cv2.split(scene.astype(np.int16))
    fill = ((red >= 143) & (green < 100) & (red - green >= 80)
            & (red - blue >= 59) & (abs(green - blue) < 49)).astype(np.uint8)
    fill = cv2.morphologyEx(fill, cv2.MORPH_OPEN, np.ones((1, 4), np.uint8))
    _, _, components, _ = cv2.connectedComponentsWithStats(fill)
    for x, y, w, h, area in components[1:]:
        if not (4 <= w <= 69 and 1 <= h <= 6 and w >= 2 * h
                and area >= .6 * w * h and 3 <= y <= scene.shape[0] - 15):
            continue
        inner = slice(x + 1, x + w - 1)
        core = red[y:y + h, inner].max(axis=0)
        top = red[y - 3:y, inner].min(axis=0)
        bottom = red[y + h:y + h + 3, inner].min(axis=0)
        # Effects can wash over part of a wide outline. Keep the stricter
        # edge and track requirements when only a few red pixels remain.
        narrow = w < 12
        edge_fraction = ((core - top >= 62) & (core - bottom >= 62)).mean()
        if np.median(core) < 169 or edge_fraction < (.72 if narrow else .55):
            continue
        if w < 54:
            # A near-dead guard keeps the empty portion of the full-length track.
            tail = scene[y + h // 2, x + w + 2:x + 56]
            if len(tail) < 3 or (tail.max(axis=1) < 118).mean() < (.66 if narrow else .40):
                continue
        # The second gauge starts directly under the red one. Red laser lines,
        # combat effects and the elevator's red fan lack this narrow silver edge.
        left = max(0, x - 1)
        strip = scene[y + 2:y + 13, left:left + 12].astype(np.int16)
        center = strip[2:-2]
        brightness = strip.mean(axis=2)
        contrast = brightness[2:-2] - np.minimum(brightness[:-4], brightness[4:])
        silver = (center.min(axis=2) > 100) & (np.ptp(center, axis=2) < 66) & (contrast > 28)
        if silver.sum(axis=1).max() >= 6:
            return True
    return False


def lobby_guard_state(pixels):
    if lobby_guard_bar(pixels):
        return "guard"
    screen = reference_frame(pixels)
    x, y, w, h = vision.REGIONS["team"]
    if vision.match(screen[y:y+h, x:x+w], "health_bar_slash", .72) or portrait_state(screen)[0]:
        return "clear"
    return None


@lru_cache
def template(name):
    return cv2.imread(str(ASSETS / f"heist_{name}.png"), cv2.IMREAD_GRAYSCALE)


def elevator_prompt(tile):
    gray = cv2.cvtColor(tile, cv2.COLOR_BGR2GRAY)
    for name, action, threshold in (("lobby_lg1_destination", "board", .86),
                                    ("lobby_open_label", "open", .82),
                                    ("force_open", "lock", .79)):
        score = cv2.matchTemplate(gray, template(name), cv2.TM_CCOEFF_NORMED)
        if cv2.minMaxLoc(score)[1] >= threshold:
            return action
    return None


def office_lg2_prompt(tile):
    gray = cv2.cvtColor(tile, cv2.COLOR_BGR2GRAY)
    scores = cv2.matchTemplate(gray, template("office_lg2_destination"), cv2.TM_CCOEFF_NORMED)
    return cv2.minMaxLoc(scores)[1] >= .82


def lobby_prompt_in_frame(pixels):
    screen = reference_frame(pixels)
    x, y, w, h = PROMPT_REGION
    return elevator_prompt(screen[y:y+h, x:x+w])


def blocked_at_security_jamb(pixels):
    gray = cv2.cvtColor(cv2.resize(pixels, (960, 540)), cv2.COLOR_BGR2GRAY)
    region = gray[26:106, 100:565]
    for size in (.94, 1., 1.06):
        header = cv2.resize(template("lobby_security_jamb"), None, fx=size, fy=size)
        _, score, _, (x, _) = cv2.minMaxLoc(cv2.matchTemplate(region, header, cv2.TM_CCOEFF_NORMED))
        if score >= .84 and x + 100 + header.shape[1] / 2 < 410:
            return True
    return False


def elevator_lamp(pixels, *, red):
    # The elevator has a semicircular fan over the door. Its illuminated
    # lower half is wider than its arch. Screen centre excludes HUD icons.
    scene = cv2.resize(pixels, (512, 288), interpolation=cv2.INTER_AREA)
    upper = scene[:140, 90:422].astype(np.int16)
    b, g, r = cv2.split(upper)
    mask = ((r > 125) & (r - g > 45) & (r - b > 55) if red else
            (upper.min(axis=2) > 150) & (np.ptp(upper, axis=2) < 60))
    mask = cv2.morphologyEx(mask.astype(np.uint8), cv2.MORPH_CLOSE, np.ones((3, 5), np.uint8))
    centers = []
    for x, y, w, h, area in cv2.connectedComponentsWithStats(mask)[2][1:]:
        if 16 <= w <= 68 and 8 <= h <= 35 and 1.5 <= w/h <= 2.6 and area >= .53*w*h:
            fan = mask[y:y+h, x:x+w]
            if y == 0 or fan[h//2:].mean() > fan[:h//2].mean():
                centers.append((90 + x + w/2) / 512)
    return centers[0] if len(centers) == 1 else None


def lobby_guard_and_lift(pixels):
    """Read the guard HUD and the elevator's unlock signal on the same frame."""
    state = lobby_guard_state(pixels)
    if state != "clear":
        return state, None
    prompt = lobby_prompt_in_frame(pixels)
    if prompt in ("open", "board"):
        return "unlocked", elevator_lamp(pixels, red=False)
    scene = cv2.resize(pixels, (512, 288), interpolation=cv2.INTER_AREA)
    white = next(framed_lift_fans(scene), None)
    if white is not None:
        return "unlocked", white[0] / 512
    return ("locked" if next(framed_lift_fans(scene, red=True), None) else "clear"), None


def lobby_door_center(pixels, *, red=False):
    scene = cv2.resize(pixels, (512, 288), interpolation=cv2.INTER_AREA)
    fan = next(framed_lift_fans(scene, red=red), None)
    return fan[0] / 512 if fan is not None else elevator_lamp(pixels, red=red)


def office_lift_center(pixels):
    center = elevator_lamp(pixels, red=True)
    if center is not None:
        return center
    # Close to the office lift the red fan clips above the video. Both ends
    # of the steel lintel and the seam of the closed doors are still visible.
    gray = cv2.cvtColor(cv2.resize(pixels, (960, 540), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
    lintel = template("office_lift_lintel")
    best = .80
    for scale in (.65, .73, .82, .88, .94, 1., 1.08, 1.17):
        sample = cv2.resize(lintel, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
        _, score, _, (x, _) = cv2.minMaxLoc(cv2.matchTemplate(gray[:237, 110:866], sample, cv2.TM_CCOEFF_NORMED))
        if score > best:
            best = score
            center = (110 + x + sample.shape[1] / 2) / 960
    return center


def first_office_passage(pixels):
    """Find the open doorway from the carpeted office or the marble lobby beyond it."""
    scene = cv2.resize(pixels, (480, 270), interpolation=cv2.INTER_AREA)
    b, g, r = cv2.split(scene.astype(np.int16))
    marble = (b > 82) & (b > g + 15) & (g > r + 7)
    if marble[210:236, 32:182].mean() > .42 and marble[210:236, 270:403].mean() > .42:
        return "hall", None
    if (scene[228:247, 35:386].max(axis=2) < 48).mean() < .76:
        return "unknown", None
    # A narrow strip of blue floor is visible through the open door when
    # Mint has run into its jamb. Dark carpet still fills the foreground.
    blue = (b > 95) & (b > g + 20) & (g > r + 15)
    columns = (blue[157:206].mean(axis=0) > .53).astype(np.uint8)[None, :]
    columns = cv2.morphologyEx(columns, cv2.MORPH_CLOSE, np.ones((1, 5), np.uint8))
    for x, _, w, _, _ in cv2.connectedComponentsWithStats(columns)[2][1:]:
        if 25 <= w <= 124 and 25 < x < x + w < 430 and blue[200:220, x:x+w].any():
            return "door", (x + w/2) / 480
    return "unknown", None


def still_inside_office_stair_door(pixels):
    # The safe beside the stairs stands on blue marble. From the inner jamb,
    # Mint still faces beige wallpaper above the gold and black parquet.
    scene = cv2.resize(pixels, (480, 270), interpolation=cv2.INTER_AREA)
    b, g, r = cv2.split(scene.astype(np.int16))
    beige = (r > 77) & (g > 56) & (r > g + 5) & (g > b + 4) & (r > b + 14)
    gold = (r > 85) & (g > 59) & (r > g + 10) & (g > b + 10) & (r > b + 24)
    blue = (b > 55) & (b > r + 16) & (b > g + 5)
    return (beige[53:140, 35:215].mean() > .35 and gold[210:255, 41:221].mean() > .20
            and blue[38:212, 35:300].mean() < .11)


def office_safe_pair(pixels):
    """Two outlined freestanding safes flank the carpet after the office lasers."""
    scene = cv2.resize(pixels, (960, 540), interpolation=cv2.INTER_AREA)
    region = scene[155:466, 115:845].astype(np.int16)
    white = ((region.min(2) > 205) & (np.ptp(region, axis=2) < 65)).astype(np.uint8)
    outlines = cv2.morphologyEx(white, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    boxes = [(x + 115 + w / 2, y, w, h) for x, y, w, h, area in cv2.connectedComponentsWithStats(outlines)[2][1:]
             if 42 <= h <= 220 and .56 * h < w < .86 * h and .045 * w * h < area < .24 * w * h]
    return any(lx < 465 and rx > 495 and abs(ly - ry) < lh * .12 and abs(lh - rh) < lh * .13
               and 2.2 * lw < rx - lx < 3.1 * lw for lx, ly, lw, lh in boxes for rx, ry, _, rh in boxes)


def office_safe_exit(pixels):
    """The warm lintel and blue floor beyond the automatic door at the end of WP2."""
    scene = cv2.resize(pixels, (960, 540), interpolation=cv2.INTER_AREA)
    search = cv2.cvtColor(scene[25:227, 240:720], cv2.COLOR_BGR2GRAY)
    lintel = template("office_safe_exit")
    for scale in (.78, .87, .94, 1., 1.08, 1.16, 1.27, 1.40, 1.54):
        part = cv2.resize(lintel, None, fx=scale, fy=scale)
        _, score, _, (x, y) = cv2.minMaxLoc(cv2.matchTemplate(search, part, cv2.TM_CCOEFF_NORMED))
        if score < .72:
            continue
        x, y, w = x + 240, y + 25, part.shape[1]
        interior = scene[int(y + 1.04*w):int(y + 1.19*w), int(x + .1*w):int(x + .88*w)]
        if interior.size:
            b, g, r = cv2.split(interior.astype(np.int16))
            if np.mean((b > r + 20) & (b > g + 7) & (b > 75)) > .24:
                return True
    return False


@lru_cache
def lit_fans():
    # The arch and the spokes separate the white fan from bright combat effects.
    fan = template("lobby_lit_fan")
    return [cv2.resize(fan, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
            for s in (.47, .59, .72, .85, 1., 1.18, 1.40, 1.66, 1.95)]


def framed_lift_fans(scene, *, red=False, threshold=.80):
    # The door arch and radial spokes distinguish the lamp from Sakiri's red
    # clothing below it. The red channel preserves the lit spokes of a locked door.
    upper = scene[:165, 24:488]
    gray = upper[:, :, 2] if red else cv2.cvtColor(upper, cv2.COLOR_BGR2GRAY)
    for fan in lit_fans():
        h, w = fan.shape
        _, score, _, (left, top) = cv2.minMaxLoc(cv2.matchTemplate(gray, fan, cv2.TM_CCOEFF_NORMED))
        if score < threshold:
            continue
        x, y = 24 + left + w // 2, top + h // 2
        light = scene[y-h//5:y+h//6+1, x-w//4:x+w//4+1].astype(np.int16)
        if red:
            b, g, r = cv2.split(light)
            illuminated = (r > 125) & (r-g > 45) & (r-b > 55)
        else:
            illuminated = (light.min(2) > 150) & (np.ptp(light, axis=2) < 60)
        if illuminated.mean() >= .40:
            yield x, y, w


def open_cabin_center(pixels):
    """Normalized lobby lift centre, if its white fan and cabin floor are visible."""
    scene = cv2.resize(pixels, (512, 288), interpolation=cv2.INTER_AREA)
    for x, y, w in framed_lift_fans(scene, threshold=.76):
        # At this perspective the patterned ivory floor is just above the
        # threshold, between 2.25 and 3.25 fan-template widths below its centre.
        floor = scene[round(y+2.25*w):round(y+3.25*w), x-w//2:x+w//2+1]
        if not floor.size:
            continue
        b, g, r = cv2.split(floor.astype(np.int16))
        ivory = (g > 105) & (r > 110) & (b > 75) & (abs(r-g) < 64) & (g-b >= -15) & (r-b < 83)
        if ivory.mean() >= .30 and np.percentile(g, 80) - np.percentile(g, 15) >= 45:
            return x / 512
    return None


def open_cabin_floor_center(pixels):
    """Normalized horizontal center of the close-range ivory cabin floor after opening."""
    scene = cv2.resize(pixels, (512, 288), interpolation=cv2.INTER_AREA)
    band = scene[115:185, 40:472].astype(np.int16)
    b, g, r = cv2.split(band)
    ivory = (r > 165) & (g > 155) & (b > 125) & (np.abs(r - g) < 35) & (r - b < 55) & (g - b >= 0)
    col_counts = ivory.sum(axis=0)
    if int(col_counts.sum()) < 220:
        return None
    xs = np.where(col_counts >= 5)[0]
    if not len(xs):
        return None
    return float((xs.min() + xs.max()) / 2 + 40) / 512.0
