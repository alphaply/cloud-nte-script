# SPDX-License-Identifier: GPL-3.0-only
"""Playwright input and video checkpoints for the imported OK-NTE routes."""

import asyncio
import sys
import time
from collections import deque
from dataclasses import dataclass
from types import SimpleNamespace

from cloud_nte.browser import TaskError
from cloud_nte.game.combat_capture import TILES, VideoTileSource
from cloud_nte.game.combat_hud import portrait_tiles
from cloud_nte.game.modules.heist.routes import vision
from cloud_nte.game.modules.heist.routes.base import AbortException, Timer
from cloud_nte.game.modules.heist.routes.camera import lobby_camera_view
from cloud_nte.game.targets import turn
from cloud_nte.game.visual import normalized_text

KEY_NAMES = {"lshift": "ShiftLeft", "shift": "ShiftLeft", "space": "Space", "esc": "Escape"}
FLOOR_REGION = (.012, .220, .235, .08)
FLOOR_TITLES = {1: "办公层", 2: "藏品层"}
class StageReached(Exception):
    """An optional diagnostic boundary, after inputs have been released."""


@dataclass
class Switch:
    role: str
    keys: list[str]
    expires: float


class BrowserHeist:
    CONF_FIGHTER = "战斗角色"
    ROLE_FIGHTER = "fighter"

    def __init__(self, game, roles, *, stop_after=None, trace=None):
        self.game = game
        self.roles = roles
        self.stop_after = stop_after
        self.trace = trace
        self.inputs = game.browser.input
        self.page = game.browser.page
        self.pointer = None
        self.held_buttons = set()
        self.lift_heading = None
        self.clock = SimpleNamespace(timer=Timer)
        self.config = {self.CONF_FIGHTER: [str(slot) for slot in roles["fighters"]]}
        self._dead_fighter_keys = set()
        self.current_fighter = None
        self.source = VideoTileSource(game)
        portraits = {f"slot{i}": TILES[f"slot{i}"][:4] for i in range(1, 5)}
        self.source.set_extra_regions({**portraits, **vision.REGIONS}, include_combat=False)
        self.video_lock = asyncio.Lock()
        self.latest = None
        self.pick_lock = asyncio.Lock()
        self.pick_at = None
        self.scroll_sign = -1
        self.scroll_steps = 0
        self.last_key_at = {}
        self.watch_result = None
        self.pending_switch = None
        self.failure = None
        self.tasks = ()
        self.floor = 0
        self.stages = []
        self.segment = "入场"
        self.started = time.perf_counter()
        self.recent = deque(maxlen=30)

    async def __aenter__(self):
        await self.game.checkpoint()
        self.tasks = (asyncio.create_task(self.quick_pick()), asyncio.create_task(self.watch()))
        return self

    async def __aexit__(self, _type, error, _traceback):
        if isinstance(error, TaskError):
            error.details.update(segment=self.segment, floor=self.floor, stages=list(self.stages),
                                 recent_inputs=list(self.recent))
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        for button in list(self.held_buttons):
            try:
                await self._dispatch_mouse("mouseReleased", button)
            except Exception:
                pass
        self.held_buttons.clear()
        await self.inputs.release()
        await self.source.close()
        if self.pointer:
            try:
                await self.pointer.detach()
            except Exception:
                pass
        self.game.current = None

    def event(self, action, **values):
        event = {"seconds": round(time.perf_counter() - self.started, 3), "segment": self.segment,
                 "floor": self.floor, "action": action, **values}
        self.recent.append(event)
        if self.trace is not None:
            self.trace.append(event)

    def log_round_info(self, message):
        self.segment = message
        self.event("segment")
        self.game.ctx.log(f"粉爪 {self.roles['route']} · {message}")

    def log_error(self, message):
        self.game.ctx.log(f"粉爪 {self.roles['route']} · {message}")

    def check(self):
        if self.failure:
            raise self.failure

    async def sleep(self, seconds):
        self.check()
        deadline = time.perf_counter() + seconds
        while (now := time.perf_counter()) < deadline:
            if sys.platform == "win32":
                # The Windows asyncio clock can round a series of recorded
                # key holds to 15.6 ms ticks. Python's native sleep uses a
                # high-resolution waitable timer and leaves the page loop free.
                slice_sec = min(0.25, max(0.0, deadline - now))
                await asyncio.to_thread(time.sleep, slice_sec)
            else:
                await asyncio.sleep(min(0.25, deadline - now))
            self.check()

    async def next_frame(self):
        return await self.tiles(fresh=True)

    async def send_key_down(self, key, after_sleep=0):
        self.check()
        if key == "f":
            if self.pick_at is None:
                self.pick_at = time.monotonic() + .3
            self.scroll_sign = -1
            self.event("pick_start")
            return
        await self.inputs.key_down(KEY_NAMES.get(key, key))
        self.event("down", key=key)
        await self.sleep(after_sleep)

    async def send_key_up(self, key, after_sleep=0):
        if key == "f":
            async with self.pick_lock:
                self.pick_at = None
                self.event("pick_end")
            return
        await self.inputs.key_up(KEY_NAMES.get(key, key))
        self.event("up", key=key)
        await self.sleep(after_sleep)

    async def tap_key(self, key, duration):
        self.check()
        key_name = KEY_NAMES.get(key, key)
        await self.inputs.key_down(key_name)
        self.event("down", key=key)
        try:
            await self.sleep(duration)
        finally:
            await self.inputs.key_up(key_name)
            self.event("up", key=key)

    async def send_key(self, key, down_time=.02, after_sleep=0, interval=0):
        key_group = KEY_NAMES.get(key, key)
        now = time.monotonic()
        if interval and now - self.last_key_at.get(key_group, -float("inf")) < interval:
            return
        self.last_key_at[key_group] = now
        if key == "f":
            async with self.pick_lock:
                await self.tap_key(key, down_time)
        else:
            await self.tap_key(key, down_time)
        await self.sleep(after_sleep)

    async def _video_bounds(self):
        bounds = await self.page.locator("#gameVideo video").bounding_box()
        if not bounds:
            raise TaskError("no_video", "游戏画面不可见")
        return bounds

    async def _cdp(self):
        if self.pointer is None:
            self.pointer = await self.game.browser.context.new_cdp_session(self.page)
        return self.pointer

    async def _dispatch_mouse(self, event_type, key="left", x=0.5, y=0.5):
        bounds = await self._video_bounds()
        cdp = await self._cdp()
        # CDP can address the game surface without injecting a mousemove
        # that the cloud game would interpret as a camera turn.
        buttons = {"left": 1, "right": 2, "middle": 4}[key] if event_type == "mousePressed" else 0
        await cdp.send(
            "Input.dispatchMouseEvent",
            {
                "type": event_type,
                "x": bounds["x"] + x * bounds["width"],
                "y": bounds["y"] + y * bounds["height"],
                "button": key,
                "buttons": buttons,
                "clickCount": 1,
            },
        )

    async def mouse_down(self, key="left"):
        self.check()
        await self._dispatch_mouse("mousePressed", key)
        self.held_buttons.add(key)
        self.event("mouse_down", key=key)

    async def mouse_up(self, key="left"):
        try:
            await self._dispatch_mouse("mouseReleased", key)
        finally:
            self.held_buttons.discard(key)
        self.event("mouse_up", key=key)

    async def click(self, x=None, y=None, key="left", down_time=.02, after_sleep=0):
        self.check()
        if x is None or y is None:
            await self.mouse_down(key)
            try:
                await self.sleep(down_time)
            finally:
                await self.mouse_up(key)
        else:
            await self.click_at(x, y, key, down_time)
        await self.sleep(after_sleep)

    click_relative = click

    async def click_at(self, x, y, key, down_time):
        try:
            await self._dispatch_mouse("mousePressed", key, x, y)
            self.held_buttons.add(key)
            self.event("mouse_down", key=key, x=x, y=y)
            await self.sleep(down_time)
        finally:
            try:
                await self._dispatch_mouse("mouseReleased", key, x, y)
            finally:
                self.held_buttons.discard(key)
            self.event("mouse_up", key=key, x=x, y=y)

    async def quick_pick(self):
        try:
            while True:
                await asyncio.sleep(.01)
                async with self.pick_lock:
                    began = time.monotonic()
                    if self.pick_at is None or began < self.pick_at:
                        continue
                    await self.tap_key("f", .002)
                    await self.sleep(.001)
                    # OK-NTE uses negative for a downward Windows wheel notch.
                    # Playwright/CDP uses a positive pixel delta for that direction.
                    await self.sleep(.01)
                    bounds = await self._video_bounds()
                    cdp = await self._cdp()
                    await cdp.send(
                        "Input.dispatchMouseEvent",
                        {
                            "type": "mouseWheel",
                            "x": bounds["x"] + 0.5 * bounds["width"],
                            "y": bounds["y"] + 0.5 * bounds["height"],
                            "deltaX": 0,
                            "deltaY": -120 * self.scroll_sign,
                        },
                    )
                    self.scroll_steps += 1
                    if self.scroll_steps == 3:
                        self.scroll_steps = 0
                        self.scroll_sign *= -1
                    self.pick_at = began + .2
        except Exception as error:
            self.failure = error
            await self.inputs.release()

    async def tiles(self, timeout=2, *, fresh=False):
        self.check()
        async with self.video_lock:
            if not fresh and self.latest and time.monotonic() - self.latest.captured_at <= .065:
                return self.latest
            self.latest = await self.fresh_tiles(self.source, timeout)
            return self.latest

    async def fresh_tiles(self, source, timeout):
        try:
            async with asyncio.timeout(timeout):
                while True:
                    frame = await source.capture()
                    if frame and time.monotonic() - frame.captured_at < 1:
                        return frame
                    await asyncio.sleep(0)
        except TimeoutError:
            pass
        raise TaskError("heist_frame_stale", "粉爪检查点未取得新视频帧")

    async def find_interac(self):
        return bool(vision.match((await self.tiles()).tile("interactable"), "interactable", .7))

    async def safe_prompt(self):
        return bool(vision.match((await self.tiles()).tile("prompt"), "heist_interac_lock_pick", .8))

    async def is_lock_pick_active(self):
        return vision.lock_active((await self.tiles()).tile("lock"))

    async def lock_pick_finished(self):
        return not await self.is_lock_pick_active()

    async def team_visible(self):
        tile = await self.tiles()
        return bool(vision.match(tile.tile("team"), "health_bar_slash", .72)
                    or await self.active_slot(tile))

    async def active_slot(self, tile=None):
        if tile is None:
            tile = await self.tiles()
        return portrait_tiles([tile.tile(f"slot{i}") for i in range(1, 5)])[0]

    async def extract_panel(self):
        return bool(vision.match((await self.tiles()).tile("exit"), "heist_exit_panel"))

    async def wait_until(self, predicate, *, time_out=10, settle_time=0, pre_action=None):
        deadline = Timer(time_out)
        first_seen = None
        while True:
            if pre_action:
                await pre_action()
            await self.next_frame()
            result = await predicate()
            if result:
                first_seen = first_seen or time.monotonic()
                if time.monotonic() - first_seen >= settle_time:
                    break
                continue
            first_seen = None
            if deadline.expired():
                break
        if self.trace is not None and predicate in (self.is_lock_pick_active, self.lock_pick_finished):
            self.event("lock_wait", predicate=predicate.__name__, matched=bool(result),
                       elapsed=round(time_out - deadline.remaining(), 3))
        return result

    async def wait_ocr(self, x, y, to_x, to_y, match, time_out=3):
        async def read():
            return any(hit.score >= .8 and match.search(normalized_text(hit.text))
                       for hit in await self.game.texts((x, y, to_x - x, to_y - y), fresh=True))

        return await self.wait_until(read, time_out=time_out)

    async def start_interaction_watch(self):
        self.watch_result = False


    async def stop_interaction_watch(self):
        found, self.watch_result = self.watch_result, None
        if found is False:
            raise AbortException(f"{self.segment}：录制路段内未出现交互提示")
        return bool(found)

    async def watch(self):
        try:
            while True:
                await asyncio.sleep(.1)
                if self.watch_result is False and await self.find_interac() and self.watch_result is False:
                    self.watch_result = True
                pending = self.pending_switch
                if pending and time.monotonic() >= pending.expires:
                    self.pending_switch = None
                elif pending and not await self.team_visible() and await self.revive_dialog():
                    if pending is self.pending_switch:
                        self.pending_switch = None
                        await self.recover_switch(pending.role, pending.keys)
        except Exception as error:
            self.failure = error
            await self.inputs.release()

    async def revive_dialog(self):
        return await self.game.find("使用复活道具", (.30, .16, .40, .17), contains=True, fresh=True)

    async def recover_switch(self, role, keys):
        await self.send_key("esc")
        if not await self.wait_until(self.team_visible, time_out=4):
            raise AbortException("复活窗口关闭后未回到角色界面")
        if role == self.ROLE_FIGHTER:
            self._dead_fighter_keys.add(keys[0])
        elif len(keys) < 2:
            raise AbortException(f"{role} 的 {keys[0]} 号位不可用")
        return await self._begin_character_switch(role, keys[1:], check_switched=True)


    async def _begin_character_switch(self, role, keys, check_switched=False):
        if not keys:
            raise AbortException(f"没有可用的 {role} 号位")
        key = keys[0]
        if role == self.ROLE_FIGHTER:
            self.current_fighter = key
        await self.send_key(key)
        pending = Switch(role, keys, time.monotonic() + 1)
        if not check_switched:
            self.pending_switch = pending
            return key
        self.pending_switch = None
        timer = Timer(10)
        while not timer.expired():
            if await self.active_slot() == int(key):
                return key
            if not await self.team_visible() and await self.revive_dialog():
                return await self.recover_switch(role, keys)
            await self.send_key(key, interval=.5)
            await self.sleep(.10)
        raise AbortException(f"{role} 的 {key} 号位切换未确认")

    async def switch_to_fighter(self, check_switched=False):
        keys = [key for key in self.config[self.CONF_FIGHTER] if key not in self._dead_fighter_keys]
        return await self._begin_character_switch(self.ROLE_FIGHTER, keys, check_switched)

    async def switch_to_avoider(self, check_switched=False):
        if self.roles["avoider"]:
            return await self._begin_character_switch("avoider", [str(self.roles["avoider"])], check_switched)

    async def switch_to_runner(self, check_switched=False):
        return await self._begin_character_switch("runner", [str(self.roles["runner"])], check_switched)

    def avoider_strategy_index(self):
        return ("shift", "attack", "g").index(self.roles["method"]) if self.roles["avoider"] else -1

    async def perform_avoidance_action(self):
        index = self.avoider_strategy_index()
        if index == 0:
            await self.send_key_down("w", after_sleep=.1)
            await self.send_key("lshift", down_time=1, after_sleep=.1)
            await self.send_key_up("w")
        elif index == 1:
            await self.click(down_time=.6)
        elif index == 2:
            await self.send_key("g", down_time=1)


    async def clear_current_combat(self):
        pre_bearing = None
        if self.roles["route"] == "B" and self.floor == 0:
            pre_bearing = await self.try_lift_bearing()
        key = await self.switch_to_fighter(check_switched=True)

        await self.wait_until(lambda: vision.video_enemy_bar(self.game, 100))
        deadline = Timer(60)
        clear_since = missing_since = None
        while not deadline.expired():
            await self.send_key_down("space", after_sleep=.05)
            await self.mouse_down()
            await self.sleep(.05)
            await self.send_key_up("space", after_sleep=.05)
            await self.mouse_up()
            await self.sleep(.5)
            if await self.team_visible():
                missing_since = None
                key = self.current_fighter or key
            else:
                missing_since = missing_since or time.monotonic()
                if time.monotonic() - missing_since > 1:
                    self._dead_fighter_keys.add(key)
                    await self.ensure_team()
                    key = await self.switch_to_fighter()
                    missing_since = None
            await self.send_key(key, down_time=.02)
            await self.next_frame()
            if await vision.video_enemy_bar(self.game, 10):
                clear_since = None
            else:
                clear_since = clear_since or time.monotonic()
                if time.monotonic() - clear_since > 2:
                    await self.switch_to_runner(check_switched=True)
                    if pre_bearing is not None:
                        current = await self.try_lift_bearing()
                        if current is not None and abs((pre_bearing - current + 180) % 360 - 180) > 12:
                            await self.face_first_lift(pre_bearing)
                    return
        raise AbortException("清场超过 60 秒")

    async def interaction_gone(self):
        return not await self.find_interac()

    async def wait_and_interact(self, direction=None, interact=True, key_up_sleep=.7,
                                is_lock=False, time_out=10, raise_timeout=False):
        found = await self.wait_until(self.find_interac, time_out=time_out)
        if interact and direction is not None:
            await self.send_key_up(direction, after_sleep=key_up_sleep)
        self.event("prompt", found=bool(found), lock=is_lock, direction=direction)
        if not found:
            if raise_timeout:
                raise AbortException(f"{self.segment}：等待交互提示超时")
            return False
        if not interact:
            return True
        await self.wait_until(self.interaction_gone, pre_action=lambda: self.send_key("f", interval=1))
        if is_lock:
            await self.wait_until(self.is_lock_pick_active, settle_time=.5, time_out=2)
            await self.wait_until(self.lock_pick_finished, settle_time=.5)
            return await self.interaction_gone()
        return True

    async def loot_safes_while_walking(self, direction=None, min_walk_time=0, time_out=10,
                                       hold=False, send_pick=False):
        timer, pick_timer = Timer(time_out), Timer(min_walk_time)
        picking = False
        if direction:
            await self.send_key_down(direction)
        while not timer.expired():
            if send_pick and not picking and pick_timer.expired():
                await self.send_key_down("f")
                picking = True
            if await self.safe_prompt():
                if not pick_timer.expired():
                    await self.sleep(pick_timer.remaining())
                    if send_pick and not picking:
                        await self.send_key_down("f")
                        picking = True
                started = time.monotonic()
                if direction:
                    await self.send_key_up(direction)
                await self.wait_until(self.is_lock_pick_active, settle_time=.5)
                await self.wait_until(self.lock_pick_finished, settle_time=.5)
                await self.sleep(.5)
                timer.extend(time.monotonic() - started)
                if direction:
                    await self.send_key_down(direction)
            await self.next_frame()
        if direction and not hold:
            await self.send_key_up(direction)

    async def wait_for_safe_loot(self, time_out=10, raise_timeout=False):
        timer = Timer(time_out)
        while not timer.expired():
            if await self.safe_prompt():
                await self.wait_until(self.is_lock_pick_active, settle_time=.5)
            if await self.is_lock_pick_active():
                await self.wait_until(self.lock_pick_finished, settle_time=.5)
                await self.sleep(.5)
                return
            await self.next_frame()
        if raise_timeout:
            raise AbortException("等待保险箱超时")

    async def team_hidden(self):
        return not await self.team_visible()

    async def ensure_team(self):
        if not await self.wait_until(self.team_visible, pre_action=lambda: self.send_key("esc", interval=2)):
            raise AbortException("未回到角色界面")

    async def try_open_exit(self, direction=None):
        if not await self.wait_until(self.find_interac):
            raise AbortException("未找到出口交互")
        if direction:
            await self.send_key_up(direction, after_sleep=.3)
        if await self.wait_until(self.team_hidden, pre_action=lambda: self.send_key("f", interval=2), time_out=2):
            if await self.wait_until(self.extract_panel, time_out=2):
                await self.sleep(.3)
                await self.ensure_team()
                return True
        return False

    async def walk_until_extract_panel(self, direction=None, time_out=10):
        if direction:
            await self.send_key_down(direction)
        try:
            await self.wait_until(self.extract_panel, pre_action=lambda: self.send_key("f", interval=.25),
                                  time_out=time_out)
        finally:
            if direction:
                await self.send_key_up(direction)

    async def sleep_send_key(self, time_out, key, interval=.2):
        timer = Timer(time_out)
        while not timer.expired():
            await self.send_key(key, interval=interval)
            await self.sleep(.01)

    async def wait_team_ui_settle(self):
        await self.wait_until(self.team_hidden, time_out=1)
        if not await self.wait_until(self.team_visible, time_out=30, settle_time=.25):
            raise AbortException("电梯转场后队伍尚未恢复")
        expected = self.floor + 1
        await self.sleep(.1)  # OK-NTE wait_in_team settles after a successful match.
        # await self.game.wait_text([f"LG{expected}", FLOOR_TITLES[expected]], FLOOR_REGION, timeout=15, contains=True)
        self.floor = expected
        self.finish_stage(f"elevator{expected}", verified=False)

    def finish_stage(self, name, *, verified=True):
        self.stages.append({"stage": name, "floor": self.floor, "verified": verified})
        self.event("stage", stage=name, verified=verified)
        if self.stop_after == name:
            raise StageReached

    async def try_lift_bearing(self, timeout=1.5):
        # Require agreement on two different video frames after skill/camera animation.
        timer = Timer(timeout)
        last_video = previous = None
        while not timer.expired():
            frame = await self.game.frame(fresh=True)
            video = self.game.last_video
            if video is not None and video[1] != last_video:
                last_video = video[1]
                _, bearing = lobby_camera_view(frame.pixels)
                if bearing is not None and previous is not None and abs((bearing-previous+180)%360-180) <= 5:
                    return bearing
                previous = bearing
            await self.sleep(.08)
        return None

    async def lift_bearing(self):
        bearing = await self.try_lift_bearing(timeout=3)
        if bearing is None:
            raise AbortException("第一部电梯前未读到稳定的小地图视锥，已停止前进")
        return bearing

    async def remember_lift_bearing(self):
        self.lift_heading = await self.lift_bearing()
        self.event("lift_heading", target=self.lift_heading)

    async def face_first_lift(self, target=None):
        target = self.lift_heading if target is None else target
        if target is None:
            return
        for attempt in range(16):
            bearing = await self.lift_bearing()
            delta = (target - bearing + 180) % 360 - 180
            self.event("lift_alignment", target=target, bearing=bearing, attempt=attempt)
            if abs(delta) <= 12:
                return
            if attempt < 15:
                bursts = max(1, min(4, int(abs(delta) // 18) + 1))
                dx = max(-120, min(120, delta * 4))
                await turn(self.game, dx, bursts=bursts)
                await self.sleep(.16)
        raise AbortException("清场后未能转回第一部电梯，已停止前进")
