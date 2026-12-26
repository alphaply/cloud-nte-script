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
    score = cv2.matchTemplate(a, center, cv2.TM_CCOEFF_NORMED).max()
    if score >= 0.90:
        return True
    # An assigned lane adds a colored badge at the top left of the same
    # preset. Require a near-exact inner portrait when that corner overlaps.
    if score < 0.78 or center.shape[:2] != (44, 44):
        return False
    inner = center[4:-4, 4:-4]
    return bool(
        np.std(inner.mean(axis=2)) >= 12
        and cv2.matchTemplate(a, inner, cv2.TM_CCOEFF_NORMED).max() >= 0.975
    )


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


def lineup_faces(pixels, xs, y):
    """Accept a short saved lineup only with a positive empty-slot mark at the tail."""
    occupied = occupied_slots(pixels, xs, y)
    if occupied and occupied == list(range(1, len(occupied) + 1)) and len(occupied) < 4:
        for x in xs[len(occupied) :]:
            plus = pixels[y - 45 : y + 45, x - 45 : x + 45, :3].min(axis=2) > 174
            # A faint/occluded face is not proof of a blank position.
            if not (
                0.05 < plus.mean() < 0.18
                and all(
                    30 <= plus.sum(axis=axis).max() <= 48
                    and 32 <= np.argmax(plus.sum(axis=axis)) <= 58
                    for axis in (0, 1)
                )
            ):
                break
        else:
            return portrait_strip(pixels, xs[: len(occupied)], y)
    return portrait_strip(pixels, xs, y)


def identify_party(faces, presets, portraits, extra=()):
    """A saved station lineup can mix world presets with roster-only members."""
    if not faces or len(faces) > 4:
        return None
    known = [
        (name, face)
        for preset in presets
        if preset.slot in portraits
        for name, face in zip(preset.members, portraits[preset.slot], strict=True)
    ]
    known.extend(extra)
    members = []
    for face in faces:
        matches = {name for name, reference in known if same_face(reference, face)}
        if len(matches) != 1:
            return None
        members.append(matches.pop())
    return members if len(set(members)) == len(faces) else None


# Perceptual hashes of the small in-game portrait centers, independent of
# player nicknames and presets. No screenshots are stored. This is only a
# rotation hint for the original-team mode, never evidence for a roster edit.
PORTRAIT_HASHES = {
    0x94646E9DCCD74466: "异能者·零",
    0xA663DDBCB29A21A4: "浔",
    0x8CE91CA45B876BB2: "娜娜莉",
    0xB7094EB83FB89099: "九原",
    0x803913CB6E9E6DCC: "安魂曲",
    0xD1FE06B12FE12893: "早雾",
    0x91E28D8C5257A3DD: "哈尼娅",
    0xCB3443C03CF26DD9: "真红",
    0x9CE13185CECE66A3: "明音凛",
    0x90E887BE3BC146BC: "曳尔沐",
    0x95CF1DFA1520CF88: "伊洛伊",
    0x90EBD4953B22E29E: "残虹",
    0x9F5839944ADA6553: "黑羽",
    0x9D7C74D26BB13412: "黑羽",
    0xC1B64BA48C4EBC6B: "哈索尔",
    0x946294A372A4DEE7: "妮夏",
}


def portrait_hash(crop):
    grey = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    small = cv2.resize(grey, (32, 32), interpolation=cv2.INTER_AREA)
    block = cv2.dct(small.astype(np.float32))[:8, :8]
    return int.from_bytes(np.packbits(block > np.median(block)).tobytes(), "big")


def portrait_hint(face):
    if face.shape[:2] != (70, 70):
        return None
    # The terminal row is aligned a few pixels differently from an ordinary one.
    for y in (7, 5, 9, 3, 11, 1, 13):
        for x in (7, 5, 9, 3, 11, 1, 13):
            key = portrait_hash(face[y : y + 56, x : x + 56])
            for reference, name in PORTRAIT_HASHES.items():
                if (reference ^ key).bit_count() <= 8:
                    return name
    return None


def original_team(image, xs, y, lane):
    """Preserve occupied positions. A missing name only loses its bespoke rotation."""
    slots = occupied_slots(image, xs, y)
    if not slots:
        return []
    team = []
    for slot in range(1, max(slots) + 1):
        x = xs[slot - 1]
        face = cv2.GaussianBlur(image[y - 35 : y + 35, x - 35 : x + 35, :3], (5, 5), 0)
        name = portrait_hint(face) if slot in slots else None
        team.append(name if name and name not in team else f"未知槽位{slot}·{lane}")
    return team


def profile_open(screen):
    return (
        screen.one("养成指南", (0.77, 0.02, 0.14, 0.08))
        and screen.one("信息", (0.04, 0.01, 0.13, 0.08))
        and screen.one("属性", (0.66, 0.34, 0.14, 0.1))
    )


def grid_open(screen):
    return (
        screen.one("养成指南", (0.77, 0.02, 0.14, 0.08))
        and screen.one("角色列表", (0.17, 0.78, 0.13, 0.1))
        and screen.one("属性", (0.66, 0.34, 0.14, 0.1))
    )


def grid_portrait(screen, face):
    """Match only the circular portraits inside the information page's roster."""
    image = reference_pixels(screen.frame)
    strip = cv2.GaussianBlur(image[47:850, 35:555, :3], (5, 5), 0)
    candidates = []
    # The highlighted portrait scales up, and adjacent cards can differ
    # slightly in scale. Reject a second plausible position at any size.
    for width in (53, 56, 59):
        core = cv2.resize(face[13:-13, 13:-13], (width, width))
        scores = cv2.matchTemplate(strip, core, cv2.TM_CCOEFF_NORMED)
        ys, xs = np.where(scores >= 0.9)
        if not len(xs):
            continue
        if np.ptp(xs) > 15 or np.ptp(ys) > 15:
            return None
        _, confidence, _, (x, y) = cv2.minMaxLoc(scores)
        candidates.append((confidence, x + 35 + width // 2, y + 47 + width // 2))
    if not candidates or any(np.ptp(axis) > 15 for axis in list(zip(*candidates))[1:]):
        return None
    _, x, y = max(candidates)
    column = min((125, 306, 487), key=lambda c: abs(c - x))
    return (column, y) if abs(column - x) < 21 and 113 <= y <= 788 else None


def focused_member(screen, face):
    if not grid_open(screen) or not (point := grid_portrait(screen, face)):
        return None
    x, y = point
    image = reference_pixels(screen.frame)
    # The white outline surrounds only the highlighted roster card. The name
    # must agree twice after the highlight has moved, including after scrolling.
    for left in (x - 86, x + 73):
        if (image[y - 50 : y + 50, left : left + 13, :3].min(axis=2) > 200).mean() < 0.16:
            return None
    labels = [h for h in screen.hits if 0.68 < h.x < 0.815 and 0.17 < h.y < 0.22 and h.score >= 0.9]
    return labels[0].text if len(labels) == 1 else None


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


def ambiguous_slots(presets, portraits) -> set[int]:
    """Quarantine both sides of a conflicting OCR name or portrait in direct mode."""
    invalid = set()
    for left, right in combinations(presets, 2):
        if left.slot not in portraits or right.slot not in portraits:
            continue
        try:
            verify_catalog([left, right], portraits)
        except TaskError as exc:
            if exc.code != "trackless_preset":
                raise
            invalid.update((left.slot, right.slot))
    return invalid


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
