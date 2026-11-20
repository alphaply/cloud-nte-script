"""Run the OK-NTE heist recordings from the cloud browser's normal task entry."""

import asyncio
import re
import time
from contextlib import asynccontextmanager

from cloud_nte.browser import TaskError
from cloud_nte.game import party
from cloud_nte.game.combat_hud import portrait_state, reference_frame
from cloud_nte.game.heist_routes import vision, vision_gallery, vision_health, vision_lift
from cloud_nte.game.heist_routes.browser import BrowserHeist, LobbyLiftBoarded, StageReached
from cloud_nte.game.heist_routes.HeistEntrancePath import HeistEntrancePath
from cloud_nte.game.heist_routes.HeistPathB import HeistPathB
from cloud_nte.game.heist_routes.HeistPathC import HeistPathC
from cloud_nte.game.leisure import open_leisure
from cloud_nte.game.overworld_navigation import open_map
from cloud_nte.game.results import StepResult, complete
from cloud_nte.game.visual import normalized_text

JOIN = (.65, .36, .30, .23)
ENTRY_TITLE = (.57, .03, .39, .14)
ENTRY_BUTTON = (.60, .76, .34, .19)
EXIT_DIALOG = (.40, .28, .20, .13)
EXIT_BUTTON = (.55, .61, .14, .12)
EXIT_WORDS = ["确认退出", "退出挑战", "退出副本", "放弃挑战", "离开副本"]
EXTRACT_BUTTON = (.51, .64, .20, .12)
RECEIPT_TITLE = (.24, .20, .53, .22)
CAMERA = {"移动镜头修正": "禁用", "按下锁定镜头回正": "启用"}
STOPS = ("elevator1", "elevator2", "loot", "extraction")


