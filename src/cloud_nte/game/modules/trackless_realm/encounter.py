"""One fresh observer, planner and party per lane. Never infer victory from a missing HUD."""

import asyncio
import re
import time
from dataclasses import dataclass, replace

import cv2
import numpy as np

from cloud_nte.game.combat import continuous_combat
from cloud_nte.game.combat.combat_capture import VideoTileSource
from cloud_nte.game.combat.combat_hud import SLOT_Y, portrait_state
from cloud_nte.game.combat.combat_observer import CombatObserver, white_mask
from cloud_nte.game.combat.rotation import RotationPlanner
from cloud_nte.game.common.targets import turn
from cloud_nte.game.common.visual import normalized_text
from cloud_nte.game.modules.overworld.overworld_combat import SCENE, enemy_anchor
from cloud_nte.game.modules.stamina.treasure import interaction_key_visible
from cloud_nte.runtime.browser import TaskError

from .config import LANE_LABELS, Lane
from .party import LaneParty, Strategy
from .vision import (
    INTERACTION,
    RecordPrompt,
    Scan,
    comparison_dialog,
    inside,
    reference_pixels,
    scan,
    station_number,
)

SHARED_CLOCK_ALLOWANCE = 660
TITLE = (0.015, 0.225, 0.29, 0.092)
WAVE = (0.015, 0.315, 0.25, 0.06)
TIMER = (0.38, 0.005, 0.24, 0.17)
WAVE_DIGITS = (258 / 1920, 338 / 1080, 94 / 1920, 63 / 1080)


@dataclass(frozen=True)
class LaneResult:
    waves: int | None
    seconds_left: int | None
    elapsed: float


@dataclass(frozen=True)
class BattleReading:
    station: int
    lane: Lane
    wave: tuple[int, int]
    seconds: int


def battle_station(title: str, terminal_station: int | None = None) -> int | None:
    # This HUD omits the number. Bind it to an already verified terminal
    # ticket, never to an assumed lane count or a fixed station ordinal.
    if terminal_station and re.fullmatch(
        r"(?:\d{1,2}m)?终点站[上中下]行线(?:\d{1,2}m)?", normalized_text(title)
    ):
        return terminal_station
    # The light outline on 八 in the arena title can join into 人.
    return station_number(normalized_text(title).replace("第人站", "第八站"))


def read_battle(title, wave, timer, *, solo=False, terminal_station=None) -> BattleReading | None:
    title = normalized_text(title)
    station = battle_station(title, terminal_station)
    lines = [key for key, label in LANE_LABELS.items() if label in title]
    if solo and not lines and "行" not in title:
        lines = ["up"]
    # The narrow slash in the outlined 1080p counter can read as "1".
    # Only accept that substitution for the exact HUD label and single digits.
    wave = normalized_text(wave)
    count = re.search(r"波次[:：]?(\d{1,2})/(\d{1,2})(?!\d)", wave)
    if not count:
        count = re.fullmatch(r"怪物波次([0-9])1([1-9])", wave)
    clocks = re.findall(r"(?<!\d)(\d{1,2}):([0-5]\d)(?!\d)", normalized_text(timer))
    clock = clocks[0] if len(clocks) == 1 else None
    if not station or not count or not clock or len(lines) != 1:
        return None
    done, total = int(count[1]), int(count[2])
    if not 0 <= done <= total or not total:
        return None
    return BattleReading(station, lines[0], (done, total), int(clock[0]) * 60 + int(clock[1]))


def live_title(text, station=None):
    # Re-entering a regular two-lane station directly after the terminal can
    # display “终点站 下行线 上行线”. Only the appended lane is current.
    # Bind this exact duplicate heading to the ticket we just entered.
    duplicate = re.fullmatch(r"终点站[上中下]行线([上中下]行线)", normalized_text(text))
    return f"第{station}站{duplicate[1]}" if duplicate and station else text


def battle_from_scan(screen: Scan, solo: bool, terminal_station=None, *, station=None):
    # Enemy levels, damage and the timer are separate OCR boxes. Joining with
    # no delimiter turns "Lv.77" and "09:51" into the invalid "Lv.7709:51".
    timer = "|".join(h.text for h in screen.hits if inside(h, TIMER))
    return read_battle(
        live_title(screen.text(TITLE), station),
        screen.text(WAVE),
        timer,
        solo=solo,
        terminal_station=terminal_station,
    )


async def entry_reading(game, screen: Scan, solo: bool, terminal_station=None, *, station=None):
    """Re-read a dropped slash on the same frame, before spending seconds on a retry."""
    reading = battle_from_scan(screen, solo, terminal_station, station=station)
    if reading or not re.fullmatch(r"怪物波次\d{0,3}", screen.text(WAVE)):
        return reading
    title = live_title(screen.text(TITLE), station)
    if not battle_station(title, terminal_station) or not re.search(r"\d:\d", screen.text(TIMER)):
        return None
    fractions = [
        normalized_text(h.text)
        for h in await game.texts(WAVE_DIGITS)
        if h.score >= 0.8 and re.fullmatch(r"\d{1,2}/\d{1,2}", normalized_text(h.text))
    ]
    if len(fractions) != 1:
        return None
    timer = "|".join(h.text for h in screen.hits if inside(h, TIMER))
    return read_battle(
        title,
        "怪物波次" + fractions[0],
        timer,
        solo=solo,
        terminal_station=terminal_station,
    )


