# SPDX-License-Identifier: GPL-3.0-only
"""Browser adaptation of OK-NTE AutoHeistTask at e684d80fbbc360fc6bde7a5d7747b209432a362a.

Input leases and fresh video observations bound recorded motion. Doors preserve
the recorded held directions and actors; combat runs only at upstream branches.
"""

import asyncio
import inspect
import json
import time
import traceback
from collections import deque
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np

from cloud_nte.browser import TaskError
from cloud_nte.game.combat_capture import VideoTileSource
from cloud_nte.game.combat_hud import portrait_state
from cloud_nte.game.visual import GameFrame

ASSETS = Path(__file__).parent / "heist_routes/assets"
# Only the regions consumed by route checks. Movement itself is unchanged.
HEIST_TILES = {
    **{f"slot{i+1}": (1740, y-55, 111, 111, i*111, 0)
       for i, y in enumerate((247, 380, 513, 646))},
    "floor": (0, 230, 365, 180, 444, 0),
    "interaction": (1020, 450, 480, 260, 0, 180),
    "exit": (270, 170, 350, 300, 480, 180),
    "health": (805, 1003, 315, 27, 0, 480),
    "mint_skill": (1634, 932, 86, 65, 350, 442),
}
HEIST_ATLAS = (830, 507)
SECOND_LIFT_SHIFT_SECONDS = 1.5
GALLERY_LASER_CHECKS = {"lg2_after_gallery_safes", "lg2_laser_room_entry"}


def route_pixels(tiles):
    pixels = np.zeros((1080, 1920, 3), np.uint8)
    for x, y, w, h, dx, dy in HEIST_TILES.values():
        pixels[y:y+h, x:x+w] = tiles[dy:dy+h, dx:dx+w]
    return pixels


class Timer:
    def __init__(self, timeout, **_):
        self.deadline = time.monotonic() + timeout

    def expired(self):
        return time.monotonic() >= self.deadline

    def remaining(self):
        return max(0, self.deadline - time.monotonic())

    def extend(self, seconds):
        self.deadline += seconds


