"""Overworld enemy bars gate the existing party rotation. Pickups are read separately."""

import asyncio
import re
import time
from collections import deque

import cv2
import numpy as np

from cloud_nte.game.combat.combat_capture import VideoTileSource
from cloud_nte.game.combat.combat_hud import observe_fast
from cloud_nte.game.combat.combat_observer import CombatObserver
from cloud_nte.game.combat.continuous_combat import fight
from cloud_nte.game.combat.rotation import (
    E_REPEAT_SECONDS,
    E_SETTLE_SECONDS,
    Decision,
    RotationPlanner,
    reaction_neighbors,
)
from cloud_nte.game.common.targets import turn
from cloud_nte.game.common.visual import TextHit
from cloud_nte.game.modules.overworld.overworld_field import (
    CONTROLS,
    MINIMAP,
    CameraSweep,
    WalkMotion,
    climbing,
)
from cloud_nte.game.modules.overworld.overworld_navigation import template
from cloud_nte.game.modules.overworld.overworld_progress import loot_rows
from cloud_nte.runtime.browser import TaskError

SCENE = (0, 74, 1920, 826, 960, 413)
# The anchored "获得道具" label sits above the first reward (including coins).
PICKUPS = (0, 448, 420, 345)


class FieldRotation(RotationPlanner):
    """In-place E, basic attacks and an aerial attack, then the next available teammate."""

    def __post_init__(self):
        super().__post_init__()
        self.basics = self.rounds = 0
        self.visited_slots = set()

    def decide(self, hud, now):
        slot = hud.active_slot
        if slot not in self.slots or not (hud.health_ratio or 0):
            return Decision("wait", "", "等待队伍界面")
        self.observe_elements(getattr(hud, "elements", ()))
        if getattr(hud, "cycle_full", None) is False:
            self.reaction_latched = False
        if self.active != slot:
            self.confirm_handoff(slot)
            if self.active is not None:
                self.slots[self.active].last_left = now
            self.active, self.entered_at = slot, now
            self.basics = 0
            self.served.clear()
            self.pending_switch = None
            self.visited_slots.add(slot)
            if self.visited_slots.issuperset(self.slots):
                self.rounds += 1
                self.visited_slots.clear()
        attack = Decision("attack", "attack", "原地普攻", slot)
        if self.pending_switch:
            if now - self.switch_sent_at < .95:
                return attack
            self.switch_blocked_until[self.pending_switch] = now + 1.5
            self.pending_switch = None
        state = self.slots[slot]
        state.last_seen = now
        if now - state.last_e < max(E_SETTLE_SECONDS, state.profile.e_settle_seconds):
            return Decision("wait", "", "等待 E 动作结束")
        for key, reading in (("e", hud.skill), ("q", hud.ultimate)):
            cooldown = getattr(reading, "cooldown", None)
            expected = now
            if not reading.ready:
                expected = now + cooldown if cooldown is not None else float("inf")
            if key == "e":
                state.next_e = expected
            else:
                state.next_q = expected
        usable = [s for s in self.slots if hud.party_usable[s-1] is True
                  and (not hud.switch_ready or hud.switch_ready[s-1] is True)
                  and now >= self.switch_blocked_until.get(s, 0)]
        partners = self.reaction_partners(hud)
        candidates = self.available_partners(partners, usable, now)
        if candidates:
            target = self.rank_reaction(hud, candidates, now)
            return Decision("switch", str(target), "环合已满，切入可触发反应的队友", target, cause="reaction")
        profile = self.slots[slot].profile
        if "e" not in self.served and hud.skill.ready and now - state.last_e >= E_REPEAT_SECONDS:
            return Decision("skill", "e", f"{self.names[slot-1]} E，接普攻", slot, profile.e_hold_seconds)
        if self.basics >= 1 and "q" not in self.served and hud.ultimate.ready and "q" not in profile.mechanics and now >= state.q_lock:
            return Decision("skill", "q", f"{self.names[slot-1]} Q，接普攻", slot, profile.q_hold_seconds)
        if self.basics == 2:
            return Decision("jump_attack", "Space", "原地跳起接普攻", slot)
        if self.basics >= 3:
            neighbors = reaction_neighbors(self.elements, slot)
            if any(hud.party_usable[s-1] is True for s in partners):
                return attack
            candidates = [s for s in usable if s != slot]
            if candidates:
                target = min(candidates, key=lambda s: (
                    s in self.visited_slots, s not in neighbors, (s - slot) % len(self.slots),
                ))
                return Decision("switch", str(target), f"轮换至{self.names[target-1]}", target)
        return attack

    def sent(self, decision, now):
        if decision.kind in {"attack", "jump_attack"}:
            self.basics += 1
        elif decision.kind == "skill":
            self.served.add(decision.key)
            state = self.slots[decision.slot]
            if decision.key == "q":
                state.q_lock = now + state.profile.ultimate_lock_seconds
                state.next_q = float("inf")
            else:
                state.last_e = now
                state.next_e = now + state.profile.cooldown_recheck_seconds
        elif decision.kind == "switch":
            super().sent(decision, now)


