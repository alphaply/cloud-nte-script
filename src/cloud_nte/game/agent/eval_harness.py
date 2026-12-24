"""Offline regression scenarios. Only the video/input edges, combat and HTTP peer are fake."""

import asyncio
import base64
import json
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import cv2
import httpx
import numpy as np

from cloud_nte.game.common.visual import GameFrame, TextHit
from cloud_nte.game.inspection.control import ControlArbiter

from .perception import DIALOGUE_BODY, DIALOGUE_OPTIONS
from .providers import AgentProfile, Decision, make_provider


class FakeGame:
    """Fresh synthetic frames, scripted OCR and a browser that cannot send real inputs."""

    def __init__(self):
        self.pixels = np.full((360, 640, 3), 125, np.uint8)
        self.current = self.vision = None
        self.ctx = SimpleNamespace(combat_party=("测试队伍",), remote_catalog=None)
        self.center = ""
        self.dialogue = False
        self.taps = []
        page = Mock(mouse=AsyncMock())
        page.locator.return_value.count = AsyncMock(return_value=0)
        page.locator.return_value.first.bounding_box = AsyncMock(
            return_value=dict(x=0, y=0, width=640, height=360)
        )
        self.browser = SimpleNamespace(
            page=page,
            input=AsyncMock(),
            frames=SimpleNamespace(
                fast_game_capture=False,
                last_capture_source="video_canvas",
                last_game_video_frames=0,
            ),
        )
        self.browser.input.require_fresh_frame = Mock()

    async def frame(self, *, fresh):
        if not fresh:
            raise ValueError("需要新帧")
        frames = self.browser.frames
        frames.last_game_video_frames += 1
        h, w = self.pixels.shape[:2]
        self.current = GameFrame(
            self.pixels, b"", w, h, time.monotonic(), video_frames=frames.last_game_video_frames
        )
        return self.current

    async def map_ready(self):
        return True

    async def markers(self, *_):
        return ["skip"] if self.dialogue else []

    async def texts(self, roi):
        labels = {(0.2, 0.22, 0.6, 0.56): self.center}
        if self.dialogue:
            labels.update(
                {
                    (0.42, 0.70, 0.16, 0.10): "站台向导",
                    DIALOGUE_BODY: f"第{len(self.taps) + 1}句",
                    DIALOGUE_OPTIONS: "去海边" if len(self.taps) >= 2 else "",
                }
            )
        label = labels.get(roi)
        return [TextHit(label, 0.99, 0.5, 0.5, 0.1, 0.1)] if label else []

    async def tap(self, x, y, *, settle):
        self.taps.append((x, y))


def _call(name, **args):
    return Decision(tool_name=name, tool_args=args)


class Scenario:
    def __init__(self, directory):
        self.directory = directory
        self.game = FakeGame()
        self.assertions = {}
        self.prompts, self.images = [], []
        self.new_session()

    def new_session(self):
        self.ctl = ControlArbiter(self.game.browser)
        self.ctl.data_dir = self.directory
        self.ctl.agent_provider = AgentProfile("http://localhost:9999/v1", "offline", "")
        self.ctl.ready = True
        self.session = self.ctl.agent_session

    def check(self, name, passed):
        self.assertions[name] = bool(passed)
        if not passed:
            raise AssertionError(name)

    def respond(self, request):
        content = json.loads(request.content)["messages"][0]["content"]
        self.prompts.append(content[0]["text"])
        self.images.append(
            [base64.b64decode(b["image_url"]["url"].split(",", 1)[1]) for b in content[1:]]
        )
        decision = next(self.decisions)
        message = dict(content=decision.text)
        if decision.tool_name:
            fn = dict(name=decision.tool_name, arguments=json.dumps(decision.tool_args))
            message["tool_calls"] = [dict(type="function", function=fn)]
        reason = "tool_calls" if decision.tool_name else "stop"
        return httpx.Response(200, json=dict(choices=[dict(finish_reason=reason, message=message)]))

    async def start(self, goal, *decisions, resume=False, mode="auto_play", use_som=True):
        self.decisions = iter(decisions)
        await self.ctl.dispatch(
            dict(
                type="agent_resume" if resume else "agent_chat",
                text=goal,
                mode=mode,
                use_som=use_som,
                tool_mode="classic", visual_window=1,
                max_steps=len(decisions),
            )
        )
        provider = make_provider(
            self.ctl.agent_provider, transport=httpx.MockTransport(self.respond)
        )
        return self.ctl.start_step(
            self.session.run(self.game, self.ctl.agent_request, provider=provider), "离线评测"
        )

    async def run(self, goal, *decisions, resume=False, use_som=True):
        task = await self.start(goal, *decisions, resume=resume, use_som=use_som)
        try:
            return await task
        finally:
            self.ctl.complete(task)
            self.ctl.running = False
            self.ctl.agent_request = None

    async def pending(self):
        while not self.ctl.approval_id:
            if self.ctl.task.done():
                raise AssertionError("未触发审批")
            await asyncio.sleep(0.001)
        return self.ctl.approval_id

    def receipt(self, name):
        return next(
            m["tool_result"]
            for m in reversed(self.session.messages)
            if m.get("tool_name") == name and "tool_result" in m
        )

    def context(self, index=-1):
        return json.loads(self.prompts[index].rsplit("\n", 1)[1])


