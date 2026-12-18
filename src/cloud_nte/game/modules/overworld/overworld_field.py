"""Ground controls, motion and camera measurements from the visible training ground."""

import asyncio

import cv2
import numpy as np

from cloud_nte.game.combat.combat_hud import bar_health, portrait_state
from cloud_nte.game.common.minimap import MINIMAP_CONE_CENTER, WALK_MINIMAP, minimap_tile
from cloud_nte.game.modules.overworld.overworld_navigation import reference, template
from cloud_nte.runtime.browser import TaskError
from cloud_nte.runtime.pointer import relative_mouse

CONTROLS = (1616, 912, 252, 140, 126, 70)
MINIMAP = WALK_MINIMAP


def controls(pixels):
    return cv2.resize(pixels[912:1052, 1616:1868], (126, 70), interpolation=cv2.INTER_AREA)


def climbing(crop):
    # Both silhouettes replace the E/Q buttons while attached to a wall.
    white = (np.min(crop, axis=2) > 172).astype(np.uint8) * 255
    return all(cv2.matchTemplate(white[6:51, x:x+47], template(name),
                                 cv2.TM_CCOEFF_NORMED).max() >= .69
               for x, name in ((7, "drop"), (79, "climb")))


def field_hud(pixels):
    active, usable, scores = portrait_state(pixels)
    # Two pink portraits can obscure which character is selected after dismounting.
    party_visible = active is not None or (all(slot is True for slot in usable) and max(scores) >= .12)
    return party_visible and (bar_health(pixels[1003:1030, 805:1120])[0] or 0) > 0


async def release_wall(game):
    await game.browser.input.release()
    if not climbing(controls(reference(await game.frame(fresh=True)))):
        return
    game.ctx.log("检测到攀爬提示 X / SPACE，按 X 脱离并后退拉开距离")
    control = game.browser.input
    for key in ("x", "Space"):
        await control.key_down("s")
        try:
            await asyncio.sleep(.16)
            await control.hold(key, .12)
            await asyncio.sleep(.9)
        finally:
            await control.key_up("s")
        grounded = 0
        for _ in range(4):
            pixels = reference(await game.frame(fresh=True))
            grounded = grounded + 1 if field_hud(pixels) and not climbing(controls(pixels)) else 0
            if grounded >= 2:
                game.ctx.log("已连续确认回到普通地面动作")
                return
            await asyncio.sleep(.13)
        if key == "x" and not climbing(controls(pixels)):
            break
    raise TaskError("overworld_climb_unconfirmed", "未确认已脱离攀爬，保留当前点位")


async def vault_fence(game):
    """Climb one workshop fence only from its confirmed two-button HUD."""
    control = game.browser.input
    await control.release()
    if not climbing(controls(reference(await game.frame(fresh=True)))):
        return
    game.ctx.log("院区围栏：沿网向上，越过顶沿后接回街道")
    await control.key_down("w")
    try:
        await asyncio.sleep(.22)
        await control.hold("Space", .12)
        await asyncio.sleep(1.5)
        for _ in range(4):
            pixels = reference(await game.frame(fresh=True))
            if not climbing(controls(pixels)) and field_hud(pixels):
                await asyncio.sleep(.45)
                break
            await asyncio.sleep(.35)
    finally:
        await control.key_up("w")
    for _ in range(3):
        pixels = reference(await game.frame(fresh=True))
        if field_hud(pixels) and not climbing(controls(pixels)):
            game.ctx.log("已结束攀爬，重新测量角色与道路的位置")
            return
        await asyncio.sleep(.16)
    await release_wall(game)


class WalkMotion:
    """Check static map texture and terrain only while walking keys are already held."""

    def __init__(self):
        self.previous = None
        self.unchanged = 0
        self.next_sample = 0.

    def blocked(self, tiles):
        if tiles.captured_at < self.next_sample:
            return False
        self.next_sample = tiles.captured_at + .65
        mini = cv2.cvtColor(tiles.tile("mini"), cv2.COLOR_BGR2GRAY)
        y, x = np.ogrid[-38:38, -38:38]
        ring = (x*x+y*y > 13**2) & (x*x+y*y < 36**2)
        terrain = cv2.cvtColor(cv2.resize(tiles.tile("field"), (192, 83)), cv2.COLOR_BGR2GRAY)
        sides = np.hstack((terrain[20:66, 20:72], terrain[20:66, 120:172]))
        old = self.previous
        self.previous = (mini, sides)
        if old is None:
            return False
        edges = ring & (cv2.dilate(cv2.Canny(old[0], 14, 38), np.ones((3,3), np.uint8)) != 0)
        static = (edges.sum() >= 40 and np.percentile(cv2.absdiff(mini, old[0])[edges], 75) < 5
                  and np.percentile(cv2.absdiff(sides, old[1]), 70) < 8)
        self.unchanged = self.unchanged + 1 if static else 0
        return self.unchanged >= 3


# Convert the observed cone origin to tile pixel centres, including half-pixel resampling.
_left, _top, _width, _height, _w, _h = MINIMAP
_Y, _X = np.ogrid[:_h, :_w]
_X = _X + .5 - (MINIMAP_CONE_CENTER[0] - _left) * _w / _width
_Y = _Y + .5 - (MINIMAP_CONE_CENTER[1] - _top) * _h / _height
_RADIUS = np.hypot(_Y, _X) * _width / _w  # 1080p pixels
_CONE_RING = (_RADIUS >= 20) & (_RADIUS <= 48)
_CONE_DIRECTIONS = np.exp(1j*np.arctan2(_X, -_Y))[_CONE_RING]


