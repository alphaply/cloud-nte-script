# SPDX-License-Identifier: GPL-3.0-only
"""Playwright input and video checkpoints for the imported OK-NTE routes."""

import asyncio
import sys
import time
from collections import deque
from dataclasses import dataclass
from types import SimpleNamespace

import cv2

from cloud_nte.browser import TaskError
from cloud_nte.game.overworld_field import CameraSweep
from cloud_nte.game.combat_capture import VideoTileSource
from cloud_nte.game.combat_hud import portrait_tiles
from cloud_nte.game.heist_routes import vision, vision_gallery, vision_lift
from cloud_nte.game.heist_routes.base import AbortException
from cloud_nte.game.heist_routes.vision_interaction import selected_interaction
from cloud_nte.game.visual import normalized_text

KEY_NAMES = {"lshift": "ShiftLeft", "shift": "ShiftLeft", "space": "Space", "esc": "Escape"}
FLOOR_REGION = (.012, .220, .235, .08)
FLOOR_TITLES = {1: "办公层", 2: "藏品层"}
FIGHTER_RETREAT_RATIO = .20


class StageReached(Exception):
    """An optional diagnostic boundary, after inputs have been released."""


class LobbyLiftBoarded(Exception):
    """The LG1 option was submitted. Resume at the route's floor check."""


