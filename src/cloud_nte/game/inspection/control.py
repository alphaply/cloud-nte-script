"""One input lease per inspection session, shared by the WS and legacy API."""

import asyncio
import math
import time
from enum import StrEnum

from cloud_nte.game.common.cloud_editor import dismiss_editor, editor_state

from .demo_recorder import DEFAULT_AFTER_DELAY_MS, DEMO_TYPES, MAX_EVENTS, DemoRecorder


class ControlState(StrEnum):
    WATCH_IDLE = "WATCH_IDLE"
    HUMAN_CONTROL = "HUMAN_CONTROL"
    RECORDING = "RECORDING"
    WORKFLOW_RUNNING = "WORKFLOW_RUNNING"
    AGENT_RUNNING = "AGENT_RUNNING"
    AGENT_WAITING_APPROVAL = "AGENT_WAITING_APPROVAL"
    HUMAN_PAUSED_AGENT = "HUMAN_PAUSED_AGENT"
    STOPPING = "STOPPING"


class ControlArbiter:
    def __init__(self, browser):
        self.browser = browser
        self.notify = lambda: None
        self.ready = self.active = self.returned = self.quit_requested = False
        self.owner = self.take_request = None
        self.generation = 0
        self.heartbeat = 0.0
        self.bounds = None
        self.cloud_editor = ""
        self.lock = asyncio.Lock()
        self.task = None
        self.checking_idle = False
        self.parked_in_menu = lambda: False
        self.steps = []
        self.index = 0
        self.paused_step = None
        self.running = False
        self.message = "等待编排"
        self.label = ""
        self.on_take = lambda: None
        self.recorder = self.demo = self.data_dir = None
        self.capture_frame = None
        self.last_demo = None
        self.demo_error = ""
        self.recording = False
        self.storage = None
        self.agent_provider = self.agent_request = self.paused_agent = None
        self.on_pause_agent = lambda request: request
        self.steer_queue = asyncio.Queue(maxsize=32)
        self.approval = self.approval_id = None
        self.approval_text = ""
        self.overlay = []
        from cloud_nte.game.agent.runtime import GameAgentSession

        self.agent_session = GameAgentSession(self)

    @property
    def ready(self):
        return self._ready

    @ready.setter
    def ready(self, value):
        self._ready = value
        self.notify()

    @property
    def state(self):
        # Project legacy command-loop flags onto a single mutually exclusive state.
        if self.quit_requested:
            return ControlState.STOPPING
        if self.recording:
            return ControlState.RECORDING
        if self.active:
            if self.paused_agent is not None:
                return ControlState.HUMAN_PAUSED_AGENT
            return ControlState.HUMAN_CONTROL
        if self.agent_request is not None:
            if self.approval and not self.approval.done():
                return ControlState.AGENT_WAITING_APPROVAL
            return ControlState.AGENT_RUNNING
        if self.running or (self.task is not None and not self.task.done()):
            return ControlState.WORKFLOW_RUNNING
        if self.paused_agent is not None:
            return ControlState.HUMAN_PAUSED_AGENT
        return ControlState.WATCH_IDLE

    def status(self):
        state = dict(
            state=self.state,
            ready=self.ready and not self.returned,
            active=self.active,
            owner=self.owner,
            take_request=self.take_request,
            running=self.running or self.task is not None,
            checking_idle=self.checking_idle,
            parked_in_menu=self.parked_in_menu() and not self.active,
            step=self.index,
            paused_step=self.paused_step,
            label=self.label,
            message=self.message,
            recording=self.recording,
            cloud_editor=self.cloud_editor,
            demo=self.demo is not None,
            storage=self.storage,
            agent_paused=self.paused_agent is not None,
            approval_id=self.approval_id,
            agent_tool_mode=getattr(self.agent_request or self.paused_agent, "tool_mode", None),
            agent_visual_window=getattr(self.agent_request or self.paused_agent, "visual_window", None),
            agent_allow_combat=getattr(self.agent_request or self.paused_agent, "allow_combat", None),
            agent_mode=getattr(self.agent_request or self.paused_agent, "mode", None),
            agent_max_steps=getattr(self.agent_request or self.paused_agent, "max_steps", None),
            agent_use_som=getattr(self.agent_request or self.paused_agent, "use_som", None),
            agent_compact_vision=getattr(
                self.agent_request or self.paused_agent, "compact_vision", None
            ),
        )
        if self.demo is not None:
            state["demo_info"] = self.demo.summary()
            state["demo_info"]["elapsed_ms"] = round((self.demo.clock() - self.demo.started) * 1000)
        if self.last_demo is not None:
            state["last_demo"] = self.last_demo
        if self.demo_error:
            state["demo_error"] = self.demo_error
        if self.agent_provider:
            state["agent"] = {
                **self.agent_provider.public(),
                "running": self.agent_request is not None,
                "progress": self.agent_session.progress if self.agent_request else None,
            }
        if planner := self.agent_session.planner.status():
            state["planner"] = planner
        return state

    def set_overlay(self, shapes):
        self.overlay = list(shapes)
        self.notify()

    async def wait_for_approval(self):
        if not self.agent_request or self.approval is not None:
            raise ValueError("当前无法等待审批")
        self.approval = asyncio.get_running_loop().create_future()
        self.notify()
        try:
            return await self.approval
        finally:
            self.approval = None
            self.notify()

    def start_step(self, coroutine, label, *, checking_idle=False):
        if self.active or self.returned or self.task is not None or self.quit_requested:
            coroutine.close()
            raise RuntimeError("当前控制权不允许执行步骤")
        self.label = label
        self.checking_idle = checking_idle
        self.task = asyncio.create_task(coroutine)
        self.notify()
        return self.task

    async def interrupt(self, *, pause=False):
        if pause and self.agent_request is not None:
            self.paused_agent = self.on_pause_agent(self.agent_request)
        elif pause and self.running:
            self.paused_step = self.index
        self.running = False
        self.agent_request = None
        if self.approval and not self.approval.done():
            self.approval.cancel()
        task, label = self.task, self.label
        if task and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            self.message = f"已中断 {label}，请核对现场并选择续跑步骤"
        self.notify()

    def complete(self, task):
        if self.task is task:
            self.task = None
            self.checking_idle = False
            self.label = ""
            self.notify()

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
            if step.get("demo") is True:
                if (
                    not isinstance(sub_steps, list)
                    or not 1 <= len(sub_steps) <= MAX_EVENTS
                    or not all(
                        isinstance(s, dict)
                        and s.get("type") in DEMO_TYPES
                        and type(s.get("at_ms")) is int
                        and 0 <= s["at_ms"] <= 3600000
                        for s in sub_steps
                    )
                ):
                    raise ValueError("示范步骤或时间戳无效")
                return dict(step)
            if not isinstance(sub_steps, list) or not 1 <= len(sub_steps) <= 64:
                raise ValueError("sequence 需要 1 至 64 个子步骤")
            return {
                **step,
                "type": "sequence",
                "steps": [self._validate_step(s, depth=depth + 1) for s in sub_steps],
            }
        return dict(step, type=kind)

    def validate_steps(self, steps):
        if not isinstance(steps, list) or not 1 <= len(steps) <= 64:
            raise ValueError("编排需要 1 至 64 个步骤")
        return [self._validate_step(step) for step in steps]

    def schedule(self, event):
        validated = self.validate_steps(event.get("steps"))
        index = event.get("index", 0)
        if type(index) is not int or not 0 <= index < len(validated):
            raise ValueError("请选择有效的起始步骤")
        self.steps = validated
        self.index = index
        self.paused_step = None
        self.running = True
        self.message = "编排已就绪"
        self.notify()

    async def _capture_demo_frame(self):
        if callable(self.capture_frame):
            return await self.capture_frame()
        frames = getattr(self.browser, "frames", None)
        if frames is None:
            return None
        lock = getattr(frames, "_game_capture_lock", None)

        async def grab():
            fast = getattr(frames, "_fast_video_frame", None)
            if callable(fast):
                data = await fast()
                if data is not None:
                    return data
            capture = getattr(frames, "capture", None)
            if callable(capture):
                return await capture(game_only=True, max_game_capture_attempts=1)
            return None

        if lock is not None:
            async with lock:
                fast = getattr(frames, "_fast_video_frame", None)
                if callable(fast):
                    data = await fast()
                    if data is not None:
                        return data
            capture = getattr(frames, "capture", None)
            if callable(capture):
                return await capture(game_only=True, max_game_capture_attempts=1)
            return None
        return await grab()

    async def _release(self):
        demo = self.demo
        self.active = self.recording = False
        self.owner = self.take_request = self.demo = None
        self.returned = True
        self.notify()
        await self.browser.input.release()
        if demo is not None and demo.capture_frames:
            try:
                draft = await demo.finish(status="draft")
                self.last_demo = draft.get("bundle")
            except Exception:
                self.demo_error = f"自动保存草稿失败，请检查录制目录：{demo.bundle_dir}"
                await demo.close()
            self.notify()

    async def _stop(self):
        self.quit_requested = True
        self.ready = False
        # A queued plan that never started could not have pressed any keys.
        busy = self.active or self.task is not None
        await self.interrupt()
        if busy:
            await self._release()

    async def stop(self):
        async with self.lock:
            await self._stop()

    async def disconnect(self, client_id):
        async with self.lock:
            if self.take_request == client_id:
                self.take_request = None
                self.notify()
            if self.active and self.owner == client_id:
                await self._release()

    async def expire(self):
        async with self.lock:
            if self.active and time.monotonic() - self.heartbeat > 3:
                await self._release()

    def require_idle(self, *, accept_goal=False):
        # The command loop awaits the current parking check before it can
        # start the agent. Reserve just one goal without interrupting that
        # check or sending input from this request handler.
        if (
            accept_goal
            and self.ready
            and not self.returned
            and self.checking_idle
            and not self.active
            and not self.running
            and self.agent_request is None
            and not self.recording
            and not self.quit_requested
        ):
            return
        if (
            not self.ready
            or self.returned
            or self.active
            or self.task
            or self.state not in (ControlState.WATCH_IDLE, ControlState.HUMAN_PAUSED_AGENT)
        ):
            raise ValueError("请先交还控制并等当前步骤结束")

    async def refresh_editor(self):
        state = await editor_state(self.browser.page)
        if state != self.cloud_editor:
            self.cloud_editor = state
            self.notify()

    async def dispatch(self, event, *, client_id=None):
        # PatrolSamplingControl overrides dispatch(event). The gateway always overwrites
        # the client id before calling that same one-argument method.
        client = client_id or event.get("client_id", "legacy")
        async with self.lock:
            kind = event["type"]
            owns = (
                self.active
                and (self.owner or "legacy") == client
                and event.get("id") == self.generation
            )
            if kind == "status":
                if owns:
                    self.heartbeat = time.monotonic()
                return self.status()
            try:
                if kind == "quit":
                    await self._stop()
                    return True
                if self.quit_requested:
                    return False
                if kind == "cancel_cloud_editor":
                    if not owns:
                        self.require_idle()
                    if self.recording or not self.cloud_editor or event.get("expected") != self.cloud_editor:
                        return False
                    closed = await dismiss_editor(self.browser, expected=self.cloud_editor)
                    await self.refresh_editor()
                    return closed
                if kind == "request_take" and self.active and self.owner != client:
                    self.take_request = client
                    return True
                if kind == "emergency":
                    if self.active:
                        await self._release()
                    elif self.running or self.task:
                        self.returned = True
                        self.on_take()
                        await self.interrupt(pause=True)
                        await self._release()
                    return True
                if kind == "agent_steer" and self.agent_request:
                    from cloud_nte.game.agent.tools.sequence import stop_command

                    if stop_command(self._agent_text(event)):
                        kind = "agent_stop"
                if kind == "agent_stop" and self.agent_request:
                    if self.checking_idle:
                        # No agent task has started. Leave the parking check intact.
                        self.agent_request = None
                        self.running = False
                    else:
                        await self.interrupt()
                    self.message = "Agent 已停止，请核对现场"
                    self.agent_session.append("system", "stop", self.message)
                    self.set_overlay([])
                    return True
                if kind == "agent_steer":
                    text = self._agent_text(event)
                    if not self.agent_request or not text or self.steer_queue.full():
                        raise ValueError("当前无法追加纠偏，请检查运行状态及内容")
                    self.steer_queue.put_nowait(text)
                    self.agent_session.planner.reset("按玩家纠偏更新")
                    return True
                if kind == "agent_approval":
                    if (
                        not self.approval
                        or self.approval.done()
                        or self.approval_id != event.get("approval_id")
                    ):
                        raise ValueError("审批已过期，请核对当前请求")
                    self.approval_text = self._agent_text(event)
                    self.approval.set_result(event.get("approved") is True)
                    return True
                if kind in {"agent_chat", "agent_resume", "agent_clear"}:
                    self.require_idle(accept_goal=kind != "agent_clear")
                    if kind == "agent_clear":
                        self.agent_session.clear()
                    else:
                        self._chat(event)
                    return True
                if kind in {"schedule", "agent_start"}:
                    self.require_idle()
                    if kind == "schedule":
                        self.schedule(event)
                    else:
                        self._start_agent(event)
                    return True
                if kind == "take":
                    if not self.ready or self.active or self.returned:
                        return None
                    # Claim before yielding so the command loop cannot start another step.
                    self.active = True
                    self.owner = client
                    try:
                        self.on_take()
                        await self.interrupt(pause=True)
                        await self.browser.input.release()
                        video = self.browser.page.locator("#gameVideo video").first
                        self.bounds = await video.bounding_box(timeout=1500)
                        if not self.bounds:
                            raise ValueError("尚未取得游戏画面")
                    except BaseException:
                        self.active = False
                        self.owner = None
                        raise
                    self.generation += 1
                    self.heartbeat = time.monotonic()
                    return self.generation
                if not owns:
                    return False
                if kind == "return":
                    await self._release()
                    return True
                if kind in {"record_begin", "record_save", "demo_begin", "demo_save", "checkpoint"}:
                    return await self._record(event)
                if self.cloud_editor and kind not in {"key_up", "up"}:
                    # Even an apparently empty part of the video may be the
                    # browser editor's submit button. Always allow releases.
                    return False
                try:
                    await self._input(event)
                    return True
                except BaseException:
                    await self._release()
                    raise
            finally:
                self.notify()

    def _agent_text(self, event):
        text = event.get("text", "")
        if not isinstance(text, str) or len(text) > 300:
            raise ValueError("请填写 300 字以内的文本")
        if self.agent_session.sanitize(text) != text:
            raise ValueError("请勿在对话中填写模型密钥或其他敏感内容")
        return text.strip()

    def _chat(self, event):
        from cloud_nte.game.agent.model import ChatRequest, Request

        if not self.agent_provider:
            raise ValueError("请先选择模型档案")
        resume = event["type"] == "agent_resume"
        text = self._agent_text(event)
        if resume:
            request = self.paused_agent
            if isinstance(request, Request):
                request = ChatRequest(
                    goal=request.goal,
                    mode="step" if request.execute else "suggest",
                    max_steps=request.steps,
                )
            if not isinstance(request, ChatRequest):
                raise ValueError("当前没有暂停的 Agent 目标")
        else:
            try:
                request = ChatRequest(
                    goal=text,
                    mode=event.get("mode", "suggest"),
                    **({"max_steps": event["max_steps"]} if "max_steps" in event else {}),
                    use_som=event.get("use_som", False),
                    compact_vision=event.get("compact_vision", False),
                    **{key: event[key] for key in ("tool_mode", "visual_window", "allow_combat") if key in event},
                )
            except ValueError:
                raise ValueError(
                    "请检查目标、工具模式、视觉窗口（1 至 6 帧）、自主等级和步数（持续执行或 1 至 30 步）"
                ) from None
        self.paused_agent = None
        self.agent_request = request
        self.steer_queue = asyncio.Queue(maxsize=32)
        self.agent_session.begin(request, resume=resume, note=text)
        self.running = True
        self.message = "正在准备游戏 Agent"

    def _start_agent(self, event):
        if not self.agent_provider:
            raise ValueError("请先在游戏 Agent 面板配置服务或使用 --agent")
        from cloud_nte.game.agent.model import Request

        try:
            self.agent_request = Request.model_validate(event.get("request"))
        except ValueError:
            raise ValueError("请填写 1 至 300 字的目标和 1 至 30 步的上限") from None
        self.paused_agent = None
        self.steer_queue = asyncio.Queue(maxsize=32)
        self.running = True
        self.message = "正在准备 Agent"

    async def _record(self, event):
        kind = event["type"]
        if kind == "checkpoint" and self.demo:
            if self.demo.capture_frames:
                return await self.demo.record_checkpoint(event.get("label"))
            return self.demo.checkpoint(event.get("label"))
        if self.browser.input.held or (self.demo and self.demo.pressed):
            raise ValueError("请先松开全部按键和鼠标")
        try:
            if kind == "demo_begin" and not self.recording and self.data_dir:
                await self.browser.input.release()
                capture_frames = bool(event.get("capture_frames", False))
                sanitize = bool(event.get("sanitize", True))
                after_delay_ms = event.get("after_delay_ms", DEFAULT_AFTER_DELAY_MS)
                name = event.get("name") or "demo"
                demo = DemoRecorder(
                    self.data_dir,
                    name=name,
                    capture_frames=capture_frames,
                    sanitize=sanitize,
                    after_delay_ms=after_delay_ms,
                    capture_frame=self._capture_demo_frame if capture_frames else None,
                    on_update=self.notify,
                )
                if capture_frames:
                    demo.start()
                self.last_demo = None
                self.demo_error = ""
                self.demo = demo
                self.recording = True
                return demo.summary() if capture_frames else True
            if kind == "demo_save" and self.demo:
                demo = self.demo
                if demo.capture_frames:
                    result = await demo.finish(event.get("name"), status="saved")
                    self.last_demo = result.get("bundle")
                else:
                    result = demo.export(event["name"])
                self.recording = False
                self.demo = None
                return result
            if self.recorder is not None and not self.demo:
                if kind == "record_begin" and not self.recording:
                    await self.browser.input.release()
                    await self.recorder.begin()
                    self.recording = True
                    return "正在录制营地驾驶"
                if kind == "record_save" and self.recording:
                    message = await self.recorder.save()
                    self.recording = False
                    return message
            raise ValueError("当前无法执行录制操作")
        finally:
            self.heartbeat = time.monotonic()

    async def _input(self, event):
        io = self.browser.input
        mouse = self.browser.page.mouse
        kind = event["type"]
        stamp = time.monotonic()
        if self.recording and not self.demo:
            from cloud_nte.game.modules.overworld_v2.recording import (
                driving_event,
                send_driving_input,
            )

            command = driving_event(event)
            if command is not None:
                await send_driving_input(io, command)
                self.recorder.append(command, stamp)
            return
        if kind in {"down", "up", "point"}:
            if "x" in event and not self.cloud_editor:
                x, y = event["x"], event["y"]
                if not (0 <= x <= 1 and 0 <= y <= 1):
                    raise ValueError("鼠标位置超出游戏画面")
        elif kind in {"move", "wheel"}:
            dx, dy = event["dx"], event["dy"]
            if not (math.isfinite(dx) and math.isfinite(dy)):
                raise ValueError("无效鼠标位移")
        elif kind not in {"key_down", "key_up"}:
            raise ValueError("未知手动输入")

        before_state = None
        if self.demo and self.demo.capture_frames:
            before_state = await self.demo.before_input(event, stamp)

        if kind == "key_down":
            await io.key_down(event["key"])
        elif kind == "key_up":
            await io.key_up(event["key"])
        elif kind in {"down", "up", "point"}:
            if "x" in event and not self.cloud_editor:
                x, y = event["x"], event["y"]
                box = self.bounds
                await mouse.move(
                    box["x"] + x * (box["width"] - 1), box["y"] + y * (box["height"] - 1)
                )
            if kind == "down":
                await mouse.down(button=event["button"])
            elif kind == "up":
                await mouse.up(button=event["button"])
        elif kind == "move":
            await io.move_relative(event["dx"], event["dy"])
        else:
            await mouse.wheel(event["dx"], event["dy"])

        if self.demo:
            self.demo.append(event, stamp, before_state=before_state)


InspectionControl = ControlArbiter
