"""Read the live combat HUD without treating a sent key as a confirmed action."""

import re
from dataclasses import dataclass

import cv2
import numpy as np

from cloud_nte.game.common.visual import normalized_text

BOTTOM = (0.39, 0.835, 0.59, 0.13)
SLOT_Y = (247, 380, 513, 646)
_YY, _XX = np.mgrid[:111, :111]
_RADIUS = np.hypot(_XX - 55, _YY - 55)
_LOWER_ARC = (_YY > 69) & (_XX < 83)
ACTIVE_MASK = (_RADIUS > 27) & (_RADIUS < 43) & _LOWER_ARC
_BACKGROUND_MASK = (_RADIUS > 48) & (_RADIUS < 56) & _LOWER_ARC
HEALTH_MASKS = [
    (np.hypot(_XX - 55 - dx, _YY - 55 - dy) > 40)
    & (np.hypot(_XX - 55 - dx, _YY - 55 - dy) < 48)
    & (_YY > 55 + dy)
    & (_XX < 65 + dx)
    for dx in (-6, 0, 6)
    for dy in (-6, 0, 6)
]


@dataclass(frozen=True)
class SkillReading:
    ready: bool
    cooldown: float | None
    white_fraction: float


@dataclass(frozen=True)
class CombatHUD:
    observed_at: float
    active_slot: int | None
    hp: int | None
    hp_max: int | None
    party_usable: tuple[bool | None, ...]
    skill: SkillReading
    ultimate: SkillReading
    active_scores: tuple[float, ...]
    health_fraction: float | None = None
    health_approximate: bool = False
    cycle_full: bool | None = None
    reaction_ready: tuple[bool | None, ...] = (None, None, None, None)
    switch_ready: tuple[bool | None, ...] = ()
    reaction_feedback: str | None = None
    elements: tuple[str | None, ...] = ()

    @property
    def health_ratio(self):
        return (
            self.hp / self.hp_max if self.hp is not None and self.hp_max else self.health_fraction
        )


def reference_frame(pixels):
    return cv2.resize(pixels, (1920, 1080), interpolation=cv2.INTER_AREA)


def portrait_state(pixels):
    return portrait_tiles([pixels[y - 55 : y + 56, 1740:1851] for y in SLOT_Y])


def portrait_tiles(crops):
    """The active portrait has a pink crescent inside the separate white HP arc."""
    active, health, tinted_health = [], [], []
    for crop in crops:
        h, s, v = cv2.split(cv2.cvtColor(crop, cv2.COLOR_BGR2HSV))
        # The Inquisitor's red arena also wraps to high hue. Pink has more blue
        # than green. Subtract the same slot's backdrop just outside the HP arc.
        blue_excess = cv2.subtract(crop[:, :, 0], crop[:, :, 1])
        pink = (h >= 145) & (s > 90) & (v > 100) & (blue_excess > 20)
        contrast = pink[ACTIVE_MASK].mean() - pink[_BACKGROUND_MASK].mean()
        active.append(max(0.0, float(contrast)))
        # Benched portraits are dimmed during another character's animation.
        # Their HP arc remains visible at lower brightness; treating only pure
        # white pixels as health falsely reported full-health teammates as dead.
        white = (s < 100) & (v > 150)
        tinted = (s < 160) & (v > 115)
        # Combat animations shift/enlarge portraits by several pixels. A fixed
        # ring center falsely marked a full-health teammate as down in live play.
        health.append(max(float(white[mask].mean()) for mask in HEALTH_MASKS))
        tinted_health.append(max(float(tinted[mask].mean()) for mask in HEALTH_MASKS))
    order = sorted(range(4), key=lambda i: active[i], reverse=True)
    best, second = order[:2]
    selected = best + 1 if active[best] >= 0.12 and active[best] - active[second] >= 0.08 else None
    # A missing arc can mean either a fallen or critically injured party member.
    # Callers must confirm it across frames and must not act during HUD fades.
    # Some ultimate overlays tint living teammates' entire HP arc. A substantial
    # colored arc is ambiguous, not confirmation of death or permission to switch.
    usable = tuple(
        True if value >= 0.18 else False if value < 0.08 and tinted < 0.34 else None
        for value, tinted in zip(health, tinted_health)
    )
    return selected, usable, tuple(round(value, 4) for value in active)


