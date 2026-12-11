# SPDX-License-Identifier: GPL-3.0-only
# BnanZ0/ok-nte @ d64b1bccaee217f010adf6d58635b2816127b344.
# Browser port of the upstream route. See THIRD_PARTY_NOTICES.md.

import asyncio
import re

from cloud_nte.game.modules.heist.routes.base import AbortException
from cloud_nte.game.modules.heist.routes.HeistPathB import HeistPathB


class HeistPathC(HeistPathB):

    async def lobby_to_lg1(self):
        await self.goto_lg1_skip_Cankou()
        await self.wait_team_ui_settle(1)

    async def lg1_to_lg2(self):
        await self.switch_to_runner(check_switched=True)
        await self.lg1_wp1_safer()
        await self.lg1_wp2()
        await self.lg1_wp3()
        await self.lg1_wp4_buster()
        await self.lg1_wp5_Cankou()
        await self.wait_team_ui_settle(2)

    async def lg2_to_extraction(self):
        await self.lg2_wp1_to_exit1_Cankou()
        self.task.guard_exit1_pick = True
        await self.lg2_wp1_remains_Cankou()
        self.task.guard_exit1_pick = False
        await self.lg2_wp2_to_exit2_Cankou()
        await self.lg2_wp3_to_layzer_room()
        await self.lg2_wp3_in_layzer_room()
        await self.lg2_wp4()
        self.finish_stage("loot", verified=False)
        if self.exit_state[1]:
            await self.lg2_wp4_to_exit1()
        elif self.exit_state[2]:
            await self.lg2_wp4_to_exit2()
        else:
            await self.lg2_wp4_to_exit3()

    async def goto_lg1_skip_Cankou(self):
        self.log_round_info("残虹、大厅前往LG1")
        await self.sleep(0.30)
        await self.switch_to_avoider(check_switched=True)
        await self.send_key_down("w")
        await self.sleep(0.35)
        await self.send_key_down("shift")
        await self.sleep(0.28)
        await self.send_key_up("shift")
        await self.sleep(0.32)
        await self.send_key_down("shift")
        await self.sleep(0.5)
        await self.send_key_up("shift")
        await self.sleep(1.61)
        await self.send_key("d", down_time=2.68, after_sleep=0.28)
        await self.send_key("a", down_time=0.40)
        await self.send_key_up("w")
        await self.send_key("w", down_time=0.04, after_sleep=1.00)
        await self.wait_and_interact(direction="w", is_lock=True, time_out=6.4)
        await self.send_key("g", down_time=0.12, after_sleep=1.32)
        await self.start_interaction_watch()
        await self.send_key_down("f")  # start pick
        await self.send_key_down("w", after_sleep=0.86)
        await self.send_key("d", down_time=0.13, after_sleep=1.64)
        await self.send_key("space", down_time=0.24)
        await self.stop_interaction_watch()
        await self.send_key_up("f")
        await self.sleep(1.64)
        await self.wait_and_interact(direction="w", is_lock=True, time_out=5.2)
        await self.align_open_lobby_gate()
        await self.send_key_down("w", after_sleep=0.32)
        await self.send_key_down("d", after_sleep=0.19)
        await self.send_key("shift", down_time=0.22, after_sleep=0.92)
        await self.send_key_up("d")
        await self.send_key_down("a", after_sleep=0.61)
        await self.send_key_up("w", after_sleep=0.85)
        await self.send_key("shift", down_time=0.17, after_sleep=1.90)
        await self.send_key_down("s")
        await self.send_key_up("a", after_sleep=1.86)
        await self.send_key_down("d", after_sleep=0.13)
        await self.send_key_up("s", after_sleep=2.42)
        await self.send_key_up("d")
        await self.send_key_down("w", after_sleep=0.71)
        await self.send_key_down("a", after_sleep=0.13)
        await self.send_key_up("w", after_sleep=0.38)  # Shorten the A-only approach before camera recenter.
        await self.send_key_up("a", after_sleep=0.37)
        await self.send_key("d", down_time=0.13, after_sleep=0.41)
        await self.send_key("s", down_time=0.06, after_sleep=0.83)
        await self.click(0.50, 0.50, key="middle", down_time=0.15)
        await self.send_key("g", down_time=0.08, after_sleep=1.33)
        await self.send_key_down("w", after_sleep=0.31)
        await self.send_key("shift", down_time=0.20, after_sleep=1.08)
        await self.send_key("shift", down_time=1.06, after_sleep=0.40)
        await self.send_key_up("w")
        await self.sleep(0.1)
        await self.send_key_down("d")
        await self.wait_and_interact(direction="d", is_lock=True, time_out=3.2, allow_blocked=True,
                                     locked_lift=True)
        if await self.find_interac():
            await self.clear_current_combat()
            await self.sleep(0.20)
            await self.send_key("a", down_time=2.32, after_sleep=0.35)  # press key 'a'
            await self.send_key_down("w", after_sleep=1.08)  # key down 'w'
            await self.send_key("a", down_time=0.63, after_sleep=0.30)  # press key 'a'
            await self.send_key_up("w", after_sleep=0.84)  # key up 'w'
            await self.send_key("d", down_time=2.07, after_sleep=0.16)  # press key 'd'
            if await self.wait_ocr(
                x=0.55, y=0.48, to_x=0.75, to_y=0.61, match=re.compile("开门"), time_out=1.14
            ) or await self.recover_lobby_door(after_combat=True):
                await self.sleep(0.20)
                await self.send_key("f", down_time=0.01)
                await self.sleep(0.20)
                await self.send_key_down("a")
                await self.sleep(0.15)
                await self.send_key_up("a")
                await self.send_key_down("w")
                await self.wait_and_interact(direction="w", is_lock=False, time_out=5.0, office_lift=True)
                return
            else:
                from cloud_nte.game.modules.heist.routes.base import AbortException

                raise AbortException("首梯清场后未在白色门灯前确认开门提示")

        await self.send_key_down("a")
        await self.sleep(0.2)
        await self.send_key_down("w")
        await self.sleep(0.2)
        await self.send_key_up("a")
        if not await self.wait_and_interact(
            direction="w", is_lock=False, time_out=3.2, raise_timeout=False, office_lift=True
        ):
            await self.align_lobby_lift()
            await self.send_key_down("w")
            await self.wait_and_interact(
                direction="w", is_lock=False, time_out=3.2, raise_timeout=True, office_lift=True
            )
        # lobby_to_lg1 immediately waits for the office label on a fresh frame.

    async def lg1_wp5_Cankou(self):
        self.log_round_info("LG1 WP5 残虹 开始避战路线")

        await self.switch_to_avoider(check_switched=True)
        await self.sleep(0.50)
        await self.perform_avoidance_action()
        await self.sleep(0.10)
        await self.send_key_down("w")
        await self.sleep(1.00)
        await self.send_key_down("shift")
        await self.sleep(0.3)
        await self.send_key_up("shift")
        await self.sleep(0.30)
        await self.wait_and_interact(direction="a", is_lock=True, time_out=5.2)
        await self.sleep(0.10)
        await self.send_key_down("w")
        await self.sleep(0.30)
        await self.wait_and_interact(direction="w")

    async def lg2_wp1_to_exit1_Cankou(self):
        self.log_round_info("“残虹、隐身到撤离点1”")
        # 使用残虹隐身搜藏品层大厅，极度安全
        await self.sleep(0.53)
        await self.send_key_down("w")
        await self.sleep(5.15)
        await self.send_key_up("w")
        await self.send_key_down("g")
        await self.sleep(0.1)
        await self.send_key_up("g")
        await self.sleep(0.3)
        await self.send_key_down("a")
        await self.send_key_up("w")
        await self.sleep(0.2)
        await self.send_key_down("f")  # start pick
        await self.sleep(4.52)
        await self.send_key_up("a")
        await self.sleep(0.31)
        await self.send_key_down("s")
        await self.sleep(0.98)
        await self.send_key_up("s")
        await self.sleep(0.33)
        await self.send_key_down("d")
        await self.sleep(0.66)
        await self.send_key_down("w")
        await self.sleep(1.00)
        await self.send_key_up("d")
        await self.sleep(1.86)
        await self.send_key_up("w")
        await self.sleep(0.19)
        await self.send_key_down("d")
        await self.sleep(0.79)
        await self.send_key_down("w")
        await self.send_key_up("d")
        await self.sleep(0.56)
        await self.send_key_up("w")
        await self.sleep(0.19)
        await self.send_key_down("d")
        await self.sleep(0.62)
        await self.send_key_up("d")
        await self.send_key("s", down_time=0.74)
        await self.send_key_down("d")
        await self.sleep(0.52)
        await self.send_key_up("d")
        await self.sleep(0.11)
        await self.send_key_up("f")  # end pick
        await self.send_key_down("w")
        await self.sleep(0.5)
        self.exit_state[1] = await self.probe_exit1_after_approach()
        await self.sleep(0.5)

    async def probe_exit1_after_approach(self):
        # W has already been held for 0.50 s on the approach.
        available = await self.try_open_exit(direction="w", walk_limit=3.50)
        if self.stop_after == "exit1":
            self.finish_stage("exit1")
        return available

    async def try_open_exit(self, direction=None, *, walk_limit=None):
        found = False
        try:
            if walk_limit is None:
                found = await self.wait_until(self.find_interac)
            else:
                try:
                    async with asyncio.timeout(walk_limit):
                        found = await self.wait_until(self.first_exit_prompt)
                except TimeoutError:
                    pass
        finally:
            if direction:
                await self.send_key_up(direction, after_sleep=.30)
        if not found and walk_limit is not None:
            found = await self.wait_until(self.first_exit_prompt, time_out=1.5)
        if not found:
            raise AbortException("未找到出口交互")

        hidden = await self.wait_until(lambda: self.team_hud_matches(False), time_out=2,
                                       pre_action=lambda: self.send_key("f", interval=2))
        if not hidden or not await self.wait_until(self.extract_panel, time_out=2):
            self.result_log("exit", "未确认可用撤离预览，继续搜集", available=False)
            return False
        await self.sleep(.30)
        returned = await self.wait_until(lambda: self.team_hud_matches(True),
                                         pre_action=lambda: self.send_key("esc", action_name="ensure_in_team", interval=2))
        if not returned:
            raise AbortException("撤离预览关闭后未确认队伍 HUD 恢复")
        self.result_log("exit", "撤离预览已关闭，队伍 HUD 已恢复", available=True)
        return True

    async def lg2_wp1_remains_Cankou(self):
        self.log_round_info("残虹、lg2_wp1_remains_Cankou")
        if self.exit_state[1]:
            await self.align_exit1_for_loot()
        loot_before = await self.lobby_cash()
        await self.send_key("w", down_time=1.39)
        await self.send_key("a", down_time=0.71, after_sleep=0.18)
        await self.send_key_down("s", after_sleep=0.85)  # key down 's'
        await self.send_key_down("a")  # key down 'a'
        await self.send_key_up("s", after_sleep=0.43)  # key up 's'
        await self.send_key_down("s", after_sleep=0.27)  # key down 's'
        await self.send_key_up("a", after_sleep=0.39)  # key up 'a'
        await self.send_key_up("s", after_sleep=0.59)  # key up 's'
        await self.start_interaction_watch()
        await self.send_key_down("f")
        await self.send_key("g", down_time=0.09, after_sleep=1.27)  # press key 'g'
        await self.send_key("d", down_time=0.48, after_sleep=0.18)  # press key 'd'
        await self.send_key("w", down_time=2.08)  # press key 'w'
        await self.send_key_down("a", after_sleep=0.79)  # key down 'a'
        await self.send_key_down("w", after_sleep=0.40)  # key down 'w'
        await self.send_key_up("a", after_sleep=0.40)  # key up 'a'
        await self.send_key("a", down_time=0.29, after_sleep=1.11)  # press key 'a'
        await self.send_key_up("w", after_sleep=1.87)  # key up 'w'
        await self.send_key("d", down_time=1.67)  # press key 'd'
        await self.send_key_down("w", after_sleep=0.30)  # key down 'w'
        await self.send_key("d", down_time=0.32, after_sleep=0.61)  # press key 'd'
        await self.send_key_down("d", after_sleep=0.19)  # key down 'd'
        await self.send_key_up("w", after_sleep=0.92)  # key up 'w'
        await self.send_key_up("f")
        await self.send_key_up("d")
        await self.send_key_down("f")
        await self.send_key_down("s", after_sleep=6.13)  # key down 's'
        await self.send_key_down("d")  # key down 'd'
        await self.send_key_up("s", after_sleep=4.04)  # key up 's'
        await self.send_key_up("d")  # key up 'd'
        await self.log_table_loot(loot_before)
        await self.send_key("d", down_time=0.05, after_sleep=0.32)  # press key 'd'
        await self.send_key("d", down_time=0.09, after_sleep=1.63)  # press key 'd'
        await self.send_key_down("f")
        await self.send_key("g", down_time=0.09, after_sleep=1.53)  # press key 'g'
        await self.loot_safes_while_walking(
            direction="w", min_walk_time=0.20, time_out=0.64, hold=False, send_pick=True
        )

        await self.send_key_down("w", after_sleep=0.13)
        await self.send_key("space", down_time=0.14, after_sleep=0.18)  # press key 'space'
        await self.send_key("space", down_time=0.17, after_sleep=2.17)  # press key 'space'
        await self.send_key("a", down_time=0.10)
        await self.send_key("space", down_time=0.13, after_sleep=0.27)  # press key 'space'
        await self.send_key("space", down_time=0.13, after_sleep=1.65)  # press key 'space'
        await self.send_key_up("w")  # key up 'w'
        await self.send_key("d", down_time=1.74, after_sleep=0.24)  # press key 'd'
        await self.send_key("s", down_time=0.55, after_sleep=0.17)  # press key 's'
        await self.send_key_down("d", after_sleep=0.75)  # key down 'd'
        await self.send_key_down("s")  # key down 's'
        await self.send_key_up("d", after_sleep=0.87)  # key up 'd'
        await self.send_key_up("s")  # key up 's'
        await self.send_key("a", down_time=0.52)  # press key 'a'
        await self.send_key("s", down_time=6.69)  # press key 's'
        await self.send_key_down("d", after_sleep=0.89)  # key down 'd'
        await self.send_key_down("w", after_sleep=0.13)  # key down 'w'
        await self.send_key_up("d", after_sleep=1.57)  # key up 'd'
        await self.send_key_up("w")  # key up 'w'
        await self.send_key("d", down_time=0.83)  # press key 'd'
        await self.send_key_down("w", after_sleep=0.63)  # key down 'w'
        await self.send_key_down("d")  # key down 'd'
        await self.send_key_up("w", after_sleep=0.38)  # key up 'w'
        await self.send_key_down("w")  # key down 'w'
        await self.send_key_up("d", after_sleep=0.99)  # key up 'd'
        await self.send_key_up("w")  # key up 'w'
        await self.send_key("d", down_time=0.46, after_sleep=0.11)  # press key 'd'
        await self.send_key("w", down_time=0.70, after_sleep=1.36)  # press key 'w'
        await self.send_key_up("f")  # end pick
        await self.stop_interaction_watch()

    async def lg2_wp2_to_exit2_Cankou(self):
        self.log_round_info("残虹、藏品层小房间")
        await self.sleep(0.5)
        await self.send_key("g", down_time=0.08, after_sleep=0.42)
        await self.send_key("s", down_time=1.12, after_sleep=0.82)  # press key 's'
        await self.send_key("d", down_time=1.41, after_sleep=0.21)  # press key 'd'
        await self.send_key_down("w", after_sleep=1.76)  # key down 'w'
        await self.send_key_down("d")  # key down 'd'
        await self.send_key_up("w", after_sleep=3.21)  # key up 'w'
        await self.send_key_up("d")  # key up 'd'
        await self.send_key("s", down_time=0.49)  # press key 's'
        await self.send_key("d", down_time=0.53)  # press key 'd'
        await self.send_key("w", down_time=2.66)
        await self.start_interaction_watch()
        await self.send_key_down("f")  # press key 'w'
        await self.send_key("d", down_time=0.86, after_sleep=0.14)  # press key 'd'
        await self.send_key("w", down_time=0.41)  # press key 'w'
        await self.send_key("a", down_time=1.09, after_sleep=0.13)  # press key 'a'
        await self.send_key("w", down_time=0.45)  # press key 'w'
        await self.send_key("d", down_time=0.67, after_sleep=0.34)  # press key 'd'
        await self.send_key("w", down_time=1.63, after_sleep=2.53)  # press key 'w'
        await self.send_key("g", down_time=0.10, after_sleep=3.49)  # press key 'g'
        await self.send_key("d", down_time=1.18, after_sleep=0.31)  # press key 'd'
        await self.send_key("d", down_time=0.28, after_sleep=0.27)  # press key 'd'
        await self.send_key("w", down_time=2.34, after_sleep=0.22)  # press key 'w'
        await self.send_key("a", down_time=0.17, after_sleep=0.37)  # press key 'a'
        await self.send_key("s", down_time=1.80, after_sleep=0.94)  # press key 's'
        await self.send_key("f", down_time=0.09, after_sleep=0.69)  # press key 'f'
        await self.align_small_room_exit()
        await self.send_key("d", down_time=1.07, after_sleep=0.23)  # press key 'd'
        await self.send_key("d", down_time=0.15, after_sleep=0.14)  # press key 'd'
        await self.send_key("s", down_time=0.64, after_sleep=2.47)  # press key 's
        await self.send_key_up("f")  # end pick
        await self.confirm_small_room_stairs()
        self.log_round_info("薄荷、前往撤离点2")
        await self.stop_interaction_watch()
        await self.switch_to_runner(check_switched=True)
        await self.sleep(0.11)
        await self.send_key_down("w")
        await self.sleep(0.56)
        await self.send_key_up("f")  # end pick
        await self.sleep(2.00)
        await self.send_key_down("a")
        await self.sleep(0.40)
        await self.send_key_up("a")
        await self.sleep(1.57)
        self.exit_state[2] = await self.try_open_exit(direction="w")
        await self.sleep(0.40)
