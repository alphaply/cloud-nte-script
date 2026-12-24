# SPDX-License-Identifier: GPL-3.0-only
"""Playwright input and video checkpoints for the imported OK-NTE routes."""

import asyncio
import sys
import time
from collections import deque
from dataclasses import dataclass
from types import SimpleNamespace

from cloud_nte.game.combat.combat_capture import TILES, VideoTileSource
from cloud_nte.game.common.account_guard import NOTICE_REGION, stop_if_account_in_use
from cloud_nte.game.common.minimap import LEGACY_MINIMAP_CENTER
from cloud_nte.game.common.parsing import integer_amount
from cloud_nte.game.common.visual import normalized_text
from cloud_nte.game.modules.heist.routes import vision
from cloud_nte.game.modules.heist.routes.base import AbortException, Timer
from cloud_nte.game.modules.overworld.overworld_field import CameraSweep, minimap
from cloud_nte.game.modules.overworld.overworld_navigation import reference
from cloud_nte.runtime.browser import TaskError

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

    def __init__(self, game, roles, *, stop_after=None, trace=None, verify_start=None):
        self.game = game
        self.roles = roles
        self.stop_after = stop_after
        self.verify_start = verify_start
        self.trace = trace
        self.inputs = game.browser.input
        self.page = game.browser.page
        self.pointer = None
        self.held_buttons = set()
        self.clock = SimpleNamespace(timer=Timer)
        self.config = {self.CONF_FIGHTER: [str(slot) for slot in roles["fighters"]]}
        self._dead_fighter_keys = set()
        self.current_fighter = None
        self.source = VideoTileSource(game)
        party_regions = {key: region[:4] for key, region in TILES.items()
                        if key.startswith(("slot", "switch"))}
        self.source.set_extra_regions({**party_regions, **vision.REGIONS}, include_combat=False)
        self.notice_source = VideoTileSource(game, capture_key="__cloudNteHeistAccountNotice")
        self.notice_source.set_extra_regions({"band": (501, 375, 4, 330, 2, 22)}, include_combat=False)
        self.exit1_source = None
        self.video_lock = asyncio.Lock()
        self.latest = None
        self.pick_lock = asyncio.Lock()
        self.pick_at = None
        self.guard_exit1_pick = False
        self.scroll_sign = -1
        self.scroll_steps = 0
        self.last_interval_at = {}
        self.watch_result = None
        self.pending_switch = None
        self.failure = None
        self.tasks = ()
        self.handoff = getattr(getattr(game, "ctx", None), "heist_handoff", None)
        self.floor = 0
        self.stages = []
        self.interaction_number = 0
        self.intro_skip_attempts = 0
        self.segment = "入场"
        self.started = time.perf_counter()
        self.recent = deque(maxlen=30)

    async def __aenter__(self):
        await self.game.checkpoint()
        self.start_watchers()
        return self

    def start_watchers(self):
        self.tasks = (asyncio.create_task(self.quick_pick()), asyncio.create_task(self.watch()))

    async def __aexit__(self, _type, error, _traceback):
        if self.handoff and self.handoff.route is self:
            self.handoff.detach()
        try:
            for task in self.tasks:
                task.cancel()
            await asyncio.gather(*self.tasks, return_exceptions=True)
            for button in self.held_buttons.copy():
                try:
                    await self._dispatch_mouse("mouseReleased", button)
                except Exception:
                    pass
        finally:
            self.held_buttons.clear()
            await self.inputs.release()
        await self.source.close()
        await self.notice_source.close()
        if self.exit1_source is not None:
            await self.exit1_source.close()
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
        if self.handoff and self.handoff.route is self:
            self.handoff.publish()
        self.interaction_number = 0
        self.event("segment")
        self.game.ctx.log(f"粉爪 {self.roles['route']} · {message}")

    def result_log(self, action, message, **values):
        self.event(action, **values)
        self.game.ctx.log(f"粉爪 · {self.segment} · {message}")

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
        key_name = KEY_NAMES.get(key, key)
        try:
            await self.inputs.key_down(key_name)
        except BaseException:
            # Cancellation may arrive after Chrome received the down event.
            await self.inputs.key_up(key_name)
            raise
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
        try:
            await self.inputs.key_down(key_name)
            self.event("down", key=key)
            await self.sleep(duration)
        finally:
            await self.inputs.key_up(key_name)
            self.event("up", key=key)

    async def send_key(self, key, down_time=.02, after_sleep=0, interval=0, action_name="input"):
        # ok-script check_interval shares one clock for interval-limited inputs.
        # BaseNTETask gives explicitly named actions their own clock.
        if interval > 0:
            now = time.monotonic()
            if now - self.last_interval_at.get(action_name, -float("inf")) < interval:
                return
            self.last_interval_at[action_name] = now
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
        exit1_clear_after = 0.0
        clear_since = None
        try:
            while True:
                await asyncio.sleep(.01)
                if self.pick_at is None or time.monotonic() < self.pick_at:
                    continue
                if self.guard_exit1_pick:
                    # Sample on the picker task, outside the input lock so movement and F-up
                    # never wait for a video frame. Recheck the schedule before sending input.
                    scheduled = self.pick_at
                    if self.exit1_source is None:
                        self.exit1_source = VideoTileSource(self.game, capture_key="__heistExit1Capture")
                        self.exit1_source.set_extra_regions(
                            {"exit": vision.REGIONS["exit"], "exit1_prompt": vision.EXIT1_PROMPT_REGION},
                            include_combat=False,
                        )
                    frame = await self.fresh_tiles(self.exit1_source, timeout=2)
                    if self.pick_at != scheduled or not self.guard_exit1_pick:
                        continue
                    if vision.match(frame.tile("exit"), "heist_exit_panel"):
                        raise AbortException("1 号撤离预览再次打开，已停止藏品段回放")
                    now = time.monotonic()
                    if vision.exit1_prompt_visible(frame.tile("exit1_prompt")):
                        # On the recorded transition the label faded one pick tick before
                        # the preview appeared. Keep sampling through that gap.
                        exit1_clear_after = now + .5
                        clear_since = None
                    elif clear_since is None:
                        clear_since = now
                    elif now - clear_since >= 2.0:
                        # The exit is behind us. Resume OK-NTE's normal background F cadence.
                        self.guard_exit1_pick = False
                        self.event("exit1_pick_guard_finished")
                    if now < exit1_clear_after:
                        self.pick_at = now + .2
                        continue
                async with self.pick_lock:
                    began = time.monotonic()
                    if self.pick_at is None or began < self.pick_at:
                        continue
                    if self.watch_result is False and await self.find_interac():
                        self.watch_result = True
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
        return bool(vision.match((await self.tiles()).tile("prompt"), "heist_interac_lock_pick", .7))

    async def first_exit_prompt(self):
        if not await self.find_interac():
            return False
        frame = await self.game.frame(fresh=True)
        x, y, w, h = vision.EXIT1_PROMPT_REGION
        return vision.exit1_prompt_visible(vision.reference_frame(frame.pixels)[y:y + h, x:x + w])

    async def align_exit1_for_loot(self):
        async def marker():
            point = vision.nearby_exit1_marker((await self.game.frame(fresh=True)).pixels)
            if point is None:
                await self.sleep(.15)
                point = vision.nearby_exit1_marker((await self.game.frame(fresh=True)).pixels)
            return point

        # At rest after a successful preview, this marker is 15 px east and 6 px
        # north of the player. The recorded table walk starts at that position.
        cx, cy = LEGACY_MINIMAP_CENTER
        target_x, target_y = cx / 2 + 15, cy / 2 - 6
        point = await marker()
        for attempt in range(4):
            if point is None:
                raise AbortException("1 号预览关闭后未读到近处的撤离标记，无法确认展示台路线起点")
            dx, dy = target_x - point[0], target_y - point[1]
            if max(abs(dx), abs(dy)) <= 3:
                self.result_log("exit1_position", f"展示台路线起点已核对，小地图撤离标记 {point}", marker=point)
                return
            if attempt == 3:
                break
            horizontal = abs(dx) > abs(dy)
            error = dx if horizontal else dy
            # The camera faces south. A/W move the stationary icon left/up on this minimap.
            key = ("d" if dx > 0 else "a") if horizontal else ("s" if dy > 0 else "w")
            self.result_log("exit1_position", f"展示台起点偏移，小地图撤离标记 {point}，短按 {key.upper()} 复位",
                            marker=point, correction=key)
            await self.send_key(key, down_time=min(.55, abs(error) / 23), after_sleep=.14)
            point = await marker()
        raise AbortException(f"1 号撤离点修正后仍未对准展示台路线起点，小地图标记 {point}")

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
        return vision.active_party_slot([tile.tile(f"slot{i}") for i in range(1, 5)],
                                      [tile.tile(f"switch{i}") for i in range(1, 5)])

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
        self.watch_result = await self.find_interac()

    async def stop_interaction_watch(self):
        found, self.watch_result = self.watch_result, None
        if found is False:
            raise AbortException(f"{self.segment}：录制路段内未出现交互提示")
        return bool(found)

    async def check_account_notice(self):
        frame = await self.notice_source.capture()
        if frame is not None and vision.forced_logout_band(frame.tile("band")):
            await stop_if_account_in_use(self.game, await self.game.texts(NOTICE_REGION, fresh=True))

    async def watch(self):
        next_notice = 0.
        try:
            while True:
                await asyncio.sleep(.04 if self.watch_result is False else .1)
                if time.monotonic() >= next_notice:
                    next_notice = time.monotonic() + .65
                    await self.check_account_notice()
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
        entering = not self.stages
        if entering:
            # Keep the established bank approach's single first press and HUD polling.
            self.last_interval_at["switch_char"] = time.monotonic()
        while not timer.expired():
            if not entering:
                await self.send_key(key, interval=.5, action_name="switch_char")
            tile = await self.tiles(fresh=not entering)
            if await self.active_slot(tile) == int(key):
                self.result_log("switch", f"画面确认 {key} 号位", slot=int(key), frame=tile.frame_id)
                return key
            if not await self.team_visible() and await self.revive_dialog():
                return await self.recover_switch(role, keys)
            if entering:
                await self.send_key(key, interval=.5, action_name="switch_char")
                await self.sleep(.10)
        raise AbortException(f"{role} 的 {key} 号位切换未确认")

    async def switch_to_fighter(self, check_switched=False, mode=None):
        keys = [key for key in self.config[self.CONF_FIGHTER] if key not in self._dead_fighter_keys]
        if mode == 1:
            keys = sorted(keys, key=int)[:1]
        return await self._begin_character_switch(self.ROLE_FIGHTER, keys, check_switched)

    async def switch_to_avoider(self, check_switched=False):
        if self.roles["avoider"]:
            return await self._begin_character_switch("avoider", [str(self.roles["avoider"])], check_switched)

    async def switch_to_runner(self, check_switched=False):
        return await self._begin_character_switch("runner", [str(self.roles["runner"])], check_switched)

    async def perform_avoidance_action(self):
        method = self.roles.get("method", "shift")
        if method == "g":
            await self.send_key("g", down_time=.10, after_sleep=.90)
            return
        if method == "attack":
            await self.mouse_down()
            await self.sleep(.6)
            await self.mouse_up()
            return
        await self.send_key_down("w", after_sleep=.1)
        await self.send_key_down("lshift", after_sleep=1)
        await self.send_key_up("lshift", after_sleep=.1)
        await self.send_key_up("w")

    async def clear_current_combat(self, *, enemy_confirmed=False):
        key = await self.switch_to_fighter(check_switched=True)

        if not enemy_confirmed and not await self.wait_until(lambda: vision.video_enemy_bar(self.game, 100)):
            raise AbortException("清场未看到敌方血条")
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
                    return
        raise AbortException("清场超过 60 秒")

    async def interaction_gone(self):
        return not await self.find_interac()

    async def align_open_lobby_gate(self):
        # At 49.1% a guard could push Cankou back onto the reception side.
        # Leave a little clearance for the next forward-right stride.
        async def read_edge():
            return vision.lobby_gate_right_edge((await self.game.frame(fresh=True)).pixels)

        for attempt in range(4):
            edge = await read_edge()
            if edge is None and attempt:
                # A guard's hit can obscure the lintel after a successful strafe.
                for _ in range(6):
                    await self.sleep(.22)
                    edge = await read_edge()
                    if edge is not None:
                        break
            if edge is None:
                if attempt:
                    raise AbortException("接待大厅铁门横移后未能重新确认右门框")
                return
            if edge >= .505:
                self.result_log("entry_gate", f"接待大厅铁门右框位于画面 {edge:.1%}，已核对门洞", right_edge=edge)
                return
            if attempt == 3:
                break
            self.result_log("entry_gate", f"人物偏在接待大厅铁门右侧，右框位于画面 {edge:.1%}，短按 A 回到门洞",
                            right_edge=edge)
            await self.send_key("a", down_time=min(.18, max(.07, (.515 - edge) * 1.85)), after_sleep=.18)
        raise AbortException(f"接待大厅铁门横移后仍未进入门洞，右框位于画面 {edge:.1%}")

    async def lobby_office_prompt(self):
        return vision.lobby_office_prompt((await self.game.frame(fresh=True)).pixels)

    async def lobby_open_door_prompt(self):
        return await self.find_interac() and bool(
            await self.game.find("开门", (.55, .48, .20, .13), contains=True, fresh=True, score=.80))

    async def lobby_door_action(self):
        frame = await self.game.frame(fresh=True)
        if vision.lobby_office_prompt(frame.pixels):
            return "office"
        if vision.lift_force_open(frame.pixels):
            return "lock"
        if await self.lobby_open_door_prompt():
            return "open"
        return None

    async def recover_lift_door(self, *, after_combat=False, to_floor=1):
        if after_combat:
            name = "首梯" if to_floor == 1 else "第二部电梯"
            self.result_log("elevator_retry", f"{name}清场后重新定位门灯")
            locate = vision.cleared_lobby_lift_center if to_floor == 1 else vision.red_lift_center
            prompt = self.lobby_door_action if to_floor == 1 else self.collection_lift_state
            tolerance = .04
        else:
            # On the locked approach a guard can pin Cankou against the side wall.
            self.result_log("elevator_retry", "首梯开门提示缺失，退离墙边寻找红色门头")
            await self.send_key("s", down_time=.55, after_sleep=.16)
            locate = vision.locked_lobby_lift_center
            prompt = self.lift_force_open
            tolerance = .06
        width = (await self._video_bounds())["width"]
        turns = 0
        sweep = None
        for _ in range(24 if after_combat else 14):
            frame = await self.game.frame(fresh=True)
            x = locate(frame.pixels)
            if x is None and after_combat and to_floor == 1:
                x = vision.locked_lobby_lift_center(frame.pixels) or vision.lobby_lift_center(frame.pixels)
            if x is not None and abs(x - .5) <= tolerance:
                message = (f"已对准{name}门灯（{x:.0%}），靠近读取门的当前状态" if after_combat else
                           f"已对准首梯红色门头（{x:.0%}），重新靠近确认开锁提示")
                self.result_log("elevator_retry", message)
                await self.send_key_down("w")
                try:
                    return await self.wait_until(prompt, time_out=4.8)
                finally:
                    await self.send_key_up("w", after_sleep=.18)
            if x is None and after_combat:
                if sweep is None:
                    # Fighting can leave the camera pitched at the floor. Recenter
                    # once, then search for the lamp from the new view while stationary.
                    self.result_log("elevator_retry", f"清场后门灯不在视野，回正镜头后原地转向寻找{name}")
                    await self.click(.5, .5, key="middle", down_time=.08, after_sleep=.32)
                    frame = await self.game.frame(fresh=True)
                    sweep = CameraSweep(minimap(reference(frame)), -1)
                    continue
                sweep.observe(minimap(reference(frame)))
                stalled = sweep.stalled if isinstance(getattr(sweep, "stalled", None), int) else 0
                if sweep.complete or sweep.attempts >= 16:
                    degrees = float(sweep.degrees) if isinstance(getattr(sweep, "degrees", None), (int, float)) else 0.
                    self.result_log(
                        "elevator_retry",
                        f"清场后转向寻找{name}未见门灯（累计 {degrees:.0f}°，{sweep.attempts} 次）",
                        degrees=round(degrees, 1),
                        attempts=sweep.attempts,
                        stalled=stalled,
                    )
                    break
                self.check()
                if stalled >= 2:
                    sweep.attempts += 1
                    await self.inputs.move_relative(round(-.24 * width), 0)
                    await self.sleep(.20)
                else:
                    await sweep.reward_step(self.game, still_searching=lambda: self.failure is None)
                continue
            if x is None:
                if turns >= 10:
                    break
                turns += 1
                dx = -.24
            else:
                dx = (x - .5) * .45
            await self.inputs.move_relative(round(dx * width), 0)
            await self.sleep(.20)
        return False

    async def clear_lobby_lift_guards(self):
        if not await self.wait_until(lambda: vision.video_enemy_bar(self.game, 10), time_out=.6):
            return False
        self.result_log("elevator_retry", "首梯开门后门前仍有守卫阻挡，切战斗位清场后重新乘梯")
        await self.clear_current_combat(enemy_confirmed=True)
        await self.board_lobby_lift_after_combat()
        return True

    async def board_lobby_lift_after_combat(self):
        action = await self.lobby_door_action() or await self.recover_lift_door(after_combat=True)
        if not action:
            raise AbortException("首梯清场后未在门前读到开锁、开门或前往办公层的提示")
        if action == "lock":
            self.result_log("elevator_retry", "首梯清场后仍显示强制开启，重新撬锁一次")
            await self.pick_lift_lock()
            async def unlocked():
                current = await self.lobby_door_action()
                return current if current in ("office", "open") else None

            action = await self.wait_until(unlocked, time_out=1.2)
            if not action and await self.lift_force_open():
                raise AbortException("首梯重新撬锁后仍显示强制开启")
        if action == "office":
            await self.send_key("f")
            return
        if action == "open":
            await self.send_key("f", after_sleep=.90)
        await self.send_key_down("w")
        await self.wait_and_interact(direction="w", is_lock=False, time_out=5.0, office_lift=True)

    async def align_office_laser_exit(self):
        frame = await self.game.frame(fresh=True)
        if not vision.office_laser_wall(frame.pixels):
            return
        self.result_log("office_exit", "激光房出口仍正对壁灯，向右补走到蓝色楼梯厅")
        for _ in range(5):
            await self.send_key("d", down_time=.42, after_sleep=.12)
            post = vision.office_stair_post((await self.game.frame(fresh=True)).pixels)
            if post is None:
                continue
            if .65 <= post <= .86:
                self.result_log("office_exit", f"已对准楼梯左侧通道，梯柱位于画面 {post:.0%}")
                return
            if post < .65:
                break
        raise AbortException("激光房横移后未确认楼梯左侧通道")

    async def lift_force_open(self):
        return vision.lift_force_open((await self.game.frame(fresh=True)).pixels)

    async def pick_lift_lock(self):
        await self.send_key("f")
        if not await self.wait_until(self.is_lock_pick_active, time_out=2.5):
            raise AbortException("电梯按 F 后未看到撬锁进度")
        if not await self.wait_until(self.lock_pick_finished, settle_time=.22, time_out=12):
            raise AbortException("电梯撬锁进度未结束")

    async def unlock_collection_lift(self):
        self.interaction_number += 1
        try:
            found = await self.wait_until(self.lift_force_open, time_out=5.2)
        finally:
            await self.send_key_up("w", after_sleep=.12)
        if not found or not await self.wait_until(self.lift_force_open, time_out=.9):
            raise AbortException("第二部电梯门前未确认强制开启")
        await self.pick_lift_lock()
        self.result_log("prompt", f"交互 {self.interaction_number} 撬锁进度结束，核对门的状态")

    async def collection_lift_state(self):
        pixels = (await self.game.frame(fresh=True)).pixels
        if vision.collection_lift_prompt(pixels):
            return "travel"
        if vision.lift_force_open(pixels):
            return "lock"
        return None

    async def approach_collection_button(self):
        try:
            state = await self.wait_until(self.collection_lift_state, time_out=4.8)
        finally:
            await self.send_key_up("w", after_sleep=.12)
        if state:
            return await self.wait_until(self.collection_lift_state, time_out=1.)
        return None

    async def board_collection_lift(self):
        state = await self.approach_collection_button()
        if state == "lock":
            self.result_log("elevator_retry", "第二部电梯仍显示强制开启，撬锁被打断")
            if await self.wait_until(lambda: vision.video_enemy_bar(self.game, 10), time_out=.8):
                await self.clear_current_combat(enemy_confirmed=True)
                await self.switch_to_avoider(check_switched=True)
                state = await self.collection_lift_state() or await self.recover_lift_door(after_combat=True, to_floor=2)
            if state == "lock":
                # Confirm the current door again after combat before the single retry.
                if not await self.lift_force_open():
                    raise AbortException("第二部电梯补开前未确认强制开启")
                self.result_log("elevator_retry", "第二部电梯重新撬锁一次")
                await self.pick_lift_lock()
                await self.send_key_down("w")
                state = await self.approach_collection_button()
        if state != "travel":
            raise AbortException("第二部电梯未出现前往 LG2 藏品层的提示")

        self.result_log("prompt", f"交互 {self.interaction_number} 已确认开锁", lock=True)
        self.interaction_number += 1
        await self.send_key("f")
        self.result_log("prompt", f"交互 {self.interaction_number} 已按 F 前往 LG2 藏品层")

    async def align_lobby_lift(self):
        async def center():
            frame = await self.game.frame(fresh=True)
            return vision.lobby_lift_center(frame.pixels)

        x = await center()
        if x is None:
            self.result_log("elevator_retry", "乘梯提示未出现，按原回退左移路线重试")
            await self.send_key("s", down_time=.35, after_sleep=.10)
            await self.send_key("a", down_time=.45, after_sleep=.10)
            return
        self.result_log("elevator_retry", f"首梯门心位于画面 {x:.0%}，后退脱离门侧后对正")
        await self.send_key("s", down_time=.55, after_sleep=.16)
        backed_up = await center()
        if backed_up is not None:
            x = backed_up
        for _ in range(3):
            if abs(x - .50) <= .085 or await self.lobby_office_prompt():
                return
            direction = "a" if x < .50 else "d"
            await self.send_key(direction, down_time=min(.52, abs(x - .50) * 1.35), after_sleep=.16)
            # After moving sideways the previous measurement cannot direct another input.
            x = await center()
            if x is None:
                await self.sleep(.12)
                x = await center()
            if x is None:
                if await self.lobby_office_prompt():
                    return
                raise AbortException("首梯横移后未重新看到门心或乘梯提示")
        if abs(x - .50) > .085 and not await self.lobby_office_prompt():
            raise AbortException(f"首梯横向修正后门心仍位于画面 {x:.0%}")

    async def lobby_cash(self):
        previous = None
        for attempt in range(3):
            if attempt:
                await self.sleep(.12)
            hits = await self.game.texts((.109, .332, .071, .056), fresh=True)
            values = [(amount, hit.score) for hit in hits if hit.score >= .55
                      and (amount := integer_amount(hit.text)) is not None]
            if len(values) == 1:
                amount, score = values[0]
                if score >= .85 or amount == previous:
                    return amount
                previous = amount
            else:
                previous = None
        return None

    async def log_table_loot(self, before):
        after = await self.lobby_cash()
        message = (f"展示台搜集段本局收益 {before:,} → {after:,}"
                   if before is not None and after is not None and after > before else "展示台搜集段未读到收益增加")
        self.result_log("table_loot", message, before=before, after=after)

    async def small_room_position(self, *, stairs=False):
        for attempt in range(2):
            if attempt:
                await self.sleep(.15)
            frame = await self.game.frame(fresh=True)
            offset = vision.small_room_map_offset(frame.pixels, stairs=stairs)
            if offset is not None:
                return offset
        return None

    async def align_small_room_exit(self):
        # A small depth error is corrected once. The recorded D crosses the door.
        offset = await self.small_room_position()
        if offset is None or abs(offset[0]) > 8 or not 1 < abs(offset[1]) <= 10:
            return
        dy = offset[1]
        key = "s" if dy < 0 else "w"
        self.result_log("room_exit", f"小房间门前纵向偏移 {dy}，短按 {key.upper()} 对正门口",
                        offset=offset, correction=key)
        await self.send_key(key, down_time=min(.36, abs(dy) / 24), after_sleep=.16)

    async def confirm_small_room_stairs(self):
        if await self.small_room_position(stairs=True) is None:
            raise AbortException("小房间搜集后未确认穿过侧门到达红毯楼梯")
        self.result_log("room_exit", "已穿过小房间侧门，确认到达红毯楼梯")

    async def wait_and_interact(self, direction=None, interact=True, key_up_sleep=.7,
                                is_lock=False, time_out=10, raise_timeout=True, allow_blocked=False,
                                allow_cash_pickup=False, locked_lift=False, office_lift=False):
        self.interaction_number += 1
        label = f"交互 {self.interaction_number}"
        cankou = self.roles["route"] == "C"
        prompt = self.lift_force_open if locked_lift else self.find_interac
        found = await self.wait_until(prompt, time_out=time_out)
        if interact and direction is not None:
            await self.send_key_up(direction, after_sleep=key_up_sleep)
        if locked_lift and not found:
            found = await self.recover_lift_door()
            if not found:
                raise AbortException(f"{self.segment} · {label} 未在首梯红色门头前确认开锁提示")
        if found and office_lift and not await self.lobby_office_prompt():
            self.result_log("prompt", f"{label} 未看到前往 LG1 办公层的提示")
            if raise_timeout:
                raise AbortException(f"{self.segment} · {label} 未确认前往 LG1 办公层的提示")
            return False
        if not found:
            if raise_timeout:
                raise AbortException(f"{self.segment} · {label} 等待提示超时（{time_out:g} 秒）")
            self.result_log("prompt", f"{label} 可选提示未出现", found=False)
            return False
        if not interact:
            return True
        optional_safe = cankou and is_lock and not raise_timeout and not allow_blocked
        saw_safe_prompt = optional_safe and await self.safe_prompt()
        before = await self.lobby_cash() if allow_cash_pickup else None
        gone = await self.wait_until(self.interaction_gone, pre_action=lambda: self.send_key("f", interval=1))
        lock_started = lock_finished = None
        if is_lock:
            lock_started = await self.wait_until(self.is_lock_pick_active, settle_time=.5, time_out=2)
            lock_finished = await self.wait_until(self.lock_pick_finished, settle_time=.5)
        if cankou:
            if locked_lift and is_lock and not lock_started:
                if not await self.lift_force_open():
                    await self.send_key("a", down_time=.18, after_sleep=.15)
                if await self.lift_force_open():
                    self.result_log("elevator_retry", f"{label} 未确认起锁，门前补按 F 重新撬锁")
                    await self.pick_lift_lock()
                    lock_started = lock_finished = True
            # AutoHeistTask.wait_and_interact returns the final F state for locks.
            still_prompt = await self.find_interac() if is_lock else False
            if not gone or still_prompt or (locked_lift and is_lock and not lock_started):
                reason = ("提示未消失" if not gone else
                          "开锁后仍有交互提示" if still_prompt else "未确认首梯开始撬锁")
                if allow_blocked and (still_prompt or await self.find_interac()):
                    self.result_log("prompt", f"{label} {reason}，仍有交互提示", blocked=True)
                    return False
                if raise_timeout:
                    raise AbortException(f"{self.segment} · {label} {reason}")
                ended_lock = optional_safe and lock_finished and (saw_safe_prompt or lock_started)
                if ended_lock and gone and still_prompt and not await self.safe_prompt():
                    # An opened safe can immediately offer its contents on F.
                    self.result_log("prompt", f"{label} 开锁提示已切换为后续交互，继续搜集",
                                    prompt_changed=True, lock_started=lock_started, lock_finished=lock_finished)
                else:
                    self.result_log("prompt", f"{label} 可选锁未确认", opened=False)
                return False
            message = "已确认开锁" if is_lock and lock_started and lock_finished else "已确认互动"
            self.result_log("prompt", f"{label} {message}", prompt_gone=gone, lock=is_lock)
            return True
        if not gone or (is_lock and not (lock_started and lock_finished)):
            # The desk can spawn loose notes in place of a safe. Confirm the
            # gain on the HUD before continuing past this particular pickup.
            if gone and not lock_started and before is not None and not await self.find_interac():
                after = await self.lobby_cash()
                if after is not None and after > before:
                    await self.sleep(.15)
                    if await self.lobby_cash() == after:
                        self.result_log("prompt", f"{label} 已拾取纸钞，本局收益 {before} → {after}",
                                        prompt_gone=True, cash_before=before, cash_after=after)
                        return True
            # Two Sakiri doors have an upstream guard/combat branch while F remains visible.
            reason = "提示未消失" if not gone else "未确认撬锁开始或结束"
            if allow_blocked and await self.find_interac():
                self.result_log("prompt", f"{label} {reason}，仍有交互提示", blocked=True)
                return False
            if raise_timeout:
                raise AbortException(f"{self.segment} · {label} {reason}")
            self.result_log("prompt", f"{label} 可选锁未确认", opened=False)
            return False
        self.result_log("prompt", f"{label} 已确认" + ("开锁" if is_lock else "互动"), lock=is_lock)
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
                # AutoHeistTask uses two non-raising waits for optional safes.
                lock_started = await self.wait_until(self.is_lock_pick_active, settle_time=.5)
                lock_finished = await self.wait_until(self.lock_pick_finished, settle_time=.5)
                await self.sleep(.5)
                paused = time.monotonic() - started
                timer.extend(paused)
                if direction:
                    await self.send_key_down(direction)
                self.result_log("safe_pause",
                                f"保险箱 · 开始{'已确认' if lock_started else '未确认'}、"
                                f"结束{'已确认' if lock_finished else '未确认'}，补回 {paused:.2f} 秒",
                                paused_seconds=round(paused, 3), started=lock_started, finished=lock_finished)
            await self.next_frame()
        if direction and not hold:
            await self.send_key_up(direction)

    async def wait_for_safe_loot(self, time_out=10, raise_timeout=False):
        timer = Timer(time_out)
        while not timer.expired():
            if await self.safe_prompt():
                await self.wait_until(self.is_lock_pick_active, settle_time=.5)
            if await self.is_lock_pick_active():
                if not await self.wait_until(self.lock_pick_finished, settle_time=.5):
                    raise AbortException(f"{self.segment} · 保险箱撬锁未结束")
                await self.sleep(.5)
                return
            await self.next_frame()
        if raise_timeout:
            raise AbortException("等待保险箱超时")

    async def team_hidden(self):
        return not await self.team_visible()

    async def ensure_team(self):
        if not await self.wait_until(
            self.team_visible, pre_action=lambda: self.send_key("esc", interval=2, action_name="ensure_in_team")
        ):
            raise AbortException("未回到角色界面")

    async def try_open_exit(self, direction=None):
        if not await self.wait_until(self.find_interac):
            raise AbortException("未找到出口交互")
        if direction:
            await self.send_key_up(direction, after_sleep=.3)

        async def exit_state():
            tile = await self.tiles()
            if vision.exit_closed(tile.tile("exit_message")):
                return "closed"
            if await self.extract_panel():
                return "preview"

        async def opening():
            return await exit_state() or ("opening" if await self.team_hidden() else None)

        state = await self.wait_until(opening, pre_action=lambda: self.send_key("f", interval=2), time_out=2)
        if state == "opening":
            state = await self.wait_until(exit_state, time_out=2)
        if state == "closed":
            self.result_log("exit", "画面确认撤离点已关闭", available=False)
            return False
        if state == "preview":
            await self.sleep(.3)
            await self.ensure_team()
            self.result_log("exit", "撤离预览已确认并关闭", available=True)
            return True
        raise AbortException(f"{self.segment} · 未看到安全撤离面板或撤离点已关闭提示")

    async def walk_until_extract_panel(self, direction=None, time_out=10):
        if direction:
            await self.send_key_down(direction)
        try:
            if not await self.wait_until(self.extract_panel, pre_action=lambda: self.send_key("f", interval=.25),
                                         time_out=time_out):
                raise AbortException(f"{self.segment} · 未确认安全撤离面板")
        finally:
            if direction:
                await self.send_key_up(direction)

    async def confirm_floor(self, expected):
        try:
            if expected == 1:
                await self.game.wait_text("办公层", FLOOR_REGION, contains=True, timeout=12)
            else:
                await self.game.wait_text([f"LG{expected}", FLOOR_TITLES[expected]], FLOOR_REGION,
                                          contains=True, timeout=5)
        except TaskError as error:
            if error.code != "game_page_not_recognized":
                raise
            raise AbortException(f"未在楼层栏确认 LG{expected} {FLOOR_TITLES[expected]}") from error

    async def team_hud_matches(self, visible):
        if self.roles["route"] == "C":
            present = vision.cankou_elevator_hud((await self.tiles()).tile("team"))
        else:
            present = await self.team_visible()
        return present == visible

    async def wait_team_ui_settle(self, expected):
        if expected == 1 and self.roles["route"] == "C":
            try:
                await self.confirm_floor(1)
            except AbortException:
                # Only re-enter an open lift if a fresh frame still shows the lobby.
                frame = await self.game.frame(fresh=True)
                if vision.lobby_lift_center(frame.pixels) is None or not any(
                    "接待大厅" in normalized_text(hit.text) and hit.score >= .8
                    for hit in await self.game.texts(FLOOR_REGION)
                ):
                    raise
                self.result_log("elevator_retry", "交互后仍在接待大厅，按已打开的首梯重新对正")
                await self.align_lobby_lift()
                await self.send_key_down("w")
                await self.wait_and_interact(direction="w", time_out=3.2, office_lift=True)
                await self.confirm_floor(1)
            self.floor = 1
            self.finish_stage("elevator1")
            return
        if expected == 2 and self.roles["route"] == "C":
            # The same lift now offers the return to LG1. A stable HUD and
            # this changed label confirm arrival even when a black frame was missed.
            async def arrived():
                return await self.team_hud_matches(True) and await self.lobby_office_prompt()

            if not await self.wait_until(arrived, settle_time=.18, time_out=3.0):
                await self.confirm_floor(2)
                if not await self.wait_until(lambda: self.team_hud_matches(True), settle_time=.18, time_out=12):
                    raise AbortException("藏品层楼层栏已出现，队伍 HUD 未恢复")
            self.floor = 2
            self.finish_stage("elevator2")
            return
        hidden = await self.wait_until(lambda: self.team_hud_matches(False), time_out=3)
        if not await self.wait_until(lambda: self.team_hud_matches(True), time_out=30, settle_time=.25):
            raise AbortException(f"前往 LG{expected} 的电梯转场后未看到稳定队伍 HUD")
        await self.sleep(.1)  # BaseNTETask.wait_in_team after a stable HUD.
        stage = f"elevator{expected}"
        verify_floor = stage in (self.stop_after, self.verify_start) or not hidden
        if verify_floor:
            await self.confirm_floor(expected)
        self.floor = expected
        self.finish_stage(stage, verified=verify_floor)

    def finish_stage(self, name, *, verified=True):
        self.stages.append({"stage": name, "floor": self.floor, "verified": verified})
        self.result_log("stage", f"到达 {name}" if verified else f"完成 {name} 动作",
                        stage=name, verified=verified)
        if self.stop_after == name:
            raise StageReached
