"""Named world-Boss combat using a local nameplate and health-bar gate."""

import asyncio
import time
from contextlib import AsyncExitStack
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np

from cloud_nte.game.combat.combat_observer import CombatObserver, white_mask
from cloud_nte.game.combat.encounter_state import EncounterState
from cloud_nte.game.common.exit_dialog import ExitDialog
from cloud_nte.game.common.movement import DirectionHold, hold_forward_until
from cloud_nte.game.common.visual import TextHit, load_template, normalized_text
from cloud_nte.game.modules.stamina.catalog import target_labels
from cloud_nte.game.modules.stamina.hunter_rewards import (
    HUNTER_RELAX_SECONDS,
    read_reward_prompt,
    reward_waypoint,
    verified_relaxed_drop,
)
from cloud_nte.game.modules.stamina.treasure import interaction_key_visible
from cloud_nte.runtime.browser import TaskError

HUNTER_REGIONS = {"hunter_header": (580, 20, 760, 85)}


@lru_cache(maxsize=6)
def arena_exit_template(width, variant="hunter_arena_exit"):
    icon = load_template(Path(__file__).parent / "assets" / f"{variant}.png",
                         grayscale=True, optional=True)
    return cv2.resize(icon, None, fx=width / 1920, fy=width / 1920) if icon is not None else None


def hunter_arena_visible(frame):
    pixels = getattr(frame, "pixels", None)
    if pixels is None or not pixels.size:
        return False
    h, w = pixels.shape[:2]
    if w < 1600:
        # Match the arrow outline at its reference scale. Small bright video
        # streams lose detail when the template is reduced and then dilated.
        pixels = cv2.resize(pixels, (1920, 1080))
        h, w = 1080, 1920
    area = pixels[:round(.085 * h), round(.014 * w):round(.064 * w)]
    icon = arena_exit_template(w)
    if icon is None or area.shape[0] < icon.shape[0] or area.shape[1] < icon.shape[1]:
        return False
    gray = cv2.cvtColor(area, cv2.COLOR_BGR2GRAY)
    edges = None
    for candidate in (icon, arena_exit_template(w, "hunter_arena_exit_black_book"),
                      arena_exit_template(w, "hunter_arena_exit_sea")):
        if candidate is None:
            continue
        _, score, _, (x, y) = cv2.minMaxLoc(cv2.matchTemplate(gray, candidate, cv2.TM_CCOEFF_NORMED))
        if score >= .86:
            return True
        if score < .75:
            continue
        # The HUD button is translucent. Check the outline at the same position
        # when the scenery behind the exit arrow reduces its grayscale score.
        kernel = np.ones((3, 3), np.uint8)
        if edges is None:
            edges = cv2.dilate(cv2.Canny(gray, 75, 150), kernel)
        template_edges = cv2.dilate(cv2.Canny(candidate, 75, 150), kernel)
        th, tw = candidate.shape
        patch = edges[max(0, y-1):y+th+1, max(0, x-1):x+tw+1]
        if cv2.matchTemplate(patch, template_edges, cv2.TM_CCOEFF_NORMED).max() >= .82:
            return True
    return False


async def scan_arena_drop(game, still_missing=None, *, relaxed=False):
    """Look around the stationary player, stopping on a drop, interaction or returning Boss."""
    from cloud_nte.game.modules.overworld.overworld_field import CameraSweep, minimap

    sweep = None
    missed_arena = False
    while True:
        frame = await game.frame(fresh=True)
        if still_missing and not still_missing():
            return False
        if not hunter_arena_visible(frame):
            if not missed_arena:
                missed_arena = True
                continue
            if still_missing:
                game.ctx.log("连续两张新画面未确认追猎场地，暂停转镜，继续核对当前画面")
            return False
        missed_arena = False
        pixels = cv2.resize(frame.pixels, (1920, 1080))
        if (health_fill(pixels[20:105, 580:1340]) or 0) > .01:
            return False
        if interaction_key_visible(frame) and await read_reward_prompt(game):
            return True
        marker = (await verified_relaxed_drop(game, frame) if relaxed
                  else await asyncio.to_thread(reward_waypoint, frame))
        if marker:
            if relaxed:
                game.hunter_drop_hint = time.monotonic()
            return True
        mini = minimap(pixels)
        if sweep is None:
            sweep = CameraSweep(mini, 1)
        else:
            sweep.observe(mini)
        if sweep.complete or sweep.attempts >= CameraSweep.REWARD_STEP_LIMIT:
            break
        await sweep.reward_step(game, still_missing)
        if still_missing and sweep.attempts == 1 and still_missing():
            game.ctx.log("已请求第一步收容搜索转镜，等待新画面")
    return False


REVIVE_REGION = (.20, .18, .60, .60)