def at_trigger(screen: Scan, station: int, lane: Lane, *, solo=False, terminal=False) -> bool:
    title = live_title(screen.text(TITLE), station)
    lines = {name for name, label in LANE_LABELS.items() if label in title}
    return (
        battle_station(title, station if terminal else None) == station
        and (lines == {lane} or (solo and "行" not in title and lane == "up"))
        and (
            "挑战区域" in screen.text((0.01, 0.22, 0.32, 0.26))
            or (
                "击败所有敌人" in screen.text((0.01, 0.35, 0.30, 0.20))
                and (
                    re.search(r"怪物波次0/[1-9]", screen.text(WAVE))
                    or (
                        re.fullmatch(r"怪物波次\d{1,2}m[1-9]?", screen.text(WAVE))
                        and (marker := _marker(reference_pixels(screen.frame))) is not None
                        and 236 <= marker <= 346
                    )
                )
                and not re.search(r"\d:\d", screen.text(TIMER))
            )
        )
    )


def goal_checked(screen: Scan) -> bool:
    """The first objective's pink check is independent of wave count and the NPC."""
    goal = screen.one("击败所有敌人", (0.048, 0.37, 0.096, 0.05))
    x = 288
    if not goal:
        goal = screen.one("三关均击败所有敌人", (0.06, 0.37, 0.12, 0.05))
        x = 360
    if not goal or goal.score < 0.9:
        return False
    patch = reference_pixels(screen.frame)[413:445, x - 16 : x + 16, :3]
    pink = cv2.inRange(cv2.cvtColor(patch, cv2.COLOR_BGR2HSV), (158, 85, 140), (178, 255, 255))
    # Verify both the circular rim and two strokes. A damage number, a red
    # warning or a bare ring does not prove that the enemies were defeated.
    y, x = np.mgrid[-16:16, -16:16]
    rim = np.abs(np.hypot(x, y) - 12.3) < 1.2
    return bool(
        np.mean(pink[rim] > 0) > 0.72
        and np.mean(pink[7:12, 11:17] > 0) < 0.2
        and all(
            np.count_nonzero(pink[b - 1 : b + 2, a - 1 : a + 2]) >= 5
            for a, b in ((11, 16), (15, 19), (20, 14), (23, 11))
        )
    )


def distant_conductor(image) -> float | None:
    """Far away the return gate is a small green arch with a white diamond."""
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    mint = cv2.inRange(hsv, (65, 105, 105), (98, 255, 255))
    candidates = []
    for x, y, w, h, area in cv2.connectedComponentsWithStats(mint)[2][1:]:
        if not (
            12 <= w <= 27
            and 16 <= h <= 34
            and 0.56 <= w / h <= 0.93
            and 0.32 <= area / (w * h) <= 0.76
            and 160 < x < 1730
            and 220 < y < 710
        ):
            continue
        patch = cv2.resize(image[y : y + h, x : x + w], (16, 20))
        walls = cv2.resize(mint[y : y + h, x : x + w], (16, 20)) > 127
        if (
            walls[5:15, 2:5].mean() >= 0.6
            and walls[5:15, 12:15].mean() >= 0.6
            and walls[13:18, 4:13].mean() >= 0.55
            and walls[5:12, 6:10].mean() < 0.26
            and (patch[5:12, 6:10].min(axis=2) > 140).sum() >= 4
            and (patch[3:14, 5:11].max(axis=2) < 127).sum() >= 15
        ):
            candidates.append((x + w / 2) / 1920)
    return candidates[0] if len(candidates) == 1 else None


def distant_platform(image) -> float | None:
    """After clearing, the cyan platform sign is visible beyond the NPC label range."""
    mask = cv2.inRange(cv2.cvtColor(image, cv2.COLOR_BGR2HSV), (85, 123, 120), (98, 255, 255))
    signs = []
    for x, y, w, h, area in cv2.connectedComponentsWithStats(mask)[2][1:]:
        if not (
            170 < x < 1730
            and 230 < y < 690
            and 13 <= w <= 70
            and 18 <= h <= 98
            and 0.45 < w / h < 1
            and 0.34 < area / (w * h) < 0.87
        ):
            continue
        icon = cv2.resize(mask[y : y + h, x : x + w], (4, 4), interpolation=cv2.INTER_AREA)
        stem = image[y + h + int(h * 0.4) : y + 2 * h, x : x + w, :3]
        if (
            icon[1:3, 1:3].mean() > 170
            and min(icon[0, 0], icon[0, 3]) < 85
            and (stem.max(axis=2) < 80).mean() > 0.045
        ):
            signs.append((x + w / 2) / 1920)
    return signs[0] if len(signs) == 1 else None


def conductor_badge(screen: Scan, guide) -> bool:
    """Distant gold text flickers. Match the numbered conductor and her green sign."""
    if (
        not guide
        or guide.score < 0.95
        or not re.fullmatch(r"浮游小姐\d{4}号", normalized_text(guide.text))
    ):
        return False
    x, y = round(guide.x * 1920), round(guide.y * 1080)
    roi = reference_pixels(screen.frame)[y - 80 : y - 17, x - 27 : x + 27, :3]
    if roi.size == 0:
        return False
    mask = cv2.inRange(cv2.cvtColor(roi, cv2.COLOR_BGR2HSV), (65, 105, 105), (98, 255, 255))
    left, _, width, height = cv2.boundingRect(mask)
    return (
        19 <= width <= 43
        and 26 <= height <= 50
        and abs(left + width / 2 - 27) <= 8
        and 210 <= cv2.countNonZero(mask) <= 900
    )


