"""Bounded menu parking for developer sessions, never a combat pause guarantee."""

import asyncio
import re
from time import monotonic

from cloud_nte.game.common.account_guard import NOTICE_REGION, stop_if_account_in_use
from cloud_nte.game.common.visual import normalized_text
from cloud_nte.runtime.browser import TaskError

PHONE_REGION = (0.7, 0.2, 0.28, 0.5)
PHONE_LABEL = (0.7, 488 / 1080, 0.28, 84 / 1080)
HEADER_REGION = (580 / 1920, 20 / 1080, 760 / 1920, 85 / 1080)


class InspectionPause:
    def __init__(self, game):
        self.game = game
        self.paused = False
        self.next_check = 0.0
        self.world_reward = False

    def disarm(self):
        # A new command can intentionally close the menu. Its own operation is
        # responsible for fresh scene checks; the idle watchdog must not race it.
        self.paused = False
        self.world_reward = False

    async def reward_visible(self):
        from cloud_nte.game.modules.stamina.hunter_rewards import reward_waypoint

        frame = await self.game.frame(fresh=True)
        if not await asyncio.to_thread(reward_waypoint, frame):
            return False
        if await self.boss_visible() or not await self.game.map_ready():
            return False
        return True

    async def boss_visible(self):
        header = await self.game.texts(HEADER_REGION)
        return any(
            h.score >= 0.8 and re.search(r"(?:lv[.·]?|等级)\d{1,3}", normalized_text(h.text), re.I)
            for h in header
        )

    async def phone_visible(self):
        # The menu is animated. Check just the fixed first row at native
        # resolution, then fall back to the full panel on other layouts.
        strip = getattr(self.game, "strip_texts", None)
        if strip:
            frame = await self.game.frame(fresh=True)
            if frame.stale:
                return False
        match = strip and any(
            hit.score >= 0.9 and normalized_text(hit.text) == "环期赏令"
            for hit in await strip(PHONE_LABEL)
        )
        if not match and not await self.game.find("环期赏令", PHONE_REGION, fresh=not strip, score=0.9):
            return False
        # A real Boss encounter exposed the phone on top of an active battlefield.
        # Menu text alone is not a pause. A red/amber pixel bar alone also matches
        # hair accessories in the safe menu: read the nameplate at this low rate.
        # Reuse the menu frame, not a later one. This is not the combat hot loop.
        if await self.boss_visible():
            raise TaskError("inspection_pause_unsafe", "菜单下仍有 Boss 血条，无法确认安全暂停")
        counter = await self.game.find(
            "剩余敌人数", (38 / 1920, 259 / 1080, 270 / 1920, 119 / 1080), contains=True
        )
        if counter:
            raise TaskError("inspection_pause_unsafe", "菜单下仍有战斗计数，无法确认安全暂停")
        return True

    async def return_from_guide(self):
        # A read-only step can finish inside F1. Close only this verified panel;
        # generic Esc loops could dismiss a reward or an unknown confirmation.
        if not await self.game.find("探索指南", (0.04, 0, 0.25, 0.12), fresh=True, score=0.9):
            return False
        if not await self.game.find("环石获取", (0.16, 0, 0.25, 0.1), contains=True, score=0.85):
            return False
        await self.game.press("Escape")
        deadline = monotonic() + 6
        while monotonic() < deadline:
            self.game.current = None
            if await self.game.map_ready():
                return True
            await asyncio.sleep(0.3)
        return False

    async def return_from_map(self):
        # A failed cost read can leave a known map panel open. Close only its
        # verified panel or overview, never a generic unknown confirmation.
        for _ in range(5):
            if (
                await self.game.find("司机列表", (0.09, 0.1, 0.13, 0.055), fresh=True)
                and await self.game.find("本单预估", (0.4, 0.1, 0.15, 0.055))
            ):
                await self.game.press("Escape")
                self.game.current = None
                continue
            selected = bool(
                await self.game.find("收取奖励消耗", (0.72, 0.25, 0.27, 0.22), fresh=True)
                and await self.game.find("传送", (0.72, 0.81, 0.27, 0.13), score=0.9)
            )
            overview = bool(
                not selected
                and await self.game.find("都市闲趣", (0, 0.8, 0.2, 0.18), fresh=True)
                and await self.game.find("异象委托", (0.85, 0.8, 0.15, 0.18))
            )
            courier = bool(
                not selected
                and not overview
                and await self.game.find("今日派送", (0.02, 0.09, 0.2, 0.06), fresh=True)
                and await self.game.find("派遣管理", (0.03, 0.86, 0.2, 0.06))
            )
            leisure = bool(
                await self.game.find("都市闲趣", (0.2, 0.1, 0.25, 0.1))
                and await self.game.find("大亨计划激励金", (0.37, 0.125, 0.17, 0.045))
            )
            pearls = bool(
                await self.game.find("即刻落槌", (0.04, 0.025, 0.12, 0.06))
                and await self.game.find("展览柜收益", (0.07, 0.235, 0.13, 0.055))
            )
            heist = bool(
                await self.game.find("粉爪大劫案", (.59, .04, .3, .13), fresh=True)
                and await self.game.find("挑战时间", (.61, .46, .31, .08))
            )
            city = bool(
                await self.game.find("都市大亨", (0, 0, 0.3, 0.15))
                and await self.game.find("都市闲趣", contains=True)
            )
            shop = bool(
                await self.game.find("一咖舍", (0.8, 0.06, 0.18, 0.07), contains=True)
                and await self.game.find("追踪", (0.72, 0.86, 0.27, 0.08))
            )
            if not any((selected, overview, courier, leisure, pearls, city, shop, heist)):
                return False
            await self.game.press("Escape")
            # Closing a cloud panel can precede the first stable HUD frame.
            # Read only during the transition; do not send a second Escape.
            deadline = monotonic() + 4
            while monotonic() < deadline:
                self.game.current = None
                if await self.game.map_ready():
                    return True
                await asyncio.sleep(0.3)
        return False

    async def pause(self):
        self.disarm()
        await self.game.browser.input.release()
        returned_from_guide = False
        returned_from_map = False
        if not await self.phone_visible():
            if not await self.game.map_ready():
                returned_from_guide = await self.return_from_guide()
                if not returned_from_guide:
                    returned_from_map = await self.return_from_map()
                    if not returned_from_map:
                        # A dismount can finish while the panel checks run. Only
                        # send Escape once the ordinary HUD is stable again.
                        for _ in range(2):
                            await asyncio.sleep(0.25)
                            self.game.current = None
                            if not await self.game.map_ready():
                                raise TaskError(
                                    "inspection_pause_unconfirmed",
                                    "无法确认可暂停的游戏界面，结束诊断并退出云游戏",
                                )
            await self.game.press("Escape")
        # A sent Escape or a transient menu frame is not a parked session.
        deadline, confirmed = monotonic() + 5, 0
        # A slow first OCR pass can consume the entire discovery window.
        # Once it has found the menu, always verify it on one more fresh frame.
        while confirmed == 1 or monotonic() < deadline:
            confirmed = confirmed + 1 if await self.phone_visible() else 0
            if confirmed >= 2:
                self.paused = True
                self.next_check = monotonic() + 5
                self.game.ctx.log("诊断已暂停，手机菜单已确认，键鼠已释放")
                return {
                    "paused_in_menu": True,
                    **({"returned_from_guide": True} if returned_from_guide else {}),
                    **({"returned_from_map": True} if returned_from_map else {}),
                }
            await asyncio.sleep(0.3)
        raise TaskError("inspection_pause_unconfirmed", "未连续确认暂停菜单，结束诊断并退出云游戏")

    async def standby(self, *, keep_reward=True):
        """Keep the browser alive at a verified drop, menu, or safe teleport point."""
        self.disarm()
        await self.game.browser.input.release()
        if keep_reward and await self.reward_visible():
            await asyncio.sleep(0.3)
            if await self.reward_visible():
                self.paused = self.world_reward = True
                self.next_check = monotonic() + 5
                return {"waiting_for_command": True, "scene": "boss_drop", "paused_in_menu": False}
        try:
            result = await self.pause()
            return {**result, "waiting_for_command": True, "scene": "menu"}
        except TaskError as error:
            if error.code != "inspection_pause_unsafe":
                raise
        # A visible combat menu is not a safe place to edit. Try one verified
        # map-tower retreat, keeping this same browser and never restarting combat.
        await self.game.capture_evidence("inspection_unsafe_menu")
        from cloud_nte.game.common.recovery import teleport_nearby_tower

        self.game.ctx.log("当前菜单仍在战斗中，先传送至海默塔，保留浏览器等待调试命令")
        async with asyncio.timeout(60):
            try:
                await teleport_nearby_tower(self.game)
            except TaskError as error:
                if error.code != "recovery_tower_missing":
                    raise
                # The 720p map can lack a recognizable tower. A separately
                # verified F1 portal is a safe retreat, not a revival or entry
                # into its challenge. Do not retry on network/identity errors.
                from cloud_nte.game.common.navigation import goto_domain
                from cloud_nte.planning.routine import FarmTarget

                self.game.ctx.log("当前地图未找到海默塔，转至已验证的合订本副本入口停留")
                destination = await goto_domain(
                    self.game, FarmTarget(category="character_exp", target_name="合订本")
                )
                result = await self.pause()
                return {
                    **result,
                    "waiting_for_command": True,
                    "retreated_to_domain": destination["arena_name"],
                    "revival_verified": False,
                }
            result = await self.pause()
        return {**result, "retreated_to_tower": True, "waiting_for_command": True}

    async def interactive_start(self):
        """Keep a connected player visible when startup could not prove a pause."""
        try:
            return await self.standby()
        except TaskError as error:
            if error.code != "inspection_pause_unconfirmed":
                raise
        self.disarm()
        await self.game.browser.input.release()
        await stop_if_account_in_use(self.game, await self.game.texts(NOTICE_REGION, fresh=True))
        return {"paused_in_menu": False, "scene": "unconfirmed"}

    async def check_idle(self):
        if not self.paused or monotonic() < self.next_check:
            return
        try:
            await self._verify_parking()
        finally:
            # Leave time for interactive commands even on slow OCR backends.
            self.next_check = monotonic() + 5

    async def _verify_parking(self):
        if self.world_reward:
            if await self.reward_visible():
                return
            await self.standby()
            return
        try:
            if await self.phone_visible():
                return
            await asyncio.sleep(0.3)
            if await self.phone_visible():
                return
        except TaskError as error:
            if error.code != "inspection_pause_unsafe":
                raise
            await self.standby(keep_reward=False)
            return
        self.disarm()
        # Only the final failed low-frequency menu recheck needs this extra OCR.
        # Reuse its frame; never add account-notice OCR to combat checkpoints.
        await stop_if_account_in_use(self.game, await self.game.texts(NOTICE_REGION))
        await self.game.browser.input.release()
        raise TaskError("inspection_pause_lost", "暂停菜单已消失，结束诊断并退出云游戏")