def enemy_anchor(scene, *, require_health_track=False):
    # Read the level tag over its health-track backing even when only a few
    # red pixels remain, or a purple shield covers most of the red fill.
    gray = cv2.cvtColor(scene, cv2.COLOR_BGR2GRAY)
    light = ((np.min(scene, axis=2) > 143) * 255).astype(np.uint8)
    scores = cv2.matchTemplate(light, template("level"), cv2.TM_CCOEFF_NORMED)
    targets = []
    for y, x in zip(*np.where(scores >= .65)):
        track = gray[y+14:y+23, max(0,x-6):x+44]
        if track.size and np.max(np.sum(track < 83, axis=1)) >= 33:
            targets.append((x + 12) / scene.shape[1])
    if targets:
        return min(targets, key=lambda point: abs(point - .5))
    if not require_health_track:
        hostile = cv2.resize(template("hostile"), (18, 18))
        scores = cv2.matchTemplate(gray, hostile, cv2.TM_CCOEFF_NORMED)
        for y, x in zip(*np.where(scores >= .70)):
            b, g, r = cv2.split(scene[y:y+18, x:x+18].astype(np.int16))
            if np.mean((r > 170) & (g < r-12) & (b >= g-8) & (b < r+5) & (g > 68)) > .26:
                return (x+9) / scene.shape[1]
    b, g, r = cv2.split(scene)
    mask = ((r > 175) & (g >= 18) & (g < 92) & (b >= 15) & (b < 110)).astype(np.uint8)
    components, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    segments = []
    for component in components:
        x, y, w, h = cv2.boundingRect(component)
        if not (8 <= w <= 95 and 1 <= h <= 6 and w >= h*3 and np.mean(mask[y:y+h, x:x+w]) >= .68):
            continue
        if not require_health_track and w >= 22 and h >= 2:
            return (x+w/2) / scene.shape[1]
        segments.append((x, y, w, h))
    # Thin health bars have regular dark divisions. Video compression can
    # shrink each red span to nine pixels, but preserves the adjacent spans.
    for x, y, w, h in segments:
        for xx, yy, ww, hh in segments:
            gap = xx - (x + w)
            if not (0 < gap < 13 and abs((yy+hh/2)-(y+h/2)) < 1.6):
                continue
            if require_health_track:
                base = max(y + h, yy + hh)
                backing = gray[base:base+2, x:xx+ww]
                if gap > 8 or max(w, ww) > 2 * min(w, ww) or not backing.size or np.mean(backing < 83) < .80:
                    continue
            return (x+w/2) / scene.shape[1]
    return None


def enemies(scene):
    return enemy_anchor(scene) is not None


async def watch_walk(game, movement):
    """Observe passively while the direction stays held, release before handing off."""
    source = VideoTileSource(game)
    source.jpeg = True
    source.set_extra_regions({"field": SCENE, "controls": CONTROLS, "mini": MINIMAP})
    motion = WalkMotion()
    seen = 0
    latest = time.monotonic()
    try:
        while True:
            tiles = await source.capture()
            if tiles:
                latest = time.monotonic()
                if climbing(tiles.tile("controls")):
                    return "climbing"
                anchor = enemy_anchor(tiles.tile("field"))
                seen = seen + 1 if anchor is not None else 0
                if seen >= 2:
                    game.overworld_target_x = anchor
                    return True
                if not seen and not movement.done() and motion.blocked(tiles):
                    return "blocked"
            elif time.monotonic() - latest > 3:
                raise TaskError("video_stalled", "锄地移动期间画面停止更新")
            if movement.done() and not seen:
                await movement
                return False
            await asyncio.sleep(.16)
    finally:
        await source.close()