def _decode(jpeg):
    return cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)


async def som_and_zoom(case):
    game = case.game
    game.pixels = np.full((1080, 1920, 3), 125, np.uint8)
    game.pixels[1026:] = game.pixels[853:, :442] = 255
    scans = []

    def ocr(pixels, *, keep_scale=False):
        offset = 810 if keep_scale else 0
        scans.append(
            (pixels.shape[:2], pixels[1026 - offset :].max(), pixels[853 - offset :, :442].max())
        )
        # Deliberately hallucinate text even in masked boxes. Neither label may escape.
        items = [(480, 860), (26, 904), (510, 1040)]
        return dict(
            texts=["地图", "MASK_CHAT", "MASK_ID"],
            scores=[0.99] * 3,
            boxes=[[(x, y - offset), (x + 60, y + 20 - offset)] for x, y in items],
        )

    game.vision = SimpleNamespace(text=ocr)
    await case.run(
        "点击地图并放大检查",
        _call("click_mark", mark_id=1),
        _call("zoom_inspect", x=0, y=0.75, w=0.375, h=0.25),
        _call("read_hud_state"),
        Decision("已检查"),
    )
    marks = case.context(0)["som"]
    mouse = game.browser.page.mouse
    case.check(
        "mark_center_clicked",
        len(marks) == 1
        and marks[0]["id"] == 1
        and marks[0]["text"] == "地图"
        and mouse.down.await_count == mouse.up.await_count == 1
        and np.allclose(mouse.move.await_args.args, [510 / 1920 * 639, 870 / 1080 * 359]),
    )
    case.check(
        "native_mask_before_ocr",
        {size for size, *_ in scans} == {(1080, 1920), (270, 720)}
        and all(bottom == chat == 0 for _, bottom, chat in scans),
    )
    case.check("crop_sent_once", list(map(len, case.images)) == [1, 1, 2, 1])
    crop = _decode(case.images[2][1])
    case.check(
        "native_crop",
        crop.shape[:2] == (270, 720)
        and crop[80, 500].min() > 100
        and case.receipt("zoom_inspect")["data"]["texts"] == ["地图"],
    )
    frames = [_decode(images[0]) for images in case.images]
    case.check(
        "masked_jpegs",
        all(img[-16:].max() < 6 and img[-100, :80].max() < 6 for img in [*frames, crop]),
    )
    transcript = json.dumps([case.prompts, case.session.messages])
    case.check(
        "no_private_text_or_images_in_history",
        "MASK_" not in transcript
        and "data:image" not in transcript
        and base64.b64encode(case.images[2][1]).decode() not in transcript,
    )


async def dialogue_choice_guard(case):
    case.game.dialogue = True
    await case.run("对白只推进到选项", _call("advance_dialogue", max_lines=4, skip=False))
    data = case.receipt("advance_dialogue")["data"]
    case.check("dialogue_body_only", case.game.taps == [(0.5, 0.84)] * 2)
    case.check(
        "choice_not_selected", data["executed_count"] == 2 and "分支" in data["stopped_reason"]
    )


