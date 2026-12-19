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
        self.task = None
        self.steps = []
        self.index = 0
        self.running = False
        self.message = "等待编排"
        self.label = ""
        self.on_take = lambda: None
        self.recorder = None
        self.recording = False
        self.agent_provider = None
        self.agent_request = None

    def start_step(self, coroutine, label):
        if self.active or self.returned or self.task is not None:
            coroutine.close()
            raise RuntimeError("当前控制权不允许执行步骤")
        self.label = label
        self.task = asyncio.create_task(coroutine)
        return self.task

    async def interrupt(self):
        self.running = False
        self.agent_request = None
        task = self.task
        if task and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            self.message = f"已中断 {self.label}，请核对现场并选择续跑步骤"

    def complete(self, task):
        if self.task is task:
            self.task = None
            self.label = ""

    ALLOWED_STEP_TYPES = {
        "action",
        "click",
        "alt_click",
        "hover",
        "key",
        "hold",
        "drag",
        "wheel",
        "relative",
        "text",
        "wait",
        "capture",
        "sequence",
    }

    def _validate_step(self, step, *, depth=0):
        if not isinstance(step, dict):
            raise ValueError("每个步骤必须是 JSON 对象")
        kind = step.get("type", "action")
        if kind not in self.ALLOWED_STEP_TYPES:
            raise ValueError(f"不支持的步骤类型: {kind}")
        if kind == "action":
            if not isinstance(step.get("name"), str) or not step["name"].isidentifier():
                raise ValueError("action 步骤需要有效的动作名称")
        elif kind == "sequence":
            if depth >= 2:
                raise ValueError("sequence 嵌套层数过深")
            sub_steps = step.get("steps")
            if not isinstance(sub_steps, list) or not 1 <= len(sub_steps) <= 64:
                raise ValueError("sequence 需要 1 至 64 个子步骤")
            return {**step, "type": "sequence", "steps": [self._validate_step(s, depth=depth + 1) for s in sub_steps]}
        return dict(step, type=kind)

    def schedule(self, event):
        steps = event.get("steps")
        index = event.get("index", 0)
        if not isinstance(steps, list) or not 1 <= len(steps) <= 64:
            raise ValueError("编排需要 1 至 64 个步骤")
        validated = [self._validate_step(step) for step in steps]
        if type(index) is not int or not 0 <= index < len(validated):
            raise ValueError("请选择有效的起始步骤")
        self.steps = validated
        self.index = index
        self.running = True
        self.message = "编排已就绪"

    async def stop(self):
        async with self.lock:
            self.recording = False
            self.ready = False
            await self.interrupt()
            if self.active:
                self.active = False
                self.returned = True
                await self.browser.input.release()

    async def expire(self):
        async with self.lock:
            if self.active and time.monotonic() - self.heartbeat > 3:
                self.active = self.recording = False
                self.returned = True
                await self.browser.input.release()

    async def dispatch(self, event):
        async with self.lock:
            kind = event["type"]
            if kind == "status":
                if self.active and event.get("id") == self.generation:
                    self.heartbeat = time.monotonic()
                state = {"ready": self.ready and not self.returned, "active": self.active,
                        "running": self.running or self.task is not None, "step": self.index,
                        "label": self.label, "message": self.message, "recording": self.recording}
                if self.agent_provider:
                    state["agent"] = {**self.agent_provider.public(),
                                      "running": self.agent_request is not None}
                return state
            if kind == "agent_stop" and self.agent_request:
                await self.interrupt()
                self.message = "Agent 已停止，请核对现场"
                return True
            if kind in {"schedule", "agent_start"}:
                if not self.ready or self.active or self.returned or self.running or self.task:
                    raise ValueError("请先交还控制并等当前步骤结束")
                if kind == "agent_start":
                    if not self.agent_provider:
                        raise ValueError("请使用 --agent 启动本机控制窗口")
                    from cloud_nte.game.agent.model import Request

                    try:
                        self.agent_request = Request.model_validate(event.get("request"))
                    except ValueError:
                        raise ValueError("请填写 1 至 300 字的目标和 1 至 30 步的上限") from None
                    self.running = True
                    self.message = "正在准备 Agent"
                else:
                    self.schedule(event)
                return True
            if kind == "quit" and (self.ready or self.active):
                self.quit_requested = True
                self.ready = False
                await self.interrupt()
                return True
            if kind == "take":
                if not self.ready or self.active or self.returned:
                    return None
                # Claim synchronously, before yielding to the inspection command loop.
                self.active = True
                self.on_take()
                try:
                    await self.interrupt()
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
                self.recording = False
                self.active = False
                self.returned = True
                await io.release()
            elif kind in {"record_begin", "record_save"}:
                if self.recorder is None or (kind == "record_save") != self.recording:
                    raise ValueError("当前无法执行录制操作")
                if io.held:
                    raise ValueError("请先松开驾驶键")
                try:
                    if kind == "record_begin":
                        await io.release()
                        await self.recorder.begin()
                        self.recording = True
                        return "正在录制营地驾驶"
                    message = await self.recorder.save()
                    self.recording = False
                    return message
                finally:
                    self.heartbeat = time.monotonic()
            elif self.recording:
                from cloud_nte.game.modules.overworld_v2.recording import (
                    driving_event,
                    send_driving_input,
                )

                command = driving_event(event)
                if command is not None:
                    try:
                        stamp = time.monotonic()
                        await send_driving_input(io, command)
                        self.recorder.append(command, stamp)
                    except BaseException:
                        self.recording = self.active = False
                        self.returned = True
                        await io.release()
                        raise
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
