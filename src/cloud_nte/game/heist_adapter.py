"""Cancellable browser implementation of the pinned OK-NTE route operations.

Combat fallback is deliberately a retreat signal. Input leases and fresh video
observations bound recorded motion; every mandatory door is a checkpoint.
"""

import asyncio
import inspect
import json
import time
from pathlib import Path
from types import SimpleNamespace

import cv2

from cloud_nte.browser import TaskError
from cloud_nte.game.combat_hud import portrait_state, reference_frame

ASSETS = Path(__file__).parent / "heist_routes/assets"


class Timer:
    def __init__(self, timeout, **_):
        self.deadline = time.monotonic() + timeout

    def expired(self):
        return time.monotonic() >= self.deadline


class HeistVision:
    def __init__(self):
        self.metadata = json.loads((ASSETS / "manifest.json").read_text())
        self.templates = {name: cv2.imread(str(ASSETS / f"{name}.png"))
                          for name in self.metadata}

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
        scores = cv2.matchTemplate(roi, template, cv2.TM_CCOEFF_NORMED)
        return cv2.minMaxLoc(scores)[1] >= threshold


class BrowserRoute:
    ROLE_FIGHTER = "fighter"
    CONF_FIGHTER = "fighters"

    def __init__(self, game, roles):
        self.game, self.roles = game, roles
        self.controls = game.browser.input
        self.clock = SimpleNamespace(timer=Timer, now=time.monotonic)
        self.config = {self.CONF_FIGHTER: [str(i) for i in roles["fighters"]]}
        self._dead_fighter_keys = set()
        self.vision = HeistVision()
        self.held = set()
        self.pick = False
        self.interaction_watch = False
        self.failure = None
        self.pixels = None
        self.last_seen = 0.0
        self.lease = time.monotonic()
        self.active_slot = None
        self.monitor = None
        self.next_pick = 0.0
        self.lock_started = None
        self.lock_directions = set()

    async def __aenter__(self):
        await self.observe()
        self.monitor = asyncio.create_task(self.watch())
        return self

    async def __aexit__(self, *_):
        if self.monitor:
            self.monitor.cancel()
            await asyncio.gather(self.monitor, return_exceptions=True)
        await self.controls.release()

    async def observe(self):
        async with asyncio.timeout(1.5):
            frame = await self.game.frame(fresh=True)
        self.pixels, self.last_seen = frame.pixels, time.monotonic()
        self.active_slot, usable, _ = portrait_state(reference_frame(frame.pixels))
        if self.active_slot and usable[self.active_slot-1] is False:
            raise TaskError("heist_character_depleted", "角色状态异常，退出本轮粉爪")

    async def watch(self):
        try:
            while True:
                await self.observe()
                if self.held and time.monotonic() - self.lease > 1.25:
                    raise TaskError("heist_input_lease_expired", "路线停止响应，已释放所有按键")
                if self.pick and time.monotonic() >= self.next_pick:
                    await self.controls.hold("f", .035)
                    self.next_pick = time.monotonic() + .22
                locking = self.interaction_watch and self.vision.match(
                    self.pixels, "heist_lock_pick", .72)
                if locking and self.lock_started is None:
                    self.lock_started = time.monotonic()
                    self.lock_directions = self.held & {"w", "a", "s", "d"}
                    for key in self.lock_directions:
                        await self.controls.key_up(key)
                elif self.lock_started is not None and not locking:
                    for key in self.lock_directions & self.held:
                        await self.controls.key_down(key)
                    self.lock_started = None
                    self.lock_directions.clear()
                if self.lock_started and time.monotonic()-self.lock_started > 15:
                    raise TaskError("heist_lock_timeout", "撬锁持续超时，退出本轮")
                await asyncio.sleep(.12)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.failure = exc
            await self.controls.release()

    def check(self):
        if self.failure:
            raise self.failure
        if time.monotonic() - self.last_seen > 2:
            raise TaskError("heist_frame_stale", "粉爪画面已过期，停止移动")
        self.lease = time.monotonic()

    async def sleep(self, seconds):
        remaining = max(0, seconds)
        while remaining > 0 or self.lock_started is not None:
            self.check()
            started, locked = time.monotonic(), self.lock_started is not None
            await asyncio.sleep(min(.08, max(.01, remaining)))
            if not locked:
                remaining -= time.monotonic()-started

    @staticmethod
    def key(value):
        return {"lshift": "Shift", "shift": "Shift", "space": "Space",
                "esc": "Escape"}.get(value.lower(), value.lower())

    async def send_key_down(self, key, after_sleep=0):
        self.check()
        key = self.key(key)
        if key == "f":
            self.pick = True
        else:
            self.held.add(key)
            await self.controls.key_down(key)
        await self.sleep(after_sleep)

    async def send_key_up(self, key, after_sleep=0):
        key = self.key(key)
        if key == "f":
            self.pick = False
        else:
            await self.controls.key_up(key)
            self.held.discard(key)
        await self.sleep(after_sleep)

    async def send_key(self, key, down_time=.06, after_sleep=0, interval=0, **_):
        if self.key(key) == "f":
            self.check()
            await self.controls.hold("f", min(.15, down_time))
            await self.sleep(max(after_sleep, interval - down_time))
            return
        await self.send_key_down(key)
        try:
            await self.sleep(down_time)
        finally:
            await self.send_key_up(key)
        await self.sleep(max(after_sleep, interval - down_time))

    async def click(self, x=None, y=None, key="left", down_time=.08, after_sleep=0, **_):
        self.check()
        if key == "left" and self.active_slot != self.roles["avoider"]:
            raise TaskError("heist_combat_disabled", "只允许浔使用避战长按，其他攻击已阻止")
        if key == "left" and self.roles["method"] != "hotori":
            raise TaskError("heist_combat_disabled", "当前避战角色不使用攻击动作")
        page = self.game.browser.page
        if x is not None and y is not None:
            bounds = await page.locator("#gameVideo video").bounding_box()
            if not bounds:
                raise TaskError("no_video", "游戏画面不可见")
            await page.mouse.move(bounds["x"] + x*bounds["width"],
                                  bounds["y"] + y*bounds["height"])
        await page.mouse.down(button=key)
        try:
            await self.sleep(down_time)
        finally:
            await page.mouse.up(button=key)
        await self.sleep(after_sleep)

    async def next_frame(self):
        await self.sleep(.1)

    async def find_interac(self):
        self.check()
        return self.vision.match(self.pixels, "interactable", .78)

    async def is_lock_pick_active(self):
        self.check()
        return self.vision.match(self.pixels, "heist_lock_pick", .72)

    async def lock_pick_finished(self):
        return not await self.is_lock_pick_active()

    async def wait_until(self, predicate, *, time_out=10, settle_time=0,
                         pre_action=None, raise_if_not_found=False, **_):
        deadline, stable = time.monotonic() + min(30, time_out), None
        while time.monotonic() < deadline:
            self.check()
            result = predicate()
            found = await result if inspect.isawaitable(result) else result
            if found:
                stable = stable or time.monotonic()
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
            raise TaskError("heist_checkpoint_timeout", "粉爪检查点未出现，撤退重试")
        return False

    async def wait_and_interact(self, direction=None, interact=True, key_up_sleep=.35,
                                is_lock=False, time_out=10, raise_timeout=False):
        found = await self.wait_until(self.find_interac, time_out=time_out)
        # Stop every held direction before reading a door, including diagonal motion.
        directions = self.held & {"w", "a", "s", "d"}
        for key in list(directions):
            await self.send_key_up(key)
        if not found:
            raise TaskError("heist_door_missing", "未到达预期交互点，退出本轮")
        if not interact:
            return True
        await self.sleep(key_up_sleep)
        await self.send_key("f")
        if is_lock:
            appeared = await self.wait_until(self.is_lock_pick_active, time_out=2)
            if appeared and not await self.wait_until(self.lock_pick_finished, time_out=15,
                                                       settle_time=.5):
                raise TaskError("heist_lock_timeout", "撬锁未结束，退出本轮")
        await self.sleep(.3)
        return True

    async def wait_for_safe_loot(self, time_out=10, raise_timeout=False):
        if await self.wait_until(self.is_lock_pick_active, time_out=time_out):
            return await self.wait_until(self.lock_pick_finished, time_out=15, settle_time=.5,
                                          raise_if_not_found=True)
        if raise_timeout:
            raise TaskError("heist_loot_unconfirmed", "未确认保险箱交互，停止本轮")
        return False

    async def loot_safes_while_walking(self, direction=None, min_walk_time=0, time_out=10,
                                      hold=False, send_pick=False):
        if direction:
            await self.send_key_down(direction)
        started = time.monotonic()
        await self.sleep(min_walk_time)
        if send_pick:
            self.pick = True
        while time.monotonic()-started < time_out:
            if await self.is_lock_pick_active():
                if direction:
                    await self.send_key_up(direction)
                locked = time.monotonic()
                await self.wait_until(self.lock_pick_finished, time_out=15, settle_time=.5,
                                      raise_if_not_found=True)
                started += time.monotonic()-locked
                if direction:
                    await self.send_key_down(direction)
            await self.sleep(.1)
        if direction and not hold:
            await self.send_key_up(direction)

    async def start_interaction_watch(self):
        self.interaction_watch = True

    async def stop_interaction_watch(self):
        self.interaction_watch = False

    async def _begin_character_switch(self, role, keys, check_switched=False):
        if not keys:
            raise TaskError("heist_role_missing", "没有可用的指定角色")
        # Fighter switching is used solely by the Sakiri crowd-control branch.
        slot = int(keys[0])
        if role == self.ROLE_FIGHTER and slot != self.roles.get("utility"):
            raise TaskError("heist_combat_disabled", "避战失败后不会自动切换战斗角色")
        await self.send_key(str(slot))
        deadline, stable = time.monotonic()+4, 0
        while time.monotonic() < deadline:
            self.check()
            stable = stable+1 if self.active_slot == slot else 0
            if stable >= 2:
                return True
            await self.sleep(.2)
        raise TaskError("heist_switch_unconfirmed", "未确认粉爪角色切换，停止当前路线")

    async def switch_to_runner(self, check_switched=False):
        return await self._begin_character_switch("runner", [self.roles["runner"]], True)

    async def switch_to_avoider(self, check_switched=False):
        return await self._begin_character_switch("avoider", [self.roles["avoider"]], True)

    def avoider_strategy_index(self):
        return {"skia": 0, "hotori": 1, "zankou": 2}[self.roles["method"]]

    async def perform_avoidance_action(self):
        if self.active_slot != self.roles["avoider"]:
            raise TaskError("heist_switch_unconfirmed", "避战角色未生效")
        if self.roles["method"] == "hotori":
            await self.click(down_time=.65)
        elif self.roles["method"] == "skia":
            await self.send_key("Shift", down_time=.8)
        else:
            await self.send_key("g")

    async def clear_current_combat(self):
        raise TaskError("heist_avoidance_failed", "避战失败，退出本轮；不进入战斗")

    async def wait_team_ui_settle(self):
        # Loading transitions may hide the timer, but must return to a live party HUD.
        deadline = time.monotonic()+25
        while time.monotonic() < deadline:
            if self.active_slot is not None:
                await self.sleep(.5)
                return
            await self.sleep(.2)
        raise TaskError("heist_floor_unconfirmed", "楼层切换后未确认队伍界面")

    async def wait_ocr(self, x, y, to_x, to_y, match, time_out=3, **_):
        # OCR is only used at stationary checkpoints, never while a direction is held.
        for key in list(self.held & {"w", "a", "s", "d"}):
            await self.send_key_up(key)
        deadline = time.monotonic()+time_out
        while time.monotonic() < deadline:
            self.lease = time.monotonic()
            if any(match.search(h.text) and h.score >= .85 for h in
                   await self.game.texts((x, y, to_x-x, to_y-y), fresh=True)):
                return True
            await self.sleep(.1)
        return False

    async def try_open_exit(self, direction=None):
        await self.wait_and_interact(direction, time_out=8)
        await self.sleep(.5)
        if self.vision.match(self.pixels, "heist_exit_panel", .8):
            await self.send_key("Escape")
            return True
        return False

    async def walk_until_extract_panel(self, direction=None, time_out=10):
        if direction:
            await self.send_key_down(direction)
        self.pick = True
        try:
            return await self.wait_until(lambda: self.vision.match(self.pixels, "heist_exit_panel"),
                                          time_out=time_out, raise_if_not_found=True)
        finally:
            self.pick = False
            for key in list(self.held & {"w", "a", "s", "d"}):
                await self.send_key_up(key)

    async def sleep_send_key(self, time_out, key, interval=.2):
        deadline = time.monotonic()+time_out
        while time.monotonic() < deadline:
            await self.send_key(key, interval=interval)

    def log_round_info(self, message):
        self.game.ctx.log("粉爪："+message)

    def log_error(self, message):
        self.game.ctx.log("粉爪："+message)
