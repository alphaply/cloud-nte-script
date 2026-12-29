"""Account and browser tasks that do not need game automation or native vision libraries."""

import asyncio
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from pydantic import Field

from cloud_nte.core.config import TITLE_TIMEOUT_SECONDS, WORLD_LOAD_TIMEOUT_SECONDS
from cloud_nte.core.schemas import StrictModel
from cloud_nte.runtime.browser import BrowserSession, CloudSite, TaskError
from cloud_nte.runtime.vision import Vision


class LoginParams(StrictModel):
    headed: bool = False
    timeout_seconds: int = Field(default=600, ge=30, le=1800)


class TimeParams(StrictModel):
    timeout_seconds: int = Field(default=120, ge=30, le=300)


class ManualPlayParams(StrictModel):
    timeout_seconds: int = Field(default=1800, ge=60, le=7200)
    queue_timeout_seconds: int = Field(default=120, ge=10, le=1800)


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
    pending_redeem_codes: list[dict] | None = None
    diagnostics: dict | None = None
    vision_llm: dict | None = None
    account_state: dict | None = None
    protagonist_name: str | None = None
    remote_catalog: Path | None = None
    combat_party: tuple[str, ...] | None = None
    combat_party_slot: int | None = None
    heist_party: dict | None = None
    heist_health: dict | None = None
    runtime_dir: Path | None = None
    persist_state: Callable | None = None
    cancel_requested: Callable[[], bool] | None = None
    heist_handoff: object | None = None
    manual_session: dict | None = None
    ocr_profile: str = "balanced"
    title_timeout_seconds: int = TITLE_TIMEOUT_SECONDS
    world_load_timeout_seconds: int = WORLD_LOAD_TIMEOUT_SECONDS
    _vision: Vision | None = field(default=None, repr=False)
    _last_game_frame: bytes | None = field(default=None, repr=False)
    on_evidence: Callable[[str], None] | None = field(default=None, repr=False)

    def vision(self) -> Vision:
        if self._vision is None:
            self._vision = Vision(
                self.runtime_dir or self.browser.chrome.parent.parent, profile=self.ocr_profile,
            )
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


BROWSER_TASKS = {
    "cloud_balance": {
        "name": "更新账户数据", "description": "在官网大厅读取免费时长、付费时长和畅玩卡状态",
        "params": TimeParams, "run": cloud_balance_task, "schedulable": False,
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
}
