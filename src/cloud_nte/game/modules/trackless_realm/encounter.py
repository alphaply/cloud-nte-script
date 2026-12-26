"""One fresh observer, planner and party per lane. Never infer victory from a missing HUD."""

import asyncio
import re
import time
from dataclasses import dataclass, replace

import cv2
import numpy as np

from cloud_nte.game.combat import continuous_combat
from cloud_nte.game.combat.combat_observer import CombatObserver, white_mask
from cloud_nte.game.combat.rotation import RotationPlanner
from cloud_nte.game.common.visual import normalized_text
from cloud_nte.game.modules.stamina.treasure import interaction_key_visible
from cloud_nte.runtime.browser import TaskError

from .config import LANE_LABELS, Lane
from .party import LaneParty, Strategy
from .vision import INTERACTION, Scan, record_prompt, reference_pixels, scan, station_number

TITLE = (0.015, 0.225, 0.29, 0.092)
WAVE = (0.015, 0.315, 0.25, 0.06)
TIMER = (0.38, 0.005, 0.24, 0.17)


@dataclass(frozen=True)
class BattleReading:
    station: int
    lane: Lane
    wave: tuple[int, int]
    seconds: int


def read_battle(title, wave, timer, *, solo=False) -> BattleReading | None:
    title = normalized_text(title)
    station = station_number(title)
    lines = [key for key, label in LANE_LABELS.items() if label in title]
    if solo and not lines and "行" not in title:
        lines = ["up"]
    count = re.search(r"波次[:：]?(\d{1,2})/(\d{1,2})(?!\d)", normalized_text(wave))
    clocks = re.findall(r"(?<!\d)(\d{1,2}):([0-5]\d)(?!\d)", normalized_text(timer))
    clock = clocks[0] if len(clocks) == 1 else None
    if not station or not count or not clock or len(lines) != 1:
        return None
    done, total = int(count[1]), int(count[2])
    if not 0 <= done <= total or not total:
        return None
    return BattleReading(station, lines[0], (done, total), int(clock[0]) * 60 + int(clock[1]))


def battle_from_scan(screen: Scan, solo: bool):
    return read_battle(screen.text(TITLE), screen.text(WAVE), screen.text(TIMER), solo=solo)


def at_trigger(screen: Scan, station: int, lane: Lane, *, solo=False) -> bool:
    title = screen.text(TITLE)
    lines = {name for name, label in LANE_LABELS.items() if label in title}
    return (
        station_number(title) == station
        and (lines == {lane} or (solo and "行" not in title and lane == "up"))
        and (
            "挑战区域" in screen.text((0.01, 0.22, 0.32, 0.26))
            or (
                "击败所有敌人" in screen.text((0.01, 0.35, 0.30, 0.20))
                and re.search(r"怪物波次0/[1-9]", screen.text(WAVE))
                and not re.search(r"\d:\d", screen.text(TIMER))
            )
        )
    )


def exit_npc(screen: Scan):
    """Two possible return anchors, each tied to the speaker or same-row F prompt."""
    end = screen.one("结束行程")
    if end and screen.one("浮游小姐", contains=True):
        return "dialog", end
    npc = screen.one("浮游小姐", INTERACTION, contains=True)
    if npc and interaction_key_visible(screen.frame, ready_row=npc.y):
        return "prompt", npc
    return None


def _marker(image) -> int | None:
    """Use the mint bullseye or a unique cyan diamond. Ignore the minimap."""
    roi = image[227:835, 350:1570, :3]
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    mint = cv2.inRange(hsv, (76, 29, 155), (96, 180, 255))
    n, _, stats, centroids = cv2.connectedComponentsWithStats(mint)
    rings = []
    gy, gx = np.mgrid[-13:14, -13:14]
    radius = np.hypot(gx, gy)
    for (_, _, width, height, area), (x, y) in zip(stats[1:n], centroids[1:n]):
        if not (8 <= width <= 16 and 8 <= height <= 16 and 55 < area < 175):
            continue
        x, y = round(x), round(y)
        patch = hsv[y - 13 : y + 14, x - 13 : x + 14]
        if patch.shape[:2] != radius.shape:
            continue
        dark = patch[:, :, 2][(radius >= 6.7) & (radius < 8.2)]
        rim = mint[y - 13 : y + 14, x - 13 : x + 14][(radius >= 9.7) & (radius < 11.5)]
        if np.mean(dark < 118) > 0.6 and np.mean(rim > 0) > 0.43:
            rings.append(350 + x)
    if rings:
        return rings[0] if len(rings) == 1 else None
    cyan = cv2.inRange(hsv, (79, 121, 156), (100, 255, 255))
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


