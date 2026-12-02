import asyncio
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from pydantic import Field

from cloud_nte.core.schemas import StrictModel
from cloud_nte.game.runner import (
    GiftScanParams,
    PlanRunParams,
    RoutineParams,
    StatusParams,
    city_task,
    daily_task,
    gift_scan_task,
    plan_task,
    stamina_task,
    status_task,
    weekly_task,
)
from cloud_nte.runtime.browser import BrowserSession, CloudSite, TaskError
from cloud_nte.runtime.vision import Vision
from cloud_nte.web.cloud_management import CloudParams, cloud_task


class LoginParams(StrictModel):
    headed: bool = False
    timeout_seconds: int = Field(default=600, ge=30, le=1800)


class TimeParams(StrictModel):
    timeout_seconds: int = Field(default=120, ge=30, le=300)


class ManualPlayParams(StrictModel):
    timeout_seconds: int = Field(default=1800, ge=60, le=7200)
    queue_timeout_seconds: int = Field(default=120, ge=10, le=1800)


class ProbeParams(StrictModel):
    timeout_seconds: int = Field(default=3900, ge=60, le=25200)
    observe_seconds: int = Field(default=30, ge=10, le=3600)
    queue_timeout_seconds: int = Field(default=3600, ge=10, le=21600)
    enter_world: bool = False
    exercise_input: bool = False
    allow_paid_time: bool = False


@dataclass
class TaskContext:
    browser: BrowserSession
    expected_uid: str | None
    log: Callable
    emit: Callable
    login_phone: str | None = None
    artifact_dir: Path | None = None
    run_id: str = ""
    routine_config: dict | None = None
    plan_config: dict | None = None
    diagnostics: dict | None = None
    vision_llm: dict | None = None
    account_state: dict | None = None
    combat_party: tuple[str, ...] | None = None
    combat_party_slot: int | None = None
    heist_party: dict | None = None
    heist_health: dict | None = None
    runtime_dir: Path | None = None
    persist_state: Callable | None = None
    heist_handoff: object | None = None
    manual_session: dict | None = None
    _vision: Vision | None = field(default=None, repr=False)
    _last_game_frame: bytes | None = field(default=None, repr=False)

    def vision(self) -> Vision:
        if self._vision is None:
            self._vision = Vision(self.runtime_dir or self.browser.chrome.parent.parent)
        return self._vision


async def login_task(ctx: TaskContext, params: LoginParams):
    site = CloudSite(ctx.browser)
    ctx.log("正在打开官方登录网页")
    await site.open()
    if not await site.identity():
        ctx.log("正在打开登录面板")
        button = site.page.locator(".login-before-panel .start-btn")
        await button.wait_for(state="visible", timeout=30000)
        await button.dispatch_event("click")
        await site.page.locator("#pop-login").wait_for(state="visible", timeout=30000)
        if ctx.login_phone:
            await site.page.locator("#login-phone-input").fill(ctx.login_phone)
            ctx.log("已填入账号配置的手机号，请手动完成验证码与短信验证")
    ctx.log("请在实时画面或本机浏览器中完成验证码与短信登录；输入不会保存到日志")
    while True:
        identity = await site.identity()
        if identity:
            if ctx.expected_uid and identity != ctx.expected_uid:
                raise TaskError("account_mismatch", "登录 UID 与绑定账号不一致", "waiting_login")
            return {
                "status": "succeeded",
                "message": "登录完成，浏览器状态已保存",
                "identity": identity,
            }
        await asyncio.sleep(1)


async def time_task(ctx: TaskContext, params: TimeParams):
    site = CloudSite(ctx.browser)
    ctx.log("正在访问云游戏官网完成每日登录赠时签到，不进入游戏")
    await site.open()
    await site.require_identity(ctx.expected_uid)
    balance = await site.ready_balance()
    if balance["award_notice_observed"]:
        message = "每日云时长签到已确认：看到官方赠时提示，已读取余额"
    else:
        message = "已访问官网；未看到本次赠时凭据，可能已经领取，未记为签到成功"
    ctx.log(message)
    return {
        "status": "succeeded" if balance["award_notice_observed"] else "skipped",
        "message": message,
        "balance": balance,
        "claim_verified": balance["award_notice_observed"],
    }