def conductor_prompt(screen: Scan, npc) -> bool:
    """Water reflections can hide the F keycap beside the highlighted return row."""
    if interaction_key_visible(screen.frame, ready_row=npc.y):
        return True
    if not 0.624 < npc.x < 0.73:
        return False
    y = round(npc.y * 1080)
    icon = reference_pixels(screen.frame)[y - 22 : y + 22, 1154:1208, :3]
    hsv = cv2.cvtColor(icon, cv2.COLOR_BGR2HSV)
    pink = cv2.inRange(hsv, (155, 95, 130), (179, 255, 255))
    mint = cv2.inRange(hsv, (65, 90, 95), (100, 255, 255))
    return cv2.countNonZero(pink) > 610 and cv2.countNonZero(mint) > 65


def exit_npc(screen: Scan):
    """Bind return, interaction and approach to the conductor's own labels."""
    end = screen.one("结束行程") or screen.one("结束行程。", (0.61, 0.44, 0.36, 0.40))
    if end and screen.one("浮游小姐", contains=True):
        return "dialog", end
    npc = screen.one("浮游小姐", INTERACTION, contains=True)
    if npc and conductor_prompt(screen, npc):
        return "prompt", npc
    guide = screen.one("浮游小姐", (0.04, 0.08, 0.92, 0.69), contains=True)
    # At a distance OCR keeps either bracket in the gold “【幽灵号】乘务员” title.
    titles = [
        hit
        for hit in screen.hits
        if 0.04 < hit.x < 0.96
        and 0.09 < hit.y < 0.78
        and re.fullmatch(r"[【\[]?幽灵号[】\]]?乘务员", normalized_text(hit.text))
    ]
    title = titles[0] if len(titles) == 1 else None
    if conductor_badge(screen, guide) or (
        guide
        and title
        and abs(guide.x - title.x) < 0.025
        and 0.012 < title.y - guide.y < 0.055
        and min(guide.score, title.score) >= 0.88
    ):
        return "attendant", guide
    return None