class CloudHeistPathB(HeistPathB):
    async def vault_position(self):
        frame = await self.task.game.frame(fresh=True)
        return await asyncio.to_thread(vision_gallery.vault_minimap_position, frame.pixels)

    async def follow_vault_aisle(self, position, steps):
        for axis, target, tolerance in steps:
            for attempt in range(4):
                if position is None:
                    raise TaskError("heist_vault_safe_position", "镭射房展柜间未能辨认小地图")
                delta = target - position[axis]
                if abs(delta) <= tolerance:
                    break
                if attempt == 3:
                    raise TaskError("heist_vault_safe_position", "沿镭射房地毯前进时被展柜挡住")
                positive, negative = ("a", "d") if axis == 0 else ("w", "s")
                await self.send_key(positive if delta > 0 else negative,
                                    down_time=min(3.9, .06 + abs(delta)/23), after_sleep=.20)
                position = await self.vault_position()

    async def round_front_vault_case(self):
        await super().round_front_vault_case()
        position = await self.vault_position()
        # From the first safe the diagonal ends against the near case at
        # (87, 150). Missing its corner sends Mint out onto the red carpet.
        if (position is not None and 55 <= position[0] <= 98 and 139 <= position[1] <= 175
                and (position[1] > 154 or position[0] < 82)):
            await self.send_key_up("f")
            self.task.event("vault_front_case_alignment", position=position)
            self.task.game.ctx.log("粉爪 · 入口保险箱旁斜行偏离柜角，回到柜边再接按键表")
            await self.follow_vault_aisle(position, ((1, 150, 2), (0, 87, 2)))
            await self.send_key_down("f")

    async def reach_vault_jump_lane(self):
        await super().reach_vault_jump_lane()
        position = await self.vault_position()
        # The two jumps start from the cross aisle behind the front cases.
        # Jumping at y=140 instead hits their front and the low laser.
        if position is not None and 46 <= position[0] <= 85 and 129 <= position[1] <= 166:
            await self.send_key_up("f")
            self.task.event("vault_jump_lane_alignment", position=position)
            self.task.game.ctx.log("粉爪 · 尚在展柜正面，走到柜间横道后再按原表双跳")
            await self.follow_vault_aisle(position, ((0, 76, 3), (1, 123, 2), (0, 66, 3)))
            await self.send_key_down("f")

    async def wait_for_safe_loot(self, time_out=10, raise_timeout=False):
        if self.task.segment != "LG2 WP3镭射房" or not raise_timeout:
            return await self.task.wait_for_safe_loot(time_out, raise_timeout)
        initial_wait = min(2.2, time_out)
        if await self.task.wait_for_safe_loot(time_out=initial_wait):
            return True

        position = await self.vault_position()
        if position is None:
            return await self.task.wait_for_safe_loot(time_out=time_out - initial_wait, raise_timeout=True)
        # The recorded jumps can end on the boxes at the front of the case.
        # Follow the clear carpet to the back before approaching the safe.
        self.task.event("vault_safe_alignment", position=position)
        self.task.game.ctx.log("粉爪 · 后排保险箱未开始撬锁，按小地图沿展柜间的地毯重新靠近")
        await self.send_key_up("f")
        if await self.task.wait_until(self.task.is_lock_pick_active, time_out=.30):
            await self.send_key_down("f")
            await self.task.finish_safe_loot()
            return True
        if position[0] >= 85 and 130 <= position[1] <= 156:
            # At the face of the blue cabinet a direct D cannot reach the
            # carpet. Step clear of the boxes, then replay the two jumps.
            await self.follow_vault_aisle(position, ((1, 155, 3), (0, 76, 3), (1, 123, 2), (0, 66, 3)))
            await self.send_key_down("f")
            await self.jump_to_rear_vault_safe()
        else:
            await self.follow_vault_aisle(position, ((0, vision_gallery.VAULT_AISLE_X, 3), (1, 66, 3), (0, 60, 4)))
            await self.send_key_down("f")
        return await self.task.wait_for_safe_loot(time_out=time_out, raise_timeout=True)

    async def cross_rear_safe_aisle(self):
        await super().cross_rear_safe_aisle()
        position = await self.vault_position()
        # A clean strafe ends at (103, 72), before the two jumps toward the
        # side door. A knockback can leave Mint behind the preceding case.
        if position is not None and 38 <= position[0] < 94 and 42 <= position[1] <= 95:
            await self.send_key_up("f")
            self.task.event("vault_side_door_alignment", position=position)
            self.task.game.ctx.log("粉爪 · 后排保险箱旁横移受阻，回到展柜间过道再接侧门跳跃")
            await self.follow_vault_aisle(position, ((1, 72, 3), (0, 103, 3)))
            await self.send_key_down("f")

    async def approach_archive_door(self):
        await super().approach_archive_door()
        await self.send_key_up("f")
        await self.task.wait_gallery_crossing("档案室门口")
        await self.send_key_down("f")

    async def turn_to_first_lobby_gate(self):
        await super().turn_to_first_lobby_gate()

        async def gate():
            pixels = (await self.task.game.frame(fresh=True)).pixels
            return await asyncio.to_thread(vision_lift.first_gate_pose, pixels)

        pose = await self.task.wait_until(gate, time_out=.60)
        if not pose:
            if await self.task.force_open_prompt():
                return
            self.task.game.ctx.log("粉爪 · 大厅右转后未见第一道栅门圆徽，后退至门前横道")
            await self.send_key_down("s")
            try:
                pose = await self.task.wait_until(gate, time_out=3.80)
            finally:
                await self.send_key_up("s")
        for attempt in range(4):
            if not pose:
                break
            center, width = pose
            self.task.event("first_gate_alignment", center=center, width=width, attempt=attempt)
            offset = center - .5
            if abs(offset) < .085:
                return
            if attempt < 3:
                await self.send_key("d" if offset > 0 else "a",
                                    down_time=min(1.35, .12 + abs(offset)*2.1*24/width), after_sleep=.24)
                pose = await self.task.wait_until(gate, time_out=.8)
        raise TaskError("heist_first_gate_approach", "未能对正大厅右侧第一道带圆徽的栅门")

    async def turn_to_lobby_stairs(self):
        for attempt in range(3):
            frame = await self.task.game.frame(fresh=True)
            center = vision.framed_security_gate_center(frame.pixels)
            if center is None:
                return await super().turn_to_lobby_stairs()
            self.task.event("lobby_gate_still_ahead", center=center)
            if attempt == 2:
                raise TaskError("heist_gate_passage", "第二道门已开，潜行后仍停在门外")
            self.task.game.ctx.log("粉爪 · 第二道门框仍在前方，狗哥对正门口再潜行")
            offset = center - .5
            if abs(offset) > .04:
                await self.send_key("d" if offset > 0 else "a",
                                    down_time=min(.65, .10 + abs(offset)*1.8))
            await self.send_key_down("w")
            try:
                await self.sleep(.08)
                await self.send_key("lshift", down_time=1.35)
                await self.sleep(.50)
            finally:
                await self.send_key_up("w")

    async def enter_office_side_room(self):
        await super().enter_office_side_room()
        pixels = (await self.task.game.frame(fresh=True)).pixels
        if not vision.at_office_entry_chair(pixels):
            return
        # The patterned rug extends under the desk. Backing into its chair
        # leaves the desk phone in the foreground and the door just to the left.
        self.task.game.ctx.log("粉爪 · 薄荷被办公椅挡住，向左绕开椅背后再进侧门")
        await self.send_key("a", down_time=.42)
        await self.send_key_down("s")
        try:
            async def at_door():
                return vision.office_side_door_prompt((await self.task.tiles()).tile("lift_prompt"))

            if not await self.task.wait_until(at_door, time_out=2.25):
                raise TaskError("heist_office_door", "绕过办公椅后未看到侧门开门提示")
        finally:
            await self.send_key_up("s")
        await self.send_key("f", down_time=.10, after_sleep=.20)

    async def walk_to_office_stair_safe(self):
        for attempt in range(3):
            await super().walk_to_office_stair_safe()
            pixels = (await self.task.game.frame(fresh=True)).pixels
            if not vision_lift.still_inside_office_stair_door(pixels):
                return
            if attempt == 2:
                raise TaskError("heist_office_stair_door", "薄荷未能从小办公室侧门进入楼梯大厅")
            self.task.game.ctx.log("粉爪 · 楼梯保险箱前仍在办公室内，退开门柱再从右侧出门")
            await self.send_key("s", down_time=.60)
            await self.send_key("d", down_time=.86)

    async def leave_first_office_room(self):
        await super().leave_first_office_room()

        async def passage():
            return vision_lift.first_office_passage((await self.task.game.frame(fresh=True)).pixels)

        state, center = await passage()
        if state != "door" or abs(center - .5) <= .08:
            return
        self.task.event("office_exit_jamb", center=center)
        self.task.game.ctx.log("粉爪 · 薄荷仍在小办公室门扇旁，退开对正门洞后穿至蓝色大厅")
        await self.send_key("s", down_time=.70)
        await self.send_key("a" if center < .5 else "d", down_time=min(.82, .14 + abs(center-.5)*1.35))
        await self.send_key_down("w")
        try:
            async def in_hall():
                return (await passage())[0] == "hall"

            if not await self.task.wait_until(in_hall, time_out=3.5):
                raise TaskError("heist_office_door", "小办公室门口修正后仍未走到大厅蓝色地面")
            await self.sleep(.18)
        finally:
            await self.send_key_up("w")

    async def burrow_through_vault_lasers(self):
        self.task.game.ctx.log("粉爪 · 狗哥沿地毯长按 Shift 穿过镭射网")
        await self.send_key_up("f")
        await self.switch_to_avoider(check_switched=True)
        await self.send_key_down("w")
        try:
            await self.sleep(.10)
            await self.send_key_down("lshift")
            try:
                deadline = time.monotonic() + 5.5
                while time.monotonic() < deadline:
                    await self.sleep(.23)
                    frame = await self.task.game.frame(fresh=True)
                    position = await asyncio.to_thread(vision_gallery.vault_minimap_position, frame.pixels)
                    if position is not None and position[1] >= vision_gallery.VAULT_LASER_EXIT_Y:
                        break
                else:
                    raise TaskError("heist_vault_burrow", "潜行后未到镭射网外的走廊")
            finally:
                await self.send_key_up("lshift")
        finally:
            await self.send_key_up("w")
        await self.switch_to_runner(check_switched=True)
        await self.send_key_down("f")
        self.task.event("vault_lasers_crossed", position=position)
        self.task.game.ctx.log("粉爪 · 已穿出镭射网，切回薄荷前往彩窗路口")
        return position

    async def leave_laser_room(self):
        async def corridor():
            frame = await self.task.game.frame(fresh=True)
            position = await asyncio.to_thread(vision_gallery.vault_minimap_position, frame.pixels)
            if position is not None:
                return position, False, None
            beams, glass = await asyncio.to_thread(vision_gallery.laser_corridor, frame.pixels)
            return None, beams, glass

        position, beams, glass = await corridor()
        if position is None and not beams:
            return await super().leave_laser_room()
        self.task.game.ctx.log("粉爪 · 镭射房出口，对正两排展柜间的地毯")
        for attempt in range(6):
            if position is not None:
                x, y = position
                self.task.event("vault_aisle_position", x=x, y=y)
                if y >= vision_gallery.VAULT_JUNCTION_Y:
                    return
                distance = x - vision_gallery.VAULT_AISLE_X
                if abs(distance) <= 3:
                    break
                if attempt < 5:
                    await self.send_key("d" if distance > 0 else "a",
                                        down_time=min(1.15, .10 + abs(distance)/22))
            elif glass is not None:
                center, width = glass
                # The stained glass is right of the corridor centre line.
                offset = center - .36 * width - .5
                self.task.event("laser_aisle", center=center, width=width, offset=offset)
                if abs(offset) < .022:
                    break
                if attempt < 5:
                    await self.send_key("d" if offset > 0 else "a", down_time=min(.72, .12 + abs(offset) * 6))
            await self.sleep(.20)
            position, _, glass = await corridor()
        else:
            raise TaskError("heist_laser_aisle", "未对正镭射房出口地毯")

        approach = 4.40
        if (position is not None and position[1] < vision_gallery.VAULT_LASER_EXIT_Y
                and self.task.roles.get("method") == "shift" and self.task.roles.get("avoider")):
            frame = await self.task.game.frame(fresh=True)
            beams, _ = await asyncio.to_thread(vision_gallery.laser_corridor, frame.pixels)
            if beams:
                position = await self.burrow_through_vault_lasers()
                approach = max(0., min(4.40, (vision_gallery.VAULT_JUNCTION_Y - position[1] - 9) / 26))
        await self.send_key_down("w")
        try:
            await self.sleep(approach)
            deadline = time.monotonic() + 8
            while True:
                position, beams, glass = await corridor()
                # At .13 the knight niches still enclose both sides. The window
                # spans a fifth of the view at the actual transverse gallery.
                at_junction = (position[1] >= vision_gallery.VAULT_JUNCTION_Y if position is not None
                               else not beams and glass is not None and glass[1] >= .20)
                if at_junction:
                    self.task.event("vault_gallery_junction", position=position)
                    self.task.game.ctx.log("粉爪 · 已穿过镭射房地毯，到达彩窗前方的展厅路口")
                    return
                if time.monotonic() >= deadline:
                    raise TaskError("heist_laser_corridor", "镭射房前进后未看到彩窗路口")
                if position is not None:
                    distance = position[0] - vision_gallery.VAULT_AISLE_X
                    if abs(distance) > 5:
                        await self.send_key("d" if distance > 0 else "a",
                                            down_time=min(.55, .09 + abs(distance)/22))
                await self.sleep(.22)
        finally:
            await self.send_key_up("w")

    async def cross_central_gallery(self):
        await self.send_key_up("f")
        # Missing the jump over the low couch can leave Mint another counter
        # width to the left. The scanner passes directly over that cross aisle.
        # The reference runner watches it from the carpet's right border.
        for attempt in range(4):
            pixels = (await self.task.game.frame(fresh=True)).pixels
            edge = vision_gallery.central_carpet_right_edge(pixels)
            self.task.event("gallery_carpet_edge", right=edge)
            if edge is not None and abs(edge - .455) <= .052:
                if vision_gallery.at_central_gallery_stairs(pixels):
                    break
                raise TaskError("heist_gallery_carpet", "红毯纹理相似，但脚下没有通向中央楼梯的菱形边线")
            if attempt == 3:
                raise TaskError("heist_gallery_carpet", "未到达中央地毯右侧黑白边线")
            if edge is None:
                if attempt:
                    raise TaskError("heist_gallery_carpet", "横移后未看到中央地毯右侧边线")
                await self.send_key("d", down_time=1.55, after_sleep=.18)
            else:
                offset = edge - .455
                await self.send_key("d" if offset > 0 else "a",
                                    down_time=min(2.85, .14 + abs(offset) * 2.85), after_sleep=.18)
        self.task.game.ctx.log("粉爪 · 薄荷已到中央地毯右边线，观察对面巡逻灯")
        await self.task.wait_gallery_crossing("展柜通道")
        await self.send_key_down("f")
        # Keep the long counter on Mint's right, as in the reference run.
        # The full 3.36 s here places her in the scanner lane on its other side.
        await self.send_key("d", down_time=1.17)

    async def wait_at_gallery_register(self):
        await super().wait_at_gallery_register()

        async def light(expected):
            tile = (await self.task.tiles()).tile("gallery_register_floor")
            return vision_gallery.register_patrol_light(tile) == expected

        if await self.task.wait_until(lambda: light("near"), time_out=.35):
            await self.send_key_up("f")
            self.task.event("gallery_register_patrol")
            self.task.game.ctx.log("粉爪 · 收银台右边出现扫描圈，薄荷在柜内等它移开再横跳")
            if not await self.task.wait_until(lambda: light("clear"), time_out=24, settle_time=.65):
                raise TaskError("heist_register_patrol", "收银台右侧的巡逻扫描未离开")
            await self.send_key_down("f")

    async def pass_first_exit_knights(self):
        if self.task.roles.get("method") != "shift" or not self.task.roles.get("avoider"):
            return await super().pass_first_exit_knights()
        await self.send_key_up("f")
        await self.switch_to_avoider(check_switched=True)
        self.task.game.ctx.log("粉爪 · 一号出口，从沙发旁沿直廊长按 Shift 潜行通过骑士")
        await self.send_key_down("s")
        try:
            await self.sleep(.08)
            await self.send_key_down("lshift")
            try:
                # The stone rail stops the burrow at the foot of Mint's jump.
                # Release here even when the two levels overlap on the minimap.
                await self.sleep(3.60)

                async def at_rail():
                    frame = await self.task.game.frame(fresh=True)
                    return vision_gallery.first_exit_railing(frame.pixels)

                if not await self.task.wait_until(at_rail, time_out=4, settle_time=.18):
                    raise TaskError("heist_first_exit_lane", "一号出口潜行后未到跳台石栏")
                self.task.event("first_exit_knights_passed", landmark="stone_rail")
                self.task.game.ctx.log("粉爪 · 已潜行到一号出口石栏，薄荷接手翻栏")
            finally:
                await self.send_key_up("lshift")
        finally:
            await self.send_key_up("s")
        await self.switch_to_runner(check_switched=True)
        await self.send_key_down("f")

    async def walk_past_gallery_knight(self):
        # W is already down. On a clear run this is the original continuous
        # 7.46 s walk. Observe only the floor between the stairs and the case.
        end = time.monotonic() + 7.46
        await self.sleep(.90)

        async def light(expected):
            frame = await self.task.tiles()
            return vision_gallery.knight_patrol_light(frame.tile("gallery_knight_floor")) == expected

        for attempt in range(3):
            remaining = end - time.monotonic() - 2.90
            if remaining <= 0 or not await self.task.wait_until(lambda: light("near"), time_out=remaining):
                break
            await self.send_key_up("w")
            stopped = time.monotonic()
            await self.send_key_up("f")
            self.task.event("gallery_knight_patrol", stop=attempt + 1)
            self.task.game.ctx.log("粉爪 · 骑士像前出现第二个扫描圈，薄荷停步等它移开")
            if attempt == 2 or not await self.task.wait_until(lambda: light("clear"), time_out=24, settle_time=.55):
                raise TaskError("heist_knight_patrol", "骑士像前的扫描圈未能安全通过")
            await self.send_key_down("f")
            await self.send_key_down("w")
            end += time.monotonic() - stopped
        await self.sleep(max(0, end - time.monotonic()))

    async def pass_end_of_gallery_counter(self):
        await super().pass_end_of_gallery_counter()
        # Restore the remaining lateral distance after passing the counter.
        await self.send_key("d", down_time=.64)

    async def leave_gallery_side_alcove(self):
        # The next patrol crosses the return lane independently of exit one.
        # Observe its light from cover. Keep the original total S and D times.
        await self.send_key_up("f")
        await self.send_key("s", down_time=.27)
        await self.task.wait_gallery_crossing("回程壁龛")
        await self.send_key_down("f")
        await self.send_key("s", down_time=.63, after_sleep=.11)
        await self.send_key("d", down_time=2.02)

    async def cross_gallery_to_alcove(self):
        await super().cross_gallery_to_alcove()
        await self.align_gallery_alcove()

    async def align_gallery_alcove(self):
        # A fresh cloud frame can still show the tail of Mint's dash after D
        # is up. A single centered frame can precede another meter of travel.
        async def settled_center():
            previous, stable_since = None, None
            deadline = time.monotonic() + 2.4
            while time.monotonic() < deadline:
                pixels = (await self.task.game.frame(fresh=True)).pixels
                center = await asyncio.to_thread(vision_gallery.alcove_center, pixels)
                now = time.monotonic()
                if center is None or previous is None or abs(center - previous) > .017:
                    stable_since, previous = now, center
                elif stable_since is not None and now - stable_since >= .34:
                    return center
                await self.sleep(.09)
            return None

        for attempt in range(5):
            await self.sleep(.24)
            center = await settled_center()
            self.task.event("gallery_alcove", center=center)
            if center is None:
                continue
            offset = center - .5
            if abs(offset) <= .035:
                return
            if attempt < 4:
                await self.send_key("d" if offset > 0 else "a", down_time=min(.52, .10 + abs(offset)*1.4))
        raise TaskError("heist_gallery_alcove", "未对正藏品壁龛，停止进入展柜通道")

    async def enter_gallery_alcove(self):
        for attempt in range(2):
            await super().enter_gallery_alcove()
            await self.sleep(.22)
            pixels = (await self.task.game.frame(fresh=True)).pixels
            if not vision_gallery.outside_gallery_alcove(pixels):
                self.task.game.ctx.log("粉爪 · 薄荷已进入壁龛，沿展台边返回收银台")
                return
            if not attempt:
                self.task.game.ctx.log("粉爪 · 前进一步后仍在壁龛外的红毯上，退开门柱重新进入")
                await self.send_key("s", down_time=.50)
                await self.align_gallery_alcove()
        raise TaskError("heist_gallery_alcove", "薄荷仍在壁龛外，停止执行返回收银台的按键")

    async def lg2_wp1_remains(self):
        await self.task.wait_gallery_crossing()
        await super().lg2_wp1_remains()

    async def lobby_lift_guard_action(self):
        if self.task.roles.get("sakiri_slot") is None:
            return await super().lobby_lift_guard_action()
        if self.task.fighter_on_field == str(self.task.roles["sakiri_slot"]):
            self.task.game.ctx.log("粉爪 · 第一部电梯，早雾长按 E 后原地空格接普攻")
            # In the live fight the transformation is visible and E is on
            # cooldown within 0.6 s. Jump as soon as the long press is accepted.
            await self.send_key("e", down_time=.85)
        await self.task.clear_lobby_lift_guard()
        await self.task.open_and_board_lobby_lift()

    async def switch_to_fighter(self, check_switched=False, mode="all_desc"):
        # The two control casts in the Shift lobby recording belong to Sakiri.
        # Resolve her within the configured fighters, independent of preset order.
        slot = self.task.roles.get("sakiri_slot")
        if mode == 1 and self.task.segment == "早雾、大厅前往LG1" and slot is not None:
            return await self.task._begin_character_switch("fighter", [str(slot)], check_switched)
        return await super().switch_to_fighter(check_switched=check_switched, mode=mode)

    async def goto_lg1_skip_Sakiri(self):
        try:
            await super().goto_lg1_skip_Sakiri()
        except LobbyLiftBoarded:
            # run_path now verifies the LG1 floor label before leaving the car.
            return

    async def find_interac(self):
        if getattr(self.task, "door2_just_opened", False):
            self.task.door2_just_opened = False
            return False
        return await super().find_interac()

    async def cross_reception_aisle(self):
        # The cloud recording surfaces alongside the terminals. Dive into shadow
        # immediately so the doorway guard cannot stagger the initial right shift,
        # then stay in the clear right aisle until the far security door.
        self.task.game.ctx.log("粉爪 · 狗哥沿柜台右侧潜行至第二道门")
        for attempt in range(2):
            await self.send_key_down("w")
            try:
                await self.sleep(.05)
                await self.send_key_down("lshift")
                try:
                    await self.sleep(.85)
                    await self.send_key("d", down_time=.50)
                    await self.sleep(3.05)
                    pixels = (await self.task.game.frame(fresh=True)).pixels
                    at_desk = vision.at_reception_desk(pixels)
                    at_jamb = not at_desk and vision.at_first_door_right_jamb(pixels)
                finally:
                    await self.send_key_up("lshift")
                if not at_desk and not at_jamb:
                    await self.sleep(.35)
                    await self.send_key("a", down_time=.30)
                    await self.sleep(.55)
            finally:
                await self.send_key_up("w")
            if not at_jamb:
                break
            if attempt:
                raise TaskError("heist_entry_jamb", "重新对正后仍在第一道门外")
            self.task.game.ctx.log("粉爪 · 守卫将狗哥挤到第一道门右框，左移对正后重新潜行")
            await self.send_key("a", down_time=.45)
        if at_desk:
            self.task.game.ctx.log("粉爪 · 潜行终点仍在柜台前，先向右绕过柜台")
            reached = await self.task.clear_reception_desk(self.task.force_open_prompt, key_up_sleep=.12)
            if not reached:
                await self.send_key_down("w")
                try:
                    await self.task.align_security_gate()
                    if not await self.task.wait_until(self.task.force_open_prompt, time_out=2.5):
                        raise TaskError("heist_reception_desk", "绕过柜台后未确认第二道门的强制开启")
                finally:
                    await self.send_key_up("w")
        await self.sleep(.1)