class HeistVision:
    def __init__(self):
        self.metadata = json.loads((ASSETS / "manifest.json").read_text())
        self.templates = {name: cv2.imread(str(ASSETS / f"{name}.png"))
                          for name in self.metadata}
        self.rotations = {}
        self.force_open_label = cv2.imread(str(Path(__file__).parent / "assets/heist_force_open.png"),
                                           cv2.IMREAD_GRAYSCALE)
        self.lobby_destination_label = cv2.imread(
            str(Path(__file__).parent / "assets/heist_lobby_lg1_destination.png"), cv2.IMREAD_GRAYSCALE)
        self.lobby_open_label = cv2.imread(
            str(Path(__file__).parent / "assets/heist_lobby_open_label.png"), cv2.IMREAD_GRAYSCALE)
        self.lobby_security_jamb = cv2.imread(
            str(Path(__file__).parent / "assets/heist_lobby_security_jamb.png"), cv2.IMREAD_GRAYSCALE)
        self.desk_keyboard, self.desk_arch = (
            cv2.imread(str(Path(__file__).parent / f"assets/heist_lobby_desk_{name}.png"),
                       cv2.IMREAD_GRAYSCALE) for name in ("keyboard", "arch"))
        self.desk_monitor, self.desk_center_arch = (
            cv2.imread(str(Path(__file__).parent / f"assets/heist_lobby_desk_{name}.png"),
                       cv2.IMREAD_GRAYSCALE) for name in ("monitor", "center_arch"))
        self.desk_overhead, self.desk_chair = (
            cv2.imread(str(Path(__file__).parent / f"assets/heist_lobby_desk_{name}.png"),
                       cv2.IMREAD_GRAYSCALE) for name in ("overhead", "chair"))
        self.desk_wide_chair = cv2.imread(
            str(Path(__file__).parent / "assets/heist_lobby_desk_wide_chair.png"), cv2.IMREAD_GRAYSCALE)
        self.desk_round_arch = cv2.imread(
            str(Path(__file__).parent / "assets/heist_lobby_desk_round_arch.png"), cv2.IMREAD_GRAYSCALE)
        self.laser_exit_office, self.laser_exit_doorway, self.laser_exit_doorway_near = (
            cv2.imread(str(Path(__file__).parent / f"assets/heist_lg1_laser_exit_{name}.png"),
                       cv2.IMREAD_GRAYSCALE) for name in ("office", "doorway", "doorway_near"))
        self.mint_skill = cv2.imread(str(Path(__file__).parent / "assets/heist_mint_skill.png"),
                                     cv2.IMREAD_GRAYSCALE)
        self.wp3_left_jamb, self.wp3_right_jamb = (
            cv2.imread(str(Path(__file__).parent / f"assets/heist_wp3_{side}_jamb.png"),
                       cv2.IMREAD_GRAYSCALE) for side in ("left", "right"))
        self.npc_label = cv2.imread(str(Path(__file__).parent / "assets/heist_npc_interaction.png"),
                                   cv2.IMREAD_GRAYSCALE)
        self.unlocking_label = cv2.imread(
            str(Path(__file__).parent / "assets/heist_unlocking_label.png"), cv2.IMREAD_GRAYSCALE)
        self.unlocking_glare_label = cv2.imread(
            str(Path(__file__).parent / "assets/heist_unlocking_glare_label.png"), cv2.IMREAD_GRAYSCALE)

    def force_open(self, pixels):
        """A door's label, not the shared pink rim of nearby paper/loot prompts."""
        return self.interaction_label(pixels, self.force_open_label, .88)

    def npc_interaction(self, pixels):
        return self.interaction_label(pixels, self.npc_label, .9)

    def lobby_destination(self, pixels):
        return self.interaction_label(pixels, self.lobby_destination_label, .90)

    @staticmethod
    def cleared_lift_center(pixels, *, locked=False):
        # The semi-circular fan over the lobby lift changes from red to white
        # when combat unlocks it. Its flat base is wider than the arched top.
        scene = cv2.resize(pixels, (512, 288), interpolation=cv2.INTER_AREA)
        upper = scene[:140, 90:422].astype(np.int16)
        b, g, r = cv2.split(upper)
        lit = ((r > 125) & (r-g > 45) & (r-b > 55) if locked else
               (upper.min(axis=2) > 150) & (np.ptp(upper, axis=2) < 60))
        shape = cv2.morphologyEx(lit.astype(np.uint8), cv2.MORPH_CLOSE, np.ones((3, 5), np.uint8))
        centers = []
        for x, y, w, h, area in cv2.connectedComponentsWithStats(shape)[2][1:]:
            if 16 <= w <= 68 and 8 <= h <= 35 and 1.5 <= w/h <= 2.6 and area >= .53*w*h:
                fan = shape[y:y+h, x:x+w]
                if y == 0 or fan[h//2:].mean() > fan[:h//2].mean():
                    centers.append((90+x+w/2)/512)
        return centers[0] if len(centers) == 1 else None

    def at_lobby_security_jamb(self, pixels):
        scene = cv2.resize(cv2.cvtColor(pixels, cv2.COLOR_BGR2GRAY), (960, 540),
                           interpolation=cv2.INTER_AREA)
        # From the blocked right jamb, the open doorway is left of the runner.
        search = scene[26:106, 125:565]
        for scale in (1., .94, 1.06):
            header = cv2.resize(self.lobby_security_jamb, None, fx=scale, fy=scale)
            _, score, _, (x, _) = cv2.minMaxLoc(cv2.matchTemplate(search, header, cv2.TM_CCOEFF_NORMED))
            if score >= .84 and 125 + x + header.shape[1]/2 < 410:
                return True
        return False

    def at_lobby_desk(self, pixels):
        scene = cv2.resize(cv2.cvtColor(pixels, cv2.COLOR_BGR2GRAY), (640, 360))

        def matches(region, template, threshold, scales=(1.,)):
            for scale in scales:
                sample = template if scale == 1. else cv2.resize(template, None, fx=scale, fy=scale)
                score = cv2.matchTemplate(region, sample, cv2.TM_CCOEFF_NORMED)
                if cv2.minMaxLoc(score)[1] >= threshold:
                    return True
            return False

        return ((matches(scene[170:315, 70:635], self.desk_keyboard, .74)
                 and matches(scene[40:130, 230:435], self.desk_arch, .85))
                or (matches(scene[178:251, 160:295], self.desk_monitor, .72, (1., .94, 1.06))
                    and matches(scene[95:151, 260:420], self.desk_center_arch[:18], .86))
                or (matches(scene[15:107, 235:465], self.desk_overhead, .85)
                    and matches(scene[177:298, 150:330], self.desk_chair, .85))
                or (matches(scene[143:280, 190:345], self.desk_wide_chair, .84)
                    and matches(scene[55:195, 230:440], self.desk_center_arch[:18], .72, (1.20, 1.25)))
                or (matches(scene[150:302, 170:360], self.desk_chair, .76, (1., .94))
                    and matches(scene[80:169, 263:400], self.desk_round_arch, .86, (1., .94, 1.06))))

    def at_reception_aisle(self, pixels):
        # At the second lock, this arch is still in the distance when the
        # player has stopped short. The NPC can obscure the desk and chair.
        full = cv2.resize(cv2.cvtColor(pixels, cv2.COLOR_BGR2GRAY), (640, 360))
        view = full[70:185, 254:413]
        for scale in (1., 1.12, 1.18, 1.24, 1.30):
            template = cv2.resize(self.desk_center_arch[:18], None, fx=scale, fy=scale)
            matches = cv2.matchTemplate(view, template, cv2.TM_CCOEFF_NORMED)
            if cv2.minMaxLoc(matches)[1] >= .74:
                return True
        return False

    def lg1_laser_exit_position(self, pixels):
        scene = cv2.resize(cv2.cvtColor(pixels, cv2.COLOR_BGR2GRAY), (640, 360))
        office = cv2.matchTemplate(scene[43:215, 80:305], self.laser_exit_office, cv2.TM_CCOEFF_NORMED)
        if cv2.minMaxLoc(office)[1] >= .85:
            return "office"
        region = scene[46:165, 195:453]
        for template in (self.laser_exit_doorway, self.laser_exit_doorway_near):
            for scale in (1., .95, 1.05):
                header = template if scale == 1. else cv2.resize(template, None, fx=scale, fy=scale)
                doorway = cv2.matchTemplate(region, header, cv2.TM_CCOEFF_NORMED)
                _, score, _, (x, _) = cv2.minMaxLoc(doorway)
                if score >= .85 and abs(195+x+header.shape[1]/2 - 320) < 22:
                    return "doorway"
        from cloud_nte.game.heist_minimap import locate, office_floor

        if office_floor(pixels) and locate(pixels)["landmark"] == "after_lg1_lasers":
            return "office"
        return None

    def mint_is_active(self, pixels):
        x, y, w, h, _, _ = HEIST_TILES["mint_skill"]
        region = cv2.cvtColor(pixels[y:y+h, x:x+w], cv2.COLOR_BGR2GRAY)
        scores = cv2.matchTemplate(region, self.mint_skill, cv2.TM_CCOEFF_NORMED)
        return cv2.minMaxLoc(scores)[1] >= .87

    def wp3_jamb_correction(self, pixels):
        full = cv2.resize(pixels, (1920, 1080), interpolation=cv2.INTER_AREA)
        gray = cv2.cvtColor(full, cv2.COLOR_BGR2GRAY)
        for template, region, scales, correction in (
                (self.wp3_left_jamb, gray[50:700, 800:1250], (.65, .70, .75, .95, 1., 1.05), ("d", .25)),
                (self.wp3_right_jamb, gray[38:440, 380:1070], (.85, .92, 1., 1.08, 1.15), ("a", .40))):
            for scale in scales:
                sample = template if scale == 1. else cv2.resize(template, None, fx=scale, fy=scale)
                scores = cv2.matchTemplate(region, sample, cv2.TM_CCOEFF_NORMED)
                if cv2.minMaxLoc(scores)[1] >= .85:
                    return correction
        return None

    @staticmethod
    def interaction_label(pixels, label, threshold):
        scale = pixels.shape[1]/1920
        template = cv2.resize(label, None, fx=scale, fy=scale)
        roi = pixels[round(480*scale):round(710*scale), round(1130*scale):round(1510*scale)]
        scores = cv2.matchTemplate(cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY), template,
                                  cv2.TM_CCOEFF_NORMED)
        return cv2.minMaxLoc(scores)[1] >= threshold

    def lock_active(self, pixels):
        """Rotation-tolerant white lock glyph, adapted from OK-NTE VisionMixin.

        Match distance/coverage in the lock's small region. The glyph rotates
        continuously, so a single RGB template incorrectly reports early completion.
        """
        # The cloud safe animation is shifted from the native rotating glyph.
        # Its stationary "撬锁中" label remains visible throughout the action.
        scale = pixels.shape[1]/1920
        roi = pixels[round(480*scale):round(710*scale), round(1020*scale):round(1420*scale)]
        for template_label in (self.unlocking_label, self.unlocking_glare_label):
            label = cv2.resize(template_label, None, fx=scale, fy=scale)
            scores = cv2.matchTemplate(cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY), label,
                                      cv2.TM_CCOEFF_NORMED)
            if cv2.minMaxLoc(scores)[1] >= .82:
                return True
        meta, template = self.metadata["heist_lock_pick"], self.templates["heist_lock_pick"]
        scale = pixels.shape[1]/meta["width"]
        resized = cv2.resize(template, None, fx=scale, fy=scale)
        height, width = resized.shape[:2]
        cx, cy = round((meta["x"]+template.shape[1]/2)*scale), round((meta["y"]+template.shape[0]/2)*scale)
        radius = round(max(height, width)*.85)
        roi = pixels[max(0, cy-radius):cy+radius, max(0, cx-radius):cx+radius]
        mask = cv2.inRange(roi, (225, 225, 225), (255, 255, 255))
        foreground = cv2.countNonZero(mask)
        if foreground < 25 or foreground > mask.size*.65:
            return False
        if scale not in self.rotations:
            binary = cv2.inRange(resized, (200, 200, 200), (255, 255, 255))
            side = round((height*height+width*width)**.5)+2
            padded = np.zeros((side, side), dtype=np.uint8)
            top, left = (side-height)//2, (side-width)//2
            padded[top:top+height, left:left+width] = binary
            variants = []
            for angle in range(0, 360, 5):
                rotated = cv2.warpAffine(padded, cv2.getRotationMatrix2D((side/2, side/2), angle, 1),
                                        (side, side), flags=cv2.INTER_NEAREST)
                x, y, w, h = cv2.boundingRect(rotated)
                variants.append((rotated[y:y+h, x:x+w] > 0).astype(np.float32))
            self.rotations[scale] = variants
        distance = np.minimum(cv2.distanceTransform(255-mask, cv2.DIST_L2, 3), 6).astype(np.float32)
        near = (distance <= 2).astype(np.float32)
        for variant in self.rotations[scale]:
            if any(a > b for a, b in zip(variant.shape, mask.shape)):
                continue
            total = float(variant.sum())
            coverage = cv2.matchTemplate(near, variant, cv2.TM_CCORR)/total
            score = .7*coverage+.3*(1-cv2.matchTemplate(distance, variant, cv2.TM_CCORR)/total/6)
            filled = cv2.matchTemplate((mask > 0).astype(np.float32),
                                       np.ones_like(variant), cv2.TM_CCORR)
            if np.any((coverage >= .8) & (score >= .82) & (filled <= total*2)):
                return True
        return False

    def match(self, pixels, name, threshold=.82):
        meta, template = self.metadata[name], self.templates[name]
        scale = pixels.shape[1] / meta["width"]
        template = cv2.resize(template, None, fx=scale, fy=scale)
        x, y = round(meta["x"] * scale), round(meta["y"] * scale)
        height, width = template.shape[:2]
        pad_x, pad_y = round(100 * scale), round(80 * scale)
        roi = pixels[max(0, y-pad_y):min(pixels.shape[0], y+height+pad_y),
                     max(0, x-pad_x):min(pixels.shape[1], x+width+pad_x)]
        if roi.shape[0] < height or roi.shape[1] < width:
            return False
        if name == "interactable":
            # OK-NTE BaseNTETask.find_interac matches the common pink rim,
            # not its center glyph (chat, force-open, lockpick, loot, etc.).
            mask = cv2.inRange(template, (119, 71, 197), (133, 78, 221))
            mask = cv2.dilate(mask, np.ones((5, 5), np.uint8))
            scores = cv2.matchTemplate(cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY),
                cv2.cvtColor(template, cv2.COLOR_BGR2GRAY), cv2.TM_CCOEFF_NORMED, mask=mask)
            scores = np.nan_to_num(scores, nan=-1, posinf=-1, neginf=-1)
        else:
            scores = cv2.matchTemplate(roi, template, cv2.TM_CCOEFF_NORMED)
        return cv2.minMaxLoc(scores)[1] >= threshold

    def confirm_center(self, pixels, region, threshold=.9):
        """Find OK-NTE's rounded confirmation edge inside a known dialog region.

        Use the upstream edge crops. Grayscale tolerates the cloud renderer's
        shifted dark colors better than a hard binary black mask. Never search
        the entire screen for a button.
        """
        height, width = pixels.shape[:2]
        x1, y1, x2, y2 = (round(v * size) for v, size in
                           zip(region, (width, height, width, height)))
        roi = pixels[y1:y2, x1:x2]
        if not roi.size:
            return None
        scene = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
        best = None
        for name in ("confirm_btn_1", "confirm_btn_2"):
            scale = width / self.metadata[name]["width"]
            template = cv2.resize(self.templates[name], None, fx=scale, fy=scale)
            mask = cv2.cvtColor(template, cv2.COLOR_BGR2GRAY)
            h, w = mask.shape
            if h > scene.shape[0] or w > scene.shape[1] or not np.std(mask):
                continue
            scores = cv2.matchTemplate(scene, mask, cv2.TM_CCOEFF_NORMED)
            _, score, _, (x, y) = cv2.minMaxLoc(scores)
            if score >= threshold and (best is None or score > best[0]):
                best = (score, (x1+x+w/2)/width, (y1+y+h/2)/height)
        return best[1:] if best else None


