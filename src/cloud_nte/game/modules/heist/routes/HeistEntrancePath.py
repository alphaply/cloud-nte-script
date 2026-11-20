# SPDX-License-Identifier: GPL-3.0-only
# BnanZ0/ok-nte @ d64b1bccaee217f010adf6d58635b2816127b344.
# Browser port of the upstream route. See THIRD_PARTY_NOTICES.md.

from cloud_nte.game.modules.heist.routes.base import HeistPath


# 寻路到小吱
class HeistEntrancePath(HeistPath):
    async def run_path(self):
        await self.goto_heist_entrance()

    async def goto_heist_entrance(self):
        self.log_round_info("正在寻路到小吱")
        await self.sleep(0.50)
        await self.switch_to_runner()
        await self.sleep(0.20)
        await self.send_key('s', down_time=0.73, after_sleep=0.20)
        await self.send_key('a', down_time=0.10, after_sleep=0.10)
        await self.send_key('a', down_time=0.10, after_sleep=0.10)
        await self.send_key('a', down_time=2.40, after_sleep=0.20)
        await self.send_key('w', down_time=0.10, after_sleep=0.10)
        await self.send_key('w', down_time=0.10, after_sleep=0.10)
        await self.send_key('w', down_time=5.20, after_sleep=0.20)
        await self.send_key('d', down_time=0.10, after_sleep=0.10)
        await self.send_key('d', down_time=0.10, after_sleep=0.10)
        await self.send_key('d', down_time=2.50, after_sleep=0.20)
        await self.send_key('w', down_time=0.10, after_sleep=0.10)
        await self.send_key('w', down_time=0.10, after_sleep=0.10)
        await self.send_key('w', down_time=9.80, after_sleep=0.20)
        await self.send_key('d', down_time=0.10, after_sleep=0.10)
        await self.send_key('d', down_time=0.10, after_sleep=0.10)
        await self.click_relative(0.600, 0.001, key="middle", down_time=0.10, after_sleep=0.10)
        await self.send_key('w', down_time=12.86, after_sleep=0.10)
        await self.send_key('d', down_time=0.10, after_sleep=0.10)
        await self.send_key('d', down_time=0.10, after_sleep=0.10)
        await self.click_relative(0.600, 0.001, key="middle", down_time=0.10, after_sleep=0.10)
        await self.send_key('w', down_time=9.32, after_sleep=0.20)
        await self.send_key('d', down_time=2.80, after_sleep=0.20)
        await self.send_key('w', down_time=1.60, after_sleep=0.20)
        await self.send_key('d', down_time=1.00, after_sleep=0.20)
        await self.send_key('w', down_time=0.10, after_sleep=0.10)
        await self.send_key('w', down_time=0.10, after_sleep=0.10)
        await self.send_key('d', down_time=0.10, after_sleep=0.10)
        await self.send_key('d', down_time=0.10, after_sleep=0.10)
        await self.send_key('s', down_time=0.38, after_sleep=0.20)
        await self.send_key('a', down_time=1.28, after_sleep=0.20)
        await self.send_key('w', down_time=0.72, after_sleep=0.20)
        self.log_round_info("完成寻路！")
        await self.sleep(0.30)
        return True