class CloudHeistPathC(HeistPathC):
    """Browser adapter for OK-NTE Route C (残虹 G stealth)."""

    async def goto_lg1_skip_Cankou(self):
        try:
            await super().goto_lg1_skip_Cankou()
        except LobbyLiftBoarded:
            return

    async def clear_current_combat(self):
        if self.task.floor == 0:
            self.task.game.ctx.log("粉爪 C · 大厅接战，战斗位释放 E 后原地跳攻")
            sakiri = self.task.roles.get("sakiri_slot")
            slots = list(map(str, self.task.roles["fighters"]))
            if sakiri:
                slots = [str(sakiri), *slots]
            selected = await self.task._begin_character_switch("fighter", slots, check_switched=True)
            await self.send_key("e", down_time=.85 if selected == str(sakiri) else .10)
            await self.task.clear_lobby_lift_guard()
            await self.task.open_and_board_lobby_lift()
            return
        await super().clear_current_combat()

    async def lg1_wp5_Cankou(self):
        self.log_round_info("LG1 WP5 残虹 开始避战路线")
        await self.switch_to_avoider(check_switched=True)
        await self.sleep(0.50)
        await self.perform_avoidance_action()
        await self.sleep(0.10)
        await self.send_key_down("w")
        try:
            await self.sleep(1.00)
            await self.send_key_down("shift")
            await self.sleep(0.30)
            await self.send_key_up("shift")
            await self.sleep(0.30)
            # Release W cleanly when approaching the LG2 lift lock (upstream held W
            # and passed direction="a" without releasing W).
            await self.wait_and_interact(direction="w", is_lock=True, time_out=5.2)
        finally:
            await self.send_key_up("w")
        await self.sleep(0.10)
        await self.send_key_down("w")
        try:
            await self.sleep(0.30)
            await self.wait_and_interact(direction="w")
        finally:
            await self.send_key_up("w")
        await self.task.wait_team_ui_settle()


