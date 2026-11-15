"""Bounded menu parking for developer sessions, never a combat pause guarantee."""

import asyncio
from time import monotonic

from cloud_nte.browser import TaskError

PHONE_REGION = (0.7, 0.2, 0.28, 0.5)


class InspectionPause:
    def __init__(self, game):
        self.game = game
        self.paused = False
        self.next_check = 0.0

    def disarm(self):
        # A new command can intentionally close the menu. Its own operation is
        # responsible for fresh scene checks; the idle watchdog must not race it.
        self.paused = False

    async def phone_visible(self):
        return bool(await self.game.find("环期赏令", PHONE_REGION, fresh=True, score=0.9))

    async def pause(self):
        self.disarm()
        await self.game.browser.input.release()
        if not await self.phone_visible():
            if not await self.game.map_ready():
                raise TaskError(
                    "inspection_pause_unconfirmed",
                    "无法确认可暂停的游戏界面，结束诊断并退出云游戏",
                )
            await self.game.press("Escape")
        # A sent Escape or a transient menu frame is not a parked session.
        deadline, confirmed = monotonic() + 5, 0
        while monotonic() < deadline:
            confirmed = confirmed + 1 if await self.phone_visible() else 0
            if confirmed >= 2:
                self.paused = True
                self.next_check = monotonic() + 5
                return {"paused_in_menu": True}
            await asyncio.sleep(0.3)
        raise TaskError(
            "inspection_pause_unconfirmed", "未连续确认暂停菜单，结束诊断并退出云游戏"
        )

    async def check_idle(self):
        if not self.paused or monotonic() < self.next_check:
            return
        self.next_check = monotonic() + 5
        if await self.phone_visible():
            return
        await asyncio.sleep(0.3)
        if await self.phone_visible():
            return
        self.disarm()
        await self.game.browser.input.release()
        raise TaskError(
            "inspection_pause_lost", "暂停菜单已消失，结束诊断并退出云游戏"
        )
