"""One fresh observer, planner and party per lane. Never infer victory from a missing HUD."""

import asyncio
import re
import time
from dataclasses import dataclass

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
from .vision import INTERACTION, Scan, reference_pixels, scan, station_number

TITLE = (0.015, 0.225, 0.29, 0.071)
WAVE = (0.015, 0.29, 0.25, 0.09)
TIMER = (0.4, 0.085, 0.2, 0.11)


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
    clock = re.fullmatch(r"(?:剩余时间)?(\d{1,2}):([0-5]\d)", normalized_text(timer))
    if not station or not count or not clock or len(lines) != 1:
        return None
    done, total = int(count[1]), int(count[2])
    if not 0 <= done <= total or not total:
        return None
    return BattleReading(station, lines[0], (done, total), int(clock[1]) * 60 + int(clock[2]))


def battle_from_scan(screen: Scan, solo: bool):
    return read_battle(screen.text(TITLE), screen.text(WAVE), screen.text(TIMER), solo=solo)


def at_trigger(screen: Scan, station: int, lane: Lane, *, solo=False) -> bool:
    title = screen.text(TITLE)
    lines = {name for name, label in LANE_LABELS.items() if label in title}
    return (
        station_number(title) == station
        and (lines == {lane} or (solo and "行" not in title and lane == "up"))
        and "挑战区域" in screen.text((0.01, 0.22, 0.32, 0.26))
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
    """Only approach a single cyan diamond in the playable area, never the minimap."""
    roi = image[227:835, 350:1570, :3]
    cyan = cv2.inRange(cv2.cvtColor(roi, cv2.COLOR_BGR2HSV), (79, 121, 156), (100, 255, 255))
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
    sweeps = iter((90, -110, -70, 90))
    previous = None
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        screen = await scan(game)
        if previous is not None and screen.evidence_id() <= previous:
            raise TaskError("trackless_stale", "触发区画面未推进，停止移动")
        previous = screen.evidence_id()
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


class TracklessObserver(CombatObserver):
    def __init__(self, game, *, station, lane, solo, following):
        super().__init__(
            game,
            regions={
                "rail_title": (29, 243, 557, 77),
                "rail_wave": (29, 313, 480, 97),
                "rail_timer": (768, 92, 384, 119),
            },
        )
        self.station, self.lane = station, lane
        self.solo, self.following = solo, following
        self.verified_at = 0.0
        self.anchor = None
        self.last_wave = None
        self.exit_signal = None

    def needs_reference(self):
        return False

    def matches(self, tiles):
        if self.anchor is None or time.monotonic() - self.verified_at > 1.8:
            return False
        mask = white_mask(tiles.tile("rail_title"))
        overlap = np.count_nonzero(mask & self.anchor)
        return overlap / max(1, np.count_nonzero(mask | self.anchor)) >= 0.68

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
            and self.progress[0] < self.progress[1]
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
        if any(item in exit_text for item in ("挑战失败", "全员倒下", "重新挑战", "战败")):
            raise TaskError("combat_defeat", "轨外之境挑战失败，停止交战")
        if reading and reading.station != self.station:
            raise TaskError("trackless_battle", "站号发生变化")
        if reading and reading.lane == self.lane:
            done, total = reading.wave
            if not reading.seconds:
                raise TaskError("trackless_timeout", "本行倒计时已结束")
            if self.last_wave and (self.last_wave[1] != total or self.last_wave[0] > done):
                raise TaskError("trackless_wave", "战斗波次回退或总数不一致")
            self.progress = self.last_wave = reading.wave
            if done < total:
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
                text = ""
                next_trigger = npc = False
                if not reading or reading.wave[0] == reading.wave[1]:
                    self.gate = False
                    self.anchor = None
                    screen = await scan(self.game)
                    if previous_result is not None and screen.evidence_id() <= previous_result:
                        raise TaskError("trackless_stale", "交战结果画面未推进")
                    previous_result = screen.evidence_id()
                    text = screen.text()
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
        await approach(game, station, lane, solo=solo)
        game.ctx.combat_party = tuple(team.members)
        game.ctx.combat_party_slot = team.preset
        settings = combat.model_copy(
            update={
                "preferred_main_dps": team.main,
                "character_profiles": strategy.overrides(team.main),
            }
        )
        observer = TracklessObserver(
            game, station=station, lane=lane, solo=solo, following=following
        )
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
        return observer.last_wave[0]
    finally:
        await clear_party(game)
