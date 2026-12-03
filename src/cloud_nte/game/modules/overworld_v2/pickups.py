"""Read the patrol's pickup notifications while the driver follows the route."""

import asyncio
import time
from contextlib import asynccontextmanager, suppress

import cv2

from cloud_nte.game.combat.combat_capture import VideoTileSource
from cloud_nte.game.modules.overworld.overworld_combat import PICKUPS, read_pickup_rows
from cloud_nte.game.modules.overworld.overworld_progress import LootFeed


class PatrolPickups:
    def __init__(self, current, read_pixels):
        self.read_pixels = read_pixels
        current.setdefault("materials", {})
        current.setdefault("unread", [])
        # A new departure cannot be a continuation of the previous HUD.
        current["feed"] = []
        self.feed = LootFeed(current)
        self.last_receipt_at = float("-inf")
        self.previous_names = set()

    async def observe(self, crop, captured_at):
        rows = await read_pickup_rows(crop, captured_at, self.last_receipt_at, self.read_pixels)
        if rows is None:
            return []
        if rows:
            self.last_receipt_at = captured_at
            names = {name for name, _ in rows}
            confirmed = [row for row in rows if row[0] in self.previous_names]
            self.previous_names = names
            if not confirmed:
                return []
            rows = confirmed
        else:
            self.previous_names.clear()
        self.feed.observe(rows, verified=bool(rows))
        return self.feed.added


@asynccontextmanager
async def collect_patrol_pickups(game, current):
    source = VideoTileSource(game, capture_key="__ntePolicePickups")
    source.jpeg = True
    source.set_extra_regions({"pickups": PICKUPS}, include_combat=False)
    reader = PatrolPickups(current, lambda crop: asyncio.to_thread(game.vision.text, crop))
    ctx = game.ctx

    async def sample():
        try:
            while True:
                tiles = await source.capture()
                if tiles is not None:
                    crop = tiles.tile("pickups")
                    added = await reader.observe(crop, tiles.captured_at)
                    if added:
                        evidence = None
                        if ctx.artifact_dir and (ctx.diagnostics is None or ctx.diagnostics.get("screenshots")):
                            filename = f"{ctx.run_id}_police_pickups_{time.time_ns()}.png"
                            if cv2.imwrite(str(ctx.artifact_dir / filename), crop):
                                evidence = filename
                        for name, quantity in added:
                            current.setdefault("receipts", []).append({
                                "name": name, "quantity": quantity, "run_id": ctx.run_id,
                                "completed_legs": len(current.get("visited_legs", [])), "evidence": evidence,
                            })
                        ctx.log("警车巡场实收：" + "、".join(f"{n} × {v}" for n, v in added))
                await asyncio.sleep(.55)
        except Exception as exc:
            current["pickup_observation_error"] = type(exc).__name__
            ctx.log(f"本次素材记录中断（{type(exc).__name__}），已读数量保留")

    current.pop("pickup_observation_error", None)
    task = asyncio.create_task(sample())
    try:
        yield
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
        with suppress(TimeoutError):
            await asyncio.wait_for(source.close(), 1)