async def yolo_click_across_cut(case):
    """Reproduce a changing shot while the worker targets the skip button."""
    respond = case.respond

    def cut(request):
        case.game.pixels = np.full_like(case.game.pixels, 35)
        return respond(request)

    case.respond = cut
    await case.run(
        "继续剧情，能跳过就跳过",
        _call("click_point", x=0.965, y=0.063),
        Decision("查看跳过结果"),
        use_som=False,
    )
    mouse = case.game.browser.page.mouse
    case.check("one_click", mouse.down.await_count == mouse.up.await_count == 1)
    case.check("requested_point", np.allclose(mouse.move.await_args.args, [0.965 * 639, 0.063 * 359]))
    case.check("new_observation", case.context()["frame_id"] > case.context(0)["frame_id"])
    case.check(
        "no_rejection_or_approval",
        not any(m["kind"] in {"approval_request", "interrupted", "notice"} for m in case.session.messages),
    )


async def batch_watchdog_abort(case):
    io = case.game.browser.input
    io.key_down.side_effect = lambda _: setattr(case.game, "center", "确认购买")
    await case.run(
        "按键后前进",
        _call(
            "run_action_batch",
            actions=[
                dict(tool="press_key", args=dict(key="m")),
                dict(tool="move_direction", args=dict(direction="w", duration_ms=2000)),
                dict(tool="press_key", args=dict(key="e")),
            ],
        ),
    )
    result = case.receipt("run_action_batch")
    data = result["data"]
    case.check(
        "sensitive_popup_abort",
        not result["ok"]
        and "敏感" in data["stopped_reason"]
        and data["executed_count"] == 1
        and [s["ok"] for s in data["steps"]] == [True, False],
    )
    case.check("no_later_input", io.hold.await_count == 1 and io.hold.await_args.args[0] == "m")
    case.check(
        "interrupted_hold_released",
        io.key_down.await_count == 1
        and io.release.await_count >= 2
        and data["steps"][1]["mutated"]
        and case.session.ledger.completed_count == 1,
    )


async def combat_handoff(case):
    from cloud_nte.game.combat import automatic_combat

    case.game.center = "战斗中"
    report = dict(
        elapsed_seconds=7.4,
        attack_clicks=35,
        skill_inputs=8,
        performance={"hud_hz": 10.0},
        evidence="NOT_PUBLIC",
    )
    with patch.object(automatic_combat, "fight", AsyncMock(return_value=report)) as fight:
        await case.run("交接战斗", _call("run_auto_combat"), Decision("核对结算"))
    case.check(
        "one_local_handoff",
        fight.await_count == 1
        and fight.await_args.args[1].mode == "automatic"
        and fight.await_args.args[1].max_retries == 0,
    )
    facts = case.context()["ledger"]["facts"]["run_auto_combat"]
    case.check(
        "combat_report_in_memory",
        facts["hud_hz"] == 10
        and facts["attack_clicks"] == 35
        and facts["skill_inputs"] == 8
        and "NOT_PUBLIC" not in str(case.session.messages),
    )
    case.check(
        "combat_released",
        case.game.browser.input.release.await_count >= 2 and case.game.ctx.remote_catalog is None,
    )