class Timer:
    def __init__(self, timeout, **_):
        self.deadline = time.monotonic() + timeout

    def expired(self):
        return self.remaining() <= 0

    def remaining(self):
        return self.deadline - time.monotonic()

    def extend(self, seconds):
        self.deadline += seconds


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
        self.clock = SimpleNamespace(timer=Timer)
        self.config = {self.CONF_FIGHTER: [str(slot) for slot in roles["fighters"]]}
        self._dead_fighter_keys = set()
        self.resting_fighters = set()
        self.fighter_on_field = None
        self.fighter_health = {}
        self.fighter_health_ocr_at = {}
        self.low_health_frame = None
        self.source = VideoTileSource(game)
        self.gallery_source = None
        self.source.set_extra_regions({**vision.REGIONS, "lift_prompt": vision_lift.PROMPT_REGION})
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
        self.lobby_locks = 0
        self.door2_just_opened = False
        self.reception_recovery_attempted = False
        self.lobby_lift_reached = False
        self.last_unlocked_lift = None
        self.lobby_fight_heading = None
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
        await self.inputs.release()
        await self.source.close()
        if self.gallery_source is not None:
            await self.gallery_source.close()
        if self.pointer:
            await self.pointer.detach()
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
            # A patrol alert releases held inputs in the observer. Wake the
            # route promptly too, including during the recorded 7.46 s walk.
            wake = min(deadline, now + .20) if self.gallery_source is not None else deadline
            if sys.platform == "win32":
                # The Windows asyncio clock can round a series of recorded
                # key holds to 15.6 ms ticks. Python's native sleep uses a
                # high-resolution waitable timer and leaves the page loop free.
                await asyncio.to_thread(lambda: time.sleep(max(0, wake - time.perf_counter())))
            else:
                await asyncio.sleep(wake - now)
            self.check()

    async def next_frame(self):
        await self.tiles()
        await self.sleep(.1)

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
        if key in ("lshift", "shift") and down_time < .06:
            down_time = .06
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

    async def mouse_down(self, key="left"):
        self.check()
        await self.page.mouse.down(button=key)
        self.event("mouse_down", key=key)

    async def mouse_up(self, key="left"):
        await self.page.mouse.up(button=key)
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
        bounds = await self.page.locator("#gameVideo video").bounding_box()
        if not bounds:
            raise TaskError("no_video", "游戏画面不可见")
        if self.pointer is None:
            self.pointer = await self.game.browser.context.new_cdp_session(self.page)
        state = {"x": bounds["x"] + x * bounds["width"],
                 "y": bounds["y"] + y * bounds["height"], "button": key, "clickCount": 1}
        # CDP can address the recorded point without injecting a mousemove
        # that the cloud game would interpret as a camera turn.
        buttons = {"left": 1, "right": 2, "middle": 4}[key]
        try:
            await self.pointer.send("Input.dispatchMouseEvent", {**state, "type": "mousePressed",
                                                                 "buttons": buttons})
            self.event("mouse_down", key=key, x=x, y=y)
            await self.sleep(down_time)
        finally:
            await self.pointer.send("Input.dispatchMouseEvent", {**state, "type": "mouseReleased",
                                                                 "buttons": 0})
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
                    # OK-NTE uses negative for a downward Windows wheel notch.
                    # Playwright uses a positive pixel delta for that direction.
                    await self.page.mouse.wheel(0, -100 * self.scroll_sign)
                    self.scroll_steps += 1
                    if self.scroll_steps == 3:
                        self.scroll_steps = 0
                        self.scroll_sign *= -1
                    self.pick_at = began + .2
        except Exception as error:
            self.failure = error
            await self.inputs.release()

    async def tiles(self, timeout=2):
        self.check()
        async with self.video_lock:
            if self.latest and time.monotonic() - self.latest.captured_at <= .065:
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
                    await asyncio.sleep(.03)
        except TimeoutError:
            pass
        raise TaskError("heist_frame_stale", "粉爪检查点未取得新视频帧")

    async def find_interac(self):
        return bool(vision.match((await self.tiles()).tile("prompt"), "interactable", .74))

    async def safe_prompt(self):
        return bool(vision.match((await self.tiles()).tile("prompt"), "heist_interac_lock_pick", .8))

    async def force_open_prompt(self):
        return vision.force_open((await self.tiles()).tile("prompt"))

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

    async def lobby_lift_prompt(self):
        return vision_lift.elevator_prompt((await self.tiles()).tile("lift_prompt"))

    async def board_lobby_lift(self, time_out):
        # Movement into the car is already held by the upstream approach.
        async def destination():
            action = await self.lobby_lift_prompt()
            if action == "open":
                # The open option can return as W brings Sakiri back into range.
                await self.send_key("f", down_time=.10, interval=.8)
            return action == "board"

        try:
            seen = await self.wait_until(destination, time_out=time_out)
        finally:
            await self.send_key_up("w")
        if not seen:
            # Re-read the open doorway center so we nudge toward the cabin
            # instead of pushing further into a doorframe or side wall.
            pixels = (await self.game.frame(fresh=True)).pixels
            center = vision_lift.open_cabin_center(pixels) or vision_lift.open_cabin_floor_center(pixels)
            await self.send_key("s", down_time=.22)
            if center is not None and abs(center - .5) > .04:
                side = "a" if center < .5 else "d"
                dur = min(.55, max(.12, abs(center - .5) * 1.5))
                self.game.ctx.log(f"粉爪 · 第一部电梯未进轿厢，朝轿厢方向微调 {side} {dur:.2f}s")
                await self.send_key(side, down_time=dur)
            else:
                self.game.ctx.log("粉爪 · 第一部电梯未进轿厢，向右回中后重试进入")
                await self.send_key("d", down_time=.45)
            await self.send_key_down("w")
            try:
                seen = await self.wait_until(destination, time_out=3.0)
            finally:
                await self.send_key_up("w")
        if not seen:
            raise AbortException("接近第一部电梯后未看到轿厢内的前往 LG1")
        self.game.ctx.log("粉爪 · 已确认前往 LG1，乘坐第一部电梯")
        await self.send_key("f", down_time=.10)

        async def consumed():
            if await self.lobby_lift_prompt() != "board":
                return True
            # Nearby drops can occupy the selected row. Retry only while the
            # LG1 destination itself remains visible after the previous F.
            await self.send_key("f", down_time=.10, interval=.8)
            return False

        if not await self.wait_until(consumed, settle_time=.3, time_out=4):
            raise AbortException("第一部电梯乘坐选项仍在，未进入 LG1")
        self.event("lift_board", destination="LG1")
        raise LobbyLiftBoarded

    async def enter_visible_lobby_car(self, pixels=None):
        def visible_center(frame):
            center = vision_lift.open_cabin_center(frame)
            if center is not None:
                x, y, w, h = vision_lift.PROMPT_REGION
                height, width = frame.shape[:2]
                prompt = frame[round(y*height/1080):round((y+h)*height/1080),
                               round(x*width/1920):round((x+w)*width/1920)]
                prompt = cv2.resize(prompt, (w, h), interpolation=cv2.INTER_LINEAR)
                if vision_lift.elevator_prompt(prompt) in ("open", "lock"):
                    return None
            return center

        if pixels is None:
            pixels = (await self.game.frame(fresh=True)).pixels
        if visible_center(pixels) is None:
            return False
        # A dying guard's flash can illuminate the closed door like the car
        # floor for one frame. Recheck at rest before the first direction key.
        await self.sleep(.18)
        center = visible_center((await self.game.frame(fresh=True)).pixels)
        if center is None:
            return False
        self.game.ctx.log("粉爪 · 第一部电梯已露出轿厢，直接对准入口乘梯")
        self.event("lift_cabin_open", center=round(center, 3))
        for _ in range(2):
            offset = center - .5
            if abs(offset) <= .065:
                break
            await self.send_key("a" if offset < 0 else "d", down_time=min(.70, abs(offset) * 2.4))
            await self.sleep(.20)
            if await self.lobby_lift_prompt() == "board":
                await self.board_lobby_lift(1.0)
            center = vision_lift.open_cabin_center((await self.game.frame(fresh=True)).pixels)
            if center is None:
                break
        await self.send_key_down("w")
        await self.board_lobby_lift(4.5)

    async def open_lobby_cabin(self):
        self.game.ctx.log("粉爪 · 第一部电梯已解锁，按 F 开门并进入轿厢")
        # locate_lobby_lift saw the exact open option while approaching. Invoke
        # it before release/inertia makes the prompt disappear for a few frames.
        await self.send_key("f", down_time=.10)

        async def consume_open():
            action = await self.lobby_lift_prompt()
            if action != "open":
                return True
            await self.send_key("f", down_time=.1, interval=.55)
            return False

        if not await self.wait_until(consume_open, time_out=4, settle_time=.30):
            raise AbortException("第一部电梯开门选项未消失")
        await self.sleep(.45)
        await self.enter_visible_lobby_car()
        pixels = (await self.game.frame(fresh=True)).pixels
        center = vision_lift.open_cabin_floor_center(pixels)
        await self.send_key("s", down_time=.15)
        if center is not None:
            offset = center - .5
            if abs(offset) > .04:
                side = "a" if offset < 0 else "d"
                await self.send_key(side, down_time=min(.55, max(.12, abs(offset) * 1.5)))
        else:
            await self.send_key("a", down_time=.35)
        await self.send_key_down("w")

    async def open_and_board_lobby_lift(self):
        """After clearing the lift guards, locate the unlocked elevator, open it, and board LG1."""
        await self.enter_visible_lobby_car()
        prompt = await self.locate_lobby_lift()
        self.event("lift_prompt", seen=prompt)
        if not prompt:
            raise AbortException("清怪后第一部电梯未找到开门或前往 LG1")
        self.lobby_lift_reached = True
        if prompt == "lock":
            self.game.ctx.log("粉爪 · 第一部电梯仍显示强制开启，直接撬锁")
            await self.send_key("f", down_time=.10)
            if await self.wait_until(self.is_lock_pick_active, time_out=2.5):
                await self.wait_until(self.lock_pick_finished, settle_time=.25, time_out=9)
            prompt = await self.wait_until(self.lobby_lift_prompt, time_out=2.0)
        if prompt == "open":
            await self.open_lobby_cabin()
        await self.board_lobby_lift(3.65)

    async def approach_lobby_lift_lock(self, time_out, key_up_sleep):
        # W+D are already held. Freeze at the elevator's own menu, including
        # the case where killing the guard unlocks it before we arrive.
        try:
            prompt = await self.wait_until(self.lobby_lift_prompt, time_out=time_out)
        finally:
            await self.send_key_up("d")
            await self.send_key_up("w")
        self.event("lift_prompt", seen=prompt)
        if not prompt:
            raise AbortException("第一部电梯未找到强制开启、开门或前往 LG1")
        self.lobby_lift_reached = True
        await self.sleep(key_up_sleep)
        for attempt in range(2):
            if prompt == "lock":
                self.game.ctx.log("粉爪 · 第一部电梯强制开启")
                await self.send_key("f", down_time=.10)
                if await self.wait_until(self.is_lock_pick_active, time_out=2.5):
                    async def pick_ended_or_hurt():
                        return self.fighter_needs_relief() or await self.lock_pick_finished()

                    await self.wait_until(pick_ended_or_hurt, settle_time=.15, time_out=9)
                prompt = (await self.lobby_lift_prompt() if self.fighter_needs_relief()
                          else await self.wait_until(self.lobby_lift_prompt, time_out=1.3))
            if prompt in ("open", "board"):
                break
            await self.enter_visible_lobby_car()
            if attempt:
                raise AbortException("清怪后第一部电梯仍未出现开门或前往 LG1")
            self.game.ctx.log("粉爪 · 电梯撬锁未完成，按已配置战斗位清除警卫")
            await self.clear_lobby_lift_guard()
            prompt = await self.locate_lobby_lift()
        if prompt == "open":
            await self.open_lobby_cabin()
        await self.board_lobby_lift(3.65)

    async def jump_attack(self):
        await self.send_key("space", down_time=.06)
        await self.click(down_time=.10)
        await self.sleep(.40)

    async def observe_lobby_guard(self):
        """Return guard sightings on unlock, or request a grounded look after combat goes quiet."""
        clear_since = None
        previous_clear = None
        last_video = None
        clear_samples = 0
        unlocked_samples = 0
        last_unlock = None
        sightings = 0
        quiet_since = None
        while True:
            frame = await self.game.frame(fresh=True)
            video = self.game.last_video
            if video is None or video == last_video:
                await self.sleep(.20)
                continue
            state, center = await asyncio.to_thread(vision_lift.lobby_guard_and_lift, frame.pixels)
            last_video = video
            now = time.monotonic()
            if self.lobby_fight_heading is None and state in ("guard", "locked", "unlocked"):
                _, self.lobby_fight_heading = vision_lift.lobby_camera_view(frame.pixels)
            if state in ("clear", "locked", "unlocked"):
                quiet_since = now if quiet_since is None else quiet_since
            else:
                quiet_since = None
            if state in ("clear", "unlocked"):
                if previous_clear is None or now - previous_clear > 2.5:
                    clear_since = now
                    clear_samples = 0
                    unlocked_samples = 0
                previous_clear = now
                clear_samples += 1
                if state == "unlocked":
                    if last_unlock is None or now - last_unlock > 2.5:
                        unlocked_samples = 0
                    if center is not None:
                        if self.last_unlocked_lift and abs(center - self.last_unlocked_lift[1]) > .12:
                            unlocked_samples = 0
                        self.last_unlocked_lift = (now, center)
                    last_unlock = now
                    unlocked_samples += 1
                    if unlocked_samples >= 2 and clear_samples >= 3 and now - clear_since >= (2.5 if sightings else 5.0):
                        return sightings
            else:
                sightings += state == "guard"
                previous_clear = None
                self.last_unlocked_lift = None
            if (quiet_since is not None and now - quiet_since >= 7
                    and (last_unlock is None or now - last_unlock > 2.5)):
                self.event("lift_guard_quiet", guard_frames=sightings)
                return None
            await self.sleep(.20)

    async def inspect_lobby_lift_at_rest(self):
        # Sakiri and her umbrella can cover the unlocked fan on every jump.
        await self.sleep(.55)
        frame = await self.game.frame(fresh=True)
        mini, bearing = vision_lift.lobby_camera_view(frame.pixels)
        target = self.lobby_fight_heading
        if bearing is not None and target is not None:
            delta = (target - bearing + 180) % 360 - 180
            if abs(delta) >= 45:
                self.game.ctx.log(f"粉爪 · 受击后镜头偏转 {abs(delta):.0f}°，原地转回第一部电梯")
                sweep = CameraSweep(mini, 1 if delta > 0 else -1)
                for _ in range(10):
                    sweep.direction = 1 if delta > 0 else -1
                    await sweep.step(self.game, short=True)
                    frame = await self.game.frame(fresh=True)
                    mini, bearing = vision_lift.lobby_camera_view(frame.pixels)
                    sweep.observe(mini)
                    if bearing is None:
                        return False
                    delta = (target - bearing + 180) % 360 - 180
                    if abs(delta) < 14:
                        break
                else:
                    return False

        previous_video = None
        matches = 0
        deadline = Timer(2.8)
        while not deadline.expired():
            video = self.game.last_video
            if video is not None and video != previous_video:
                previous_video = video
                state, center = await asyncio.to_thread(vision_lift.lobby_guard_and_lift, frame.pixels)
                if state == "guard":
                    return False
                matches = matches + 1 if state == "unlocked" else 0
                if matches >= 2:
                    if center is not None:
                        self.last_unlocked_lift = (time.monotonic(), center)
                    return True
            await self.sleep(.12)
            frame = await self.game.frame(fresh=True)
        return False

    async def clear_lobby_lift_guard(self):
        slots = [str(slot) for slot in self.roles["fighters"]]
        deadline = Timer(60)
        attacks = 0
        while not deadline.expired():
            if self.fighter_needs_relief() or self.fighter_on_field not in slots:
                slot = await self._begin_character_switch(self.ROLE_FIGHTER, slots, check_switched=True)
                self.game.ctx.log(f"粉爪 · 电梯前由 {slot} 号位接替跳攻")
            observer = asyncio.create_task(self.observe_lobby_guard())
            try:
                while not deadline.expired():
                    if observer.done():
                        sightings = observer.result()
                        if sightings is None and not await self.inspect_lobby_lift_at_rest():
                            break
                        self.event("lift_guard_clear", attacks=attacks, guard_frames=sightings)
                        self.game.ctx.log(f"粉爪 · 守卫血条消失，第一部电梯已解锁，共跳攻 {attacks} 次")
                        return
                    if self.fighter_needs_relief():
                        break
                    await self.jump_attack()
                    attacks += 1
            finally:
                observer.cancel()
                await asyncio.gather(observer, return_exceptions=True)
        raise AbortException("第一部电梯清怪超过 60 秒")

    async def locate_lobby_lift(self):
        action = await self.lobby_lift_prompt()
        if action:
            return action
        # A fighter's skill may end facing the stairs. Recenter only until
        # the fan above this specific elevator is visible again.
        for key in (None, "s", "d", "d", "d"):
            if key:
                await self.send_key(key, down_time=.14)
                await self.click(.5, .5, key="middle", down_time=.15, after_sleep=.5)
            pixels = (await self.game.frame(fresh=True)).pixels
            await self.enter_visible_lobby_car(pixels)
            center = vision_lift.elevator_lamp(pixels, red=False)
            if center is None and key is None and self.last_unlocked_lift is not None:
                seen, previous_center = self.last_unlocked_lift
                if time.monotonic() - seen < 4:
                    # The jump camera can clip the white fan just as Sakiri
                    # lands. Its last position is valid until the first turn.
                    center = previous_center
            if center is not None:
                # The call pedestal stands just right of the door's centre.
                offset = center - .46
                if abs(offset) > .04:
                    await self.send_key("a" if offset < 0 else "d", down_time=min(.55, abs(offset) * 1.6))
            elif key is not None:
                continue
            # At landing the white fan can be clipped entirely. The character
            # was just jumping in front of this lift. Keep that heading for
            # the recording's W/D approach before attempting any camera turn.
            for direction, seconds in (("w", 3.2), ("d", 1.10)):
                await self.send_key_down(direction)
                try:
                    action = await self.wait_until(self.lobby_lift_prompt, time_out=seconds)
                finally:
                    await self.send_key_up(direction)
                if action:
                    return action
        raise AbortException("清怪后未重新定位第一部电梯门灯")

    async def wait_until(self, predicate, *, time_out=10, settle_time=0, pre_action=None):
        deadline = Timer(time_out)
        first_seen = None
        while not deadline.expired():
            if pre_action:
                await pre_action()
            result = await predicate()
            if result:
                first_seen = first_seen or time.monotonic()
                if time.monotonic() - first_seen >= settle_time:
                    return result
            else:
                first_seen = None
            await self.sleep(.08)
        return False

    async def wait_ocr(self, x, y, to_x, to_y, match, time_out=3):
        async def read():
            return any(hit.score >= .8 and match.search(normalized_text(hit.text))
                       for hit in await self.game.texts((x, y, to_x - x, to_y - y), fresh=True))

        return await self.wait_until(read, time_out=time_out)

    async def start_interaction_watch(self):
        self.watch_result = False

    async def stop_interaction_watch(self):
        found = self.watch_result
        self.watch_result = None
        if self.floor == 1 and self.segment == "LG1 WP2":
            pixels = (await self.game.frame(fresh=True)).pixels
            if vision_lift.office_safe_pair(pixels):
                self.game.ctx.log("粉爪 · 办公层激光使跑图延迟，已看到双保险箱，继续穿过金色门框")

                async def beyond_safes():
                    return vision_lift.office_safe_exit((await self.game.frame(fresh=True)).pixels)

                await self.send_key_down("w")
                try:
                    if not await self.wait_until(beyond_safes, time_out=5):
                        raise AbortException("办公层通过双保险箱后，未确认金色门框已打开")
                    await self.sleep(.60)
                finally:
                    await self.send_key_up("w")
                found = True
                self.event("office_safe_exit", evidence="paired_safes_and_open_door")
        self.event("interaction_watch", found=found)
        if found is False:
            raise AbortException(f"{self.segment}：录制路段内未出现交互提示")
        return bool(found)

    async def watch(self):
        next_gallery_check = 0.
        last_alert = None
        try:
            while True:
                await asyncio.sleep(.1)
                if self.gallery_source is not None and time.monotonic() >= next_gallery_check:
                    frame = await self.fresh_tiles(self.gallery_source, 2)
                    next_gallery_check = time.monotonic() + .25
                    scene = frame.tile("gallery_enemies")
                    markers = vision_gallery.enemy_markers(scene)
                    guard = bool(markers) and vision_lift.guard_bar_in(scene)
                    if guard or (markers and last_alert and frame.frame_id != last_alert.frame_id
                                 and .12 <= frame.captured_at - last_alert.captured_at < 1.2):
                        self.event("gallery_exposed", markers=markers, guard_health=guard, frame=frame.frame_id)
                        raise TaskError("heist_gallery_exposed", "藏品层已确认敌人追击，已停止跑图并退出本轮")
                    if not markers:
                        last_alert = None
                    else:
                        last_alert = frame
                if self.watch_result is False:
                    tile = (await self.tiles()).tile("prompt")
                    seen = vision.match(tile, "interactable", .74) or selected_interaction(tile)
                    if seen and self.watch_result is False:
                        self.watch_result = True
                if self.fighter_on_field is not None:
                    await self.observe_fighter_health()
                pending = self.pending_switch
                if pending is None:
                    continue
                if time.monotonic() >= pending.expires:
                    self.pending_switch = None
                elif not await self.team_visible() and await self.revive_dialog():
                    if pending is self.pending_switch:
                        self.pending_switch = None
                        await self.recover_switch(pending.role, pending.keys)
        except Exception as error:
            self.failure = error
            self.pick_at = None
            await self.inputs.release()

    def fighter_needs_relief(self):
        slot = self.fighter_on_field
        if slot not in self.resting_fighters:
            return False
        candidates = self.fighter_candidates(self.config[self.CONF_FIGHTER])
        return bool(candidates and candidates[0] != slot)

    def fighter_candidates(self, preferred):
        ordered = dict.fromkeys([*preferred, *self.config[self.CONF_FIGHTER]])
        available = [key for key in ordered if key not in self._dead_fighter_keys]
        healthy = [key for key in available if key not in self.resting_fighters]
        if healthy:
            return healthy + [key for key in available if key in self.resting_fighters]
        # If all survivors need healing, stay with the active fighter. When
        # returning from the runner, select the survivor with the most HP left.
        return sorted(available, key=lambda key: (
            key == self.fighter_on_field and self.fighter_health.get(key, 1) > 0,
            self.fighter_health.get(key, 0),
        ), reverse=True)

    async def observe_fighter_health(self):
        from cloud_nte.game.heist_routes.vision_health import read_health

        slot = self.fighter_on_field
        if slot is None:
            return
        # Fighter HP is a background observation. Skill cut-ins can hold the
        # encoded picture for several seconds even while the input loop runs.
        frame = await self.tiles(timeout=5)
        hud = await read_health(frame, self.game.vision, exact=False)
        if hud.active_slot != int(slot):
            self.low_health_frame = None
            return
        critical_bar = hud.ratio is not None and hud.ratio <= FIGHTER_RETREAT_RATIO
        possible_recovery = (slot in self.resting_fighters and hud.ratio is not None
                             and FIGHTER_RETREAT_RATIO < hud.ratio < .70)
        # The digits cover the center of the bar. Sample OCR at most once a
        # second per fighter, with an immediate check when it first turns low.
        if hud.hp is None and (hud.ratio in (None, .5) or critical_bar or possible_recovery):
            key = (slot, critical_bar)
            if frame.captured_at - self.fighter_health_ocr_at.get(key, -float("inf")) >= 1.0:
                self.fighter_health_ocr_at[key] = frame.captured_at
                hud = await read_health(frame, self.game.vision,
                                        exact=True if critical_bar or possible_recovery else None)
            elif not critical_bar:
                self.low_health_frame = None
                return
        if (slot != self.fighter_on_field or hud.active_slot != int(slot)
                or hud.ratio is None):
            self.low_health_frame = None
            return
        ratio = hud.ratio
        if hud.is_approximate and ratio <= FIGHTER_RETREAT_RATIO:
            # An ultimate cutscene can paint a red stripe where the HP bar
            # was. Accept a bar-only warning only on two separate HUD frames.
            if not vision.match(frame.tile("team"), "health_bar_slash", .72):
                self.low_health_frame = None
                return
            previous_frame = self.low_health_frame
            self.low_health_frame = (slot, frame.frame_id)
            if not previous_frame or previous_frame[0] != slot or previous_frame[1] == frame.frame_id:
                return
        else:
            self.low_health_frame = None
        if slot in self.resting_fighters and hud.is_approximate and FIGHTER_RETREAT_RATIO < ratio < .70:
            return  # The digits obscure the middle of the bar. Wait for a numeric confirmation.
        previous = self.fighter_health.get(slot)
        if (previous is None or abs(previous - ratio) >= .045
                or (previous <= FIGHTER_RETREAT_RATIO) != (ratio <= FIGHTER_RETREAT_RATIO)):
            self.event("fighter_health", slot=int(slot), hp=hud.hp, maximum=hud.hp_max,
                       ratio=round(ratio, 3), approximate=hud.is_approximate)
        self.fighter_health[slot] = ratio
        if ratio <= FIGHTER_RETREAT_RATIO and slot not in self.resting_fighters:
            self.resting_fighters.add(slot)
            amount = f"{hud.hp}/{hud.hp_max}" if hud.hp is not None else f"约 {ratio:.0%}"
            self.game.ctx.log(f"粉爪 · {slot} 号位剩余生命 {amount}，优先由健康战斗位接替")
        elif ratio > FIGHTER_RETREAT_RATIO:
            self.resting_fighters.discard(slot)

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
        if role == self.ROLE_FIGHTER:
            keys = self.fighter_candidates(keys)
            if not keys:
                raise TaskError("heist_fighters_depleted", "复活提示已确认全部配置战斗位倒下，退出本轮")
            if (keys[0] == self.fighter_on_field and keys[0] in self.resting_fighters
                    and await self.active_slot() == int(keys[0])):
                self.pending_switch = None
                return keys[0]
        self.fighter_on_field = None
        if not keys:
            raise AbortException(f"没有可用的 {role} 号位")
        self.pending_switch = None
        key = keys[0]
        if not check_switched and role == "runner" and self.floor == 2:
            active = await self.active_slot()
            if active == int(key):
                await self.send_key(key)
                return key
            if active is not None and active != int(key):
                await self.send_key(key)
                await self.sleep(.25)
                if await self.active_slot() != int(key):
                    raise AbortException("藏品层跑图角色不可用，提前止损退出本轮")
                return key
        if check_switched and await self.active_slot() == int(key):
            self.event("switch_confirmed", slot=int(key), already_active=True)
            if role == self.ROLE_FIGHTER:
                self.fighter_on_field = key
            return key
        self.event("switch", role=role, slot=int(key), confirm=check_switched)
        await self.send_key(key)
        if not check_switched:
            self.pending_switch = Switch(role, keys, time.monotonic() + 1)
            return key
        deadline = Timer(10)
        retry_at = time.monotonic() + .3
        step_free_after = time.monotonic() + 1.1
        at_open_gate = role == "avoider" and self.segment == "早雾、大厅前往LG1" and self.lobby_locks == 2
        first_match = False
        while not deadline.expired():
            if await self.active_slot() == int(key):
                if first_match:
                    self.event("switch_confirmed", slot=int(key))
                    if role == self.ROLE_FIGHTER:
                        self.fighter_on_field = key
                    return key
                first_match = True
            else:
                first_match = False
                if time.monotonic() >= retry_at:
                    if not await self.team_visible() and await self.revive_dialog():
                        return await self.recover_switch(role, keys)
                    if at_open_gate and time.monotonic() >= step_free_after:
                        # When Sakiri is wedged between the jamb and an umbrella
                        # guard, the game rejects switching until she steps free.
                        at_open_gate = False
                        self.game.ctx.log("粉爪 · 第二道门前换人未生效，先离开门框再切避战位")
                        await self.send_key("a", down_time=.22)
                        await self.send_key("w", down_time=.28)
                    await self.send_key(key)
                    retry_at = time.monotonic() + .3
            await self.sleep(.085)
        raise AbortException(f"{role} 的 {key} 号位切换未确认")

    async def switch_to_runner(self, check_switched=False):
        return await self._begin_character_switch("runner", [str(self.roles["runner"])], check_switched)

    async def switch_to_avoider(self, check_switched=False):
        if self.roles["avoider"] is not None:
            slot = await self._begin_character_switch("avoider", [str(self.roles["avoider"])], check_switched)
            if check_switched and self.segment == "早雾、大厅前往LG1" and self.lobby_locks >= 2:
                pixels = (await self.game.frame(fresh=True)).pixels
                if vision_lift.blocked_at_security_jamb(pixels):
                    self.game.ctx.log("粉爪 · 第二道门开口在左侧，离开右门框后穿门")
                    await self.send_key("a", down_time=.30)
            return slot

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
            await self.send_key("g", down_time=.10)

    async def wait_and_interact(self, direction=None, interact=True, key_up_sleep=.7,
                                is_lock=False, time_out=10, raise_timeout=False):
        skia_lobby = self.segment == "早雾、大厅前往LG1"
        cankou_lobby = self.segment == "残虹、大厅前往LG1"
        office_lift = self.floor == 1 and self.segment == "LG1 WP5 Buster 开始避战路线"
        if office_lift and direction == "w" and not is_lock:
            return await self.board_office_lift()
        if (skia_lobby or cankou_lobby) and direction == "d" and is_lock:
            return await self.approach_lobby_lift_lock(time_out, key_up_sleep)
        if (skia_lobby or cankou_lobby) and direction == "w" and not is_lock and self.lobby_lift_reached:
            return await self.board_lobby_lift(time_out)
        lobby_lock = is_lock and skia_lobby
        if lobby_lock:
            # An interrupted second lock is approached again after Sakiri's E.
            self.lobby_locks = min(self.lobby_locks + 1, 2)
        vault_safe = self.roles["route"] == "B" and is_lock and self.segment == "LG2 WP3镭射房"
        prompt = self.force_open_prompt if lobby_lock or (office_lift and is_lock) or vault_safe else self.find_interac
        second_gate = lobby_lock and self.lobby_locks == 2
        aligned = second_gate and await self.align_security_gate()
        if office_lift and is_lock:
            found = await self.align_office_lift_lock()
        else:
            found = await self.wait_until(prompt, time_out=time_out)
        if second_gate and not found and not aligned and await self.align_security_gate():
            found = await self.wait_until(prompt, time_out=.8)
        if interact and direction is not None:
            stop_sleep = .12 if second_gate or office_lift else key_up_sleep
            await self.send_key_up(direction, after_sleep=stop_sleep)
        if not found and lobby_lock and self.lobby_locks == 2:
            found = await self.realign_reception_desk(prompt, key_up_sleep)
        self.event("prompt", found=bool(found), lock=is_lock, direction=direction)
        self.game.ctx.log(f"粉爪 · {self.segment} · {'门锁' if is_lock else '交互'}"
                          f"{'出现' if found else '等待超时'}")
        if not found:
            if raise_timeout or lobby_lock or office_lift:
                raise AbortException(f"{self.segment}：等待交互提示超时")
            return False
        if not interact:
            return True
        if lobby_lock:
            return await self.unlock_lobby_door()
        if office_lift and is_lock:
            return await self.unlock_office_lift()

        async def gone():
            return not await prompt()

        await self.wait_until(gone, pre_action=lambda: self.send_key("f", interval=1))
        if vault_safe:
            # This safe is optional in the loot layout. When it exists, the
            # drop row appears after the dial finishes. A brief loss of its
            # caption cannot start the movement away from the case.
            async def drop_ready():
                frame = await self.tiles()
                menu = frame.tile("prompt")
                return (selected_interaction(menu) and not vision.force_open(menu)
                        and not vision.lock_active(frame.tile("lock")))

            if not await self.wait_until(drop_ready, time_out=13, settle_time=.15):
                raise AbortException("镭射房入口保险箱未出现撬锁后的掉落物")
            await self.finish_safe_loot()
            return True
        if is_lock:
            started = await self.wait_until(self.is_lock_pick_active, settle_time=.5, time_out=2)
            self.event("lock_animation", seen=bool(started))
            if not await self.wait_until(self.lock_pick_finished, settle_time=.5):
                raise AbortException(f"{self.segment}：撬锁动画未结束")
            return not await prompt()
        return True

    async def office_lift_destination(self):
        return vision_lift.office_lg2_prompt((await self.tiles()).tile("lift_prompt"))

    async def unlock_office_lift(self):
        for attempt in range(2):
            await self.send_key("f")
            started = await self.wait_until(self.is_lock_pick_active, settle_time=.30, time_out=2.5)
            self.event("lock_animation", seen=bool(started), attempt=attempt + 1)
            if started:
                if await self.wait_until(self.lock_pick_finished, settle_time=.24, time_out=13):
                    return True  # The next recorded input immediately holds W into the cabin.
                raise AbortException("第二部电梯撬锁动画仍未结束")
            if await self.office_lift_destination():
                return True
            if not await self.force_open_prompt():
                break
        raise AbortException("第二部电梯未确认开始撬锁")

    async def board_office_lift(self):
        async def prompt():
            nonlocal locked_since
            frame = await self.tiles()
            if vision_lift.office_lg2_prompt(frame.tile("lift_prompt")):
                return "board"
            if vision.force_open(frame.tile("prompt")):
                if locked_since is None:
                    locked_since = frame.captured_at
                elif frame.captured_at - locked_since >= .20:
                    return "locked"
            else:
                locked_since = None

        for attempt in range(3):
            locked_since = None
            # W is already down. Cross the threshold while the doors open and
            # press F as soon as the actual LG2 destination appears.
            try:
                cue = await self.wait_until(prompt, time_out=5)
                if cue == "board":
                    await self.send_key("f", down_time=.06)
                    self.event("office_lift_board", destination="LG2")
            finally:
                await self.send_key_up("w")
            if cue == "board":
                self.game.ctx.log("粉爪 · 已进入第二部电梯，按 F 前往 LG2 藏品层")
                await self.sleep(.35)
                if await self.office_lift_destination():
                    await self.send_key("f", down_time=.06)
                return True
            if cue != "locked" or attempt == 2:
                break
            self.game.ctx.log("粉爪 · 第二部电梯再次显示强制开启，战斗位清掉门边守卫后重新开锁")
            await self.clear_current_combat(office_lift=True)
            if not await self.align_office_lift_lock():
                break
            await self.unlock_office_lift()
            await self.send_key_down("w")
        raise AbortException("第二部电梯进门后未看到前往 LG2 藏品层")

    async def align_office_lift_lock(self):
        if await self.wait_until(self.force_open_prompt, time_out=.65):
            return True
        # The call panel is just right of the closed doors. A small sideways
        # error after the burrow leaves Mint facing the door with no F option.
        for _ in range(3):
            frame = await self.game.frame(fresh=True)
            center = vision_lift.office_lift_center(frame.pixels)
            if center is None:
                break
            offset = center - .49
            key = "d" if offset >= 0 else "a"
            duration = min(.45, .12 + 1.7 * abs(offset))
            self.event("align_office_lift", lamp=round(center, 3), key=key, seconds_held=round(duration, 3))
            self.game.ctx.log("粉爪 · 已定位第二部电梯门框，移向门旁的强制开启位置")
            await self.send_key(key, down_time=duration)
            await self.send_key_down("w")
            try:
                if await self.wait_until(self.force_open_prompt, time_out=.70):
                    return True
            finally:
                await self.send_key_up("w")
        return False

    async def align_security_gate(self):
        # The caller is holding W toward the second lock. At a projecting
        # pillar, diagonal movement leaves the fighter pressed into its base.
        if await self.force_open_prompt():
            return False
        frame = await self.game.frame(fresh=True)
        offset = vision.security_gate_offset(frame.pixels)
        if offset is None or abs(offset) < .15:
            return False
        try:
            for attempt in (1, 2):
                side = "a" if offset < 0 else "d"
                back = .58 if abs(offset) >= .45 else .32
                sideways = min(1.28 if attempt == 1 else .82, .14 + 1.25 * abs(offset))
                self.game.ctx.log(f"粉爪 · 第二道门在{'左' if offset < 0 else '右'}侧，"
                                  f"后退离开柱脚，再横移对门（第 {attempt} 次）")
                self.event("align_security_gate", offset=round(offset, 3), key=side,
                           back_seconds=back, side_seconds=round(sideways, 3), attempt=attempt)
                await self.send_key_up("w")
                await self.send_key("s", down_time=back)
                await self.send_key(side, down_time=sideways)
                await self.send_key_down("w")
                if await self.wait_until(self.force_open_prompt, time_out=1.4) or attempt == 2:
                    break
                frame = await self.game.frame(fresh=True)
                offset = vision.security_gate_offset(frame.pixels)
                if offset is None or abs(offset) < .15:
                    break
        except BaseException:
            await self.send_key_up("w")
            raise
        # wait_and_interact owns the forward approach and releases W as soon
        # as the actual force-open option is visible.
        return True

    async def unlock_lobby_door(self):
        if self.lobby_locks == 2:
            return await self.unlock_security_gate()
        # The first two gates animate for about four seconds. Disappearance of
        # the F label alone can also mean the player stepped out of range.
        async def interact_if_present():
            if await self.force_open_prompt():
                await self.send_key("f", interval=1)

        next_ocr, text_seen = 0., False

        async def picking():
            nonlocal next_ocr, text_seen
            tile = (await self.tiles()).tile("lock")
            if vision.lock_active(tile):
                return True
            if time.perf_counter() >= next_ocr:
                # Use the *same* decoded frame as the template check. Only the
                # caption beneath the circle is passed to the OCR engine.
                read = await asyncio.to_thread(self.game.vision.text, tile, (20, 142, 185, 87))
                text_seen = any(score >= .72 and any(word in normalized_text(label) for word in
                                ("撬锁中", "撬鎖中")) for label, score in zip(read["texts"], read["scores"]))
                next_ocr = time.perf_counter() + .4
            return text_seen

        async def finished_picking():
            return not await picking()

        started = await self.wait_until(picking, pre_action=interact_if_present,
                                        settle_time=.15, time_out=5)
        self.event("lock_animation", seen=bool(started), door=self.lobby_locks)
        if not started:
            if self.lobby_locks == 1:
                async def open_corridor():
                    return vision.lobby_entry_open((await self.game.frame(fresh=True)).pixels)

                if await self.wait_until(open_corridor, time_out=2.5, settle_time=.18):
                    self.event("lock_finished", door=1, opened=True, evidence="reception_corridor")
                    self.game.ctx.log("粉爪 · 第一道门已打开，已看见门内接待通道")
                    return True
            raise AbortException(f"大厅第 {self.lobby_locks} 道门未确认开始撬锁")
        settle = .25 if self.lobby_locks == 1 else .5
        if not await self.wait_until(finished_picking, settle_time=settle):
            raise AbortException(f"大厅第 {self.lobby_locks} 道门撬锁动画未结束")
        finished = not await self.force_open_prompt()
        self.event("lock_finished", door=self.lobby_locks, opened=finished)
        if self.lobby_locks == 1 and not finished:
            raise AbortException("大厅第 1 道门撬锁中断")
        return finished

    async def unlock_security_gate(self):
        """Control the lobby guards with Sakiri's E, then pick Door 2 using fast tile checks."""
        sakiri = self.roles.get("sakiri_slot")
        if sakiri is not None and self.fighter_on_field == str(sakiri):
            self.game.ctx.log("粉爪 · 第二道门前早雾立即长按 E 控怪")
            await self.send_key("e", down_time=2.40, after_sleep=.05)
        deadline = Timer(22)
        attempt = 0

        async def passage_open():
            return vision.security_passage_open((await self.game.frame(fresh=True)).pixels)

        def mark_open(evidence):
            self.door2_just_opened = True
            self.event("lock_finished", door=2, opened=True, evidence=evidence)
            return True

        while not deadline.expired():
            if not await self.force_open_prompt() and not await self.is_lock_pick_active():
                if attempt and await self.wait_until(passage_open, time_out=3.5, settle_time=.18):
                    return mark_open("open_grille")
                await self.send_key_down("w")
                try:
                    if not await self.wait_until(self.force_open_prompt, time_out=1.5):
                        await self.align_security_gate()
                finally:
                    await self.send_key_up("w", after_sleep=.10)
            if self.fighter_needs_relief() and not await self.is_lock_pick_active():
                slots = [str(slot) for slot in self.roles["fighters"]]
                slot = await self._begin_character_switch(self.ROLE_FIGHTER, slots, check_switched=True)
                self.game.ctx.log(f"粉爪 · 第二道门前由 {slot} 号位接替撬锁")
            if await self.force_open_prompt():
                attempt += 1
                await self.send_key("f", down_time=.08)
                self.event("security_gate_pick", attempt=attempt)
            # A full pick shows the stationary caption for about four seconds.
            # A guard can knock Sakiri back far enough to hide both the prompt
            # and the grille. Require sustained picking before trusting its end.
            started = await self.wait_until(self.is_lock_pick_active, settle_time=2.0, time_out=4.5)
            if started:
                self.event("lock_animation", door=2, seen=True)
                finished = await self.wait_until(self.lock_pick_finished, settle_time=.35, time_out=9)
                await self.sleep(.20)
                if finished and not await self.force_open_prompt():
                    return mark_open("completed_pick")
                self.game.ctx.log("粉爪 · 第二道门撬锁被打断，继续重试")
            await self.sleep(.08)
        raise AbortException("第二道门重试后仍未确认格栅打开")

    async def realign_reception_desk(self, prompt, key_up_sleep):
        pixels = (await self.game.frame(fresh=True)).pixels
        if not vision.at_reception_desk(pixels):
            return False
        return await self.clear_reception_desk(prompt, key_up_sleep)

    async def clear_reception_desk(self, prompt, key_up_sleep):
        """From the confirmed desk, clear the right end before approaching the lock."""
        if self.reception_recovery_attempted:
            return False
        self.reception_recovery_attempted = True
        self.game.ctx.log("粉爪 · 第 2 道门前确认接待桌，从右端离桌，沿走廊找强制开启")
        self.event("reception_desk")
        slot = self.roles.get("sakiri_slot")
        if slot and str(slot) not in self._dead_fighter_keys:
            selected = await self._begin_character_switch(self.ROLE_FIGHTER, [str(slot)],
                                                          check_switched=True)
            if selected == str(slot):
                await self.send_key("e", down_time=2.60, after_sleep=.12)
        await self.send_key("d", down_time=1.15)
        await self.send_key_down("w")
        try:
            if await self.wait_until(prompt, time_out=5.5):
                return True
            if await self.align_security_gate():
                return await self.wait_until(prompt, time_out=.8)
            return False
        finally:
            await self.send_key_up("w", after_sleep=key_up_sleep)

    async def loot_safes_while_walking(self, direction=None, min_walk_time=0, time_out=10,
                                      hold=False, send_pick=False):
        route_timer, pick_timer = Timer(time_out), Timer(min_walk_time)
        pick_started = False
        walking = False
        try:
            if direction:
                await self.send_key_down(direction)
                walking = True
            while not route_timer.expired():
                if send_pick and not pick_started and pick_timer.expired():
                    await self.send_key_down("f")
                    pick_started = True
                active = await self.is_lock_pick_active()
                if active or await self.safe_prompt():
                    if not active:
                        await self.sleep(pick_timer.remaining())
                    if send_pick and not pick_started:
                        await self.send_key_down("f")
                        pick_started = True
                    paused = time.monotonic()
                    if walking:
                        await self.send_key_up(direction)
                        walking = False
                    if not active and not await self.wait_until(self.is_lock_pick_active, time_out=3):
                        raise AbortException(f"{self.segment}：保险箱提示出现但撬锁未启动")
                    await self.finish_safe_loot()
                    route_timer.extend(time.monotonic() - paused)
                    if direction:
                        await self.send_key_down(direction)
                        walking = True
                await self.next_frame()

            if walking and not hold:
                await self.send_key_up(direction)
                walking = False
            # The last quick-pick F can start an animation just as the walk ends.
            # Observe at rest, or use the current frame if the next leg needs W held.
            if hold:
                active = await self.is_lock_pick_active()
            else:
                active = await self.wait_until(self.is_lock_pick_active, time_out=.65)
            if active:
                if walking:
                    await self.send_key_up(direction)
                    walking = False
                await self.finish_safe_loot()
                if direction and hold:
                    await self.send_key_down(direction)
            if not hold and self.pick_at is not None:
                # Prevent quick_pick from starting a new safe lockpick during the
                # brief sleep before the route's send_key_up("f").
                self.pick_at = max(self.pick_at, time.monotonic() + .25)
        except BaseException:
            if walking:
                await self.send_key_up(direction)
            raise

    async def finish_safe_loot(self):
        self.event("safe_unlock_started")
        if not await self.wait_until(self.lock_pick_finished, settle_time=.5):
            raise AbortException(f"{self.segment}：保险箱撬锁动画未结束")
        # The loot row appears when the dial disappears. Keep quick-pick running
        # at the safe until the selected drop leaves the menu.
        async def drop_collected():
            tile = (await self.tiles()).tile("prompt")
            selected = selected_interaction(tile) or vision.match(tile, "interactable", .74)
            if not selected:
                return True
            y = round(selected[1])
            if vision.force_open(tile[max(0, y - 22):y + 23]):
                return True
            if self.pick_at is None:
                await self.send_key("f", down_time=.06, interval=.2)
            return False

        if not await self.wait_until(drop_collected, time_out=3, settle_time=.5):
            raise AbortException(f"{self.segment}：撬锁完毕但保险箱掉落物仍未拾取")
        self.event("safe_unlock_finished")

    async def wait_for_safe_loot(self, time_out=10, raise_timeout=False):
        if await self.wait_until(self.is_lock_pick_active, time_out=time_out):
            await self.finish_safe_loot()
            return True
        if raise_timeout:
            raise AbortException(f"{self.segment}：等待保险箱超时")
        return False

    async def sleep_send_key(self, time_out, key, interval=.2):
        deadline = Timer(time_out)
        while not deadline.expired():
            await self.send_key(key, interval=interval)
            await self.sleep(.01)

    async def try_open_exit(self, direction=None):
        async def state():
            frame = await self.tiles()
            if vision.match(frame.tile("exit"), "heist_exit_panel"):
                return "preview"
            if vision_gallery.label_visible(frame.tile("gallery_exit_message"), "extraction_closed", .81):
                return "closed"
            if vision_gallery.label_visible(frame.tile("lift_prompt"), "extraction_point", .76):
                return "prompt"

        first_b = self.segment == "LG2 WP1尝试出口1" and self.roles["route"] == "B" and direction == "w"
        try:
            # At the first door the recording already walked W for 2.81 s.
            # A long forward search passes the door and ends at the far wall.
            found = await self.wait_until(state, time_out=.75 if first_b else 10)
        finally:
            if direction:
                await self.send_key_up(direction)
        if first_b and not found:
            self.game.ctx.log("粉爪 · 已到一号撤离门旁，向左靠近后重新查看撤离点提示")
            for key, duration in (("a", .22), ("a", .22), ("s", .28), ("w", .56)):
                await self.send_key(key, down_time=duration)
                found = await self.wait_until(state, time_out=.50)
                self.event("align_first_exit", key=key, seconds_held=duration, found=found or None)
                if found:
                    break
        if not found:
            raise AbortException(f"{self.segment}：未找到撤离点交互")

        async def result():
            status = await state()
            return status if status in ("preview", "closed") else None

        for _ in range(2):
            if found != "prompt":
                break
            await self.send_key("f", down_time=.06)
            found = await self.wait_until(result, time_out=3.0) or await state()
        if found == "closed":
            self.event("exit_unavailable", evidence="撤离点已关闭")
            return False
        if found != "preview":
            raise AbortException(f"{self.segment}：撤离点反馈未确认")

        await self.sleep(.30)

        async def back_in_gallery():
            if await self.extract_panel():
                await self.send_key("esc", down_time=.08, interval=1.5)
                return False
            return await self.team_visible()

        if not await self.wait_until(back_in_gallery, time_out=5, settle_time=.22):
            raise AbortException("按 Esc 关闭撤离预览后未回到藏品层")
        self.event("exit_available", evidence="关闭撤离预览后恢复角色界面")
        return True

    async def wait_gallery_crossing(self, position="一号撤离点"):
        tile, read_light, clear_window, timeout = {
            "一号撤离点": ("gallery_aisle", vision_gallery.patrol_light, .90, 22),
            "展柜通道": ("gallery_counter_lane", vision_gallery.counter_patrol_light, .35, 35),
            # The return beam can arrive after 18 s and leave just past 22 s.
            "回程壁龛": ("gallery_side_wall", vision_gallery.side_patrol_light, None, 35),
            "档案室门口": ("gallery_archive_door", vision_gallery.archive_patrol_light, None, 35),
        }[position]
        self.game.ctx.log(f"粉爪 · {position}观察右侧走廊巡逻扫描")
        last_at = near_at = clear_since = None
        previous = None
        deadline = Timer(timeout)
        while not deadline.expired():
            frame = await self.tiles()
            if last_at != frame.captured_at:
                if last_at is not None and frame.captured_at - last_at > .55:
                    near_at = clear_since = None
                last_at = frame.captured_at
                light = read_light(frame.tile(tile))
                if light != previous:
                    self.event("gallery_patrol", position=position, light=light)
                    previous = light
                if light == "near":
                    near_at = last_at
                if light == "clear":
                    clear_since = last_at if clear_since is None else clear_since
                    crossed = near_at is not None and last_at - near_at < 3
                    if ((crossed and last_at - clear_since >= .25)
                            or (clear_window is not None and last_at - clear_since >= clear_window)):
                        self.event("gallery_crossing", position=position, saw_pass=crossed)
                        self.game.ctx.log(f"粉爪 · {position}右侧走廊已清空，继续跑图")
                        return
                else:
                    clear_since = None
            await self.sleep(.05)
        raise AbortException(f"{position}未确认巡逻扫描离开")

    async def walk_until_extract_panel(self, direction=None, time_out=10):
        if direction:
            await self.send_key_down(direction)
        try:
            if not await self.wait_until(self.extract_panel, time_out=time_out,
                                         pre_action=lambda: self.send_key("f", interval=.25)):
                raise AbortException(f"{self.segment}：未看到安全撤离面板")
            return True
        finally:
            if direction:
                await self.send_key_up(direction)

    async def wait_team_ui_settle(self):
        expected = self.floor + 1
        # Wait for the elevator loading transition to hide and restore the HUD,
        # matching OK-NTE's exact timing without a ~2s full-screen OCR delay
        # that would desync LG1/LG2 drone and laser cycles.
        hid = await self.wait_until(self.team_hidden, time_out=4.5, settle_time=.20)
        if not await self.wait_until(self.team_visible, time_out=15, settle_time=.35):
            raise AbortException(f"乘梯后未确认 LG{expected} 的队伍界面")
        if not hid:
            await self.game.wait_text([f"LG{expected}", FLOOR_TITLES[expected]], FLOOR_REGION,
                                      timeout=8, contains=True)
        elif expected == 2:
            # Lift 2 shows the HUD ~0.6s before Mint finishes materializing and accepts W.
            await self.sleep(.55)
        if expected == 2:
            async with self.video_lock:
                self.source.jpeg = True
                self.source.set_extra_regions({**vision.REGIONS, "lift_prompt": vision_lift.PROMPT_REGION,
                                               **vision_gallery.REGIONS})
                self.latest = None
            # Monitoring pursuers during fixed walks needs one crop. Drawing
            # the entire HUD here delayed key releases by up to 0.30 s on B.
            self.gallery_source = VideoTileSource(self.game, capture_key="__cloudNteGalleryCapture")
            self.gallery_source.jpeg = True
            self.gallery_source.set_extra_regions({"gallery_enemies": vision_gallery.ENEMY_REGION},
                                                  include_combat=False)
        self.floor = expected
        self.finish_stage(f"elevator{expected}")

    async def team_hidden(self):
        return not await self.team_visible()

    def finish_stage(self, name, *, verified=True):
        self.stages.append({"stage": name, "floor": self.floor, "verified": verified})
        self.event("stage", stage=name, verified=verified)
        if name == "loot" and not verified:
            self.game.ctx.log(f"粉爪 · LG{self.floor} 搜刮路段走完，收益待撤离结算核对")
        else:
            self.game.ctx.log(f"粉爪 · {name} 已完成 · LG{self.floor}")
        if self.stop_after == name:
            raise StageReached

    async def clear_current_combat(self, *, office_lift=False):
        async def has_bar(min_width):
            frame = await self.game.frame(fresh=True)
            return (vision.enemy_bar(frame.pixels, min_width)
                    or (office_lift and vision_lift.lobby_guard_bar(frame.pixels)))

        keys = [key for key in self.config[self.CONF_FIGHTER] if key not in self._dead_fighter_keys]
        sakiri = str(self.roles.get("sakiri_slot"))
        if office_lift and sakiri in keys:
            keys = [sakiri, *(key for key in keys if key != sakiri)]
        key = await self._begin_character_switch(self.ROLE_FIGHTER, keys, check_switched=True)
        if office_lift:
            await self.send_key("e", down_time=.85 if key == sakiri else .10)
        else:
            await self.wait_until(lambda: has_bar(100))
        deadline, no_enemy, no_team = Timer(60), None, None
        while not deadline.expired():
            if self.fighter_needs_relief():
                key = await self._begin_character_switch(self.ROLE_FIGHTER, keys, check_switched=True)
            await self.send_key_down("space", after_sleep=.05)
            await self.mouse_down()
            await self.sleep(.05)
            await self.send_key_up("space", after_sleep=.05)
            await self.mouse_up()
            await self.sleep(.5)
            now = time.monotonic()
            if await self.team_visible():
                no_team = None
            else:
                no_team = no_team or now
                if now - no_team > 1 and await self.revive_dialog():
                    key = await self.recover_switch(self.ROLE_FIGHTER, keys[keys.index(key):])
                    no_team = None
            if not office_lift:
                await self.send_key(key)
            if await has_bar(10):
                no_enemy = None
            else:
                no_enemy = no_enemy or now
                if now - no_enemy > 2:
                    await self.switch_to_runner(check_switched=True)
                    return
        raise AbortException("战斗超过 60 秒")