ROUTES = {"B": CloudHeistPathB, "C": CloudHeistPathC}


def resolve_roles(config, members=()):
    def slot(number, name):
        if number is not None:
            if members and number > len(members):
                raise TaskError("heist_party_slot_missing", f"当前编队没有 {number} 号位")
            return number
        if name:
            if name not in members:
                raise TaskError("heist_party_slot_missing", f"编队中未找到{name}，请设置实际号位")
            return members.index(name) + 1

    runner = slot(config.runner_slot, config.runner)
    avoider = slot(config.avoider_slot, config.avoider)
    fighters = config.fighter_slots
    if fighters is None:
        fighters = [slot(None, name) for name in config.fighters]
    if members:
        for fighter in fighters:
            slot(fighter, "")
    if not runner or not fighters:
        raise TaskError("heist_roles_required", "按 OK-NTE 配置一个跑图位和至少一个战斗位")
    if config.route == "C" and (avoider is None or config.avoid_method != "g"):
        raise TaskError("heist_route_avoidance", "路线 C 需要选择残虹所在号位和点按 G")
    if config.route == "C" and members and members[avoider - 1] != "残虹":
        raise TaskError("heist_cankou_required", f"路线 C 的 {avoider} 号避战位需要编入残虹")
    if config.route == "B" and avoider is not None and config.avoid_method == "g":
        raise TaskError("heist_route_avoidance", "路线 B 支持长按 Shift 或长按攻击")
    return {"route": config.route, "runner": runner, "avoider": avoider,
            "fighters": list(fighters), "method": config.avoid_method}