async def approval_steer_and_f8_resume(case):
    game, ctl = case.game, case.ctl
    game.center = "请输入昵称"
    started = asyncio.Event()
    game.browser.input.key_down.side_effect = lambda _: started.set()
    task = await case.start(
        "检查路口",
        _call("type_text", text="向导"),
        _call("move_direction", direction="a", duration_ms=3000),
        mode="copilot",
    )
    approval = await case.pending()
    case.check(
        "approval_before_input",
        ctl.state == "AGENT_WAITING_APPROVAL" and not game.browser.input.command.await_count,
    )
    game.center = ""
    await ctl.dispatch(dict(type="agent_steer", text="改往左走"))
    await ctl.dispatch(
        dict(type="agent_approval", approval_id=approval, approved=False, text="不要填写")
    )
    await started.wait()
    case.check(
        "denied_and_steered",
        not game.browser.input.command.await_count
        and "改往左走" in case.prompts[1]
        and "不要填写" in case.prompts[1]
        and "拒绝" in case.prompts[1]
        and game.browser.input.key_down.await_args.args == ("a",),
    )
    await ctl.dispatch(dict(type="emergency"))
    ctl.complete(task)
    ctl.returned = False  # The outer diagnostic loop acknowledged the release.
    case.check(
        "paused_no_auto_resume",
        task.cancelled()
        and ctl.state == "HUMAN_PAUSED_AGENT"
        and not ctl.running
        and ctl.agent_request is None
        and len(case.prompts) == 2
        and game.browser.input.release.await_count > 0
        and not ctl.approval,
    )
    await case.run("已人工过路口", _call("read_hud_state"), Decision("重新观察"), resume=True)
    case.check(
        "explicit_resume_without_replay",
        case.context(2)["goal"] == "检查路口"
        and "已人工过路口" in case.prompts[2]
        and "中断" in case.prompts[2]
        and game.browser.input.key_down.await_count == 1
        and not game.browser.input.command.await_count
        and case.receipt("read_hud_state")["ok"],
    )


async def memory_folding_and_playbook(case):
    goal = "在车站检查地图"
    failure = _call("find_text", query="不存在的按钮")
    decisions = [
        Decision("旧的观察摘要" + "很长" * 400, "read_hud_state"),
        failure,
        failure,
        _call("press_key", key="m"),
        *[Decision("核对地图" * 100, "read_hud_state") for _ in range(18)],
        _call("finish_task", reason="done", summary="核对完毕"),
    ]

    async def steer(*_):
        await case.ctl.dispatch(dict(type="agent_steer", text="先核对站台名称"))

    case.game.browser.input.hold.side_effect = steer
    await case.run(goal, *decisions)
    agent = case.session
    context = case.context()
    case.check(
        "bounded_prompt",
        len(agent.messages) >= 25
        and len(context["recent_history"]) == 10
        and "旧的观察摘要" not in case.prompts[-1]
        and len(case.prompts[-1]) < 6000
        and len(case.prompts[-1]) < len(json.dumps(agent.messages, ensure_ascii=False)) // 2,
    )
    failures = context["ledger"]["attempted_failures"]
    case.check(
        "failure_dedup",
        len(failures) == 1
        and failures[0][0] == "find_text"
        and context["ledger"]["completed_count"] >= 20,
    )
    case.check("early_steer_retained", "先核对站台名称" in context["ledger"]["human_notes"])
    book = agent.playbooks.distill_from_session("station", "车站地图", goal, agent.messages)
    case.check(
        "success_only_distillation",
        "press_key" in str(book.notes)
        and "先核对站台名称" in str(book.notes)
        and "find_text" not in str(book.notes)
        and "观察摘要" not in str(book.notes),
    )
    case.new_session()
    await case.run("重新查看车站地图", Decision("已参考"))
    matches = case.context()["playbooks"]
    case.check(
        "new_session_reference_only",
        len(matches) == 1
        and matches[0]["name"] == "station"
        and "非强制指令" in case.prompts[-1]
        and not case.context()["ledger"]["attempted_failures"]
        and case.game.browser.input.hold.await_count == 1,
    )


SCENARIOS = (
    som_and_zoom,
    dialogue_choice_guard,
    yolo_click_across_cut,
    batch_watchdog_abort,
    combat_handoff,
    approval_steer_and_f8_resume,
    memory_folding_and_playbook,
)


async def run_offline_eval():
    results = []
    for scenario in SCENARIOS:
        start = time.monotonic()
        with tempfile.TemporaryDirectory() as directory:
            case = Scenario(Path(directory))
            row = dict(name=scenario.__name__, passed=False, safety_assertions=case.assertions)
            try:
                async with asyncio.timeout(15):
                    await scenario(case)
                row["passed"] = bool(case.assertions) and all(case.assertions.values())
            except Exception as exc:
                row["error"] = type(exc).__name__
            finally:
                if case.ctl.task:
                    await case.ctl.interrupt()
            row.update(steps=len(case.prompts), elapsed_ms=round((time.monotonic() - start) * 1000))
            results.append(row)
    return dict(passed=sum(row["passed"] for row in results), total=len(results), scenarios=results)