async def approach(game, station, lane, *, solo):
    moved = 0
    dismissed = False
    sweeps = iter((90, -110, -70, 90))
    previous = None
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        screen = await scan(game)
        if previous is not None and screen.evidence_id() <= previous:
            raise TaskError("trackless_stale", "触发区画面未推进，停止移动")
        previous = screen.evidence_id()
        # The station's free resonance explanation covers the trigger on entry.
        # Only dismiss the non-interactive text. Leave 今日不再提示 untouched.
        if (
            not dismissed
            and station_number(screen.text(TITLE)) == station
            and screen.one("今日不再提示", (0.51, 0.59, 0.17, 0.1))
            and screen.one("点击空白区域关闭", (0.35, 0.80, 0.30, 0.08))
            and screen.text((0.31, 0.36, 0.24, 0.06))
        ):
            dismissed = True
            await game.tap(1181 / 1920, 853 / 1080, settle=0.5)
            continue
        if reading := battle_from_scan(screen, solo):
            if reading.station != station or reading.lane != lane or not reading.seconds:
                raise TaskError("trackless_battle", "进入交战前站号、倒计时或行线不符")
            return reading
        if not at_trigger(screen, station, lane, solo=solo):
            await asyncio.sleep(0.45)
            continue
        x = _marker(reference_pixels(screen.frame))
        if x is None:
            # Lost marker: a bounded look left/right under the confirmed objective.
            turn = next(sweeps, None)
            if turn is None:
                break
            await game.browser.input.move_relative(turn, 0)
        elif abs(x - 960) > 100:
            await game.browser.input.move_relative(max(-110, min(110, (x - 960) * 0.24)), 0)
        elif moved < 3:
            await game.browser.input.hold("w", 1.3)
            moved += 1
        else:
            break
        await asyncio.sleep(0.22)
    raise TaskError("trackless_trigger", "未确认触发区或交战倒计时，停止移动")


def active_digit(tiles, scores):
    """The active key legend is muted. Compare stroke contrast, not background brightness."""
    patches = [tiles.tile(f"switch{i}") for i in range(1, 5)]
    if any(p.shape[:2] != (30, 30) for p in patches):
        return None
    gray = cv2.cvtColor(np.vstack(patches), cv2.COLOR_BGR2GRAY).reshape(4, 30, 30).astype(np.int16)
    # A stroke is normally 2-3 pixels wide. Remove the local background on
    # both sides so a white wall, pink hair or a flash cannot impersonate a key.
    contrast = gray[:, 5:19, 9:18] - (gray[:, 5:19, 6:15] + gray[:, 5:19, 12:21]) * 0.5
    digits = np.percentile(contrast, 85, axis=(1, 2))
    i, j = map(int, np.argsort(digits)[:2])
    if digits[i] < 52 and digits[j] > 54 and scores[i] > 0.1:
        return i + 1
    return None


