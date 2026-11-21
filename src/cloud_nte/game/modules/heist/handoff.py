"""Cooperative handoff at a released-input boundary of the current heist route."""

import asyncio
import time

from cloud_nte.runtime.browser import TaskError


class HeistHandoff:
    def __init__(self, emit):
        self.emit = emit
        self.route = None
        self.owner = None
        self.mode = "unavailable"
        self.reason = ""
        self.last_seen = 0.
        self.resume = asyncio.Event()

    def publish(self):
        self.emit({"type": "handoff_state", "state": self.mode, "owner": self.owner,
                   "segment": self.route.segment if self.route else "", "reason": self.reason})

    def attach(self, route):
        self.route = route
        self.mode = "running"
        self.publish()

    def detach(self):
        self.owner = self.route = None
        self.mode, self.reason = "unavailable", ""
        self.resume.clear()
        self.publish()

    async def dispatch(self, owner, action, data=None):
        if not self.route:
            return
        if action == "take" and self.owner is None:
            self.owner = owner
            self.last_seen = time.monotonic()
            if self.mode == "running":
                self.mode = "pending"
            self.publish()
        if self.owner != owner:
            return
        if action in {"take", "ping"}:
            self.last_seen = time.monotonic()
        elif action == "drop":
            self.owner = None
            if self.mode == "pending":
                self.mode = "running"
            elif self.mode in {"paused", "checking"}:
                self.resume.clear()
                await self.route.inputs.release()
            self.publish()
        elif action == "input" and self.mode == "paused":
            await self.route.inputs.command(data)
        elif action == "resume" and self.mode == "paused":
            await self.route.inputs.release()
            self.mode, self.reason = "checking", ""
            self.resume.set()
            self.publish()

    async def expire(self):
        if self.owner and time.monotonic() - self.last_seen > 5:
            await self.dispatch(self.owner, "drop")

    async def boundary(self):
        route = self.route
        if self.mode != "pending" or route.inputs.held or route.held_buttons:
            return
        # All route calls run on one main coroutine. Stop the two background
        # input producers before granting manual control, including the F loop.
        for task in route.tasks:
            task.cancel()
        await asyncio.gather(*route.tasks, return_exceptions=True)
        route.check()
        await route.inputs.release()
        try:
            await route.game.checkpoint()
            slot = await route.active_slot(await route.tiles(fresh=True))
            if not slot or self.mode != "pending":
                return
            if route.floor:
                try:
                    await route.confirm_floor(route.floor)
                except TaskError as error:
                    if error.code != "heist_route_interrupted":
                        raise
                    return
            if self.mode != "pending":
                return
            self.mode, self.reason = "paused", ""
            self.publish()
            route.game.ctx.log(f"粉爪 · {route.segment} · 已暂停，交由人工控制")
            while True:
                await self.resume.wait()
                self.resume.clear()
                owner = self.owner
                try:
                    await route.game.checkpoint()
                    if route.floor:
                        await route.confirm_floor(route.floor)
                    if await route.active_slot(await route.tiles(fresh=True)) != slot:
                        raise ValueError(f"请恢复到接管时的 {slot} 号角色和原站位")
                except (TaskError, ValueError) as exc:
                    if isinstance(exc, TaskError) and exc.status == "waiting_login":
                        raise
                    self.reason = str(exc)
                else:
                    if owner and owner == self.owner:
                        self.owner = None
                        self.mode, self.reason = "running", ""
                        route.game.ctx.log(f"粉爪 · {route.segment} · 已交还，从暂停处继续")
                        self.publish()
                        return
                self.mode = "paused"
                self.publish()
        finally:
            if self.mode in {"running", "pending"}:
                route.start_watchers()