def _revive_cancel(hits):
    if not any(hit.score >= .90 and normalized_text(hit.text) == "使用复活道具"
               and .25 < hit.x < .75 and .18 < hit.y < .30 for hit in hits):
        return None
    buttons = [hit for hit in hits if hit.score >= .90 and normalized_text(hit.text) == "取消"
               and .20 < hit.x < .50 and .58 < hit.y < .78]
    return buttons[0] if len(buttons) == 1 else None


async def _cancel_revive(game, *, fresh=False):
    cancel = _revive_cancel(await game.texts(REVIVE_REGION, fresh=fresh))
    if not cancel:
        return False
    await game.tap(cancel.x, cancel.y, settle=.6)
    return True


def end_signal(hits):
    labels = {normalized_text(hit.text) for hit in hits if hit.score >= 0.9}
    if labels & {"挑战失败", "全员倒下", "队伍全灭"}:
        return "defeat"
    if labels & {"挑战成功", "挑战完成"}:
        return "challenge_success"
    containment = [
        h
        for h in hits
        if h.score >= 0.9
        and (normalized_text(h.text) in {"收容", "领取奖励", "收取奖励"}
             or normalized_text(h.text).endswith("的谢礼"))
        and 0.56 < h.x < 0.91
        and 0.33 < h.y < 0.73
    ]
    if any(
        h.score >= 0.9
        and normalized_text(h.text).upper() == "F"
        and 0 < c.x - h.x < 0.14
        and abs(c.y - h.y) < 0.04
        for c in containment
        for h in hits
    ):
        return "containment_interaction"
    return None


def health_fill(header):
    """The measured world-Boss bar is above the separate grey stagger bar."""
    if header.shape[:2] != (85, 760):
        return None
    hsv = cv2.cvtColor(header[37:53, 50:680], cv2.COLOR_BGR2HSV)
    red = ((hsv[:, :, 0] < 30) | (hsv[:, :, 0] > 170)) & (hsv[:, :, 1] > 110) & (hsv[:, :, 2] > 120)
    # The HUD fills from a fixed left cap between two dark track edges.
    # Red scenery in this band must not veto a confirmed containment drop.
    value = hsv[:, :, 2].astype(np.int16)
    edge = np.maximum(value[:3].mean(axis=0), value[-3:].mean(axis=0))
    columns = (red[5:11].sum(axis=0) >= 3) & (value[5:11].mean(axis=0) > edge + 35)
    columns = cv2.morphologyEx(columns.astype(np.uint8)[None, :], cv2.MORPH_CLOSE,
                               np.ones((1, 3), np.uint8))[0].astype(bool)
    anchored = np.flatnonzero(columns[:11])
    if not anchored.size:
        return 0.0
    start = anchored[0]
    gaps = np.flatnonzero(~columns[start:])
    length = int(gaps[0]) if gaps.size else len(columns) - start
    return length / len(columns)


@dataclass
class BossPlate:
    bounds: tuple[int, int, int, int]
    mask: object

    @classmethod
    def from_reading(cls, header, result, target_name):
        if (health_fill(header) or 0) < 0.01:
            return None
        accepted_names = target_labels(target_name)
        matches = [
            box
            for text, score, box in zip(result["texts"], result["scores"], result["boxes"])
            if score >= 0.85 and any(name in normalized_text(text) for name in accepted_names)
        ]
        if len(matches) != 1:
            return None
        box = np.array(matches[0])
        left, top = np.floor(box.min(axis=0)).astype(int)
        right, bottom = np.ceil(box.max(axis=0)).astype(int)
        if left < 0 or top < 0 or right > 760 or bottom > 40 or right - left < 30:
            return None
        mask = white_mask(header)[top:bottom, left:right].copy()
        if not mask.size or np.std(mask) < 10:
            return None
        return cls((left, top, right, bottom), mask)

    def matches(self, header):
        if not health_fill(header):
            return False
        left, top, right, bottom = self.bounds
        area = white_mask(header)[max(0, top - 2) : bottom + 2, max(0, left - 2) : right + 2]
        if area.shape[0] < self.mask.shape[0] or area.shape[1] < self.mask.shape[1]:
            return False
        return float(cv2.matchTemplate(area, self.mask, cv2.TM_CCOEFF_NORMED).max()) >= 0.82


async def identify_boss_plate(game, frame, target_name):
    pixels = frame.pixels
    if pixels.shape[:2] != (1080, 1920):
        pixels = cv2.resize(pixels, (1920, 1080))
    header = pixels[20:105, 580:1340]
    if (health_fill(header) or 0) < .01:
        return None
    reading = await asyncio.to_thread(game.vision.text, header)
    return BossPlate.from_reading(header, reading, target_name)