@asynccontextmanager
async def configured_party(game, config):
    await party.restore_pending(game)
    await game.ensure_map()
    await party.open_party(game)
    try:
        original = await party.read_party(game, require_active=True, require_full=False)
        selected = original
        if config.team_slot and config.team_slot != original["slot"]:
            selected = await party.inspect_preset(game, config.team_slot)
        roles = resolve_roles(config, selected["members"])
    except BaseException:
        await party.close_party(game)
        raise
    should_restore = config.restore_party and selected != original
    try:
        await party.journal(game, {"original": original, "target": selected, "reason": "heist",
                                   "restore": should_restore})
        if selected != original:
            await party.activate(game, selected, previewed=True)
            game.ctx.combat_party = None
        else:
            await party.close_party(game)
        names = selected["members"]
        roles["party_size"] = len(names)
        roles["sakiri_slot"] = next((s for s in roles["fighters"] if names[s - 1] == "早雾"), None)
        game.ctx.log(f"粉爪 · 队伍 {selected['slot']} · 跑图 {roles['runner']} 号"
                     f" · 避战 {roles['avoider'] or '未选'} · 战斗 {roles['fighters']}")
        if roles["route"] == "B" and roles["avoider"] and roles["method"] == "shift":
            first = roles["sakiri_slot"] or min(roles["fighters"])
            game.ctx.log(f"粉爪 · {roles['avoider']} 号长按 Shift 避战，大厅门前由战斗位"
                         f" {first} 号（{names[first - 1]}）释放 E")
        yield roles
    finally:
        if (game.ctx.account_state or {}).get("party_recovery"):
            await party.finish_restore(game)