class BrowserRoute:
    ROLE_FIGHTER = "fighter"
    CONF_FIGHTER = "fighters"

    def __init__(self, game, roles, *, on_checkpoint=None, on_scene=None):
        self.game, self.roles = game, roles
        self.corridor_2_stop_buffer = .20 if roles.get("route") == "B" else 0.
        self.controls = game.browser.input
        self.clock = SimpleNamespace(timer=Timer, now=time.monotonic)
        self.config = {self.CONF_FIGHTER: [str(i) for i in roles["fighters"]]}
        if roles.get("method") == "skia" and roles.get("utility"):
            # The upstream Sakiri branch selects the first configured fighter
            # solely to cast crowd control; never substitute an arbitrary fighter.
            self.config[self.CONF_FIGHTER] = [str(roles["utility"])]
        self._dead_fighter_keys = set()
        self.vision = HeistVision()
        self.held = set()
        self.mouse_held = set()
        self.combat_mode = False
        self.gallery_patrol = None
        self.combat_fighter = None
        self.pick = False
        self.interaction_watch = False
        self.interaction_found = False
        self.failure = None
        self.pixels = None
        self.last_seen = 0.0
        self.lease = time.monotonic()
        self.active_slot = None
        self.switch_pending = None
        self.desired_slot = None
        self.role_mismatch_frames = 0
        self.recovery_task = None
        self.recovery_seconds = 0.
        self.floor = 0
        self.wp3_jamb_corrected = False
        self.monitor = None
        self.picker = None
        self.next_pick = 0.0
        self.scroll_count = 0
        self.scroll_direction = 1
        self.f_lock = asyncio.Lock()
        self.last_actions = {}
        self.on_checkpoint = on_checkpoint
        self.on_scene = on_scene
        # Playwright page screenshots serialize input behind screenshot work.
        # Copy the existing decoded video instead, as the combat observer does.
        self.frames = VideoTileSource(game)
        self.frames.layout = HEIST_TILES
        self.frames.size = HEIST_ATLAS
        self.identity_checked_at = 0.0
        self.observation_lock = asyncio.Lock()
        self.segment = "route_start"
        self.interaction_index = 0
        self.interaction = None
        self.recent_actions = deque(maxlen=16)
        self.started = time.monotonic()

    async def __aenter__(self):
        try:
            await self.read_checkpoint()
        except BaseException:
            await self.controls.release()
            await self.frames.close()
            raise
        self.checkpoint("route_start")
        self.monitor = asyncio.create_task(self.watch())
        self.picker = asyncio.create_task(self.quick_pick())
        return self

    async def stop_inputs(self):
        self.pick = False
        self.interaction_watch = False
        self.switch_pending = None
        tasks = [task for task in (self.monitor, self.picker, self.recovery_task)
                 if task and task is not asyncio.current_task()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await self.controls.release()
        self.held.clear()
        self.mouse_held.clear()

    async def __aexit__(self, _type, error, _tb):
        if isinstance(error, TaskError):
            error.details.setdefault("route", self.failure_context(error))
        await self.stop_inputs()
        await self.frames.close()
        self.game.current = None

    def failure_context(self, error):
        locations = [{"file": Path(frame.filename).name, "function": frame.name,
                      "line": frame.lineno}
                     for frame in traceback.extract_tb(error.__traceback__)
                     if Path(frame.filename).parent.name == "heist_routes"]
        return {"segment": self.segment, "checkpoint": self.interaction,
                "location": locations[-1] if locations else None,
                "active_slot": self.active_slot, "confirmed_floor": self.floor,
                "seconds": round(time.monotonic()-self.started, 3),
                "frame_age": round(time.monotonic()-self.last_seen, 3),
                "held_at_failure": sorted(self.held),
                "mouse_held_at_failure": sorted(self.mouse_held),
                "recent_actions": list(self.recent_actions)}

    async def abort_interaction(self, code, message):
        error = TaskError(code, message)
        # Stop pickup and every held direction before any post-interaction sleep.
        # __aexit__ adds the source location once the exception has a traceback.
        self.failure = error
        self.interaction["held_at_failure"] = sorted(self.held)
        await self.stop_inputs()
        raise error

    def checkpoint(self, label):
        self.recent_actions.append({"event": label,
                                    "seconds": round(time.monotonic()-self.started, 3),
                                    "held": sorted(self.held)})
        # Diagnostics may retain an existing observer frame in memory. They
        # must not capture, recognize or write files during timed movement.
        if self.on_checkpoint is not None:
            self.on_checkpoint(label, self)

    async def scene_checkpoint(self, label, *, wait=0.):
        # Observations at stationary doors and route boundaries.
        started = time.perf_counter()
        if self.floor == 1 and self.roles.get("route") == "B" and label == "after_lg1_lasers":
            await self.confirm_lg1_laser_exit()
        if self.floor == 2 and self.roles.get("route") == "B" and label in GALLERY_LASER_CHECKS:
            from cloud_nte.game.heist_laser import wait_for_gallery_laser

            await wait_for_gallery_laser(self, label)
        elif self.on_scene is not None and not self.held and not self.mouse_held:
            await self.on_scene(label, self)
        if wait:
            await self.sleep(max(0., wait - (time.perf_counter() - started)))

    async def confirm_lg1_laser_exit(self):
        position = await self.lg1_laser_exit_view("lg1_laser_exit")
        if position == "doorway":
            self.game.ctx.log("粉爪：激光后仍在金色门框前，先补走到办公室再继续")
            await self.send_key("w", down_time=1.8)
            await self.sleep(.18)
            position = await self.lg1_laser_exit_view("lg1_laser_exit_recheck")
        if position == "doorway":
            raise TaskError("heist_laser_exit_unconfirmed", "补走后仍正对激光后的门框")
        if position is None:
            self.game.ctx.log("粉爪：过门路段已走完，按 WP3 继续，在下一处交互核对位置")

    async def lg1_laser_exit_view(self, label):
        frame = await self.game.frame(fresh=True)
        self.checkpoint(f"scene_frame:{label}")
        return self.vision.lg1_laser_exit_position(frame.pixels)

    async def observe(self):
        async with asyncio.timeout(1.5):
            if time.monotonic()-self.identity_checked_at > 5:
                await self.game.checkpoint()
                self.identity_checked_at = time.monotonic()
            frame = await self.frames.capture()
        if frame is None:
            return
        if frame.source != "video_tiles":
            raise TaskError("heist_video_capture_unavailable", "视频帧读取不可用，停止定时路线")
        self.pixels = frame.pixels if self.combat_mode else route_pixels(frame.pixels)
        self.last_seen = frame.captured_at
        # OCR can reuse these complete route regions without a page screenshot.
        # No full-scene image is claimed; evidence is captured after releasing input.
        self.game.current = GameFrame(self.pixels, b"", 1920, 1080, frame.captured_at)
        self.active_slot = self.read_active_slot(self.pixels)
        # A small/red portrait HP arc is not death. Heist never aborts on HP.
        if self.switch_pending:
            pending = self.switch_pending
            pending["stable"] = pending["stable"]+1 if self.active_slot == pending["slot"] else 0
            if pending["stable"] >= 2:
                self.switch_pending = None
            elif time.monotonic() >= pending["deadline"]:
                self.switch_pending = None
                self.recovery_task = asyncio.create_task(self.recover_switch(pending["slot"]))
            elif (self.active_slot != pending["slot"]
                  and time.monotonic() >= pending["next_retry"]):
                # A switch can be ignored during dodge/skill recovery. Retry the
                # intended role before interpreting silence as a revive request.
                pending["next_retry"] = time.monotonic()+.5
                await self.controls.hold(str(pending["slot"]), .06)
                self.checkpoint(f"switch_retry:{pending['slot']}")
        elif self.desired_slot is not None and self.recovery_task is None:
            mismatch = self.active_slot is not None and self.active_slot != self.desired_slot
            self.role_mismatch_frames = self.role_mismatch_frames+1 if mismatch else 0
            if self.role_mismatch_frames >= 2:
                self.role_mismatch_frames = 0
                self.recovery_task = asyncio.create_task(
                    self.recover_switch(self.desired_slot, reselect=True))

    async def await_recovery(self):
        task = self.recovery_task
        if task is not None and task is not asyncio.current_task():
            try:
                await asyncio.shield(task)
            finally:
                if task.done():
                    self.recovery_task = None

    def read_active_slot(self, pixels):
        slot, _, _ = portrait_state(pixels)
        runner = self.roles.get("runner")
        # Red lighting in the gallery can tint a benched portrait's arc.
        # Only the on-field character owns the bottom E skill icon.
        if runner is not None and slot != runner and self.vision.mint_is_active(pixels):
            return runner
        return slot

    async def recover_switch(self, slot, *, reselect=False):
        from cloud_nte.game.heist_survival import confirmed_revive_button, revive_character

        started = time.monotonic()
        held, picking = set(self.held), self.pick
        self.pick = False
        async with self.f_lock:
            await self.controls.release()
        self.held.clear()
        self.mouse_held.clear()
        finished = False
        try:
            if reselect:
                await self.controls.hold(str(slot), .06)
                await asyncio.sleep(.5)
                frame = await self.game.frame(fresh=True)
                active = self.read_active_slot(frame.pixels)
                if active == slot:
                    self.active_slot = slot
                    finished = True
                    return
            fighters = self.roles.get("fighters", [])
            if self.combat_fighter == slot and slot in fighters:
                index = fighters.index(slot)
                for reserve in fighters[index+1:] + fighters[:index]:
                    if str(reserve) in self._dead_fighter_keys:
                        continue
                    if not await confirmed_revive_button(self.game, slot):
                        raise TaskError("heist_switch_unconfirmed", "战斗位切换未确认，未见复活窗口")
                    self._dead_fighter_keys.add(str(slot))
                    await self.game.click_text("取消", (.25, .64, .23, .17), timeout=2)
                    self.game.ctx.log(f"粉爪：{slot} 号位倒地，改用 {reserve} 号战斗位")
                    slot = self.combat_fighter = self.desired_slot = reserve
                    await self.controls.hold(str(slot), .06)
                    for _ in range(5):
                        await asyncio.sleep(.25)
                        frame = await self.game.frame(fresh=True)
                        if self.read_active_slot(frame.pixels) == slot:
                            self.active_slot = slot
                            finished = True
                            return
            if not await revive_character(self.game, slot, use_item=self.roles.get("use_revive_items", True)):
                raise TaskError("heist_switch_unconfirmed", "换人未生效且没有可用复活窗口，保留现场")
            self.active_slot = slot
            finished = True
        finally:
            self.recovery_seconds += time.monotonic()-started
            self.lease = time.monotonic()
            if finished:
                self.pick = picking
                for key in held:
                    self.held.add(key)
                    await self.controls.key_down(key)

    async def read_checkpoint(self, *, refresh_lease=True):
        """Read only when a route operation explicitly needs visual feedback."""
        await self.await_recovery()
        self.check(refresh_lease=refresh_lease)
        async with self.observation_lock:
            # A predicate called by wait_until may reuse that same fresh read.
            if self.pixels is not None and time.monotonic()-self.last_seen < .08:
                return
            previous = self.last_seen
            deadline = time.monotonic()+2
            while time.monotonic() < deadline:
                await self.observe()
                if self.last_seen > previous and time.monotonic()-self.last_seen < 2:
                    return
                self.check(refresh_lease=refresh_lease)
                await asyncio.sleep(.05)
        raise TaskError("heist_frame_stale", "关键步骤未取得新画面，停止当前路线")

    async def watch(self):
        try:
            while True:
                if self.recovery_task is not None:
                    await asyncio.sleep(.05)
                    continue
                if (self.held or self.mouse_held or self.pick) and time.monotonic() - self.lease > 1.25:
                    raise TaskError("heist_input_lease_expired", "路线停止响应，已释放所有按键")
                # Ordinary recorded movement has no screenshots, OCR or HUD
                # polling. Only a pending switch and upstream's explicit
                # interaction-watch windows temporarily enable observation.
                if self.switch_pending or self.interaction_watch:
                    await self.read_checkpoint(refresh_lease=False)
                    if self.interaction_watch and self.vision.match(self.pixels, "interactable", .78):
                        self.interaction_found = True
                        self.interaction_watch = False
                if self.gallery_patrol is not None and not self.switch_pending and not self.combat_mode:
                    await self.gallery_patrol.observe()
                await asyncio.sleep(.12)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.failure = exc
            self.pick = False
            await self.controls.release()

    async def quick_pick(self):
        """Keep OK-NTE's 0.3 s startup, 0.2 s pick cadence and 3-notch alternation.

        This runs independently from capture latency. F is serialized with door
        interactions so their key-up events cannot interrupt each other.
        """
        try:
            while True:
                if self.pick and time.monotonic() >= self.next_pick:
                    began = time.monotonic()
                    self.check(refresh_lease=False)
                    async with self.f_lock:
                        if self.pick:
                            await self.controls.hold("f", .03)
                            await self.game.browser.page.mouse.wheel(0, self.scroll_direction * 120)
                            self.scroll_count += 1
                            if self.scroll_count >= 3:
                                self.scroll_count = 0
                                self.scroll_direction *= -1
                    self.next_pick = max(began+.2, time.monotonic())
                await asyncio.sleep(.02)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.failure = exc
            self.pick = False
            await self.controls.release()

    def check(self, *, refresh_lease=True):
        if self.failure:
            raise self.failure
        if refresh_lease:
            self.lease = time.monotonic()

    async def sleep(self, seconds):
        # Match HeistPath.sleep: yield for the bulk of the recorded delay,
        # then finish its last 20 ms against a high-resolution clock. A minimum
        # asyncio sleep would round short route gaps up on Windows.
        remaining = max(0, seconds)
        while remaining > 0:
            await self.await_recovery()
            self.check()
            patrol = self.gallery_patrol
            if (patrol is not None and patrol.pending and not self.switch_pending and not self.mouse_held
                    and asyncio.current_task() not in (self.monitor, self.picker, self.recovery_task)):
                self.gallery_patrol = None
                began = time.monotonic()
                fighting = patrol.pending[0] == "fight"
                try:
                    await patrol.handle(self)
                finally:
                    self.gallery_patrol = patrol
                elapsed = time.monotonic()-began
                if fighting:
                    self.recovery_seconds += elapsed
                else:
                    remaining -= elapsed
                    if remaining <= 0:
                        return
            started = time.perf_counter()
            if remaining > .0200001:
                await asyncio.sleep(min(.08, remaining-.02))
            else:
                self.finish_sleep(remaining)
            remaining -= time.perf_counter()-started

    @staticmethod
    def finish_sleep(seconds):
        deadline = time.perf_counter()+seconds
        while time.perf_counter() < deadline:
            pass

    @staticmethod
    def key(value):
        return {"lshift": "Shift", "shift": "Shift", "shiftleft": "ShiftLeft", "space": "Space",
                "esc": "Escape", "escape": "Escape"}.get(value.lower(), value.lower())

    async def send_key_down(self, key, after_sleep=0):
        await self.await_recovery()
        self.check()
        key = self.key(key)
        if key == "f":
            if not self.pick:
                self.next_pick = time.monotonic() + .3
            self.pick = True
            self.scroll_direction = 1
            return
        else:
            self.held.add(key)
            await self.controls.key_down(key)
        self.checkpoint(f"key_down:{key}")
        await self.sleep(after_sleep)

    async def send_key_up(self, key, after_sleep=0):
        await self.await_recovery()
        key = self.key(key)
        if key == "f":
            self.pick = False
            # Wait for an in-flight pickup to release F before proceeding.
            async with self.f_lock:
                pass
            return
        else:
            await self.controls.key_up(key)
            self.held.discard(key)
        self.checkpoint(f"key_up:{key}")
        await self.sleep(after_sleep)

    async def send_key(self, key, down_time=.02, after_sleep=0, interval=0, **_):
        key = self.key(key)
        self.check()
        previous = self.last_actions.get(key)
        if interval and previous is not None and time.monotonic()-previous < interval:
            return False
        self.last_actions[key] = time.monotonic()
        if key == "f":
            self.check()
            async with self.f_lock:
                await self.controls.hold("f", down_time)
            await self.sleep(after_sleep)
            return True
        await self.send_key_down(key)
        try:
            await self.sleep(down_time)
        finally:
            await self.send_key_up(key)
        await self.sleep(after_sleep)
        return True

    async def click(self, x=None, y=None, key="left", down_time=.02, after_sleep=0, **_):
        self.check()
        if key == "middle":
            await self.reset_camera(x, y, down_time=down_time)
            await self.sleep(after_sleep)
            return
        combat_attack = self.combat_mode and self.active_slot in self.roles.get("fighters", [])
        if key == "left" and not combat_attack and self.active_slot != self.roles["avoider"]:
            raise TaskError("heist_combat_disabled", "只允许浔使用避战长按，其他攻击已阻止")
        if key == "left" and not combat_attack and self.roles["method"] != "hotori":
            raise TaskError("heist_combat_disabled", "当前避战角色不使用攻击动作")
        page = self.game.browser.page
        if x is not None and y is not None:
            bounds = await page.locator("#gameVideo video").bounding_box()
            if not bounds:
                raise TaskError("no_video", "游戏画面不可见")
            await page.mouse.move(bounds["x"] + x*bounds["width"],
                                  bounds["y"] + y*bounds["height"])
        await page.mouse.down(button=key)
        self.mouse_held.add(key)
        try:
            await self.sleep(down_time)
        finally:
            await page.mouse.up(button=key)
            self.mouse_held.discard(key)
        self.checkpoint(f"mouse_up:{key}")
        await self.sleep(after_sleep)

    async def reset_camera(self, x=.5, y=.5, *, down_time=.15):
        """Cloud input needs cursor delivery and camera settling at this boundary.

        Match the three-pulse recenter used by the bank entry route. Do not move
        the pointer between pulses or add observations to ordinary movement.
        """
        await self.scene_checkpoint("before_camera_reset")
        page = self.game.browser.page
        bounds = await page.locator("#gameVideo video").bounding_box()
        if not bounds:
            raise TaskError("no_video", "游戏画面不可见")
        await page.mouse.move(bounds["x"]+(x if x is not None else .5)*bounds["width"],
                              bounds["y"]+(y if y is not None else .5)*bounds["height"])
        await self.sleep(.15)
        for _ in range(3):
            await page.mouse.down(button="middle")
            self.mouse_held.add("middle")
            try:
                await self.sleep(max(.08, down_time))
            finally:
                await page.mouse.up(button="middle")
                self.mouse_held.discard("middle")
            await self.sleep(.3)
        await self.sleep(.7)
        self.checkpoint("camera_reset_sent")
        await self.scene_checkpoint("after_camera_reset")

    async def next_frame(self):
        await self.sleep(.1)
        await self.read_checkpoint()

    async def mouse_down(self, key="left"):
        if self.combat_mode and self.active_slot is None:
            # The portrait highlight briefly vanishes during attacks. Wait for
            # a fresh identity before allowing another attack, not a false death.
            await self.wait_until(lambda: self.active_slot is not None,
                                  time_out=1.5, raise_if_not_found=True)
        if not self.combat_mode or self.active_slot not in self.roles.get("fighters", []):
            raise TaskError("heist_combat_disabled", "攻击只能在路线清怪分支使用配置的战斗角色")
        self.check()
        await self.game.browser.page.mouse.down(button=key)
        self.mouse_held.add(key)

    async def mouse_up(self, key="left"):
        await self.game.browser.page.mouse.up(button=key)
        self.mouse_held.discard(key)

    async def find_interac(self):
        await self.read_checkpoint()
        return self.vision.match(self.pixels, "interactable", .78)

    async def is_lock_pick_active(self):
        await self.read_checkpoint()
        return self.vision.lock_active(self.pixels)

    async def lock_pick_finished(self):
        return not await self.is_lock_pick_active()

    async def wait_until(self, predicate, *, time_out=10, settle_time=0,
                         pre_action=None, raise_if_not_found=False, **_):
        deadline, stable = time.monotonic() + min(30, time_out), None
        recovered = self.recovery_seconds
        while time.monotonic() < deadline:
            self.check()
            await self.read_checkpoint()
            deadline += self.recovery_seconds-recovered
            recovered = self.recovery_seconds
            result = predicate()
            found = await result if inspect.isawaitable(result) else result
            if found:
                stable = time.monotonic() if stable is None else stable
                if time.monotonic()-stable >= settle_time:
                    return True
            else:
                stable = None
            if pre_action:
                result = pre_action()
                if inspect.isawaitable(result):
                    await result
            await self.sleep(.15)
        if raise_if_not_found:
            raise TaskError("heist_checkpoint_timeout", "粉爪检查点未出现，停止当前路线")
        return False

    async def wait_and_interact(self, direction=None, interact=True, key_up_sleep=.7,
                                is_lock=False, time_out=10, raise_timeout=True):
        force_lock = is_lock and (self.floor == 0 or self.is_second_elevator())
        # Every imported bare call is a required waypoint, except the laser-room
        # probe that explicitly passes raise_timeout=False. Never ignore a failed
        # required door and execute the next recorded movement segment.
        self.interaction_index += 1
        self.interaction = {"index": self.interaction_index, "segment": self.segment,
                            "expected": "lock_interaction" if is_lock else "interaction",
                            "direction": direction, "is_lock": is_lock,
                            "timeout_seconds": time_out, "required": raise_timeout,
                            "stage": "waiting_for_prompt"}
        async def expected_prompt():
            if not is_lock and direction == "w" and self.is_skia_lobby():
                if self.vision.lobby_destination(self.pixels):
                    return True
            if not await self.find_interac():
                return False
            return not force_lock or self.vision.force_open(self.pixels)

        if force_lock:
            self.interaction["expected"] = "force_open_door"
        found = await self.wait_until(expected_prompt, time_out=time_out)
        if (not found and is_lock and direction == "w" and self.floor == 0
                and self.interaction_index == 2 and self.roles.get("method") == "skia"
                and self.segment == "早雾、大厅前往LG1" and self.held == {"w"}):
            await self.send_key_up("w")
            frame = await self.game.frame(fresh=True)
            at_reception = self.vision.at_lobby_desk(frame.pixels) or self.vision.at_reception_aisle(frame.pixels)
            if at_reception or await self.game.find("纸钞", (.59, .44, .21, .18), contains=True):
                self.game.ctx.log("粉爪：第二道门前确认仍在接待台通道，绕右侧一次再核对门锁")
                self.interaction["desk_detour"] = True
                await self.send_key("d", down_time=.75)
                await self.send_key("w", down_time=1.25)
                await self.send_key("a", down_time=.65)
                await self.send_key_down("w")
                found = await self.wait_until(self.find_force_open, time_out=4.8)
        self.interaction["prompt_seen"] = found
        self.checkpoint("interaction_seen" if found else "interaction_missing")
        if not found and raise_timeout:
            await self.abort_interaction("heist_door_missing", "未到达预期交互点，立即停止本轮")
        if interact and direction is not None:
            await self.send_key_up(direction)
            if is_lock or direction != "w" or not (self.is_skia_lobby() or self.is_second_elevator()):
                await self.sleep(key_up_sleep)
        if not found:
            self.interaction["stage"] = "optional_skipped"
            return False
        if not interact:
            self.interaction["stage"] = "confirmed"
            return True
        return await self.consume_interaction(direction=direction, is_lock=is_lock,
                                              raise_timeout=raise_timeout)

    async def find_force_open(self):
        return await self.find_interac() and self.vision.force_open(self.pixels)

    async def consume_interaction(self, *, direction, is_lock, raise_timeout):
        # A generic pink F prompt can also be a door or loot. Before leaving
        # the lobby, confirm the elevator destination while already stopped.
        if not is_lock and direction == "w" and self.is_skia_lobby():
            self.interaction["stage"] = "verifying_elevator_destination"
            self.interaction["expected"] = "elevator_to_LG1"
            if not await self.enter_lobby_elevator_if_ready():
                await self.abort_interaction("heist_elevator_unconfirmed",
                                             "未确认前往 LG1 的电梯交互，停止本轮")
            return True
        second_elevator = self.is_second_elevator()
        if not is_lock and second_elevator:
            import re

            self.interaction["expected"] = "elevator_to_LG2"
            if not await self.wait_ocr(
                    .59, .45, .82, .63, re.compile(r"前往\s*LG\s*2"), time_out=3):
                await self.abort_interaction("heist_elevator_unconfirmed",
                                             "第二部电梯尚未确认 LG2 目的地")
            self.game.ctx.log("粉爪：第二部电梯已确认前往 LG2，直接乘坐")
            await self.send_key("f", down_time=.1)
            await self.sleep(.25)

        async def consumed():
            if is_lock and second_elevator:
                return not await self.find_force_open()
            return not await self.find_interac()

        # One F can be swallowed by an animation. Retry at the upstream cadence
        # until the actual interaction prompt disappears.
        self.interaction["stage"] = "consuming_prompt"
        await self.wait_until(consumed, pre_action=lambda: self.send_key("f", interval=1),
                              raise_if_not_found=True)
        if is_lock:
            self.interaction["stage"] = "waiting_for_unlock"
            await self.wait_until(self.is_lock_pick_active, time_out=2, settle_time=.5)
            await self.wait_until(self.lock_pick_finished, time_out=10, settle_time=.5,
                                  raise_if_not_found=True)
            self.checkpoint("lock_finished")
            finished = await consumed()
            self.interaction["prompt_remaining"] = not finished
            if not finished and raise_timeout:
                # These two upstream branches explicitly inspect the remaining
                # prompt: door 2 retries Sakiri's E; the elevator tries opening
                # and, if blocked, clears combat before approaching again.
                if (self.roles.get("method") == "skia" and self.floor == 0
                        and self.segment == "早雾、大厅前往LG1"
                        and (direction == "d" or (self.interaction_index == 2
                             and direction == "w" and self.active_slot == self.roles.get("utility")))):
                    self.interaction["stage"] = "upstream_recovery_pending"
                    self.checkpoint("lock_interrupted_upstream_recovery")
                    self.game.ctx.log("粉爪：开锁后仍有提示，执行上游对应的开门/控场/清怪分支")
                    return False
                await self.abort_interaction("heist_unlock_unconfirmed",
                                             "开锁后交互仍未完成，立即停止本轮")
            self.interaction["stage"] = "confirmed" if finished else "optional_unconfirmed"
            if finished:
                await self.scene_checkpoint(f"door_{self.interaction_index}_opened")
            return finished
        self.interaction["stage"] = "confirmed"
        return True

    async def wait_for_safe_loot(self, time_out=10, raise_timeout=False):
        timer = Timer(min(time_out, 3))
        while not timer.expired():
            await self.read_checkpoint()
            if self.vision.match(self.pixels, "heist_interac_lock_pick", .78):
                await self.wait_until(self.is_lock_pick_active, time_out=2, settle_time=.15)
            if await self.is_lock_pick_active():
                finished = await self.wait_until(self.lock_pick_finished, time_out=10, settle_time=.75)
                await self.sleep(.5)
                if not finished:
                    self.game.ctx.log("粉爪：当前保险箱未确认完成，继续后续路线")
                return finished
            await self.next_frame()
        self.game.ctx.log("粉爪：未确认这个保险箱，跳过该处搜刮并继续")
        return False

    async def wait_for_laser_window(self, gate, *, retry_first_hold=None):
        from cloud_nte.game.heist_laser import wait_for_laser_window

        try:
            return await wait_for_laser_window(self, gate)
        except TaskError as error:
            if retry_first_hold is None or error.code != "heist_corridor_1_short":
                raise
        self.game.ctx.log("粉爪：首段仍在第一道门前，回到起跑位重新走一次")
        runup = await wait_for_laser_window(self, "corridor_1")
        await self.send_key("w", down_time=retry_first_hold + runup - self.corridor_2_stop_buffer)
        return await wait_for_laser_window(self, gate)

    async def wait_for_office_patrol(self, position):
        from cloud_nte.game.heist_laser import wait_for_patrol

        await wait_for_patrol(self, position)

    async def wait_for_gallery_scanner(self):
        from cloud_nte.game.heist_laser import wait_for_patrol

        await wait_for_patrol(self, "gallery_exit")

    async def loot_safes_while_walking(self, direction=None, min_walk_time=0, time_out=10,
                                      hold=False, send_pick=False):
        timer, pick_timer = Timer(time_out), Timer(min_walk_time)
        pick_started = False
        if direction is not None:
            await self.send_key_down(direction)
        while not timer.expired():
            await self.read_checkpoint()
            if send_pick and not pick_started and pick_timer.expired():
                await self.send_key_down("f")
                pick_started = True
            active = await self.is_lock_pick_active()
            if active or self.vision.match(self.pixels, "heist_interac_lock_pick", .78):
                await self.sleep(pick_timer.remaining())
                if send_pick and not pick_started:
                    await self.send_key_down("f")
                    pick_started = True
                locked = time.monotonic()
                if direction:
                    await self.send_key_up(direction)
                started = active or await self.wait_until(
                    self.is_lock_pick_active, time_out=2, settle_time=.15)
                if started and not await self.wait_until(
                        self.lock_pick_finished, time_out=10, settle_time=.75):
                    self.game.ctx.log("粉爪：沿途保险箱未确认完成，恢复行走")
                await self.sleep(.5)
                timer.extend(time.monotonic()-locked)
                if direction:
                    await self.send_key_down(direction)
            await self.next_frame()
        if direction and not hold:
            await self.send_key_up(direction)

    async def start_interaction_watch(self):
        self.interaction_watch = True
        self.interaction_found = False

    async def stop_interaction_watch(self):
        if not self.interaction_watch and not self.interaction_found:
            return False
        found = self.interaction_found
        self.interaction_watch = False
        self.interaction_found = False
        if not found:
            if await self.correct_wp3_door_jamb():
                return True
            self.checkpoint("optional_interaction_missed")
            self.game.ctx.log("粉爪：沿途交互提示漏检，继续路线并在下一门/电梯确认位置")
            return False
        return True

    async def correct_wp3_door_jamb(self):
        # Correct at the missed WP3 interaction, while the known doorway still
        # provides a reference. Fixed WP4/5 motion assumes this room was entered.
        if self.floor != 1 or self.segment != "LG1 WP3" or self.wp3_jamb_corrected:
            return False
        if self.held or self.mouse_held:
            return False
        frame = await self.game.frame(fresh=True)
        self.checkpoint("scene_frame:wp3_doorway")
        correction = self.vision.wp3_jamb_correction(frame.pixels)
        if correction is None:
            return False
        self.wp3_jamb_corrected = True
        key, seconds = correction
        side, movement = ("右", "左") if key == "a" else ("左", "右")
        self.game.ctx.log(f"粉爪：确认贴住 WP3 {side}门框，向{movement}对准门口后再前进")
        self.checkpoint(f"wp3_jamb_seen:{side}")
        await self.send_key(key, down_time=seconds)
        await self.start_interaction_watch()
        await self.send_key("w", down_time=5.16)
        found = self.interaction_found
        self.interaction_watch = self.interaction_found = False
        frame = await self.game.frame(fresh=True)
        self.checkpoint("scene_frame:wp3_doorway_recheck")
        if self.vision.wp3_jamb_correction(frame.pixels) is not None:
            self.checkpoint("wp3_jamb_still_blocked")
            raise TaskError("heist_wp3_doorway_blocked", "WP3 纠偏后仍贴着办公室门框")
        self.checkpoint("wp3_jamb_corrected")
        return found

    async def _begin_character_switch(self, role, keys, check_switched=False):
        if not keys:
            raise TaskError("heist_role_missing", "没有可用的指定角色")
        # Outside bounded combat only Sakiri's control switch is permitted.
        slot = int(keys[0])
        if (role == self.ROLE_FIGHTER and slot != self.roles.get("utility")
                and not (self.combat_mode and slot in self.roles.get("fighters", []))):
            raise TaskError("heist_combat_disabled", "避战失败后不会自动切换战斗角色")
        self.desired_slot = slot
        self.role_mismatch_frames = 0
        if (slot == self.active_slot and self.switch_pending is None
                and self.recovery_task is None and time.monotonic()-self.last_seen < .5):
            return slot
        self.switch_pending = {"slot": slot, "deadline": time.monotonic()+10,
                               "next_retry": time.monotonic()+.5, "stable": 0}
        await self.send_key(str(slot))
        if not check_switched:
            return slot  # The observer verifies this without adding a route delay.
        while self.switch_pending is not None:
            await self.sleep(.2)
        await self.await_recovery()
        return slot

    async def switch_to_runner(self, check_switched=False):
        return await self._begin_character_switch("runner", [self.roles["runner"]], check_switched)

    async def switch_to_avoider(self, check_switched=False):
        return await self._begin_character_switch("avoider", [self.roles["avoider"]], check_switched)

    def avoider_strategy_index(self):
        return {"skia": 0, "hotori": 1, "zankou": 2}[self.roles["method"]]

    async def perform_avoidance_action(self):
        if self.active_slot != self.roles["avoider"]:
            raise TaskError("heist_switch_unconfirmed", "避战角色未生效")
        if self.roles["method"] == "hotori":
            await self.click(down_time=.6)
        elif self.roles["method"] == "skia":
            second_lift = self.roles.get("route") == "B" and self.is_second_elevator()
            shift_key = "ShiftLeft" if second_lift else "Shift"
            hold = SECOND_LIFT_SHIFT_SECONDS if second_lift else 1.
            await self.send_key_down("w")
            try:
                await self.sleep(.1)
                await self.send_key_down(shift_key)
                try:
                    await self.sleep(hold)
                finally:
                    await self.send_key_up(shift_key)
                await self.sleep(.1)
            finally:
                await self.send_key_up("w")
            if second_lift:
                self.game.ctx.log(f"粉爪：狗哥 W + 左 Shift 固定长按 {hold:.1f} 秒，继续直行到第二部电梯")
        else:
            await self.send_key("g", down_time=1)

    async def finish_second_lift_approach(self, seconds):
        # The recorded W approach includes a one-second dash before this leg.
        await self.sleep(seconds - (SECOND_LIFT_SHIFT_SECONDS - 1.))

    async def clear_current_combat(self):
        from cloud_nte.game.heist_combat import clear_door_combat

        lobby = self.floor == 0 and self.segment == "早雾、大厅前往LG1"
        if lobby:
            await self.scene_checkpoint("lobby_elevator_before_combat")
        engaged = await clear_door_combat(self)
        if lobby:
            await self.scene_checkpoint("lobby_elevator_after_combat")
        return engaged

    async def clear_first_elevator(self, *, down_time):
        from cloud_nte.game.heist_combat import clear_door_combat

        # The Sakiri path already verified her switch before positioning for E.
        self.game.ctx.log(f"粉爪：第一部电梯，早雾（{self.roles['utility']} 号位）释放 E")
        await self.send_key("e", down_time=down_time)
        if not self.roles["fighters"]:
            self.game.ctx.log("粉爪：第一部电梯未选战斗位，继续开锁")
            return
        await clear_door_combat(self, first_elevator=True)
        await self.scene_checkpoint("first_elevator_after_combat")

    async def board_cleared_lobby_lift(self):
        import re

        frame = await self.game.frame(fresh=True)
        center = self.vision.cleared_lift_center(frame.pixels)
        if center is None and not self.roles["fighters"]:
            return False
        if center is None:
            self.game.ctx.log("粉爪：战斗后电梯门离开视野，转身并回正镜头")
            # Sakiri's ultimate can leave the camera pointing from the lift
            # towards the staircase. Face back towards it before walking.
            for direction in ("s", "d", "d", "d"):
                await self.send_key(direction, down_time=.14)
                await self.reset_camera()
                frame = await self.game.frame(fresh=True)
                center = self.vision.cleared_lift_center(frame.pixels)
                if center is not None:
                    break
            if center is None:
                raise TaskError("heist_lobby_lift_out_of_view", "清场后转身仍未定位第一部电梯门灯")
        self.game.ctx.log("粉爪：第一部电梯清场结束，靠近开门选项")

        offset = center - .5
        if abs(offset) > .035:
            await self.send_key("a" if offset < 0 else "d", down_time=min(.65, abs(offset)*3))
        def open_label():
            return self.vision.interaction_label(self.pixels, self.vision.lobby_open_label, .78)

        # Defeated guards leave paper loot at the runner's feet. Continue to
        # the elevator until its own open/board option comes into reach.
        await self.send_key_down("w")
        try:
            await self.wait_until(lambda: open_label() or self.vision.lobby_destination(self.pixels), time_out=2.4)
        finally:
            await self.send_key_up("w")
        if await self.enter_lobby_elevator_if_ready(immediate=True):
            return True
        if not open_label() and not await self.wait_ocr(.58, .45, .83, .65, re.compile("开门"), time_out=2.5):
            raise TaskError("heist_lobby_open_missing", "第一部电梯灯已变白，未读到开门选项")
        await self.send_key("f", down_time=.1)
        await self.sleep(.4)
        # F consumes the highlighted row first. Loot and Open can share the
        # same list, so consume remaining Open before attempting to walk in.
        async def press_while_open_visible():
            if open_label():
                await self.send_key("f", down_time=.1, interval=.55)

        await self.wait_until(lambda: not open_label(), settle_time=.35, time_out=4,
                              pre_action=press_while_open_visible,
                              raise_if_not_found=True)
        self.game.ctx.log("粉爪：开门选项已消失，进入轿厢前往 LG1")
        await self.send_key_down("w")
        try:
            await self.wait_until(lambda: self.vision.lobby_destination(self.pixels), time_out=2)
        finally:
            await self.send_key_up("w")
        if not await self.enter_lobby_elevator_if_ready():
            raise TaskError("heist_lobby_board_missing", "第一部电梯已开门，轿厢内未确认前往 LG1")
        return True

    def is_skia_lobby(self):
        return (self.floor == 0 and self.roles.get("method") == "skia"
                and self.segment == "早雾、大厅前往LG1")

    def is_second_elevator(self):
        return self.floor == 1 and self.segment.startswith("LG1 WP5")

    async def cross_lobby_security_door(self):
        seconds = .32
        await self.send_key("w", down_time=seconds)
        # At the end of the recorded step, the doorway is close enough to
        # identify whether Sakiri crossed or stopped against the right jamb.
        frame = await self.game.frame(fresh=True)
        if self.vision.at_lobby_security_jamb(frame.pixels):
            self.game.ctx.log("粉爪：早雾贴住大厅第二道门的右门框，先向左进门")
            self.checkpoint("lobby_security_jamb_adjust")
            await self.send_key("a", down_time=.30)
            await self.send_key("w", down_time=seconds)
        return seconds

    async def lobby_destination_ocr(self, *, timeout):
        import re

        return await self.find_interac() and await self.wait_ocr(
            .59, .45, .82, .63, re.compile(r"前往\s*LG\s*1"), time_out=timeout)

    async def enter_lobby_elevator_if_ready(self, *, immediate=False):
        if not self.is_skia_lobby():
            return False
        # At earlier doors inspect just one frame. At the lift, give the
        # destination time to appear after the opening animation.
        await self.read_checkpoint()
        destination = self.vision.lobby_destination(self.pixels)
        if not destination and not immediate:
            destination = await self.wait_until(
                lambda: self.vision.lobby_destination(self.pixels), time_out=1.5)
            if not destination:
                destination = await self.lobby_destination_ocr(timeout=2.5)
        if not destination:
            return False

        self.interaction["expected"] = "elevator_to_LG1"
        self.interaction["stage"] = "boarding"
        self.game.ctx.log("粉爪：电梯已开放且目的地为 LG1，直接乘坐")
        self.checkpoint("lobby_lg1_boarding")
        await self.send_key("f", down_time=.1)
        await self.sleep(.25)

        async def destination_consumed():
            if self.vision.lobby_destination(self.pixels):
                return False
            return not await self.lobby_destination_ocr(timeout=1)

        await self.wait_until(destination_consumed, time_out=4,
                              pre_action=lambda: self.send_key("f", down_time=.1, interval=1),
                              raise_if_not_found=True)
        self.interaction["stage"] = "confirmed"
        return True

    async def wait_team_ui_settle(self):
        await self.wait_until(lambda: self.active_slot is None, time_out=1)
        await self.wait_until(lambda: self.active_slot is not None, time_out=25,
                              settle_time=.25, raise_if_not_found=True)
        import re

        destination = self.floor + 1
        if not await self.wait_ocr(.035, .23, .19, .28,
                                  re.compile(rf"LG\s*{destination}"), time_out=5):
            raise TaskError("heist_floor_unconfirmed",
                            f"未确认到达 LG{destination}，停止后续路线并退出")
        self.floor = destination
        self.game.ctx.log(f"粉爪：已确认到达 LG{destination}，继续后续搜刮路线")

    async def wait_ocr(self, x, y, to_x, to_y, match, time_out=3, **_):
        # Preserve any movement deliberately held by the imported route. Renew
        # its lease while waiting for bounded OCR, without blocking the observer.
        deadline = time.monotonic()+time_out
        while time.monotonic() < deadline:
            await self.read_checkpoint()
            reading = asyncio.create_task(self.game.texts((x, y, to_x-x, to_y-y)))
            try:
                async with asyncio.timeout(min(3, max(.01, deadline-time.monotonic()))):
                    while not reading.done():
                        await self.sleep(.05)
                    hits = await reading
            except TimeoutError:
                return False
            finally:
                reading.cancel()
                await asyncio.gather(reading, return_exceptions=True)
            if any(match.search(h.text) and h.score >= .85 for h in hits):
                return True
            await self.sleep(.1)
        return False

    async def try_open_exit(self, direction=None):
        if not await self.wait_until(self.find_interac, time_out=10):
            raise TaskError("heist_exit_missing", "未到达撤离交互点")
        if direction is not None:
            await self.send_key_up(direction, after_sleep=.3)
        await self.scene_checkpoint("lg2_exit_approach")
        def preview():
            return self.vision.match(self.pixels, "heist_exit_panel", .8)

        left_hud = await self.wait_until(lambda: self.active_slot is None or preview(),
            pre_action=lambda: self.send_key("f", interval=2), time_out=2)
        found = left_hud and await self.wait_until(preview, time_out=2)
        if found:
            await self.scene_checkpoint("lg2_exit_preview")
            await self.sleep(.3)
            await self.send_key("Escape")
            await self.wait_until(lambda: not self.vision.match(self.pixels, "heist_exit_panel", .8)
                                  and self.active_slot is not None, time_out=5,
                                  settle_time=.25, raise_if_not_found=True)
            self.game.ctx.log("粉爪：已确认当前撤离点可用，记录后继续搜刮")
            return True
        await self.wait_until(lambda: self.active_slot is not None, time_out=3, raise_if_not_found=True)
        await self.scene_checkpoint("lg2_exit_checked")
        self.game.ctx.log("粉爪：当前撤离点未确认可用，继续原路线检查下一个")
        return False

    async def walk_until_extract_panel(self, direction=None, time_out=10):
        if direction:
            await self.send_key_down(direction)
        try:
            return await self.wait_until(lambda: self.vision.match(self.pixels, "heist_exit_panel"),
                                          pre_action=lambda: self.send_key("f", interval=.25),
                                          time_out=time_out, raise_if_not_found=True)
        finally:
            if direction:
                await self.send_key_up(direction)

    async def sleep_send_key(self, time_out, key, interval=.2):
        deadline = time.monotonic()+time_out
        while time.monotonic() < deadline:
            await self.send_key(key, interval=interval)
            await self.sleep(.01)

    def log_round_info(self, message):
        if self.segment != message:
            self.interaction = None
        self.segment = message
        self.checkpoint("segment_start")
        self.game.ctx.log("粉爪："+message)

    def log_error(self, message):
        self.game.ctx.log("粉爪："+message)