class HunterObserver(CombatObserver):
    def __init__(self, game, target_name, *, weekly=False):
        super().__init__(game, regions=HUNTER_REGIONS)
        self.weekly = weekly
        self.target_name = target_name
        self.plate = None
        self.previous_plates = []
        self.minimum_health = 1.0
        self.current_health = None
        self.plate_refreshes = 0
        self.encounter = EncounterState()
        self.transition_number = 0
        self.saved_transition = -1
        self.transition_artifacts = []
        self.capture_id = time.time_ns()
        self.next_progress = 0
        self.scanned_transition = None
        self.end_image_checks = 0
        self.end_ocr_skipped = 0
        self.end_image_ms = []

    def input_allowed(self, tiles, visible):
        before = self.encounter.state
        allowed = self.encounter.observe(visible, tiles.frame_id, tiles.captured_at)
        if visible and self.current_health is not None and tiles.captured_at >= self.next_progress:
            self.next_progress = tiles.captured_at + 10
            self.game.ctx.emit(
                {
                    "type": "combat_event",
                    "message": "Boss 战斗状态更新",
                    "details": {
                        "kind": "boss_progress",
                        "health_fraction": round(self.current_health, 3),
                        "minimum_health_fraction": round(self.minimum_health, 3),
                        **self.encounter.report(),
                    },
                }
            )
        if before != self.encounter.state and before != "engaging":
            if self.encounter.state == "transition":
                self.transition_number += 1
            self.game.ctx.emit(
                {
                    "type": "combat_event",
                    "message": "战斗信号恢复，继续当前挑战"
                    if allowed
                    else ("终结技动画期间暂停排轴，等待战斗画面恢复"
                          if time.monotonic() - getattr(self, "ultimate_sent_at", 0) < 4
                          else "Boss 血条暂不可见，等待下一阶段或奖励凭据"),
                    "details": {"kind": "encounter_state", **self.encounter.report()},
                }
            )
        return allowed and super().input_allowed(tiles, visible)

    def needs_reference(self):
        return self.plate is None

    def matches(self, tiles):
        header = tiles.tile("hunter_header")
        visible = self.plate is not None and self.plate.matches(header)
        if not visible and self.plate is not None and health_fill(header):
            visible = any(p.matches(header) for p in self.previous_plates)
        if visible:
            self.current_health = health_fill(header)
            self.minimum_health = min(self.minimum_health, self.current_health)
        return visible

    async def verify_plate(self, tiles):
        """Refresh an animated nameplate only after reading the same named Boss."""
        header = tiles.tile("hunter_header")
        if (health_fill(header) or 0) < 0.01:
            return False
        self.ocr_calls += 1
        self.ocr_task = asyncio.create_task(asyncio.to_thread(self.game.vision.text, header))
        result = await asyncio.shield(self.ocr_task)
        plate = BossPlate.from_reading(header, result, self.target_name)
        if plate is None:
            return False
        if self.plate is not None:
            self.previous_plates = [self.plate, *self.previous_plates[:2]]
            self.plate_refreshes += 1
            self.game.ctx.emit(
                {
                    "type": "combat_event",
                    "message": "低频复核确认同一 Boss，更新名称图像参照",
                    "details": {
                        "kind": "boss_plate_refreshed",
                        "target_name": self.target_name,
                        "refreshes": self.plate_refreshes,
                    },
                }
            )
        self.plate = plate
        self.current_health = health_fill(header)
        return True

    async def read_encounter(self, game):
        tiles = await self.source.capture()
        if tiles is None:
            return None
        if not self.matches(tiles) and not await self.verify_plate(tiles):
            return None
        self.progress = (0, 1)
        return self.progress

    async def read_end(self):
        frame = await self.game.frame(fresh=True)
        diagnostic = getattr(self.game.ctx, "diagnostics", None)
        if self.saved_transition != self.transition_number and self.game.ctx.artifact_dir and (diagnostic is None or diagnostic.get("screenshots")):
            name = f"{self.game.ctx.run_id}_hunter_{self.capture_id}_{self.transition_number}.png"
            (self.game.ctx.artifact_dir / name).write_bytes(frame.data)
            self.transition_artifacts.append(name)
            self.saved_transition = self.transition_number
        hud = self.hud
        alive = (hud is not None and (hud.health_ratio or 0) > 0
                 and 0 <= frame.captured_at - hud.observed_at < .9)
        missing = self.encounter.missing_since
        relaxed = missing is not None and frame.captured_at - missing >= HUNTER_RELAX_SECONDS
        in_arena = bool(alive and not self.weekly and (relaxed or hud.active_slot is None)
                        and hunter_arena_visible(frame))
        # During the end animation more than one party border may be lit. A
        # visible party and its living health bar still support drop verification.
        living_hud = alive and (hud.active_slot is not None
                                or (in_arena and len(hud.party_usable) == 4
                                    and all(slot is True for slot in hud.party_usable)))
        if living_hud and interaction_key_visible(frame):
            if await read_reward_prompt(self.game):
                return frame.captured_at, "containment_interaction"
        image_start = time.perf_counter()
        if getattr(self, "weekly", False):
            from cloud_nte.game.modules.stamina.weekly_reward import locate_reward
            marker = await asyncio.to_thread(locate_reward, frame)
        elif living_hud and relaxed and in_arena:
            marker = await verified_relaxed_drop(self.game, frame)
        else:
            marker = await asyncio.to_thread(reward_waypoint, frame)
        self.end_image_checks += 1
        self.end_image_ms.append((time.perf_counter() - image_start) * 1000)
        if marker and living_hud:
            if relaxed and in_arena:
                self.game.hunter_drop_hint = time.monotonic()
            # An unobscured, living party HUD plus a separate drop glyph does
            # not need text recognition. Missing/stale HUD keeps defeat and
            # overlay OCR checks. The caller still checks fresh Boss frames and
            # requires two separated end observations before reporting a clear.
            self.end_ocr_skipped += 1
            return frame.captured_at, "boss_reward_waypoint"
        roi = tuple(
            int(v)
            for v in (
                0.2 * frame.width,
                0.1 * frame.height,
                0.71 * frame.width,
                0.68 * frame.height,
            )
        )
        self.ocr_calls += 1
        self.ocr_task = asyncio.create_task(
            asyncio.to_thread(self.game.vision.text, frame.pixels, roi)
        )
        result = await asyncio.shield(self.ocr_task)
        hits = [
            TextHit(
                text,
                score,
                (np.mean(np.array(box)[:, 0]) + roi[0]) / frame.width,
                (np.mean(np.array(box)[:, 1]) + roi[1]) / frame.height,
                0,
                0,
            )
            for text, score, box in zip(result["texts"], result["scores"], result["boxes"])
        ]
        # With no reliable living HUD, a background glyph must not override an
        # unknown selection/defeat overlay. Keep waiting for explicit text or a
        # fresh unobscured frame rather than declaring success underneath it.
        if not self.weekly and _revive_cancel(hits):
            # OCR ran asynchronously. Stop combat first; only a new capture
            # after inputs have been released can authorize a cancel click.
            raise TaskError("combat_party_down", "已识别使用复活道具弹窗，停止追猎排轴")
        return frame.captured_at, end_signal(hits)

    async def _status(self):
        try:
            while True:
                try:
                    await asyncio.wait_for(self.request.wait(), timeout=2)
                except TimeoutError:
                    pass
                self.request.clear()
                tiles = self.latest
                if tiles is None:
                    await asyncio.sleep(0.1)
                    continue
                if self.matches(tiles):
                    self.progress = (0, 1)
                    continue
                self.gate = False
                if (self.hud is not None and self.hud.active_slot is None
                        and time.monotonic() - getattr(self, "ultimate_sent_at", 0) < 4):
                    await asyncio.sleep(.12)
                    continue
                # Entry/stage animations can change the name's shape. OCR runs
                # only on a mismatch with a visible health bar, never per frame.
                if await self.verify_plate(tiles) and self.matches(self.latest):
                    self.progress = (0, 1)
                    await asyncio.sleep(0.5)
                    continue
                # Losing a bar can be disengagement or an overlay. Require a
                # separate reward signal before reporting a defeated Boss.
                frame_id, signal = await self.read_end()
                if signal == "defeat":
                    raise TaskError("combat_defeat", "追猎队伍已倒下，停止排轴")
                # OCR may span a stage transition. A newly returned bar always
                # invalidates the old result candidate before any clear signal.
                latest = self.latest
                if latest is not None and (
                    self.matches(latest) or (health_fill(latest.tile("hunter_header")) or 0) > 0.01
                ):
                    signal = None
                if self.encounter.confirm_end(signal, frame_id, time.monotonic()):
                    self.progress, self.outcome = (1, 1), "cleared"
                    self.game.ctx.emit(
                        {
                            "type": "combat_event",
                            "message": "独立画面凭据确认战斗结束，尚未确认奖励到账",
                            "details": {"kind": "encounter_cleared", **self.encounter.report()},
                        }
                    )
                    return
                missing = self.encounter.missing_since
                if (not self.weekly and not signal and missing is not None
                        and time.monotonic() - missing >= HUNTER_RELAX_SECONDS
                        and self.scanned_transition != missing
                        and time.monotonic() - getattr(self, "ultimate_sent_at", 0) > 4
                        and self.hud and self.hud.active_slot and (self.hud.health_ratio or 0) > 0):
                    self.scanned_transition = missing
                    self.game.ctx.log("角色界面已恢复，Boss 血条仍未出现，正在查找收容掉落")
                    if await scan_arena_drop(self.game, lambda: self.encounter.missing_since == missing
                                             and not self.gate, relaxed=True):
                        self.game.ctx.log("当前画面已见收容候选，立即复核清场凭据")
                        self.request.set()
                if self.encounter.timed_out(time.monotonic()):
                    await self.game.capture_evidence("hunter_result_unconfirmed")
                    raise TaskError(
                        "hunter_result_unconfirmed",
                        "等待阶段转换后仍未确认 Boss 或结束凭据，已停止输入",
                        details={
                            "minimum_boss_health": self.minimum_health,
                            "plate_refreshes": self.plate_refreshes,
                            "encounter": self.encounter.report(),
                            "transition_artifacts": self.transition_artifacts,
                        },
                    )
                await asyncio.sleep(0.5)
        except Exception as error:
            self.error = error