class TracklessObserver(CombatObserver):
    def __init__(self, game, *, station, lane, solo, following):
        super().__init__(
            game,
            regions={
                "rail_title": (46, 289, 375, 54),
                "rail_wave": (51, 344, 347, 50),
                "rail_timer": (730, 5, 460, 184),
            },
        )
        self.station, self.lane = station, lane
        self.solo, self.following = solo, following
        self.verified_at = 0.0
        self.anchor = None
        self.last_wave = None
        self.exit_signal = None
        self.seconds_left = None

    def needs_reference(self):
        return False

    def refine_critical_health(self, tiles, reading):
        # A pink portrait can resemble the active crescent. The selected
        # character alone has a muted switch digit while the other three glow.
        if slot := active_digit(tiles, reading.active_scores):
            reading = replace(reading, active_slot=slot)
        elif sum(s > 0.1 for s in reading.active_scores) > 1:
            reading = replace(reading, active_slot=None)
        return super().refine_critical_health(tiles, reading)

    def matches(self, tiles):
        if self.anchor is None or time.monotonic() - self.verified_at > 1.8:
            return False
        mask = white_mask(tiles.tile("rail_title"))
        left = mask[12:46, 65:171]
        right = self.anchor[12:46, 65:171]
        overlap = np.count_nonzero(left & right)
        return overlap / max(1, np.count_nonzero(left | right)) >= 0.64

    def input_allowed(self, tiles, visible):
        # The shared observer grants a brief grace period after losing a title. A lane
        # may change in that period, so this module always requires the current title.
        return bool(
            visible
            and self.matches(tiles)
            and self.anchor is not None
            and not self.error
            and not self.outcome
            and self.hud
            and self.hud.active_slot
            and self.hud.health_ratio
            and self.progress
            and self.progress[0] <= self.progress[1]
        )

    async def progress_reader(self, game):
        reading = battle_from_scan(await scan(game), self.solo)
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
                raise TaskError("trackless_wave", "战斗波次回退或总数不一致")
            self.progress = self.last_wave = reading.wave
            self.seconds_left = reading.seconds
            # The HUD reports the *active* wave. 2/2 still contains live enemies.
            if done < total or (
                not npc
                and not next_trigger
                and not any(t in exit_text for t in ("挑战成功", "挑战完成"))
            ):
                self.exit_signal = None
                return "fighting"
        self.gate = False
        self.anchor = None
        full = self.last_wave and self.last_wave[0] == self.last_wave[1]
        signal = None
        if reading and reading.lane != self.lane:
            if reading.lane != self.following or not full or not reading.seconds:
                raise TaskError("trackless_lane", "未完成当前行或出现意外行线")
            signal = self.following
        elif self.following and next_trigger:
            if not full:
                raise TaskError("trackless_lane", "出现下一行触发区，但上一行未核实满波")
            signal = self.following
        elif (
            not self.following
            and full
            and (npc or any(t in exit_text for t in ("挑战成功", "挑战完成")))
        ):
            signal = "finished"
        if signal and self.exit_signal == signal:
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
        clock = read_battle(title, "波次%d/%d" % self.last_wave, timer, solo=self.solo)
        return bool(
            clock
            and (clock.station, clock.lane) == (self.station, self.lane)
            and clock.seconds
            and 0 <= self.seconds_left - clock.seconds <= 2
        )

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
                parts = []
                for key in ("rail_title", "rail_wave", "rail_timer"):
                    result = await self.read_pixels(tiles.tile(key))
                    parts.append(
                        "".join(
                            normalized_text(t)
                            for t, s in zip(result["texts"], result["scores"])
                            if s >= 0.8
                        )
                    )
                reading = read_battle(*parts, solo=self.solo)
                if not reading and self.wave_occluded(tiles, *parts):
                    await asyncio.sleep(0.12)
                    continue
                text = ""
                next_trigger = npc = False
                if not reading or (
                    reading.wave[0] == reading.wave[1]
                    and (not self.hud or not self.hud.health_ratio)
                ):
                    self.gate = False
                    self.anchor = None
                    screen = await scan(self.game, result=not self.following)
                    if previous_result is not None and screen.evidence_id() <= previous_result:
                        raise TaskError("trackless_stale", "交战结果画面未推进")
                    previous_result = screen.evidence_id()
                    text = screen.text()
                    if prompt := record_prompt(screen):
                        if (
                            prompt.station != self.station
                            or not self.last_wave
                            or self.last_wave[0] != self.last_wave[1]
                        ):
                            raise TaskError(
                                "trackless_result", "成绩确认与当前站或末波不符，未发送输入"
                            )
                        text = "挑战完成"
                    next_trigger = bool(
                        self.following and at_trigger(screen, self.station, self.following)
                    )
                    npc = not self.following and bool(exit_npc(screen))
                if (
                    self.accept(reading, exit_text=text, next_trigger=next_trigger, npc=npc)
                    == "fighting"
                ):
                    self.verified_at = tiles.captured_at
                    self.anchor = white_mask(tiles.tile("rail_title"))
                    last_valid = time.monotonic()
                elif time.monotonic() - last_valid > 14:
                    raise TaskError("trackless_result", "换行或清场结果未核实，停止战斗输入")
                await asyncio.sleep(0.24)
        except Exception as exc:
            self.gate = False
            self.error = exc


async def clear_party(game):
    game.ctx.combat_party = game.ctx.combat_party_slot = None
    await game.browser.input.release()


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
):
    await clear_party(game)
    try:
        initial = await approach(game, station, lane, solo=solo)
        game.ctx.combat_party = tuple(team.members)
        game.ctx.combat_party_slot = team.preset
        settings = combat.model_copy(
            update={
                "preferred_main_dps": team.main,
                "character_profiles": strategy.overrides(team.main),
                "max_retries": 0,
                "revive_by_teleport": False,
            }
        )
        observer = TracklessObserver(
            game, station=station, lane=lane, solo=solo, following=following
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
        outcome = await continuous_combat.fight(
            game,
            settings,
            observer=observer,
            planner=planner,
            strict_party_read=True,
            progress_reader=observer.progress_reader,
            advance=False,
            evidence_prefix=f"trackless_{station}_{lane}",
        )
        if not outcome.get("cleared") or observer.outcome != "cleared":
            raise TaskError("trackless_result", "尚未核对本行清场")
        game.ctx.emit(
            {
                "type": "trackless_lane_result",
                "message": f"{LANE_LABELS[lane]}已清场",
                "details": {
                    "station": station,
                    "lane": lane,
                    "waves": observer.last_wave[0],
                    "seconds_left": observer.seconds_left,
                },
            }
        )
        return observer.last_wave[0]
    finally:
        await clear_party(game)