def parse_health(hits):
    candidates = []
    for hit in hits:
        # A partially filled white bar can be visible between the slash
        # and the maximum. Its short horizontal stroke is recognized as '-'.
        match = re.fullmatch(r"(\d{1,7})/-?(\d{1,7})", normalized_text(hit.text))
        if hit.score >= 0.85 and 0.42 < hit.x < 0.59 and 0.92 < hit.y < 0.96 and match:
            current, maximum = map(int, match.groups())
            if 0 <= current <= maximum and maximum > 0:
                candidates.append((current, maximum))
    return candidates[0] if len(candidates) == 1 else (None, None)


def skill_reading(pixels, hits, center_x):
    values = []
    for hit in hits:
        if (
            hit.score >= 0.85
            and abs(hit.x - center_x / 1920) < 0.025
            and 0.87 < hit.y < 0.93
            and re.fullmatch(r"\d{1,2}(?:\.\d)?", normalized_text(hit.text))
        ):
            values.append(float(normalized_text(hit.text)))
    return skill_tile(pixels[935:1001, center_x - 35 : center_x + 36], values)


def skill_tile(crop, values=()):
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    white = float(((hsv[:, :, 1] < 70) & (hsv[:, :, 2] > 205)).mean())
    cooldown = values[0] if len(values) == 1 else None
    ready = not values and white >= 0.12
    return SkillReading(ready, cooldown, round(white, 4))


def _red_hp_pixels(hsv):
    h, s, v = cv2.split(hsv)
    return ((h < 8) | (h > 173)) & (s > 160) & (v > 180)


def red_health_bar(crop):
    """Look for the red fill at the HP bar's left edge, even with only a few pixels of life."""
    red = _red_hp_pixels(cv2.cvtColor(crop[:22, :26], cv2.COLOR_BGR2HSV))
    line = (red[11:16].sum(axis=0) >= 4) & ~red[6] & ~red[20]
    # A scene-wide red damage flash lacks the two dark edges of the HUD line.
    return any(line[start:start+4].all() for start in range(8, 15))


def bar_health(crop):
    """Measure the white HP bar, excluding numeric text. Mid-bar occlusion is explicit."""
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    white = ((hsv[:, :, 1] < 65) & (hsv[:, :, 2] > 205)) | _red_hp_pixels(hsv)
    columns = white[11:16].mean(axis=0) >= 0.8
    starts = np.flatnonzero(np.diff(np.r_[False, columns, False].astype(np.int8)) == 1)
    ends = np.flatnonzero(np.diff(np.r_[False, columns, False].astype(np.int8)) == -1)
    spans = [(a, b) for a, b in zip(starts, ends) if b - a >= 8]
    left = next(((a, b) for a, b in spans if a <= 14), None)
    if left is None:
        return None, False
    right = [b for a, b in spans if a >= 200 and b > 218]
    if right:
        return min(1.0, max(0.0, (max(right) - 10) / 291)), False
    if left[1] < 99:
        return max(0.0, (left[1] - 10) / 291), False
    # Numbers cover the center of this HUD. Slow, shared-frame OCR can refine
    # the fraction without blocking new frames or ordinary attacks.
    return 0.5, True


def observe_fast(tiles):
    active, usable, scores = portrait_tiles([tiles.tile(f"slot{i}") for i in range(1, 5)])
    health, approximate = bar_health(tiles.tile("health"))
    if active is not None and health is not None and health > 0:
        usable = tuple(True if i == active - 1 else value for i, value in enumerate(usable))
    return CombatHUD(
        tiles.captured_at,
        active,
        None,
        None,
        usable,
        skill_tile(tiles.tile("e")),
        skill_tile(tiles.tile("q")),
        scores,
        health,
        approximate,
    )


async def observe(game):
    frame = await game.frame(fresh=True)
    pixels = reference_frame(frame.pixels)
    active, usable, scores = portrait_state(pixels)
    hits = await game.texts(BOTTOM)
    hp, maximum = parse_health(hits)
    health, approximate = bar_health(pixels[1003:1030, 805:1120])
    if active is not None and hp is not None and hp > 0:
        usable = tuple(True if i == active - 1 else value for i, value in enumerate(usable))
    return CombatHUD(
        frame.captured_at,
        active,
        hp,
        maximum,
        usable,
        skill_reading(pixels, hits, 1675),
        skill_reading(pixels, hits, 1813),
        scores,
        health,
        approximate,
    )