async def fight_hunter(game, target_name, config, *, observer=None):
    from cloud_nte.game.combat.continuous_combat import fight

    observer = observer or HunterObserver(game, target_name)
    try:
        return await fight(
            game,
            config,
            evidence_prefix="hunter_combat",
            progress_reader=observer.read_encounter,
            advance=False,
            observer=observer,
        )
    except TaskError as error:
        if error.code == "combat_party_down":
            await game.browser.input.release()
            await _cancel_revive(game, fresh=True)
        raise


def rider_portal_hint(frame):
    """Stop on the named portal strip even while its F key is translucent."""
    pixels = getattr(frame, "pixels", None)
    if pixels is None:
        return False
    h, w = pixels.shape[:2]
    strip = pixels[round(.515 * h):round(.567 * h), round(.606 * w):round(.73 * w)]
    if not strip.size:
        return False
    hue, saturation, value = cv2.split(cv2.cvtColor(strip, cv2.COLOR_BGR2HSV))
    pink = (157 <= hue) & (hue <= 177) & (saturation >= 40) & (value >= 68)
    return np.count_nonzero(pink.mean(axis=1) >= .58) >= max(3, round(.008 * h))


async def enter_hunter_portal(game, observer, info, *, diagnostic, approach_keys=()):
    from cloud_nte.game.common.navigation import (
        ENTRY_TITLE_REGION,
        _find_interaction,
        mark_stamina_probe,
    )
    from cloud_nte.game.modules.stamina.reward_navigation import reverse_reward_step

    await game.browser.input.release()
    target_name = info["target_name"]
    labels = target_labels(target_name)
    lookup = labels if len(labels) > 1 else target_name

    async def read_portal_prompt():
        if target_name == "无首铁驭":
            hit = await game.find(lookup, (.60, .51, .16, .08), fresh=True, score=.85)
            return hit or await _find_interaction(game, lookup, fresh=False)
        return await _find_interaction(game, lookup)

    for attempt in range(3):
        if attempt:
            await asyncio.sleep(.2)
        interaction = await read_portal_prompt()
        if not interaction and target_name == "囿巢鸟" and interaction_key_visible(await game.frame(fresh=True)):
            interaction = await game.find(lookup, (.5625, .407, .318, .272), score=.77)
        named = interaction and normalized_text(interaction.text) in labels
        if target_name == "无首铁驭" and (named or approach_keys):
            frame = await game.frame(fresh=True)
            for _ in range(2):
                if interaction_key_visible(frame) or not named or not rider_portal_hint(frame):
                    break
                frame = await game.frame(fresh=True)
            if not interaction_key_visible(frame):
                await game.capture_evidence("hunter_portal_prompt_lost", frame=frame)
                if not approach_keys or attempt == 2 or not await game.map_ready():
                    raise TaskError("hunter_entry_prompt_lost", "无首铁驭交互已消失，未发送 F")
                game.ctx.log("无首铁驭交互在松键后消失，沿来路短退一次并核对")
                await reverse_reward_step(game, approach_keys, .35)
                approach_keys = ()
                continue
        if named:
            break
    else:
        raise TaskError("hunter_entry_prompt_unconfirmed", "已松键，追猎入口名称待重新确认")
    game.ctx.log(f"已停在{info['target_name']}交互处，打开追猎入口")
    mark_stamina_probe(game, "entry_interaction")
    await game.press("f", settle=.7)
    retried = False
    for attempt in range(5):
        if await observer.read_encounter(game):
            return False
        if hunter_arena_visible(await game.frame(fresh=True)):
            return True
        title = await game.find(["异象追猎", "异象界域"], (0, 0, .25, .12), fresh=True, score=.85)
        if title:
            if not await game.find(lookup, ENTRY_TITLE_REGION):
                await game.click_text(lookup, (0, .11, .17, .70), timeout=5)
            await game.wait_text(lookup, ENTRY_TITLE_REGION, timeout=5)
            if diagnostic:
                raise TaskError("hunter_entry_choice_verified", "已核对具名追猎选关，停在进入前")
            await game.wait_text("本性像素消耗", (.68, .82, .20, .06), timeout=5)
            from cloud_nte.game.common.navigation import read_entry_costs
            if await read_entry_costs(game, score=.85) != [60]:
                raise TaskError("hunter_cost_unconfirmed", "追猎选关的单次费用未确认")
            await game.click_text("进入", (.66, .87, .28, .08), timeout=5)
            break
        if attempt >= 2 and not retried and interaction_key_visible(await game.frame(fresh=True)):
            prompt = await read_portal_prompt()
            if prompt and normalized_text(prompt.text) in labels:
                if target_name != "无首铁驭" or interaction_key_visible(await game.frame(fresh=True)):
                    retried = True
                    await game.press("f", settle=.7)
        await asyncio.sleep(.35)
    for _ in range(12):
        if await observer.read_encounter(game):
            return False
        if hunter_arena_visible(await game.frame(fresh=True)):
            return True
        await asyncio.sleep(.35)
    raise TaskError("hunter_entry_unconfirmed", "已发送追猎入口按键，尚未确认具名关卡或 Boss")