async def calm_field(game):
    """Keep a navigation stop in the field only with a healthy, stable world HUD."""
    source = VideoTileSource(game)
    source.jpeg = True
    source.set_extra_regions({"field": SCENE})
    try:
        async with asyncio.timeout(8):
            first_hp = None
            for _ in range(6):
                tiles = await source.capture()
                if tiles is None or enemies(tiles.tile("field")):
                    return False
                hud = observe_fast(tiles)
                if not hud.active_slot or not (hud.health_ratio or 0):
                    return False
                if first_hp is None:
                    first_hp = hud.health_ratio
                if hud.health_ratio < first_hp - .015:
                    return False
                await asyncio.sleep(.42)
            return True
    except (TaskError, TimeoutError):
        return False
    finally:
        await source.close()


def wanted_banner(text):
    # The wanted tutorial overlaps the left edge of the pickup panel.
    label = "".join(text.split())
    return any(part in label for part in ("通缉教学", "查看通", "按下查看", "通缉状态", "部分行为被限制"))


def pickup_text(result, *, continuation=False, crop=None):
    header_y = None
    lines = []
    for name, score, box in zip(result["texts"], result["scores"], result["boxes"]):
        points = np.asarray(box)
        x, y = points.mean(axis=0)
        heading = re.search(r"获[得取](?:的)?(?:道具|物品)", name)
        if x < 85 and y < 62 and score >= .76 and (heading or name.endswith("得道具")):
            header_y = y
        elif points[:, 0].min() >= 42 and x < 365:
            if crop is not None and re.search(r"[×xX＊*]\s*\d+\s*$", name):
                # Red enemy direction markers can cover just the last digit
                # (48 → 4). Keep the name until an unobscured line arrives.
                end = int(points[:, 0].max())
                row = crop[max(0,int(y)-13):int(y)+14, max(0,end-14):end+22]
                if row.size:
                    b,g,r = cv2.split(row.astype(np.int16))
                    pink = (r>177) & (g>75) & (r-g>27) & (b-g>2) & (r-b>5)
                    if pink.sum() > 42:
                        name = re.sub(r"([×xX＊*])\s*\d+\s*$", r"\1?", name)
            lines.append(TextHit(name, score, x/1920, y/1080, 0, 0))
    if header_y is None and not continuation:
        return None
    rows = loot_rows([h for h in lines if h.y*1080 > (header_y or 0) + 12])
    # Filter after joining fragments so split OCR boxes cannot bypass the check.
    rows = [row for row in rows if not wanted_banner(row[0])]
    # The title fades earlier than the remaining item rows. A continuation
    # still needs an explicit quantity, so unrelated HUD captions cannot extend it.
    if header_y is None and not any(count is not None for _, count in rows):
        return None
    return rows


def loot_heading(crop):
    title = (np.min(crop[:42, 12:110], axis=2) > 168).astype(np.uint8) * 255
    score = cv2.matchTemplate(title, template("loot_heading"), cv2.TM_CCOEFF_NORMED)
    return cv2.minMaxLoc(score)[1] >= .40


async def read_pickup_rows(crop, captured_at, last_receipt_at, read_pixels):
    """Return visible rows, an empty feed, or None during a brief flicker."""
    elapsed = captured_at - last_receipt_at
    if loot_heading(crop) or elapsed <= 3:
        rows = pickup_text(await read_pixels(crop), continuation=True, crop=crop)
        if rows:
            return rows
    return None if elapsed < 1.3 else []


