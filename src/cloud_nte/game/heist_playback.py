# SPDX-License-Identifier: GPL-3.0-only
"""Browser primitives for the recorded OK-NTE paths at e684d80."""

import time

from cloud_nte.browser import TaskError
from cloud_nte.game.heist_adapter import BrowserRoute


class RecordedRoute(BrowserRoute):
    """Directions and waits belong to the imported path. Check interactions where it asks."""

    async def wait_and_interact(self, direction=None, interact=True, key_up_sleep=.7,
                                is_lock=False, time_out=10, raise_timeout=False):
        if is_lock and direction == "w" and self.is_skia_lobby() and self.roles.get("route") == "B":
            # Reception desks and loose cash also offer F. These security
            # doors must open before the recorded walk to the elevator.
            return await super().wait_and_interact(
                direction, interact, key_up_sleep, is_lock, time_out, raise_timeout=True)
        self.interaction_index += 1
        kind = "门锁" if is_lock else "交互"
        self.interaction = {"index": self.interaction_index, "segment": self.segment,
                            "expected": kind, "direction": direction, "required": raise_timeout}
        began = time.monotonic()
        found = await self.wait_until(self.find_interac, time_out=time_out)
        if interact and direction:
            await self.send_key_up(direction)
            await self.sleep(key_up_sleep)
        self.interaction["prompt_seen"] = bool(found)
        self.game.ctx.log(f"粉爪 {self.roles['route']} · {self.segment} · {kind} {self.interaction_index} "
                          f"{'出现' if found else '未出现'}，耗时 {time.monotonic()-began:.1f} 秒")
        if not found:
            if raise_timeout:
                raise TaskError("heist_door_missing", f"{self.segment} 未找到必需的{kind}")
            return False
        if not interact:
            return True

        async def consumed():
            return not await self.find_interac()

        await self.wait_until(consumed, pre_action=lambda: self.send_key("f", interval=1))
        if is_lock:
            await self.wait_until(self.is_lock_pick_active, settle_time=.5, time_out=2)
            await self.wait_until(self.lock_pick_finished, settle_time=.5)
            return not await self.find_interac()
        return True

    async def stop_interaction_watch(self):
        found = self.interaction_found
        self.interaction_watch = self.interaction_found = False
        self.checkpoint("interaction_watch_seen" if found else "interaction_watch_missed")
        return found

    async def observe(self):
        # An explicit switch has its own confirmation window. A later mismatch
        # during ordinary running does not justify an unscheduled swap or pause.
        if self.switch_pending is None and not self.combat_mode:
            self.desired_slot = None
        await super().observe()

    def log_round_info(self, message):
        self.segment = message
        if self.roles.get("route") == "B" and self.floor == 2:
            from cloud_nte.game.heist_gallery import GalleryPatrol

            if message in ("LG2 WP1剩余路线", "LG2 WP2 Safer 尝试出口2"):
                if self.gallery_patrol is None:
                    self.gallery_patrol = GalleryPatrol(self)
            else:
                self.gallery_patrol = None
        self.interaction = None
        self.checkpoint("segment_start")
        self.game.ctx.log(f"粉爪 {self.roles['route']} · {message} · 路线用时 {time.monotonic()-self.started:.0f} 秒")