async def approach_hunter(game, observer, info, *, diagnostic):
    from cloud_nte.game.common.navigation import climbing_visible
    from cloud_nte.game.modules.overworld.overworld_field import field_hud, release_wall
    from cloud_nte.game.modules.overworld.overworld_navigation import reference
    from cloud_nte.game.modules.stamina.treasure import interaction_key_visible

    if await observer.read_encounter(game):
        game.ctx.log("已确认目标 Boss 名称与血条，开始自动排轴")
        return
    if interaction_key_visible(await game.frame(fresh=True)):
        return await enter_hunter_portal(game, observer, info, diagnostic=diagnostic)

    # OK-NTE's AnomalyHunter uses one camera reset and a target-specific route.
    target = info["target_name"]
    if not await game.map_ready():
        raise TaskError("hunter_entry_unknown", "未确认追猎传送后的大世界画面")
    direction = "s" if target == "斑蝶" else "w"
    diagonal = target == "无首铁驭"
    route = "W 后接 W+D" if diagonal else direction.upper()
    if target == "塞润尼缇":
        game.ctx.log("塞润尼缇入口：沿传送朝向按住 W，看到交互即松键")
    else:
        game.ctx.log(f"{target}入口：中键回正，查看交互，再沿 {route} 接近")
        await game.tap(.5, .5, button="middle", settle=.35)
        if interaction_key_visible(await game.frame(fresh=True)):
            return await enter_hunter_portal(game, observer, info, diagnostic=diagnostic)
        if await observer.read_encounter(game):
            return
    controls = game.browser.input
    started = time.monotonic()
    next_map_check = started + 1.0
    async with AsyncExitStack() as moving:
        hold = await moving.enter_async_context(DirectionHold(controls, direction))
        strafe = await moving.enter_async_context(DirectionHold(controls, "d")) if diagonal else None
        while hold.moved < 8.5 and time.monotonic() - started < 15:
            await game.checkpoint()
            lease = min(1.2, max(0.08, 8.5 - hold.moved))
            near_rider = diagonal and hold.moved >= 2.4
            if near_rider:
                lease = min(.42, lease)
            await hold.renew(lease)
            if strafe and hold.moved >= .5:
                await strafe.renew(lease)
            await asyncio.sleep(min(.12 if near_rider else .18, lease))
            frame = await game.frame(fresh=True)
            now = time.monotonic()
            if now - getattr(game, "last_progress", now) > 1.5:
                raise TaskError("video_stalled", "追猎接近时没有新解码帧，已松开方向键")
            keycap = interaction_key_visible(frame)
            rider_strip = near_rider and not keycap and rider_portal_hint(frame)
            prompt = keycap or rider_strip
            climbing = not prompt and climbing_visible(frame)
            if prompt or climbing:
                approach_keys = (direction, "d") if strafe and strafe.moved else (direction,)
                await moving.aclose()
                if climbing:
                    await release_wall(game)
                if rider_strip:
                    game.ctx.log("无首铁驭入口提示条已出现，松键复核关卡名和 F 键")
                return await enter_hunter_portal(game, observer, info, diagnostic=diagnostic,
                                                 approach_keys=approach_keys if prompt else ())
            pixels = reference(frame) if diagonal and getattr(frame, "pixels", None) is not None else None
            may_have_boss = (pixels is None or (health_fill(pixels[20:105, 580:1340]) or 0) > .01)
            if may_have_boss and await observer.read_encounter(game):
                await moving.aclose()
                game.ctx.log("已确认目标 Boss 名称与血条，开始自动排轴")
                return
            if time.monotonic() >= next_map_check:
                if (pixels is None or not field_hud(pixels)) and not await game.map_ready():
                    raise TaskError("hunter_entry_unknown", "接近 Boss 时大世界状态不明，停止移动")
                next_map_check = time.monotonic() + 1.0

    if target != "塞润尼缇" and await game.map_ready():
        # The walk is over. A small look to each side can expose an occluded
        # portal without resuming movement or repeating the fixed route.
        for dx in (80, -160, 80):
            await game.checkpoint()
            await controls.move_relative(dx, 0)
            await asyncio.sleep(.22)
            if interaction_key_visible(await game.frame(fresh=True)):
                return await enter_hunter_portal(game, observer, info, diagnostic=diagnostic)
            if await observer.read_encounter(game):
                return
    raise TaskError("hunter_entry_timeout", "未在有限接近范围内确认目标 Boss")