async def verify_camera(game, enabled):
    if not enabled:
        return {}
    await game.phone()
    values = {}
    try:
        await game.tap(.809, .875)
        # Tabs are icons. Only the selected category has a text heading at
        # the upper left; the observed default page is Sound.
        heading = (0, 0, .20, .12)
        category = await game.wait_text(["声音", "控制", "按键", "其他"], heading, timeout=5)
        if normalized_text(category.text) != "控制":
            await game.tap(.422, .06)
            await game.wait_text("控制", heading, timeout=5)
        for page in range(12):
            hits = await game.texts((.06, .16, .88, .69), fresh=True)
            readable = [(normalized_text(hit.text), hit.x, hit.y) for hit in hits if hit.score >= .88]
            for name, x, y in readable:
                if name in CAMERA and x < .6:
                    choices = {value for value, column, row in readable
                               if column > .65 and abs(row - y) < .024 and value in {"启用", "禁用"}}
                    if len(choices) == 1:
                        values[name] = choices.pop()
            if len(values) == len(CAMERA):
                break
            if page < 11:
                await game.scroll(1330, x=.55, y=.68)
    finally:
        # This also covers a failure while identifying the initial tab.
        # Settings can return to either the phone menu or the world.
        await game.ensure_map()
    if len(values) != len(CAMERA):
        raise TaskError("heist_camera_unreadable", "未读清粉爪所需的两个镜头设置",
                        details={"observed": values, "required": CAMERA})
    if values != CAMERA:
        raise TaskError("heist_camera_mismatch", "粉爪路线需要禁用移动镜头修正并启用按下锁定镜头回正",
                        details={"observed": values, "required": CAMERA})
    return values


async def skip_intro(game, playback):
    title = (.33, .37, .34, .10)
    # A confirmation can cover the story with its toolbar still visible.
    modal = await game.find("是否跳过剧情", title, contains=True)
    if not modal:
        # Read the video itself. The cloud client's cursor can cover the
        # fast-forward glyph in a page screenshot after the first click.
        tile = (await playback.tiles()).tile("dialog_skip")
        icon = vision.intro_skip_button(tile)
        if not icon:
            return False
        await game.tap(*icon, settle=.4)
        game.ctx.log("粉爪 · 已点击剧情右上角跳过按钮")
        modal = await game.find("是否跳过剧情", title, contains=True, fresh=True)
    if modal:
        await game.click_text("确认", (.55, .57, .18, .09), timeout=3, settle=.4)
        game.ctx.log("粉爪 · 已确认跳过剧情")
    return True


async def enter_panel(game, playback, *, at_npc=False):
    if await game.find("粉爪大劫案", ENTRY_TITLE, fresh=True) and await game.find(
            "挑战时间", (.59, .44, .34, .13)):
        return
    option = await game.find("我要参加", JOIN, fresh=True, score=.82)
    if not option:
        await game.ensure_map()
        frame = await game.frame(fresh=True)
        if vision.at_bank_front_steps(frame.pixels):
            await walk_from_bank_front(game, playback)
        elif not at_npc and not await game.find(["小吱", "小岐"], (.36, .24, .45, .50)):
            await entrance_from_teleport(game, playback)
        if not await playback.wait_until(playback.find_interac, time_out=3):
            raise TaskError("heist_entrance_missing", "未看到小吱处的交互提示")
        await playback.send_key("f", down_time=.08)
        async with asyncio.timeout(18):
            while not option:
                option = await game.find("我要参加", JOIN, fresh=True, score=.82)
                if option:
                    break
                if await game.find("粉爪大劫案", ENTRY_TITLE) and await game.find(
                        "挑战时间", (.59, .44, .34, .13)):
                    return
                await skip_intro(game, playback)
                await asyncio.sleep(.15)
    await game.tap(option.x, option.y, settle=.25)
    async with asyncio.timeout(18):
        while not await game.find("挑战时间", (.59, .44, .34, .13), fresh=True):
            await skip_intro(game, playback)
            await asyncio.sleep(.15)
    await game.wait_text("粉爪大劫案", ENTRY_TITLE, timeout=5)


