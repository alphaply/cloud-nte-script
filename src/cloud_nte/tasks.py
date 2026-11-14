import asyncio
import time
from dataclasses import dataclass
from typing import Callable

from pydantic import Field

from cloud_nte.browser import BrowserSession, CloudSite, TaskError
from cloud_nte.schemas import StrictModel


class LoginParams(StrictModel):
    headed: bool = False
    timeout_seconds: int = Field(default=600, ge=30, le=1800)


class TimeParams(StrictModel):
    timeout_seconds: int = Field(default=120, ge=30, le=300)


class ProbeParams(StrictModel):
    timeout_seconds: int = Field(default=3900, ge=60, le=25200)
    observe_seconds: int = Field(default=30, ge=10, le=3600)
    queue_timeout_seconds: int = Field(default=3600, ge=10, le=21600)
    exercise_input: bool = False
    allow_paid_time: bool = False


@dataclass
class TaskContext:
    browser: BrowserSession
    expected_uid: str | None
    log: Callable
    emit: Callable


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
    await site.open()
    await site.require_identity(ctx.expected_uid)
    balance = await site.ready_balance()
    if balance["award_notice_observed"]:
        message = "已观察到官方每日时长发放提示，并读取当前余额"
    else:
        message = "已读取云时长；未观察到本次发放提示，不能据此确认今日是否已领取"
    ctx.log(message)
    return {
        "status": "succeeded",
        "message": message,
        "balance": balance,
        "claim_verified": balance["award_notice_observed"],
    }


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
            if params.exercise_input:
                await ctx.browser.page.locator("#gameVideo").click()
                await ctx.browser.page.keyboard.press("Escape")
                await asyncio.sleep(1)
                await ctx.browser.page.keyboard.press("Escape")
                await ctx.browser.input.hold("w", 0.5)
                await ctx.browser.input.move_relative(40, 0)
                ctx.log("已发送菜单、短距离移动和视角输入；真实游戏效果需在画面中确认")
            start = time.monotonic()
            last_time = first["current_time"]
            stalled_since = time.monotonic()
            while time.monotonic() - start < params.observe_seconds:
                await asyncio.sleep(2)
                state = await site.video_status()
                if state["current_time"] > last_time:
                    stalled_since = time.monotonic()
                elif time.monotonic() - stalled_since > 15:
                    raise TaskError("video_stalled", "视频流超过 15 秒未前进")
                last_time = state["current_time"]
                ctx.emit({"type": "metric", "details": {"video": state}})
            return {
                "status": "succeeded",
                "message": "视频探针完成",
                "video_verified": True,
                "input_dispatched": params.exercise_input,
                "camera_verified": False,
                "video": state,
            }
    except TimeoutError as exc:
        raise TaskError("time_budget", "达到时长预算，已停止探针并退出游戏") from exc
    finally:
        await ctx.browser.input.release()
        await site.exit_game()


TASKS = {
    "login": {
        "name": "登录与绑定",
        "description": "人工完成验证码，保留独立浏览器登录态",
        "params": LoginParams,
        "run": login_task,
        "schedulable": False,
    },
    "cloud_time": {
        "name": "每日云时长检查",
        "description": "读取免费时长与官方发放提示，不进入游戏",
        "params": TimeParams,
        "run": time_task,
        "schedulable": True,
    },
    "browser_probe": {
        "name": "云游戏链路探针",
        "description": "验证视频、截图和可选输入；会消耗云时长",
        "params": ProbeParams,
        "run": probe_task,
        "schedulable": True,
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