class FieldObserver(CombatObserver):
    def __init__(self, game, feed, save):
        super().__init__(game, regions={"field": SCENE, "pickups": PICKUPS, "mini": MINIMAP})
        self.source.jpeg = True
        self.input_lock = asyncio.Lock()
        self.feed, self.save = feed, save
        self.last_seen = time.monotonic()
        # The walking observer handed off two consecutive, fresh hostile frames.
        self.saw_enemy = True
        self.quiet_since = None
        self.has_reward = False
        self.last_receipt_at = float("-inf")
        self.last_drop_frame = None
        self.last_hp = {}
        self.anchor = None
        self.sweep = None
        self.scan_started = 0.
        self.turn_frame = None
        self.pending_loot = deque(maxlen=16)
        self.next_loot_sample = self.last_title = float("-inf")
        self.next_turn = self.next_defeat_check = 0
        self.aim_direction = 1 if getattr(game, "overworld_target_x", .5) >= .5 else -1
        self.progress = (0, 1)

    def needs_reference(self):
        return False

    def matches(self, tiles):
        self.anchor = enemy_anchor(tiles.tile("field"))
        return self.anchor is not None

    def input_allowed(self, tiles, visible):
        if hasattr(tiles, "tile") and tiles.captured_at >= self.next_loot_sample:
            crop = tiles.tile("pickups")
            if loot_heading(crop):
                self.last_title = tiles.captured_at
            if tiles.captured_at - self.last_title < 5 or self.feed.current.get("feed"):
                self.pending_loot.append(tiles)
                self.next_loot_sample = tiles.captured_at + .27
        if self.hud and self.hud.active_slot and self.hud.health_ratio is not None:
            slot, hp = self.hud.active_slot, self.hud.health_ratio
            previous = self.last_hp.get(slot)
            if previous is not None and hp < previous - .02:
                self.quiet_since = None
                self.last_seen = tiles.captured_at
            self.last_hp[slot] = hp
        if visible:
            self.last_seen = tiles.captured_at
            self.saw_enemy = True
            self.quiet_since = None
            self.sweep = None
            self.turn_frame = None
        elif self.hud and self.hud.active_slot and (self.hud.health_ratio or 0) > 0:
            self.quiet_since = self.quiet_since or tiles.captured_at
            sweep = getattr(self, "sweep", None)
            if sweep and not sweep.complete and tiles.captured_at >= sweep.next_read:
                sweep.next_read = tiles.captured_at + .22
                sweep.observe(tiles.tile("mini"))
        else:
            self.quiet_since = None
        # Short basic inputs can span a brief camera occlusion during a skill.
        return visible or (self.saw_enemy and self.quiet_since is not None
                           and tiles.captured_at - self.last_seen <= 1.35)

    async def read_drops(self, tiles):
        if tiles.frame_id == self.last_drop_frame:
            return
        self.last_drop_frame = tiles.frame_id
        crop = tiles.tile("pickups")
        rows = await read_pickup_rows(crop, tiles.captured_at, self.last_receipt_at, self.read_pixels)
        if rows is None:
            return
        if rows:
            self.last_receipt_at = tiles.captured_at
        unread = len(self.feed.current["unread"])
        if self.feed.observe(rows, verified=bool(rows)):
            if self.feed.added or unread != len(self.feed.current["unread"]):
                self.has_reward = True
                ctx = self.game.ctx
                evidence = None
                if ctx.artifact_dir and (ctx.diagnostics is None or ctx.diagnostics.get("screenshots")):
                    candidate = f"{ctx.run_id}_overworld_loot_{time.time_ns()}.png"
                    if cv2.imwrite(str(ctx.artifact_dir / candidate), crop):
                        evidence = candidate
                receipts = self.feed.current.setdefault("receipts", [])
                for name, quantity in self.feed.added:
                    receipts.append({"name": name, "quantity": quantity, "run_id": ctx.run_id,
                                     "point": self.feed.current.get("active_point"), "evidence": evidence})
                if unread < len(self.feed.current["unread"]):
                    for name in self.feed.current["unread"][unread:]:
                        self.feed.current.setdefault("unread_receipts", []).append({
                            "name": name, "point": self.feed.current.get("active_point"),
                            "run_id": ctx.run_id, "evidence": evidence})
                if self.feed.added:
                    ctx.log("锄地实收：" + "、".join(f"{n} × {v}" for n, v in self.feed.added))
            await self.save()

    async def start(self):
        await super().start()
        self.tasks.append(asyncio.create_task(self._read_feed()))

    async def _read_feed(self):
        while True:
            if self.pending_loot:
                await self.read_drops(self.pending_loot.popleft())
            else:
                await asyncio.sleep(.08)

    async def _status(self):
        try:
            while True:
                tiles = self.latest
                if tiles is not None:
                    now = time.monotonic()
                    normal = (self.hud and self.hud.active_slot and (self.hud.health_ratio or 0) > 0)
                    if self.saw_enemy and not normal and now - self.last_seen > 2 and now >= self.next_defeat_check:
                        self.next_defeat_check = now + 2.5
                        if await self.game.find("复活", (.39,.71,.22,.12), fresh=True):
                            raise TaskError("combat_party_down", "已看到复活界面，本场保留待核对")
                    if (normal and self.saw_enemy and now >= self.next_turn
                            and not self.mechanic_adapter and not self.input_lock.locked()):
                        if self.anchor is not None and abs(self.anchor-.5) > .28:
                            self.aim_direction = 1 if self.anchor > .5 else -1
                            async with self.input_lock:
                                await turn(self.game, self.aim_direction * 95)
                            self.next_turn = now + .5
                        elif self.anchor is None and self.quiet_since and now - self.last_seen > 1.35:
                            frame = self.latest
                            if not self.sweep:
                                self.game.ctx.log("敌条离开画面，原地短扫，最多 3 秒")
                                self.sweep = CameraSweep(frame.tile("mini"), self.aim_direction)
                                self.scan_started = time.monotonic()
                            sweep = self.sweep
                            if not self.scan_done(time.monotonic()) and self.turn_frame != frame.frame_id:
                                self.turn_frame = frame.frame_id
                                async with self.input_lock:
                                    await sweep.step(self.game, lambda: self.sweep is sweep and not self.scan_done(time.monotonic()), short=True)
                                self.next_turn = time.monotonic() + .12
                    if self.ready_to_verify_exit(time.monotonic()):
                        if (self.scan_done(time.monotonic()) and self.latest and
                                self.latest.captured_at - self.last_seen > 3.5 and
                                not self.matches(self.latest)):
                            self.game.ctx.log("短扫结束，敌条持续消失，收取掉落")
                            self.progress, self.outcome = (1, 1), "cleared"
                            return
                await asyncio.sleep(.11 if time.monotonic() - self.last_receipt_at < 3.5 else .25)
        except Exception as exc:
            self.error = exc

    def scan_done(self, now):
        return self.sweep is not None and self.sweep.short_done(now-self.scan_started)

    def ready_to_verify_exit(self, now):
        return (self.saw_enemy and self.quiet_since is not None and
                now - max(self.quiet_since, self.last_seen) > 3.5)