async def existing_drop(game, info, *, open_reward):
    consecutive = 0
    observed = False
    prior = None
    for _ in range(3):
        frame = await game.frame(fresh=True)
        frame_id = getattr(game, "last_video", None) or frame.captured_at
        if frame_id == prior:
            continue
        prior = frame_id
        drop = await asyncio.to_thread(reward_waypoint, frame)
        if not drop and interaction_key_visible(frame):
            drop = await read_reward_prompt(game)
        if drop:
            consecutive += 1
            observed = True
            if consecutive >= 2:
                game.ctx.log("发现现存掉落，优先核对收容，不重复开战")
                receipt = {
                    "diagnostic_only": True, "reward_verified": False,
                    "combat": {"skipped": True, "reason": "existing_drop"}, "entry": info,
                }
                if open_reward:
                    from cloud_nte.game.modules.stamina.hunter_rewards import inspect_reward

                    receipt["interaction"] = await inspect_reward(game, in_arena=info.get("hunter_arena_entered", False))
                return receipt
        else:
            consecutive = 0
    if observed:
        raise TaskError("hunter_drop_uncertain", "观察到疑似旧掉落，未连续确认，停止开战")
    return None


async def search_existing_drop(game, info, *, open_reward):
    """Check the spawn view first, then look to either side before starting a new fight."""
    from cloud_nte.game.common.targets import turn

    receipt = await existing_drop(game, info, open_reward=open_reward)
    if receipt or not hasattr(game.browser.input, "move_relative"):
        return receipt
    frame = await game.frame(fresh=True)
    if interaction_key_visible(frame) or not (hunter_arena_visible(frame) or await game.map_ready()):
        return None
    # A bounded scan, ending at the original bearing for the target's entry walk.
    for dx, bursts in ((-120, 3), (120, 6), (-120, 3)):
        await turn(game, dx, bursts=bursts)
        receipt = await existing_drop(game, info, open_reward=open_reward)
        if receipt:
            return receipt
    return None