def minimap(pixels):
    return minimap_tile(pixels, MINIMAP)


def cone_ring(mini):
    return cv2.cvtColor(mini, cv2.COLOR_BGR2GRAY)[_CONE_RING].astype(np.int16)


def cone_bearing(ring, background):
    # The camera cone brightens a sector around the stationary yellow avatar.
    # Subtract the same map's darkest observed layer to remove roads and pins.
    light = np.clip(ring - background - 5, 0, 43)
    weight = light.sum()
    vector = light @ _CONE_DIRECTIONS
    if weight < 520 or abs(vector) < .56*weight:
        return None
    return float(np.degrees(np.angle(vector)))


class CameraSweep:
    """A full scan requires a measured, directed revolution of the minimap view cone."""

    REWARD_STEP_DEGREES = 30
    REWARD_STEP_LIMIT = 360 // REWARD_STEP_DEGREES
    REWARD_WIDE_STEP_DEGREES = 36
    REWARD_WIDE_STEP_LIMIT = 360 // REWARD_WIDE_STEP_DEGREES

    async def reward_step(self, game, still_searching=None, *, degrees=REWARD_STEP_DEGREES):
        # At the diagnostic viewport, .016 widths turned stationary scenery by 2.41°.
        self.trusted = True
        await self.step(game, still_searching, mouse_fraction=.016 * degrees / 2.41)

    def __init__(self, mini, direction):
        self.rings = [cone_ring(mini)]
        self.direction = direction
        self.degrees = 0.
        self._swept_area = 0.
        self.stalled = self.attempts = 0
        self.complete = self.trusted = False
        self.next_read = 0.
        self.short_fraction = 0.06
        self._last_delta = None

    def short_done(self, elapsed):
        return self.degrees >= 80 or elapsed >= 3.

    def observe(self, mini):
        if self.complete:
            return 0.
        ring = cone_ring(mini)
        motion = np.abs(ring-self.rings[-1])
        # On a small turn only two thin wedges change (one lights up, one
        # goes dark). The former 15% motion test missed both for ~12° steps.
        change = float(np.mean(motion >= 10)) * 180
        self.stalled = self.stalled + 1 if change < 4 else 0
        self._swept_area += change
        self.rings.append(ring)
        rings = np.asarray(self.rings)
        # A single dark transition at the end of an ultimate would poison a
        # per-pixel minimum for the entire sweep. Roads/pins are stationary
        # throughout most samples, whereas the bright cone passes over them.
        # Interpolate the lower quantile so a newly added frame doesn't jump
        # the background by an entire sample during a short partial sweep.
        background = np.percentile(rings, 30, axis=0)
        bearings = [(i,a) for i,old in enumerate(rings) if (a:=cone_bearing(old, background)) is not None]
        segments = [((b-a+180) % 360-180)*self.direction for (i,a),(j,b) in zip(bearings,bearings[1:])
                    if j-i <= 5]
        self.degrees = sum(d for d in segments if abs(d) <= 110)
        delta = segments[-1] if segments else None
        # Before the first half turn, most of the cone can still be in the
        # background. Its exposed edges are a cone width apart even for a
        # tiny turn. Bound that provisional angle by the area that changed.
        if self._swept_area < 180 and delta is not None:
            self.degrees = max(-self._swept_area, min(self.degrees, self._swept_area))
            delta = max(-change, min(delta, change))
        self.complete = bool(segments and self.degrees >= 356)
        self._last_delta = delta or 0.
        return delta

    async def step(self, game, still_searching=None, *, short=False, mouse_fraction=None):
        if self.stalled >= 2:
            self.trusted = True
        self.attempts += 1
        await game.checkpoint()
        if self.trusted:
            # Recenter the cursor with the game's visible free-cursor modifier.
            # The following actual browser mouse motion then stays on the video.
            bounds = await game.browser.page.locator("#gameVideo video").bounding_box()
            if not bounds:
                raise TaskError("no_video", "镜头操作时游戏画面不可见")
            x, y = bounds["x"] + bounds["width"]*.5, bounds["y"] + bounds["height"]*.48
            ctl, mouse = game.browser.input, game.browser.page.mouse
            await ctl.key_down("Alt")
            try:
                await asyncio.sleep(.10)
                await mouse.move(x, y)
            finally:
                await ctl.key_up("Alt")
            await asyncio.sleep(.10)
            if still_searching is None or still_searching():
                if mouse_fraction is not None:
                    await mouse.move(x + self.direction * bounds["width"] * mouse_fraction, y, steps=3)
                elif short:
                    if self._last_delta is not None and self._last_delta < 12:
                        self.short_fraction = min(0.15, round(self.short_fraction * 1.4, 3))
                    elif self._last_delta is not None and self._last_delta > 55:
                        self.short_fraction = max(0.045, round(self.short_fraction * 0.78, 3))
                    await mouse.move(
                        x + self.direction * bounds["width"] * self.short_fraction, y, steps=2
                    )
                else:
                    await mouse.move(x + self.direction * bounds["width"] * 0.21, y, steps=5)
        else:
            if still_searching is None or still_searching():
                if short:
                    pulses = 1 if self.degrees >= 320 else 2
                    await relative_mouse(game.browser.page, self.direction * 75, 0, pulses=pulses)
                else:
                    pulses = 2 if 305 < self.degrees < 360 else 5
                    await relative_mouse(game.browser.page, self.direction * 115, 0, pulses=pulses)
        await asyncio.sleep(.19)