async def walk_from_bank_front(game, playback):
    from cloud_nte.game.fountain import recenter

    game.ctx.log("粉爪 · 已识别总行正门台阶，回正后从正门前往小吱")
    await playback.switch_to_runner(check_switched=True)
    await recenter(game)
    await playback.send_key("w", down_time=10.2)
    await playback.send_key("d", down_time=1.2)
    await playback.sleep(.25)


async def entrance_from_teleport(game, playback):
    await open_leisure(game, "粉爪大劫案")
    await game.wait_text("粉爪总行", (.70, .02, .29, .20))
    await game.click_text("传送", (.70, .79, .29, .19))
    await game.wait_map()
    # The leisure portal always drops at the bank front steps, in any time of
    # day or weather. Walk straight in rather than gating on a single-lighting crop.
    await walk_from_bank_front(game, playback)
    return


async def wait_round_ready(game, playback, *, timeout=90):
    deadline = time.monotonic() + timeout
    seen_play, seen_intro = False, False
    steady_since = None
    while time.monotonic() < deadline:
        pixels = (await game.frame(fresh=True)).pixels
        ready = (vision.on_screen(pixels, "heist_timer", .75)
                 and portrait_state(reference_frame(pixels))[0] is not None)
        if ready:
            if not seen_play:
                game.ctx.log("粉爪 · 已看到副本计时与队伍 HUD")
                seen_play = True
            steady_since = steady_since or time.monotonic()
            if time.monotonic() - steady_since >= (.2 if seen_intro else 1.0):
                return
        else:
            seen_intro = (await skip_intro(game, playback)) or seen_intro or seen_play
            steady_since = None
        await asyncio.sleep(.10)
    raise TaskError("heist_entry_unconfirmed", "未确认粉爪场景已加载")


async def enter_round(game, playback, *, at_npc=False):
    await enter_panel(game, playback, at_npc=at_npc)
    await game.click_text("进入", ENTRY_BUTTON, timeout=6, settle=0)
    await wait_round_ready(game, playback)
    game.ctx.log("粉爪 · 接待大厅已就绪，开始按键回放")


async def inside(game):
    return bool(vision.on_screen((await game.frame(fresh=True)).pixels, "heist_timer", .75))


async def retreat_if_inside(game):
    """Release the old scene before a party restore or a new round."""
    await game.browser.input.release()
    if await game.find(["本局用时", "本局藏品价值"], RECEIPT_TITLE, fresh=True, contains=True):
        await game.wait_map(timeout=40)
        return
    in_round = await inside(game)
    prompt = await game.find(EXIT_WORDS, EXIT_DIALOG, contains=True)
    if not prompt:
        cancel = await game.find("暂不撤离", (.26, .62, .26, .18))
        if cancel:
            await game.tap(cancel.x, cancel.y, settle=.3)
            in_round = True
        elif await game.find("使用复活道具", (.30, .16, .40, .17), contains=True):
            await game.press("Escape")
            in_round = await inside(game)
    if not in_round and not prompt:
        option = await game.find("打扰了", (.62, .63, .35, .22), contains=True)
        if option:
            await game.tap(option.x, option.y)
        await game.ensure_map()
        if not await inside(game):
            return
    if not prompt:
        await game.press("Escape", settle=.4)
        await game.wait_text(EXIT_WORDS, EXIT_DIALOG, timeout=6, contains=True)
    await game.click_text(["确认", "确定", "退出"], EXIT_BUTTON, timeout=5)
    await game.wait_map(timeout=35)
    if await inside(game):
        raise TaskError("heist_exit_unconfirmed", "副本退出未确认，已停止后续粉爪操作")


def settlement_amount(hits, *, require_cash_label=False):
    label = "本局收益" if require_cash_label else ""
    matches = [match for hit in hits if hit.score >= .85
               and (match := re.fullmatch(label + r"[xX×]?(\d+(?:,\d{3})*)", normalized_text(hit.text)))]
    return int(matches[0][1].replace(",", "")) if len(matches) == 1 else None


async def extract(game):
    await game.wait_text("安全撤离", (.16, .12, .66, .34), contains=True, timeout=5)
    button = await game.wait_text("确认撤离", EXTRACT_BUTTON, timeout=5)
    try:
        await game.tap(button.x, button.y, settle=.2)
        await game.wait_text(["本局用时", "本局藏品价值"], RECEIPT_TITLE, contains=True, timeout=20)
    except TaskError as error:
        if error.status == "waiting_login":
            raise
        raise TaskError("heist_extract_unconfirmed", "已提交撤离，结算画面未确认",
                        details={"cause": error.code}) from error
    rewards = {}
    # The large animated counter first reports a fraction of the payout. Its
    # final smaller label and amount fit in this region together.
    previous_cash = None
    for _ in range(4):
        await asyncio.sleep(.45)
        cash = settlement_amount(await game.texts((.365, .397, .282, .096), fresh=True),
                                 require_cash_label=True)
        if cash is not None and cash == previous_cash:
            rewards["heist_cash"] = cash
            break
        previous_cash = cash
    evidence = await game.capture_evidence(f"heist_settlement_{time.time_ns()}", fresh=False)
    for name, region in {"heist_coins": (.615, .556, .084, .060),
                         "heist_loot_value": (.546, .316, .079, .059)}.items():
        amount = settlement_amount(await game.texts(region))
        if amount is not None:
            rewards[name] = amount
    try:
        await game.wait_map(timeout=40)
        if await inside(game):
            raise TaskError("heist_exit_unconfirmed", "结算后仍在副本")
    except TaskError as error:
        if error.status == "waiting_login":
            raise
        raise TaskError("heist_extract_unconfirmed", "已看到结算，返回大世界未确认",
                        details={"cause": error.code, "settlement_evidence": evidence}) from error
    return {"reward_source": "settlement", "settled_at": time.time(),
            "settlement_evidence": evidence, **rewards}