async def approach_arena_boss(game, observer):
    arena_missing = object()

    async def probe(frame):
        now = time.monotonic()
        if now - getattr(game, "last_progress", now) > 1.5:
            raise TaskError("video_stalled", "追猎场地没有新解码帧，已松开方向键")
        if not hunter_arena_visible(frame):
            return arena_missing
        return await observer.read_encounter(game)

    game.ctx.log("已进入追猎场地，持续向前到具名 Boss 血条出现")
    result = await hold_forward_until(game, probe, max_seconds=4.5, lease_seconds=.85)
    if result.value is arena_missing:
        # The movement lease has ended. Recheck a transition frame at rest.
        await asyncio.sleep(.25)
        if not hunter_arena_visible(await game.frame(fresh=True)):
            raise TaskError("hunter_arena_unconfirmed", "追猎场地画面发生变化，已停止接敌")
        remaining = 4.5 - result.moved
        if remaining > 0:
            result = await hold_forward_until(game, probe, max_seconds=remaining, lease_seconds=.85)
            if result.value is arena_missing:
                raise TaskError("hunter_arena_unconfirmed", "追猎场地画面再次变化，已停止接敌")
    if result.status != "matched" or result.value is arena_missing:
        # A fresh nameplate can appear as the final forward lease ends.
        # Wait for the entrance animation at rest before deciding to leave.
        deadline = time.monotonic() + 2.5
        for attempt in range(4):
            if attempt:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                await asyncio.sleep(min(.32, remaining))
            frame = await game.frame(fresh=True)
            if not hunter_arena_visible(frame):
                break
            if await observer.read_encounter(game):
                game.ctx.log("接敌移动结束后已松键，新画面确认具名 Boss 血条")
                return
        raise TaskError("hunter_arena_boss_unconfirmed", "已进入场地，未确认目标 Boss 血条")


async def _switch_for_exit(game, frame, attempted):
    from cloud_nte.game.combat.combat_hud import (
        BOTTOM,
        parse_health,
        portrait_state,
        reference_frame,
    )

    hp, _ = parse_health(await game.texts(BOTTOM))
    blocked = await game.find("暂时无法使用该功能", (.2, .1, .6, .6), contains=True)
    if hp != 0 and not blocked:
        return False
    active, usable, _ = portrait_state(reference_frame(frame.pixels))
    for slot, alive in enumerate(usable, 1):
        if alive is True and slot != active and slot not in attempted:
            attempted.add(slot)
            await game.press(str(slot), settle=.65)
            return True
    return False