async def cloud_balance_task(ctx: TaskContext, params: TimeParams):
    site = CloudSite(ctx.browser)
    await site.open()
    snapshot = await site.account_balance(ctx.expected_uid)
    return {"status": "succeeded", "message": "官网账户数据已更新", "_cloud_balance": snapshot}


def available_budget(balance: dict, requested: int, allow_paid: bool) -> int:
    if allow_paid or (balance.get("membership_days") or 0) > 0:
        return requested
    free = balance.get("free_minutes")
    if free is None:
        raise TaskError("balance_unknown", "时长未知，已阻止进入游戏")
    # Reserve two full minutes for rounded displays, network delay and shutdown.
    budget = min(requested, int(free) * 60 - 120)
    if budget < 30:
        raise TaskError("insufficient_time", "免费时长不足以完成探针并保留退出余量")
    return budget


async def enter_world(ctx: TaskContext, *, allow_cleared_weekly=False, allow_detention=False):
    """A bounded, optional OCR action on the known title-screen button."""
    vision = ctx.vision()
    site = CloudSite(ctx.browser)
    from cloud_nte.game.common.visual import GameFrame, VisualGame

    game = VisualGame(ctx)
    entry_started = time.monotonic()
    deadline = entry_started + 90
    attempts, update_attempts, next_click = 0, 0, 0.0
    ctx.log("等待标题画面的“进入游戏”；仅在 OCR 匹配后点击")
    while time.monotonic() < deadline:
        await site.require_identity(ctx.expected_uid)
        data = await ctx.browser.frames.capture(game_only=True)
        ctx._last_game_frame = data
        frame = vision.decode(data)
        if await recognize_map(vision, frame):
            ctx.log("已识别到地图 HUD 与生命值，进入游戏完成")
            return
        height, width = frame.shape[:2]
        # The permit can cover the first HUD immediately after login. Reuse this
        # capture; waiting for HUD before handling it would deadlock entry.
        game.current = GameFrame(frame, data, width, height, time.monotonic())
        if allow_detention:
            from cloud_nte.game.modules.overworld_v2.detention import detention_entry

            if await detention_entry(game):
                ctx.log("已识别拘留所和管教交互")
                return "detention"
        if allow_cleared_weekly:
            from cloud_nte.game.modules.stamina.weekly_reward import in_weekly_arena

            if in_weekly_arena(game.current) and await game.find("挑战成功", (.17, .07, .67, .32), score=.9):
                ctx.log("已重连到显示挑战成功的巡礼场地，保留现场")
                return "cleared_weekly"
        if (ctx.account_state or {}).get("party_recovery"):
            # A disconnected heist resumes inside its instance, whose HUD has
            # neither F1 nor F2. Hand this observed scene to the journal recovery
            # before waiting for the ordinary world HUD.
            from cloud_nte.game.combat.combat_hud import portrait_state, reference_frame
            from cloud_nte.game.modules.heist.routes.vision import on_screen

            if on_screen(frame, "heist_timer", .75):
                active, _, _ = portrait_state(reference_frame(frame))
                if active is not None:
                    ctx.log("已识别中断后的粉爪副本，先执行原编队恢复")
                    return
            from cloud_nte.game.modules.heist.task import EXIT_BUTTON, EXIT_DIALOG

            if (await game.find("确认退出", EXIT_DIALOG, score=.9)
                    and await game.find("确认", EXIT_BUTTON, score=.9)):
                ctx.log("已识别中断后的粉爪退出确认，交给恢复流程核对")
                return
        if await game.dismiss_reward(fresh=False):
            # A verified login overlay can be followed by an obtained-items
            # popup. Both are bounded and the complete entry still has a cap.
            deadline = min(entry_started + 120, deadline + 15)
            continue
        # The observed cloud-client update failure is a central dialog. Include
        # its message and retry button in the same frame as the title action.
        roi = (width // 4, height * 3 // 10, width // 2, height * 13 // 20)
        started = time.perf_counter()
        recognized = await asyncio.to_thread(vision.text, frame, roi)
        ctx.emit(
            {
                "type": "metric",
                "details": {
                    "ocr_ms": round(recognized["latency_ms"], 1),
                    "ocr_total_ms": round((time.perf_counter() - started) * 1000, 1),
                },
            }
        )
        update_failed = any(
            "更新失败" in text.replace(" ", "") and score >= 0.9
            for text, score in zip(recognized["texts"], recognized["scores"])
        )
        if update_failed and update_attempts >= 2 and time.monotonic() >= next_click:
            raise TaskError("cloud_update_failed", "云游戏客户端更新重试两次仍失败，已退出")
        wanted = "重试" if update_failed else "进入游戏"
        for text, box, score in zip(recognized["texts"], recognized["boxes"], recognized["scores"]):
            if (
                text.replace(" ", "") == wanted
                and score >= 0.85
                and (update_attempts < 2 if update_failed else attempts < 3)
                and time.monotonic() >= next_click
            ):
                x = (sum(p[0] for p in box) / 4 + roi[0]) / width
                y = (sum(p[1] for p in box) / 4 + roi[1]) / height
                bounds = await ctx.browser.page.locator("#gameVideo video").bounding_box()
                if not bounds:
                    raise TaskError("no_video", "游戏画面不可见，已停止点击")
                await ctx.browser.page.bring_to_front()
                await ctx.browser.page.mouse.click(
                    bounds["x"] + bounds["width"] * x,
                    bounds["y"] + bounds["height"] * y,
                    delay=80,
                )
                next_click = time.monotonic() + 3
                if update_failed:
                    update_attempts += 1
                    ctx.log(f"识别到云游戏客户端更新失败，已重试（第 {update_attempts} 次）")
                else:
                    attempts += 1
                    ctx.log(f"已点击标题画面的“进入游戏”（第 {attempts} 次），等待地图确认")
                break
        await asyncio.sleep(1)
    if attempts:
        raise TaskError("world_load_timeout", "进入游戏等待时限内未确认地图；已停止后续输入")
    raise TaskError("title_not_found", "90 秒内未识别到地图或标题画面的进入游戏按钮；请查看画面")


def map_hud_ready(top: dict, bottom: dict) -> bool:
    hotkeys = {
        token
        for text in top["texts"]
        for token in re.findall(r"(?<![A-Z])(?:ESC|F[1-4]|[BC])(?![A-Z0-9])", text.upper())
    }
    # Cloud compression can turn the health slash into "1"; the ROI excludes UID text.
    health = any(
        re.search(r"\d+\s*[/|]\s*\d+", text) or len(re.sub(r"\D", "", text)) >= 6
        for text in bottom["texts"]
    )
    actions = {"F1", "F2", "F3", "F4", "B", "C"}
    # Bright street scenery can hide ESC or a single key label while neighbouring
    # controls and the numeric health bar remain legible.
    return health and (len(hotkeys & actions) >= 5 or ("ESC" in hotkeys and len(hotkeys & actions) >= 3))


async def recognize_map(vision: Vision, frame) -> bool:
    h, w = frame.shape[:2]
    top = await asyncio.to_thread(vision.text, frame, (w * 2 // 3, 0, w // 3, h // 6))
    bottom = await asyncio.to_thread(vision.text, frame, (w // 3, h * 9 // 10, w // 3, h // 10))
    return map_hud_ready(top, bottom)


async def input_probe(ctx: TaskContext):
    vision = ctx.vision()
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        frame = vision.decode(await ctx.browser.frames.capture(game_only=True))
        if await recognize_map(vision, frame):
            break
        await asyncio.sleep(2)
    else:
        raise TaskError("game_not_ready", "未识别到地图 HUD 与生命值，已停止输入测试")
    evidence = {}

    async def capture(stage):
        if ctx.artifact_dir:
            filename = f"{ctx.run_id}_{stage}.png"
            (ctx.artifact_dir / filename).write_bytes(
                await ctx.browser.frames.capture(game_only=True)
            )
            evidence[stage] = filename

    await capture("before")
    await ctx.browser.page.keyboard.press("Escape")
    await asyncio.sleep(2)
    await capture("menu")
    await ctx.browser.page.keyboard.press("Escape")
    await asyncio.sleep(2)
    await capture("restored")
    await ctx.browser.input.hold("w", 0.5)
    await asyncio.sleep(1)
    await capture("moved")
    relative = await ctx.browser.input.move_relative(40, 0)
    ctx.emit({"type": "metric", "details": {"relative_input": relative}})
    await asyncio.sleep(1)
    await capture("camera")
    ctx.log("已执行菜单、短距离移动和相对视角输入；保留各阶段游戏画面供结果核对")
    return evidence


async def manual_play_task(ctx: TaskContext, params: ManualPlayParams):
    """Keep the bound account's game open only while someone is watching."""
    site = CloudSite(ctx.browser)
    lease = ctx.manual_session
    if lease is None:
        raise TaskError("manual_unavailable", "人工会话未连接")
    await site.open()
    await site.require_identity(ctx.expected_uid)
    budget = available_budget(await site.ready_balance(), params.timeout_seconds - 10, False)
    async def play():
        while not lease["seen"]:
            await asyncio.sleep(.1)
        await site.enter_game(min(budget, params.queue_timeout_seconds), ctx.log, ctx.emit)
        await site.require_identity(ctx.expected_uid)
        lease["ready"] = True
        ctx.log("云游戏已就绪，可以使用键鼠")
        while True:
            await asyncio.sleep(3)
            await site.require_identity(ctx.expected_uid)

    game = asyncio.create_task(play())
    started = time.monotonic()
    try:
        while not game.done():
            now = time.monotonic()
            if now - started >= budget:
                return {"status": "succeeded", "message": "本次人工游玩的时长已到"}
            if now - (lease["seen"] or started) > (15 if lease["seen"] else 45):
                return {"status": "succeeded", "message": "人工会话已断开，已结束游玩"}
            await asyncio.sleep(.2)
        return await game
    finally:
        lease["ready"] = False
        game.cancel()
        await asyncio.gather(game, return_exceptions=True)
        await ctx.browser.input.release()
        await site.exit_game()


async def probe_task(ctx: TaskContext, params: ProbeParams):
    site = CloudSite(ctx.browser)
    await site.open()
    await site.require_identity(ctx.expected_uid)
    balance = await site.ready_balance()
    budget = available_budget(balance, params.timeout_seconds, params.allow_paid_time)
    ctx.log(
        f"浏览器探针开始，最长占用 {budget} 秒；输入测试{'开启' if params.exercise_input else '关闭'}"
    )
    try:
        async with asyncio.timeout(budget):
            await site.enter_game(min(params.queue_timeout_seconds, budget), ctx.log, ctx.emit)
            if params.enter_world:
                await enter_world(ctx)
            first = await site.video_status()
            await ctx.browser.frames.capture(game_only=True)
            ctx.emit(
                {
                    "type": "metric",
                    "details": {
                        "video": first,
                        "screenshot_ms": ctx.browser.frames.last_latency_ms,
                    },
                }
            )
            evidence = await input_probe(ctx) if params.exercise_input else {}
            start = time.monotonic()
            last_time = first["current_time"]
            last_frames = first["frames"]
            stalled_since = time.monotonic()
            while time.monotonic() - start < params.observe_seconds:
                await asyncio.sleep(2)
                state = await site.video_status()
                await site.require_identity(ctx.expected_uid)
                if state["current_time"] > last_time and state["frames"] > last_frames:
                    stalled_since = time.monotonic()
                elif time.monotonic() - stalled_since > 15:
                    raise TaskError("video_stalled", "视频流超过 15 秒未前进")
                last_time = state["current_time"]
                last_frames = state["frames"]
                ctx.emit({"type": "metric", "details": {"video": state}})
            return {
                "status": "succeeded",
                "message": "视频探针完成",
                "video_verified": True,
                "input_dispatched": params.exercise_input,
                "camera_verified": False,
                "input_evidence": evidence,
                "video": state,
            }
    except Exception as exc:
        # Capture verified game pixels before exit_game removes the video element.
        if ctx.artifact_dir:
            try:
                if await site.identity() == ctx.expected_uid:
                    data = await ctx.browser.frames.capture(game_only=True)
                    (ctx.artifact_dir / (ctx.run_id + ".png")).write_bytes(data)
            except Exception:
                pass
        if isinstance(exc, TimeoutError):
            raise TaskError("time_budget", "达到时长预算，已停止探针并退出游戏") from exc
        raise
    finally:
        await ctx.browser.input.release()
        await site.exit_game()


TASKS = {
    "cloud_balance": {
        "name": "更新账户数据", "description": "在官网大厅读取免费时长、付费时长和畅玩卡状态",
        "params": TimeParams, "run": cloud_balance_task, "schedulable": False,
    },
    "cloud_management": {
        "name": "云游戏检查", "description": "在官网按此账号的常用配置领取免费时长和临期礼包，每个自然日检查一次。",
        "params": CloudParams, "run": cloud_task, "schedulable": False,
    },
    "routine_plan": {
        "name": "任务清单", "description": "按清单中各模块的独立参数依次执行",
        "params": PlanRunParams, "run": daily_task, "schedulable": True,
    },
    "account_status": {
        "name": "读取账户状态",
        "description": "进入游戏读取体力、周本次数、活跃度与都市活力；不战斗、不领奖，会占用云时长",
        "params": StatusParams,
        "run": status_task,
        "schedulable": False,
    },
    "city_vitality": {
        "name": "店长特供 · 都市活力",
        "description": "进入一咖舍，逐轮核对 1-1、挂机达标与结算；活力耗尽或未确认结果时停止",
        "params": RoutineParams,
        "run": city_task,
        "schedulable": True,
    },
    "gift_inventory": {
        "name": "读取角色礼物",
        "description": "读取指定角色首屏库存供 WebUI 点选，不赠送礼物",
        "params": GiftScanParams,
        "run": gift_scan_task,
        "schedulable": False,
    },
    "weekly_boss": {
        "name": "异象巡礼周本",
        "description": "检查剩余次数，按培养或周本配置执行；确认单次奖励与体力扣减",
        "params": RoutineParams,
        "run": weekly_task,
        "schedulable": True,
    },
    "stamina_farm": {
        "name": "体力与培养计划",
        "description": "培养计划优先；按预算执行副本，确认奖励与实际体力扣减后记账",
        "params": RoutineParams,
        "run": stamina_task,
        "schedulable": True,
    },
    "daily_routine": {
        "name": "日常任务",
        "description": "按照账号保存的步骤执行，逐项反馈结果与游戏画面",
        "params": RoutineParams,
        "run": daily_task,
        "schedulable": True,
    },
    "cultivation_plan": {
        "name": "读取培养与体力计划",
        "description": "进入游戏读取材料缺口和获取途径，预览计划来源，不消耗体力",
        "params": RoutineParams,
        "run": plan_task,
        "schedulable": False,
    },
    "manual_play": {
        "name": "手动游玩", "description": "打开此账号的云游戏，直接使用键鼠操作",
        "params": ManualPlayParams, "run": manual_play_task, "schedulable": False,
    },
    "login": {
        "name": "登录与绑定",
        "description": "人工完成验证码，保留独立浏览器登录态",
        "params": LoginParams,
        "run": login_task,
        "schedulable": False,
    },
    "cloud_time": {
        "name": "每日云时长签到",
        "description": "每天访问官网触发登录赠时，核对发放提示与余额；不进入游戏",
        "params": TimeParams,
        "run": time_task,
        "schedulable": False,
    },
    "browser_probe": {
        "name": "云游戏链路探针",
        "description": "验证视频、截图和可选输入；会消耗云时长",
        "params": ProbeParams,
        "run": probe_task,
        "schedulable": False,
    },
}


def task_catalog() -> list[dict]:
    return [
        {
            "id": key,
            "name": value["name"],
            "description": value["description"],
            "params_schema": value["params"].model_json_schema(),
            "schedulable": value["schedulable"],
        }
        for key, value in TASKS.items()
    ]


def validate_task(task_id: str, params: dict) -> dict:
    if task_id not in TASKS:
        raise ValueError("未知任务类型")
    return TASKS[task_id]["params"].model_validate(params).model_dump()