async def entry_slot_health(game, playback, slot):
    async def selected():
        return await playback.active_slot() == slot

    if not await selected():
        if not await playback.wait_until(selected, time_out=4, settle_time=.20,
                                         pre_action=lambda: playback.send_key(str(slot), interval=.8)):
            if await playback.revive_dialog():
                await game.press("Escape")
                await game.wait_map(timeout=6)
                return 0.0
            raise TaskError("heist_health_unreadable", f"入场前未确认 {slot} 号位切到台前")

    first = await vision_health.read_health(await playback.tiles(), game.vision, exact=False)
    if first.active_slot == slot and first.ratio is not None and first.ratio >= .70:
        return first.ratio
    # The numeric label hides the middle of the bar. A 50% estimate can mask
    # HP on either side of the recovery threshold. Confirm against the digits.
    for _ in range(3):
        await playback.sleep(.22)
        second = await vision_health.read_health(await playback.tiles(), game.vision, exact=True)
        if second.active_slot == slot:
            if second.hp is not None:
                return second.ratio
            if (first.active_slot == slot and first.ratio is not None and second.ratio is not None
                    and first.ratio < .20 and second.ratio < .20):
                return second.ratio
            if second.ratio is not None and second.ratio >= .70:
                return second.ratio
    raise TaskError("heist_health_unreadable", f"入场前未读清 {slot} 号位生命值")


async def prepare_entry_health(game, playback, roles):
    from cloud_nte.game.city import teleport_owner_tower

    slots = list(range(1, roles.get("party_size", 4) + 1))
    slots.remove(roles["runner"])
    slots.append(roles["runner"])
    ratios = {slot: await entry_slot_health(game, playback, slot) for slot in slots}
    playback.event("entry_health", ratios=ratios.copy())
    game.ctx.log("粉爪 · 入场生命 · " + "，".join(f"{s}号 {r:.0%}" for s, r in sorted(ratios.items())))
    low = [slot for slot in slots if ratios[slot] < .20]
    if not low:
        return False
    game.ctx.log("粉爪 · 低于两成生命，传送至维特海默塔恢复")
    await teleport_owner_tower(game)
    for slot in low:
        deadline = time.monotonic() + 15
        while (ratio := await entry_slot_health(game, playback, slot)) < .20:
            if time.monotonic() >= deadline:
                raise TaskError("heist_health_not_restored", f"传送后 {slot} 号位生命仍低于两成")
            await playback.sleep(1)
        ratios[slot] = ratio
    playback.event("entry_health_recovered", ratios=ratios, recovered_slots=low)
    game.ctx.log("粉爪 · 已核对海默塔恢复，重新前往总行入口")
    return True


async def replay_round(game, roles, *, at_npc=False, stop_after=None, trace=None):
    async with BrowserHeist(game, roles, stop_after=stop_after, trace=trace) as playback:
        if await prepare_entry_health(game, playback, roles):
            await entrance_from_teleport(game, playback)
            at_npc = True
        await enter_round(game, playback, at_npc=at_npc)
        route = ROUTES[roles["route"]](playback)
        loot = route.lg2_wp4

        async def loot_checkpoint():
            await loot()
            playback.finish_stage("loot", verified=False)

        route.lg2_wp4 = loot_checkpoint
        try:
            await route.run_path()
        except StageReached:
            return {"stages": playback.stages, "stopped_after": stop_after,
                    "round_completed": False}
    rewards = await extract(game)
    return {"round_completed": True, "stages": playback.stages + [
        {"stage": "extraction", "floor": 2, "verified": True}], **rewards}


async def record_failure(game, error):
    diagnostic = dict(getattr(error, "details", {}))
    try:
        async with asyncio.timeout(2):
            diagnostic["evidence"] = await game.capture_evidence(f"heist_failure_{time.time_ns()}")
    except (TimeoutError, TaskError):
        pass
    return diagnostic


async def heist(game, routine):
    config = routine.heist
    started_at = time.time()
    rounds, failures = [], []
    async with asyncio.timeout(config.max_minutes * 60):
        camera = await verify_camera(game, config.check_camera)
        async with configured_party(game, config) as roles:
            for number in range(1, config.max_rounds + 1):
                for attempt in range(1, config.max_retries + 2):
                    started = time.monotonic()
                    try:
                        result = await replay_round(game, roles)
                    except (TaskError, TimeoutError) as error:
                        if isinstance(error, TaskError) and error.status == "waiting_login":
                            raise
                        code = getattr(error, "code", "heist_timeout")
                        game.ctx.log(f"粉爪 · 第 {number} 轮停止 · {code} · {error}")
                        failures.append({"round": number, "attempt": attempt, "code": code,
                                         "seconds": time.monotonic() - started,
                                         "diagnostic": await record_failure(game, error)})
                        await retreat_if_inside(game)
                        if code == "heist_extract_unconfirmed":
                            break
                    else:
                        rounds.append({"round": number, "attempt": attempt,
                                       "seconds": time.monotonic() - started, **result})
                        game.ctx.log(f"粉爪 · 第 {number} 轮已确认安全撤离")
                        break
                if len(rounds) != number:
                    break
    details = {"rounds": rounds, "failures": failures, "attempted_rounds": len(rounds) + len(failures),
               "started_at": started_at, "elapsed_seconds": time.time() - started_at,
               "camera": camera, "route": config.route}
    if len(rounds) == config.max_rounds:
        return complete(f"粉爪完成 {len(rounds)} 轮", **details)
    return StepResult("partial" if rounds else "failed", "粉爪路线已停止", bool(rounds), details)
