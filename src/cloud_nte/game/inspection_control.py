"""Exclusive keyboard and mouse ownership for a local diagnostic window."""

import asyncio
import math
import time


class InspectionControl:
    def __init__(self, browser):
        self.browser = browser
        self.ready = False
        self.active = False
        self.returned = False
        self.quit_requested = False
        self.generation = 0
        self.heartbeat = 0.0
        self.bounds = None
        self.lock = asyncio.Lock()

    async def stop(self):
        async with self.lock:
            self.ready = False
            if self.active:
                self.active = False
                self.returned = True
                await self.browser.input.release()

    async def expire(self):
        if self.active and time.monotonic() - self.heartbeat > 3:
            await self.stop()

    async def dispatch(self, event):
        async with self.lock:
            kind = event["type"]
            if kind == "status":
                if self.active and event.get("id") == self.generation:
                    self.heartbeat = time.monotonic()
                return {"ready": self.ready and not self.returned, "active": self.active}
            if kind == "quit" and (self.ready or self.active):
                self.quit_requested = True
                self.ready = False
                return True
            if kind == "take":
                if not self.ready or self.active or self.returned:
                    return None
                # Claim synchronously, before yielding to the inspection command loop.
                self.active = True
                try:
                    self.bounds = await self.browser.page.locator("#gameVideo video").first.bounding_box(timeout=1500)
                    if not self.bounds:
                        raise ValueError("尚未取得游戏画面")
                    await self.browser.input.release()
                except BaseException:
                    self.active = False
                    raise
                self.generation += 1
                self.heartbeat = time.monotonic()
                return self.generation
            if not self.active or event.get("id") != self.generation:
                return False
            io = self.browser.input
            mouse = self.browser.page.mouse
            if kind == "return":
                self.active = False
                self.returned = True
                await io.release()
            elif kind == "key_down":
                await io.key_down(event["key"])
            elif kind == "key_up":
                await io.key_up(event["key"])
            elif kind in {"down", "up", "point"}:
                if "x" in event:
                    x, y = event["x"], event["y"]
                    if not (0 <= x <= 1 and 0 <= y <= 1):
                        raise ValueError("鼠标位置超出游戏画面")
                    box = self.bounds
                    await mouse.move(box["x"] + x * (box["width"] - 1),
                                     box["y"] + y * (box["height"] - 1))
                if kind == "down":
                    await mouse.down(button=event["button"])
                elif kind == "up":
                    await mouse.up(button=event["button"])
            elif kind in {"move", "wheel"}:
                dx, dy = event["dx"], event["dy"]
                if not (math.isfinite(dx) and math.isfinite(dy)):
                    raise ValueError("无效鼠标位移")
                if kind == "move":
                    await io.move_relative(dx, dy)
                else:
                    await mouse.wheel(dx, dy)
            else:
                raise ValueError("未知手动输入")
            return True
