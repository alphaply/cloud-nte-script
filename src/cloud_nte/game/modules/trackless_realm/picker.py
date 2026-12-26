"""In-memory identity checks for the preparation page and its scrolling preset list."""

import re
from dataclasses import dataclass
from itertools import combinations
from statistics import median

import cv2
import numpy as np

from cloud_nte.game.common.visual import normalized_text
from cloud_nte.runtime.browser import TaskError

from .vision import PICKER, Scan, reference_pixels

PARTY_X = (967, 1102, 1243, 1378)
PRESET_X = (110, 245, 377, 514)
ROW_STEP = 182
FIRST_Y = 309
ROW_TITLE = re.compile(r"(?:(?:预设)?编队|队伍|预设|第)0?([1-6])队?")


@dataclass
class PickerRow:
    slot: int
    y: int
    faces: list[np.ndarray]


def same_face(a, b) -> bool:
    center = b[13:-13, 13:-13]
    if center.size == 0 or np.std(center.mean(axis=2)) < 3:
        return False
    return cv2.matchTemplate(a, center, cv2.TM_CCOEFF_NORMED).max() >= 0.90


def portrait_strip(pixels, xs, y):
    portraits = []
    for x in xs:
        patch = pixels[y - 35 : y + 35, x - 35 : x + 35, :3]
        if patch.shape != (70, 70, 3) or np.std(patch.mean(axis=2)) < 15:
            return None
        portraits.append(cv2.GaussianBlur(patch, (5, 5), 0))
    # Repeated add/empty silhouettes must never satisfy a four-member check.
    if any(same_face(a, b) for a, b in combinations(portraits, 2)):
        return None
    return portraits


def same_party(left, right) -> bool:
    return bool(
        left
        and right
        and len(left) == len(right) == 4
        and all(same_face(a, b) for a, b in zip(left, right))
    )


def occupied_slots(pixels, xs, y):
    """Rarity-colored rims distinguish a partial lineup from an empty row."""
    yy, xx = np.ogrid[-62:62, -62:62]
    radius = np.hypot(xx, yy + 2)
    ring = (radius >= 50) & (radius <= 58)
    occupied = []
    for slot, x in enumerate(xs, 1):
        patch = pixels[y - 62 : y + 62, x - 62 : x + 62, :3]
        if patch.shape[:2] != ring.shape:
            continue
        _, saturation, value = cv2.split(cv2.cvtColor(patch, cv2.COLOR_BGR2HSV))
        if np.count_nonzero(ring & (saturation > 75) & (value > 150)) >= 600:
            occupied.append(slot)
    return occupied


def identify_party(faces, presets, portraits):
    """Match each slot independently. A saved station lineup can mix multiple presets."""
    if not faces or len(faces) != 4:
        return None
    known = [
        (name, face)
        for preset in presets
        if preset.slot in portraits
        for name, face in zip(preset.members, portraits[preset.slot], strict=True)
    ]
    members = []
    for face in faces:
        matches = {name for name, reference in known if same_face(reference, face)}
        if len(matches) != 1:
            return None
        members.append(matches.pop())
    return members if len(set(members)) == 4 else None


def picker_open(screen: Scan):
    return screen.one("预设编队", PICKER) and screen.one("角色列表", PICKER)


def _at_top(image):
    """Require an isolated thumb at the top of the narrow list rail."""
    strip = image[209:274, 590:618, :3]
    b, g, r = cv2.split(strip)
    light = ((r > 180) & (b > 95) & ((g > 145) | (r > 1.5 * g))).astype(np.uint8)
    n, _, stats, _ = cv2.connectedComponentsWithStats(light)
    return (
        sum(
            1
            for x, y, w, h, area in stats[1:n]
            if 5 <= x <= 19 and 4 <= y <= 23 and 2 <= w <= 14 and h >= 20 and area >= h * 1.5
        )
        == 1
    )


def _scroll_origin(image, previous):
    # Match a whole strip, not a scroll-wheel count. Multiple equally plausible
    # displacements (including repeated teams) are not usable for numbering.
    x = PRESET_X[0]
    search = cv2.GaussianBlur(image[216:905, x - 35 : x + 35, :3], (5, 5), 0)
    origins = []
    for row in previous.values():
        if row.y < 253:
            continue
        core = row.faces[0][13:-13, 13:-13]
        scores = cv2.matchTemplate(search, core, cv2.TM_CCOEFF_NORMED).max(axis=1)
        positions = []
        for index in np.where(scores >= 0.87)[0]:
            y = int(index) + 216 + 22
            if not 252 <= y <= 870 or y > row.y + 4:
                continue
            if positions and y - positions[-1] < 12:
                continue
            if same_party(portrait_strip(image, PRESET_X, y), row.faces):
                positions.append(y)
        if len(positions) == 1:
            origins.append(positions[0] - (row.slot - 1) * ROW_STEP)
    if len(origins) < 2 or max(origins) - min(origins) > 8:
        return None
    return round(median(origins))


def read_rows(
    screen: Scan, slots: set[int], previous: dict[int, PickerRow] | None = None
) -> dict[int, PickerRow]:
    if not picker_open(screen):
        return {}
    image = reference_pixels(screen.frame)
    numbered = sorted(
        (h.y, int(m[1]))
        for h in screen.hits
        if h.x < 0.31 and 0.18 < h.y < 0.84 and h.score >= 0.88
        if (m := ROW_TITLE.fullmatch(normalized_text(h.text)))
    )
    if numbered:
        if any(
            a >= b or abs((v - u) * 1080 - (b - a) * ROW_STEP) > 15
            for (u, a), (v, b) in zip(numbered, numbered[1:])
        ):
            raise TaskError("trackless_preset", "预设编号重复或与列表行距不符")
        centers = [(slot, round((y + 0.069) * 1080)) for y, slot in numbered if slot in slots]
    else:
        # An omitted empty preset would shift every later ordinal. Without all
        # six full teams from the world panel we require direct number labels.
        if slots != set(range(1, 7)):
            return {}
        origin = FIRST_Y if _at_top(image) else _scroll_origin(image, previous or {})
        if origin is None:
            return {}
        centers = [(i, origin + (i - 1) * ROW_STEP) for i in sorted(slots)]
    rows = {}
    for slot, y in centers:
        if 252 <= y <= 870:
            faces = portrait_strip(image, PRESET_X, y)
            if not faces:
                if not numbered:
                    return {}
                continue
            rows[slot] = PickerRow(slot, y, faces)
    return rows


def stable_rows(a: dict[int, PickerRow], b: dict[int, PickerRow]) -> bool:
    return bool(
        a
        and a.keys() == b.keys()
        and all(
            abs(row.y - b[slot].y) < 4 and same_party(row.faces, b[slot].faces)
            for slot, row in a.items()
        )
    )


def verify_catalog(presets, portraits):
    """A player seen in two world presets must keep the same portrait in the picker."""
    known = {}
    for preset in presets:
        if preset.slot not in portraits:
            continue
        for name, face in zip(preset.members, portraits[preset.slot], strict=True):
            if name in known and not same_face(face, known[name]):
                raise TaskError("trackless_preset", "同一名队员的头像与其他预设不符")
            if any(
                other != name and same_face(face, template) for other, template in known.items()
            ):
                raise TaskError("trackless_preset", "不同队员的头像无法区分，未套用")
            known[name] = face