def _marker(image) -> int | None:
    """Use the mint bullseye or a unique cyan diamond. Ignore the minimap."""
    # The off-screen bullseye sits on the same ellipse as enemy alerts.
    # At the second lane spawn it can overlap the left objective list.
    roi = image[227:850, 150:1770, :3]
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    mint = cv2.inRange(hsv, (71, 23, 155), (100, 187, 255))
    n, _, stats, centroids = cv2.connectedComponentsWithStats(mint)
    rings = []
    gy, gx = np.mgrid[-15:16, -15:16]
    radius = np.hypot(gx, gy)
    for (_, _, width, height, area), (x, y) in zip(stats[1:n], centroids[1:n]):
        if not (8 <= width <= 17 and 8 <= height <= 17 and 55 < area < 217):
            continue
        x, y = round(x), round(y)
        patch = hsv[y - 15 : y + 16, x - 15 : x + 16]
        if patch.shape[:2] != radius.shape:
            continue
        for inner, outer in ((5.7, 8.4), (6.7, 9.7), (8.3, 11.1)):
            dark = patch[:, :, 2][(radius >= inner) & (radius < inner + 1.9)]
            rim = mint[y - 15 : y + 16, x - 15 : x + 16][(radius >= outer) & (radius < outer + 2)]
            if np.mean(dark < 138) > 0.6 and np.mean(rim > 0) > 0.43:
                rings.append(150 + x)
                break
    if rings:
        return rings[0] if len(rings) == 1 else None
    cyan = cv2.inRange(hsv[:, 200:-200], (79, 121, 156), (100, 255, 255))
    contours, _ = cv2.findContours(cyan, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    markers = []
    for contour in contours:
        x, _, w, h = cv2.boundingRect(contour)
        if (
            18 <= w <= 70
            and 0.72 < w / h < 1.22
            and 0.31 < cv2.contourArea(contour) / (w * h) < 0.69
            and len(cv2.approxPolyDP(contour, 0.05 * cv2.arcLength(contour, True), True)) == 4
        ):
            markers.append(350 + x + w // 2)
    return markers[0] if len(markers) == 1 else None


def approach_duration(screen: Scan, marker: int) -> float:
    """Run the known straight section, then correct heading close to the trigger."""
    distances = [
        int(match[1])
        for h in screen.hits
        if abs(h.x * 1920 - marker) < 22
        and 0.2 < h.y < 0.66
        and h.score >= 0.88
        and (match := re.fullmatch(r"([1-9]\d?)[mM米]", normalized_text(h.text)))
    ]
    if len(distances) == 1 and 12 <= distances[0] <= 55:
        return min(3.8, round((distances[0] - 4) / 5.5, 2))
    return 1.3


async def approach(game, station, lane, *, solo, terminal=False):
    terminal_station = station if terminal else None
    moved = 0
    dismissed = False
    sweeps = iter((90, -110, -70, 90))
    previous = None
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        screen = await scan(game, result=True)
        if prompt := comparison_dialog(screen):
            return prompt
        if previous is not None and screen.evidence_id() <= previous:
            raise TaskError("trackless_stale", "触发区画面未推进，停止移动")
        previous = screen.evidence_id()
        # The station's free resonance explanation covers the trigger on entry.
        # Only dismiss the non-interactive text. Leave 今日不再提示 untouched.
        if (
            not dismissed
            # During the explanation the game can retain the previous
            # station's heading. Read the live heading after closing it.
            and screen.one("今日不再提示", (0.51, 0.59, 0.17, 0.1))
            and screen.one("点击空白区域关闭", (0.35, 0.80, 0.30, 0.08))
            and screen.text((0.31, 0.36, 0.24, 0.06))
        ):
            dismissed = True
            await game.tap(1181 / 1920, 853 / 1080, settle=0.5)
            continue
        if reading := await entry_reading(game, screen, solo, terminal_station, station=station):
            if reading.station != station or reading.lane != lane or not reading.seconds:
                raise TaskError("trackless_battle", "进入交战前站号、倒计时或行线不符")
            return reading
        if not at_trigger(screen, station, lane, solo=solo, terminal=terminal):
            await asyncio.sleep(0.45)
            continue
        x = _marker(reference_pixels(screen.frame))
        if x is None:
            # Lost marker: a bounded look left/right under the confirmed objective.
            step = next(sweeps, None)
            if step is None:
                break
            await game.browser.input.move_relative(step, 0)
        elif abs(x - 960) > 675:
            await turn(game, -120 if x < 960 else 120, bursts=3)
        elif abs(x - 960) > 100:
            await game.browser.input.move_relative(max(-110, min(110, (x - 960) * 0.24)), 0)
        elif moved < 7:
            await game.browser.input.hold("w", approach_duration(screen, x))
            moved += 1
        else:
            break
        await asyncio.sleep(0.22)
    raise TaskError("trackless_trigger", "未确认触发区或交战倒计时，停止移动")


def battle_text_mask(image):
    """Keep small white strokes inside the HUD's dark outline, even over bright effects."""
    mask = white_mask(image)
    _, labels, stats, _ = cv2.connectedComponentsWithStats(mask)
    _, top, width, height, area = stats.T
    glyphs = (
        (width <= 45)
        & (height <= 34)
        & (area >= 2)
        & (area <= 465)
        & (top > 0)
        & (top + height < mask.shape[0])
    )
    return glyphs[labels].astype(np.uint8)


def same_battle_title(current, previous, *, lane_x):
    """An unchanged station heading alone is insufficient during a lane handoff."""

    def overlap(left, right, minimum):
        a = current[10:46, left:right]
        b = previous[10:46, left:right]
        return np.count_nonzero(a & b) >= minimum * max(40, np.count_nonzero(a | b))

    return overlap(65, 268, 0.64) and (lane_x is None or overlap(lane_x - 1, lane_x + 21, 0.58))


def active_digit(tiles, scores):
    """The active key legend is muted. Compare stroke contrast, not background brightness."""
    count = len(scores)
    if count < 2:
        return None
    patches = [tiles.tile(f"switch{i}") for i in range(1, count + 1)]
    if any(p.shape[:2] != (30, 30) for p in patches):
        return None
    gray = (
        cv2.cvtColor(np.vstack(patches), cv2.COLOR_BGR2GRAY).reshape(count, 30, 30).astype(np.int16)
    )
    # A stroke is normally 2-3 pixels wide. Remove the local background on
    # both sides so a white wall, pink hair or a flash cannot impersonate a key.
    # The key can be centered or shifted 8 px right in a rail arena.
    # Prefer the geometry with a clear majority of lit keys.
    columns = []
    for start, end, percentile in ((17, 27, 89), (9, 18, 85)):
        contrast = (
            gray[:, 4:21, start:end]
            - (gray[:, 4:21, start - 3 : end - 3] + gray[:, 4:21, start + 3 : end + 3]) * 0.5
        )
        columns.append(np.percentile(contrast, percentile, axis=(1, 2)))
    digits = max(columns, key=lambda values: sorted(values)[1])
    i, j = map(int, np.argsort(digits)[:2])
    if digits[i] < 52 and digits[j] > 54 and digits[j] - digits[i] > 18 and scores[i] > 0.1:
        return i + 1
    return None


def bench_arc(portrait, fallback):
    """Read the start of the HP arc, away from hair, skill sparks and key legends."""
    if portrait.shape[:2] != (111, 111):
        return fallback
    # The rail HUD starts both white and red health at x=1759, just below
    # the portrait centre. A fallen teammate has a dark, empty arc even
    # when the reaction sparks outside it fool the wider white mask.
    strip = portrait[59:67]
    blue, green, red = strip[:, 17:22].mean(axis=(0, 1))
    if red > 90 and red - max(green, blue) > 42:
        # A red full-screen hit flash also tints the background beside it.
        if red - strip[:, 11:16, 2].mean() > 20:
            return True
    if fallback and (blue + green + red) / 3 < 125:
        return None
    return fallback


def return_switch(pixels) -> int | None:
    """Cancel a lingering skill with a living reserve, if one is visible."""
    active, usable, _ = portrait_state(pixels)
    for slot, (y, available) in enumerate(zip(SLOT_Y, usable, strict=True), 1):
        if slot != active and bench_arc(pixels[y - 55 : y + 56, 1740:1851], available):
            return slot
    return None


def boss_health_width(strip) -> int | None:
    """The arena boss uses a fixed bar above the clock instead of a floating label."""
    if strip is None or strip.shape[:2] != (13, 624):
        return None
    b, g, r = cv2.split(strip.astype(np.int16))
    red = (r > 135) & (r - g > 60) & (r - b > 43)
    columns = np.count_nonzero(red, axis=0) >= 4
    if np.count_nonzero(columns[:6]) < 4:
        return None
    # The fill has small dark separators. A sustained gap is the end of the bar.
    gaps = np.flatnonzero(np.convolve(columns.astype(np.int16), np.ones(5), "valid") == 0)
    return int(gaps[0]) if gaps.size else len(columns)


def alert_direction(field):
    """Off-screen enemies have a pale pink circular marker on a fixed ellipse."""
    hsv = cv2.cvtColor(field, cv2.COLOR_BGR2HSV)
    light = cv2.inRange(hsv, (154, 19, 176), (179, 107, 255))
    _, _, stats, _ = cv2.connectedComponentsWithStats(light)
    sides = []
    for x, y, w, h, size in stats[1:]:
        if not (4 <= w <= 11 and 4 <= h <= 11 and 14 <= size <= 66):
            continue
        a, b = round(x + w / 2), round(y + h / 2)
        # Exclude portraits (the third character has pink hair) and minimap.
        radius = ((a - 480) / 376) ** 2 + ((b - 233) / 181) ** 2
        if not (0.79 < radius < 1.18 and 68 < a < 865 and 10 < b < 403):
            continue
        patch = field[b - 6 : b + 7, a - 6 : a + 7, 1]
        if np.count_nonzero(patch < 117) >= 25:
            sides.append(-1 if a < 480 else 1)
    return int(np.sign(sum(sides))) if sides else 0


class TracklessObserver(CombatObserver):
    def __init__(self, game, *, station, lane, solo, following, terminal=False):
        super().__init__(
            game,
            regions={
                "rail_title": (46, 289, 375, 54),
                "rail_wave": (51, 344, 347, 50),
                "rail_timer": (730, 137, 460, 63),
            },
        )
        self.station, self.lane = station, lane
        self.terminal_station = station if terminal else None
        self.label_reference = None
        # The first lane glyph follows a three- or four-character station title.
        self.lane_x = None if solo else 160 if terminal else 192 if station > 10 else 168
        self.last_title = None
        self.solo, self.following = solo, following
        self.verified_at = 0.0
        self.anchor = None
        self.last_wave = None
        self.exit_signal = None
        self.seconds_left = None
        self.clock_changed_at = time.monotonic()
        self.missing_since = None
        self.field_source: VideoTileSource | None = None
        self.target_seen_at = time.monotonic()
        self.next_search = 0.0
        self.search_direction = 0
        self.lost_scans = 0
        self.boss_width = None
        self.input_lock = asyncio.Lock()
        self.closing = False

    def needs_reference(self):
        return False

    def refine_critical_health(self, tiles, reading):
        # A pink portrait can resemble the active crescent. The selected
        # character alone has a muted switch digit while the other three glow.
        names = getattr(getattr(self.game, "ctx", None), "combat_party", None)
        scores = reading.active_scores[: len(names)] if names else reading.active_scores
        if len(scores) < len(reading.party_usable):
            # A confirmed empty tail can show white scenery through its HUD slot.
            # Never let it expand a verified short original team during combat.
            reading = replace(
                reading,
                party_usable=reading.party_usable[: len(scores)]
                + (False,) * (len(reading.party_usable) - len(scores)),
            )
        if slot := active_digit(tiles, scores):
            reading = replace(reading, active_slot=slot)
        elif reading.active_slot and reading.active_slot > len(scores):
            reading = replace(reading, active_slot=None)
        elif sum(s > 0.1 for s in scores) > 1:
            # In bright arenas the switch keys can wash out. Keep a clear
            # crescent winner, but never guess between two near-tied portraits.
            best, second = sorted(scores, reverse=True)[:2]
            if best - second < 0.11:
                reading = replace(reading, active_slot=None)
        if reading.active_slot:
            # Keep the active HP number fallback. Only adjust switch targets
            # on this frame, so low-health allies can re-enter the rotation.
            usable = list(reading.party_usable)
            for slot in range(1, len(scores) + 1):
                if slot != reading.active_slot:
                    usable[slot - 1] = bench_arc(tiles.tile(f"slot{slot}"), usable[slot - 1])
            reading = replace(reading, party_usable=tuple(usable))
        return super().refine_critical_health(tiles, reading)

    def matches(self, tiles):
        if self.anchor is None or time.monotonic() - self.verified_at > 1.8:
            return False
        if self.last_title is None or self.last_title[0] is not tiles:
            self.last_title = (tiles, battle_text_mask(tiles.tile("rail_title")))
        return same_battle_title(self.last_title[1], self.anchor, lane_x=self.lane_x)

    def input_allowed(self, tiles, visible):
        # Once the arena clock has started, the shared combat loop already
        # checks fresh frames, slot and HP before each rotation action. Audio
        # interrupts can continue across brief flashes and unreadable numbers.
        return bool(
            self.last_wave
            and self.seconds_left
            and not self.exit_signal
            and not self.error
            and not self.outcome
        )

    async def progress_reader(self, game):
        reading = await entry_reading(
            game, await scan(game), self.solo, self.terminal_station, station=self.station
        )
        if (
            reading
            and reading.station == self.station
            and reading.lane == self.lane
            and reading.seconds
        ):
            return reading.wave
        return None

    def accept(self, reading, *, exit_text="", next_trigger=False, npc=False):
        if reading and reading.station != self.station:
            raise TaskError("trackless_battle", "站号发生变化")
        # A retry button alone can also appear on a successful results page.
        # Stop input immediately, but only settle two fresh defeat readings.
        if any(word in exit_text for word in ("挑战失败", "全员倒下", "战败")):
            self.gate = False
            self.anchor = None
            if not self.last_wave or npc or next_trigger or (reading and reading.lane != self.lane):
                raise TaskError("trackless_result", "失败画面与本站交战进度不符，未继续")
            if self.exit_signal == "defeat":
                raise TaskError("trackless_defeat", "本行未通关，停在结算页")
            self.exit_signal = "defeat"
            return "waiting"
        if "重新挑战" in exit_text and not any(t in exit_text for t in ("挑战成功", "挑战完成")):
            raise TaskError("trackless_result", "未核实结算，未点击重新挑战")
        if reading and reading.lane == self.lane:
            done, total = reading.wave
            if not reading.seconds:
                raise TaskError("trackless_timeout", "本行倒计时已结束")
            if self.last_wave and (self.last_wave[1] != total or self.last_wave[0] > done):
                # A partial fraction read must not reset a running rotation.
                return "fighting"
            self.progress = self.last_wave = reading.wave
            self.seconds_left = reading.seconds
            # The HUD reports the *active* wave. 2/2 still contains live enemies.
            if (
                not npc
                and not next_trigger
                and not any(t in exit_text for t in ("挑战成功", "挑战完成"))
            ):
                self.exit_signal = None
                return "fighting"
        signal = None
        if self.following and (
            next_trigger or reading and reading.lane == self.following and reading.seconds
        ):
            signal = self.following
        elif (
            not self.following
            and self.last_wave
            and (npc or any(t in exit_text for t in ("挑战成功", "挑战完成")))
        ):
            signal = "finished"
        if signal:
            self.gate = False
            self.anchor = None
            if self.exit_signal == signal:
                self.outcome = "cleared"
            self.exit_signal = signal
        return "waiting"

    def wave_occluded(self, tiles, title, wave, timer):
        """Damage numbers can briefly cover the fraction. Never extend the last proof."""
        if (
            not self.last_wave
            or not self.seconds_left
            or not self.hud
            or not self.hud.health_ratio
            or "怪物波次" not in wave
            or "/" in wave
            or not self.matches(tiles)
            or not 0 <= tiles.captured_at - self.verified_at < 0.85
        ):
            return False
        clock = read_battle(
            title,
            "波次%d/%d" % self.last_wave,
            timer,
            solo=self.solo,
            terminal_station=self.terminal_station,
        )
        return bool(
            clock
            and (clock.station, clock.lane) == (self.station, self.lane)
            and clock.seconds
            and 0 <= self.seconds_left - clock.seconds <= 2
        )

    async def close(self):
        try:
            await super().close()
        finally:
            if self.field_source:
                await self.field_source.close()

    async def seek(self):
        """A wave number stays constant while fighting. Only search after loss of visual contact."""
        now = time.monotonic()
        if now < self.next_search or not self.gate:
            return
        self.next_search = now + 0.9
        # Sample the larger arena view separately at 1 Hz. Keep the main input
        # loop on its small lossless HUD atlas, especially during audio dodges.
        if self.field_source is None:
            self.field_source = VideoTileSource(self.game, capture_key="__tracklessArena")
            self.field_source.jpeg = True
            self.field_source.set_extra_regions(
                {"field": SCENE, "arena_boss": (633, 59, 624, 13)}, include_combat=False
            )
        sample = await self.field_source.capture()
        if sample is None or time.monotonic() - sample.captured_at > 0.8:
            return
        width = boss_health_width(sample.tile("arena_boss"))
        # A decreasing bar is proof of contact even in the absence of adds.
        # A static bar alone must not prevent seeking an off-screen boss.
        if width is not None and (self.boss_width is None or width <= self.boss_width - 2):
            self.boss_width = width
            self.target_seen_at = now
            self.lost_scans = 0
            self.closing = False
            return
        if width is not None and width > self.boss_width + 4:
            self.boss_width = width
        field = sample.tile("field")
        target = await asyncio.to_thread(enemy_anchor, field, require_health_track=True)
        if target is not None:
            self.target_seen_at = now
            self.lost_scans = 0
            if not self.closing:
                return
        else:
            direction = alert_direction(field)
            if direction:
                self.search_direction = direction
            if now - self.target_seen_at < (2.6 if direction else 6):
                return
        if not self.gate or not self.matches(self.latest):
            return
        try:
            if target is None:
                self.lost_scans += 1
                # A persistent edge arrow tells us which way to turn. Do not
                # alternate between backing up and walking into a wall while
                # the enemy is still off-screen.
                if not direction and self.lost_scans % 6 == 4:
                    await self.game.browser.input.hold("s", 0.68)
                    return
                if not direction and self.lost_scans % 6 == 5:
                    await self.game.browser.input.hold("w", 0.85)
                    return
                dx = 120 * (self.search_direction or 1)
                # Wait for an in-flight attack before turning. Split longer
                # sweeps into short pairs so audio inputs can interleave.
                for _ in range(3 if self.lost_scans > 1 else 2):
                    async with self.input_lock:
                        if self.error or self.outcome or self.exit_signal:
                            return
                        await turn(self.game, dx, bursts=2)
                self.closing = True
            else:
                if abs(target - 0.5) > 0.13:
                    async with self.input_lock:
                        await turn(self.game, 120 if target > 0.5 else -120)
                if not self.matches(self.latest) or self.error or self.outcome:
                    return
                await self.game.browser.input.hold("w", 0.55)
                self.closing = False
                self.search_direction = 0
            self.game.ctx.emit(
                {
                    "type": "trackless_seek",
                    "message": "转回寻找离屏目标" if target is None else "已重新看到敌人，接近目标",
                    "details": {"station": self.station, "lane": self.lane, "target": target},
                }
            )
        finally:
            self.next_search = time.monotonic() + (0.25 if self.closing else 0.65)

    def needs_exit_scan(self, reading, now):
        """Confirm transitions separately from transient HUD and clock occlusions."""
        if reading and reading.seconds != self.seconds_left:
            self.clock_changed_at = now
        full = bool(reading and reading.wave[0] == reading.wave[1])
        frozen = full and now - self.clock_changed_at >= 3
        if reading and self.hud and self.hud.health_ratio and reading.seconds and not frozen:
            self.missing_since = None
            return False
        if self.missing_since is None:
            self.missing_since = now
        # A result can freeze the last timer with a visible, living character.
        # Keep reading that screen until the NPC or the comparison is verified.
        return frozen or (full and self.hud is None) or now - self.missing_since >= 0.55

    async def read_progress_tiles(self, tiles):
        """Reuse only unchanged labels on this lane. Always recognize the current clock."""
        title, wave = tiles.tile("rail_title"), tiles.tile("rail_wave")
        # The fraction is gold, so a white text mask alone cannot see a wave
        # change. Compare the fraction separately and keep an absolute expiry.
        marks = (
            battle_text_mask(title)[:, 60:302],
            battle_text_mask(wave)[:, 40:190],
            cv2.inRange(wave[:, 191:310], (0, 115, 145), (170, 255, 255)),
        )
        ref = self.label_reference
        same = (
            ref
            and 0 < tiles.captured_at - ref[0] <= 1.6
            and all(
                np.count_nonzero(a & b) >= threshold * max(40, np.count_nonzero(a | b))
                for a, b, threshold in zip(marks, ref[1], (0.92, 0.92, 0.96), strict=True)
            )
        )
        parts = list(ref[2]) if same else []
        for key in ("rail_timer",) if same else ("rail_title", "rail_wave", "rail_timer"):
            result = await self.read_pixels(tiles.tile(key))
            parts.append(
                ("|" if key == "rail_timer" else "").join(
                    normalized_text(t)
                    for t, s in zip(result["texts"], result["scores"])
                    if s >= 0.8
                )
            )
        parts[0] = live_title(parts[0], self.station)
        reading = read_battle(*parts, solo=self.solo, terminal_station=self.terminal_station)
        if not reading or reading.station != self.station or reading.lane != self.lane:
            self.label_reference = None
        elif not same:
            self.label_reference = (tiles.captured_at, marks, parts[:2])
        return parts, reading

    async def _status(self):
        previous_id = None
        previous_result = None
        last_valid = time.monotonic()
        try:
            while not self.outcome:
                tiles = self.latest
                if tiles is None or tiles.frame_id == previous_id:
                    await asyncio.sleep(0.05)
                    continue
                previous_id = tiles.frame_id
                if (
                    getattr(self.game.ctx, "cancel_requested", None)
                    and self.game.ctx.cancel_requested()
                ):
                    raise TaskError("trackless_cancelled", "已停止交战")
                parts, reading = await self.read_progress_tiles(tiles)
                if not reading and self.wave_occluded(tiles, *parts):
                    await asyncio.sleep(0.12)
                    continue
                text = ""
                next_trigger = npc = False
                check_exit = self.needs_exit_scan(reading, time.monotonic())
                if not check_exit and self.missing_since is not None:
                    await asyncio.sleep(0.10)
                    continue
                if check_exit:
                    screen = await scan(self.game, result=not self.following)
                    if previous_result is not None and screen.evidence_id() <= previous_result:
                        await asyncio.sleep(0.12)
                        continue
                    previous_result = screen.evidence_id()
                    text = screen.text()
                    if comparison_dialog(screen):
                        # The dialog is stronger evidence than the last visible
                        # wave counter. Navigation decides whether to save it.
                        reading = None
                        text = "挑战完成"
                    next_trigger = bool(
                        self.following and at_trigger(screen, self.station, self.following)
                    )
                    npc = not self.following and bool(exit_npc(screen))
                    if reading and not reading.seconds:
                        # The clock reaches zero before the loss panel slides in.
                        # Stay disarmed until that panel is positively identified.
                        reading = None
                    elif reading and time.monotonic() - self.clock_changed_at >= 3 and not npc:
                        if not self.following and (
                            goal_checked(screen)
                            or self.terminal_station
                            and distant_conductor(reference_pixels(screen.frame)) is not None
                        ):
                            text = "挑战完成"
                        # Never attack through a frozen, fully completed HUD.
                        reading = None
                if (
                    self.accept(reading, exit_text=text, next_trigger=next_trigger, npc=npc)
                    == "fighting"
                ):
                    self.verified_at = tiles.captured_at
                    self.anchor = battle_text_mask(tiles.tile("rail_title"))
                    last_valid = time.monotonic()
                    await self.seek()
                elif not self.outcome and time.monotonic() - last_valid > 25:
                    raise TaskError("trackless_result", "换行或清场结果未核实，停止战斗输入")
                await asyncio.sleep(0.24)
        except Exception as exc:
            self.gate = False
            self.error = exc


async def clear_party(game):
    game.ctx.combat_party = game.ctx.combat_party_slot = None
    await game.browser.input.release()


async def recovered_battle(game, observer: TracklessObserver):
    """After a brief freeze, wait without input for two advancing frames in this fight."""
    previous = None
    if not observer.last_wave or not observer.seconds_left or not observer.last_wave[0]:
        return None
    for _ in range(5):
        await game.site.raise_service_error()
        screen = await scan(game)  # Rechecks identity, session, account conflict and modal.
        now = await entry_reading(
            game, screen, observer.solo, observer.terminal_station, station=observer.station
        )
        if now:
            if (
                (now.station, now.lane) != (observer.station, observer.lane)
                or now.wave[1] != observer.last_wave[1]
                or now.wave[0] < observer.last_wave[0]
                or not now.seconds
                or not 0 <= observer.seconds_left - now.seconds <= 20
            ):
                return None
            if previous:
                frame_id, prior = previous
                if screen.evidence_id() <= frame_id or now.wave[0] < prior.wave[0]:
                    return None
                if now.seconds < prior.seconds:
                    return now
            previous = screen.evidence_id(), now
        await asyncio.sleep(0.35)
    return None


async def fight_lane(
    game,
    combat,
    strategy: Strategy,
    station: int,
    lane: Lane,
    team: LaneParty,
    *,
    solo: bool,
    following: Lane | None,
    terminal: bool = False,
):
    await clear_party(game)
    try:
        initial = await approach(game, station, lane, solo=solo, terminal=terminal)
        if isinstance(initial, RecordPrompt):
            # Resuming on a comparison must not retrigger combat. Preserve
            # unknown timing rather than attributing a previous run's duration.
            return LaneResult(None, None, 0)
        started = time.monotonic()
        game.ctx.combat_party = tuple(team.members)
        game.ctx.combat_party_slot = team.preset
        settings = combat.model_copy(
            update={
                "preferred_main_dps": team.main,
                "character_profiles": strategy.overrides(team.main),
                # A double-lane station starts with a shared ten-minute clock.
                # The enclosing route deadline still bounds all lane attempts.
                "timeout_seconds": max(SHARED_CLOCK_ALLOWANCE, combat.timeout_seconds),
                "max_retries": 0,
                "revive_by_teleport": False,
            }
        )
        deadline = started + settings.timeout_seconds
        while True:
            observer = TracklessObserver(
                game, station=station, lane=lane, solo=solo, following=following, terminal=terminal
            )
            if isinstance(initial, BattleReading):
                observer.accept(initial)
            planner = RotationPlanner(
                tuple(team.members),
                settings,
                v2_profiles=strategy.pack,
                synergies=strategy.rules,
                protagonist_name=strategy.nickname,
            )
            try:
                outcome = await continuous_combat.fight(
                    game,
                    settings,
                    observer=observer,
                    planner=planner,
                    # Generic members are real, occupied slots on the
                    # preparation page. The rail HUD masks any empty tail.
                    strict_party_read=not any(n.startswith("未知槽位") for n in team.members),
                    progress_reader=observer.progress_reader,
                    advance=False,
                    evidence_prefix=f"trackless_{station}_{lane}",
                )
                break
            except TaskError as exc:
                if exc.code != "video_stalled" or exc.status == "waiting_login":
                    raise
                await game.browser.input.release()
                initial = await recovered_battle(game, observer)
                remaining = int(deadline - time.monotonic())
                if not initial or remaining < 1:
                    raise
                settings = settings.model_copy(update={"timeout_seconds": remaining})
                game.ctx.emit(
                    {
                        "type": "trackless_video_resumed",
                        "message": "同站同行视频与倒计时已推进，继续当前战斗",
                        "details": {
                            "station": station,
                            "lane": lane,
                            "seconds_left": initial.seconds,
                        },
                    }
                )
        if not outcome.get("cleared") or observer.outcome != "cleared":
            raise TaskError("trackless_result", "尚未核对本行清场")
        result = LaneResult(
            observer.last_wave[0], observer.seconds_left, round(time.monotonic() - started, 2)
        )
        game.ctx.emit(
            {
                "type": "trackless_lane_result",
                "message": f"{LANE_LABELS[lane]}已清场",
                "details": {
                    "station": station,
                    "lane": lane,
                    "waves": observer.last_wave[0],
                    "seconds_left": result.seconds_left,
                    "elapsed": result.elapsed,
                    "members": list(team.members),
                },
            }
        )
        return result
    finally:
        await clear_party(game)