async def leave_hunter_arena(game):
    """Only confirm the dedicated exit, never navigate the map from an arena."""
    controls = game.browser.input
    await controls.release()
    dialog = ExitDialog()
    deadline = time.monotonic() + 55
    attempted = set()
    clicked_at = None
    escaped = False
    while time.monotonic() < deadline:
        if await dialog.observe(game):
            await asyncio.sleep(.45)
            continue
        frame = game.current
        # The modal can hide both the exit arrow and the HP bar. Check the
        # same fresh capture before treating it as a world or sending Escape.
        if not dialog.clicks and await _cancel_revive(game):
            escaped, clicked_at = False, None
            continue
        if not hunter_arena_visible(frame):
            if await game.map_ready():
                return
        elif not dialog.clicks:
            if await _switch_for_exit(game, frame, attempted):
                escaped = False
                # Recheck the HUD after switching before sending Escape.
                clicked_at = time.monotonic() - 5
                continue
            if clicked_at is None:
                await controls.key_down("Alt")
                try:
                    await game.tap(74 / 1920, 49 / 1080)
                finally:
                    await controls.key_up("Alt")
                clicked_at = time.monotonic()
            elif not escaped and time.monotonic() - clicked_at >= 5:
                await game.press("Escape", settle=.45)
                escaped = True
        await asyncio.sleep(.45)
    raise TaskError("hunter_arena_exit_unconfirmed", "未确认已离开追猎场地")


async def combat_probe(game, target, config, *, open_reward=False, ledger=None, team_slot=None, full_entry=False):
    """A bounded, no-claim diagnostic; production farming is enabled separately."""
    from cloud_nte.game.combat.automatic_combat import prepare
    from cloud_nte.game.common.navigation import goto_domain, mark_stamina_probe
    from cloud_nte.game.common.recovery import RECOVERABLE, recover_before_combat, revive_party
    from cloud_nte.game.modules.stamina.catalog import target_info

    if target.category != "hunter" or not target_info(target):
        raise ValueError("追猎诊断需要目录中已具名的追猎目标")
    if config.mode != "automatic":
        raise ValueError("The hunter diagnostic currently requires automatic combat")
    await prepare(game, config, force=True, team_slot=team_slot)
    info = await goto_domain(game, target, ledger=ledger)
    if info is None:
        raise TaskError("stamina_budget", "体力或预算不足，未前往追猎", details={"before_travel": True})
    if info["reward_cost"] != 60:
        raise TaskError("hunter_cost_unconfirmed", "追猎入口未确认单次 60 体力，未进入战斗")
    if ledger is not None and ledger.current_stamina is None:
        ledger.observe(info["stamina"], info.get("capacity"))
    if ledger is not None and not ledger.affordable(info["stamina"], 60):
        raise TaskError("stamina_budget", "体力或预算不足，未开始追猎战斗")
    await recover_before_combat(game, target, info, config)
    observer = HunterObserver(game, info["target_name"])
    try:
        # A previous interrupted run can leave an unclaimed drop. Inspect it
        # before engaging; a new kill is not a prerequisite for claiming it.
        # Preserve Serenity's teleport bearing before the fixed entrance route.
        lookup = existing_drop if info["target_name"] == "塞润尼缇" else search_existing_drop
        receipt = await lookup(game, info, open_reward=open_reward)
        if receipt:
            return receipt
        controls = game.browser.input
        if hasattr(controls, "key_down") and hasattr(controls, "key_up"):
            entered_arena = await approach_hunter(game, observer, info, diagnostic=ledger is None and not full_entry)
            if entered_arena:
                info["hunter_arena_entered"] = True
                receipt = await search_existing_drop(game, info, open_reward=open_reward)
                if receipt:
                    return receipt
                await approach_arena_boss(game, observer)
        else:
            for index in range(28):
                if await observer.read_encounter(game):
                    game.ctx.log("已确认目标 Boss 名称与血条，开始自动排轴")
                    break
                if index % 4 == 0 and not await game.map_ready():
                    raise TaskError("hunter_entry_unknown", "接近 Boss 时大世界状态不明，停止移动")
                await game.checkpoint()
                await controls.hold("w", 0.25)
                game.current = None
                await asyncio.sleep(0.15)
            else:
                raise TaskError("hunter_entry_timeout", "未在有限接近范围内确认目标 Boss")
        try:
            mark_stamina_probe(game, "combat_started")
            result = await fight_hunter(game, info["target_name"], config, observer=observer)
        except TaskError as error:
            if (error.code in RECOVERABLE and config.revive_by_teleport
                    and not info.get("hunter_arena_entered")
                    and not hunter_arena_visible(await game.frame(fresh=True))):
                try:
                    error.details["recovery"] = await revive_party(game, target, info)
                except TaskError as recovery_error:
                    recovery_error.details["combat"] = error.details.get("combat", {})
                    recovery_error.details["original_code"] = error.code
                    raise
            raise
        if result.get("cleared"):
            mark_stamina_probe(game, "combat_confirmed")
        receipt = {
            "diagnostic_only": True,
            "reward_verified": False,
            "combat": result,
            "entry": info,
        }
        if open_reward:
            from cloud_nte.game.modules.stamina.hunter_rewards import inspect_reward

            receipt["interaction"] = await inspect_reward(game, in_arena=info.get("hunter_arena_entered", False))
        return receipt
    except TaskError as error:
        if info.get("hunter_arena_entered"):
            error.details["hunter_arena_entered"] = True
        raise
    finally:
        await game.browser.input.release()
        await observer.close()