async def fight_field(game, config, feed, save):
    async def on_encounter(_):
        # The caller has already observed two fresh enemy frames.
        return (0, 1)

    planner = FieldRotation(game.ctx.combat_party, config)
    while True:
        observer = FieldObserver(game, feed, save)
        result = await fight(game, config, evidence_prefix="overworld_fight", progress_reader=on_encounter,
                             advance=False, observer=observer, planner=planner)
        while observer.pending_loot:
            await observer.read_drops(observer.pending_loot.popleft())
        source = VideoTileSource(game)
        source.jpeg = True
        source.set_extra_regions({"pickups": PICKUPS, "field": SCENE})
        try:
            started = time.monotonic()
            seen = 0
            checked_pickup = False
            while True:
                await game.checkpoint()
                tiles = await source.capture()
                if tiles:
                    anchor = enemy_anchor(tiles.tile("field"))
                    seen = seen + 1 if anchor is not None else 0
                    if seen >= 2:
                        game.overworld_target_x = anchor
                        game.ctx.log("收尾时再次确认敌条，原地接续本场战斗")
                        break
                    if not seen:
                        await observer.read_drops(tiles)
                        if not checked_pickup:
                            checked_pickup = True
                            if await game.find(["拾取", "全部拾取"], (.57,.45,.24,.21), fresh=True):
                                await game.press("f", settle=.2)
                                started = time.monotonic()
                        if time.monotonic()-started > 1.1 and tiles.captured_at-observer.last_receipt_at > 2:
                            return result
                if time.monotonic() - started > 20:
                    raise TaskError("overworld_pickup_unconfirmed", "收尾画面尚未稳定，保留本场进度")
                await asyncio.sleep(.09)
        finally:
            await source.close()
