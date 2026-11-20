# SPDX-License-Identifier: GPL-3.0-only
"""First elevator of the Pink Paws Heist, from the guards to confirmed boarding."""

import asyncio
import time

import cv2

from cloud_nte.game.modules.old_heist.routes import vision_lift
from cloud_nte.game.modules.old_heist.routes.base import AbortException, Timer
from cloud_nte.game.modules.old_heist.routes.vision_interaction import selected_interaction
from cloud_nte.game.overworld_field import CameraSweep
from cloud_nte.game.targets import turn as turn_camera


class LobbyLiftBoarded(Exception):
    """The LG1 option was submitted. Resume at the route's floor check."""


class LobbyLift:
    async def align_lobby_stair_camera(self):
        # The successful stair sprint starts facing the top of the minimap (0°).
        # The middle click recentres on the character and can settle off that line.
        started = time.monotonic()
        previous = last_video = last_readable = None
        corrections = 0
        while time.monotonic() - started < 6:
            await self.sleep(.15)
            frame = await self.game.frame(fresh=True)
            video = self.game.last_video
            if video is None or video == last_video:
                continue
            last_video = video
            _, bearing = vision_lift.lobby_camera_view(frame.pixels)
            if bearing is not None:
                last_readable = bearing
            if bearing is not None and previous is not None and abs(bearing - previous) <= 4:
                if abs(bearing) <= 8 and abs(previous) <= 8:
                    self.event("lobby_stair_heading", bearing=round(bearing, 1), corrections=corrections)
                    self.game.ctx.log(f"粉爪 · 第一部电梯前视角已稳定（{bearing:.0f}°），开始冲刺")
                    return
                if time.monotonic() - started >= 1.2 and corrections < 5:
                    await turn_camera(self.game, -bearing * 2)
                    corrections += 1
                    previous = None
                    await self.sleep(.20)
                    continue
            previous = bearing
        self.event("lobby_stair_heading_timeout", bearing=last_readable, corrections=corrections)
        reason = ("未读到小地图视锥" if last_readable is None else
                  f"小地图视锥最后读数 {last_readable:.0f}°，未连续两帧稳定在目标范围")
        raise AbortException(f"第一部电梯前{reason}，已停在原地")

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

    async def open_and_board_lobby_lift(self, *, sakiri=False):
        """After clearing the lift guards, locate the unlocked elevator, open it, and board LG1."""
        pickups = 0
        for _ in range(3):
            frame = await self.tiles()
            if vision_lift.elevator_prompt(frame.tile("lift_prompt")):
                break
            if not selected_interaction(frame.tile("prompt")):
                break
            await self.send_key("f", down_time=.08, after_sleep=.22)
            pickups += 1
        self.event("lobby_guard_pickup", presses=pickups)
        self.game.ctx.log(f"粉爪 · 电梯前清场，原地拾取按 F {pickups} 次")
        await self.enter_visible_lobby_car()
        prompt = await (self.approach_sakiri_lift_pedestal() if sakiri else self.locate_lobby_lift())
        self.event("lift_prompt", seen=prompt)
        if not prompt:
            raise AbortException("清怪后第一部电梯未找到开门或前往 LG1")
        self.lobby_lift_reached = True
        if prompt == "lock":
            raise AbortException("清场后电梯仍显示强制开启，保留现场核对")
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
        if prompt == "lock":
            await self.clear_and_board_lobby_lift()
            return
        if prompt == "open":
            await self.open_lobby_cabin()
        await self.board_lobby_lift(3.65)

    async def jump_attack(self):
        await self.send_key_down("space")
        try:
            await self.sleep(.05)
            await self.mouse_down()
            try:
                await self.sleep(.05)
                await self.send_key_up("space", after_sleep=.05)
            finally:
                await self.mouse_up()
        finally:
            if "Space" in self.inputs.held:
                await self.send_key_up("space")

    async def sakiri_lift_skills_and_jump(self):
        stage = "第一部电梯"
        sakiri = self.roles.get("sakiri_slot")
        if sakiri is None:
            raise AbortException(f"{stage}未在配置的战斗位中找到早雾")
        for slot in sorted(self.roles["fighters"], key=lambda slot: slot == sakiri):
            selected = await self._begin_character_switch(self.ROLE_FIGHTER, [str(slot)], True)
            if selected != str(slot):
                raise AbortException(f"{stage}未能切到战斗位 {slot}")
            await self.send_key("e", down_time=.08, after_sleep=.12)
            self.event("fighter_skill_tap", stage=stage, slot=slot)
            self.game.ctx.log(f"粉爪 · {stage} · {slot} 号已点按 E")
        await self.jump_attack()
        self.event("sakiri_jump_attack", stage=stage, slot=sakiri)
        self.game.ctx.log(f"粉爪 · {stage} · 早雾跳攻")

    async def finish_sakiri_lift(self):
        # The recorded W+D approach ends at the elevator's own prompt.
        try:
            prompt = await self.wait_until(self.lobby_lift_prompt, time_out=7.64)
        finally:
            await self.send_key_up("d")
            await self.send_key_up("w")
        if not prompt:
            await self.enter_visible_lobby_car()
            raise AbortException("第一部电梯未找到门口交互")
        self.lobby_lift_reached = True
        self.event("lift_prompt", seen=prompt)
        if prompt == "lock":
            frame = await self.game.frame(fresh=True)
            _, self.lobby_fight_heading = vision_lift.lobby_camera_view(frame.pixels)
            deadline = Timer(35)
            while not deadline.expired():
                await self.jump_attack()
                await self.sleep(.32)
                frame = await self.game.frame(fresh=True)
                prompt = vision_lift.lobby_prompt_in_frame(frame.pixels)
                if prompt in ("open", "board"):
                    break
                state, _ = vision_lift.lobby_guard_and_lift(frame.pixels)
                if state == "unlocked" or (state == "clear" and await self.inspect_lobby_lift_at_rest()):
                    await self.open_and_board_lobby_lift(sakiri=True)
                    return
            else:
                raise AbortException("早雾跳攻后未确认第一部电梯解锁")
        if prompt == "open":
            await self.open_lobby_cabin()
        await self.board_lobby_lift(3.65)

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
                    if unlocked_samples >= 2 and clear_samples >= 3 and now - clear_since >= (1.0 if sightings else 2.0):
                        return sightings
            else:
                sightings += state == "guard"
                previous_clear = None
                self.last_unlocked_lift = None
            if (quiet_since is not None and now - quiet_since >= 3
                    and (last_unlock is None or now - last_unlock > 2.5)):
                self.event("lift_guard_quiet", guard_frames=sightings)
                return None
            await self.sleep(.20)

    async def inspect_lobby_lift_at_rest(self):
        # Sakiri and her umbrella can cover the unlocked fan on every jump.
        await self.sleep(.25)
        frame = await self.game.frame(fresh=True)
        if vision_lift.lobby_prompt_in_frame(frame.pixels) in ("open", "board"):
            return True
        if (vision_lift.lobby_guard_state(frame.pixels) == "clear"
                and vision_lift.lobby_door_center(frame.pixels) is not None):
            await self.sleep(.18)
            frame = await self.game.frame(fresh=True)
            if (vision_lift.lobby_guard_state(frame.pixels) == "clear"
                    and vision_lift.lobby_door_center(frame.pixels) is not None):
                return True
        mini, bearing = vision_lift.lobby_camera_view(frame.pixels)
        target = self.lobby_fight_heading
        if bearing is not None and target is not None:
            delta = (target - bearing + 180) % 360 - 180
            if abs(delta) >= 22:
                self.game.ctx.log(f"粉爪 · 受击后镜头偏转 {abs(delta):.0f}°，原地转回第一部电梯")
                sweep = CameraSweep(mini, 1 if delta > 0 else -1)
                for _ in range(6):
                    sweep.direction = 1 if delta > 0 else -1
                    await sweep.step(self.game, short=abs(delta) < 65)
                    frame = await self.game.frame(fresh=True)
                    mini, bearing = vision_lift.lobby_camera_view(frame.pixels)
                    sweep.observe(mini)
                    if vision_lift.lobby_prompt_in_frame(frame.pixels) in ("open", "board"):
                        return True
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

    async def clear_and_board_lobby_lift(self):
        started = time.monotonic()
        phase = "清场及镜头对正"
        try:
            async with asyncio.timeout(58):
                await self.clear_lobby_lift_guard()
                phase = "开门及乘梯"
                async with asyncio.timeout(20):
                    await self.open_and_board_lobby_lift()
        except TimeoutError as error:
            raise AbortException(f"第一部电梯{phase}超时") from error
        finally:
            elapsed = round(time.monotonic() - started, 2)
            self.event("lobby_lift_elapsed", phase=phase, seconds_used=elapsed)
            self.game.ctx.log(f"粉爪 · 第一部电梯从接战到本段结束用时 {elapsed:.1f} 秒")

    async def center_lobby_lift(self, frame, *, red):
        # A single landmark at the foot of the stairs supplies a camera
        # reference before combat and a short final correction afterwards.
        for _ in range(5):
            center = vision_lift.lobby_door_center(frame.pixels, red=red)
            if center is None or abs(center - .5) <= .05:
                break
            await turn_camera(self.game, (center - .5) * 290)
            await self.sleep(.20)
            frame = await self.game.frame(fresh=True)
        return frame

    async def clear_lobby_lift_guard(self):
        frame = await self.game.frame(fresh=True)
        frame = await self.center_lobby_lift(frame, red=True)
        _, self.lobby_fight_heading = vision_lift.lobby_camera_view(frame.pixels)
        self.event("lift_heading", bearing=self.lobby_fight_heading,
                   lamp_center=vision_lift.lobby_door_center(frame.pixels, red=True))
        slots = sorted(map(str, self.roles["fighters"]), key=lambda slot: slot != "2")
        deadline = Timer(60)
        turn = 0
        while not deadline.expired():
            observer = asyncio.create_task(self.observe_lobby_guard())
            try:
                while not deadline.expired() and not observer.done():
                    slot = await self._begin_character_switch(self.ROLE_FIGHTER, [slots[turn % 2]], True)
                    turn += 1
                    if observer.done():
                        break
                    self.event("lift_rotation", slot=slot, turn=turn)
                    await self.send_key("e", down_time=.85 if slot == str(self.roles.get("sakiri_slot")) else .12)
                    await self.send_key("q", down_time=.10, after_sleep=.30)
                    for _ in range(6):
                        if observer.done() or self.fighter_needs_relief():
                            break
                        await self.click(down_time=.12, after_sleep=.25)
                if observer.done():
                    sightings = observer.result()
                    if await self.inspect_lobby_lift_at_rest():
                        self.event("lift_guard_clear", turns=turn, guard_frames=sightings)
                        return
            finally:
                observer.cancel()
                await asyncio.gather(observer, return_exceptions=True)
        raise AbortException("第一部电梯清怪后未能确认电梯解锁")

    async def approach_sakiri_lift_pedestal(self):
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

    async def locate_lobby_lift(self):
        action = await self.lobby_lift_prompt()
        if action:
            return action
        # After combat the camera has been aligned to the saved view cone.
        # One approach and one visual correction avoid repeated blind strafes.
        for attempt in range(2):
            frame = await self.game.frame(fresh=True)
            pixels = frame.pixels
            action = vision_lift.lobby_prompt_in_frame(pixels)
            if action:
                return action
            await self.enter_visible_lobby_car(pixels)
            if vision_lift.lobby_door_center(pixels) is None:
                await self.inspect_lobby_lift_at_rest()
                frame = await self.game.frame(fresh=True)
            frame = await self.center_lobby_lift(frame, red=False)
            action = vision_lift.lobby_prompt_in_frame(frame.pixels)
            if action:
                return action
            center = vision_lift.lobby_door_center(frame.pixels)
            self.event("lift_approach_alignment", center=center)
            if center is None or abs(center - .5) > .065:
                raise AbortException("第一部电梯门未居中，已停在冲刺前")
            await self.send_key_down("w")
            try:
                if not attempt:
                    await self.send_key("shift", down_time=.10)
                action = await self.wait_until(self.lobby_lift_prompt, time_out=2.7 if not attempt else 1.4)
            finally:
                await self.send_key_up("w")
            if action:
                return action
        action = await self.wait_until(self.lobby_lift_prompt, time_out=.7)
        if action:
            return action
        raise AbortException("清怪后未找到第一部电梯交互或门灯")
