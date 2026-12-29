import asyncio
import re
import time

from pydantic import Field

from cloud_nte.core.schemas import StrictModel
from cloud_nte.game.runner import (
    GiftScanParams,
    PlanRunParams,
    RedeemParams,
    RoutineParams,
    StatusParams,
    city_task,
    daily_task,
    gift_scan_task,
    plan_task,
    redeem_task,
    stamina_task,
    status_task,
    weekly_task,
)
from cloud_nte.orchestration.browser_tasks import BROWSER_TASKS, TaskContext, available_budget
from cloud_nte.planning.advanced import DEFAULT_TIMEOUT_MINUTES
from cloud_nte.runtime.browser import CloudSite, TaskError
from cloud_nte.runtime.vision import Vision
from cloud_nte.web.cloud_management import CloudParams, cloud_task


class ProbeParams(StrictModel):
    timeout_seconds: int = Field(default=DEFAULT_TIMEOUT_MINUTES * 60, ge=60, le=25200)
    observe_seconds: int = Field(default=30, ge=10, le=3600)
    queue_timeout_seconds: int = Field(default=3600, ge=10, le=21600)
    enter_world: bool = False
    exercise_input: bool = False
    allow_paid_time: bool = False


def detect_non_16_9_frame(frame) -> str | None:
    """Detect non-16:9 video frames or symmetric left/right black pillarbox bars."""
    if frame is None or getattr(frame, "ndim", 0) < 2:
        return None
    height, width = frame.shape[:2]
    if width <= 0 or height <= 0:
        return None
    ratio = width / height
    if ratio < 1.65 or ratio > 1.90:
        return f"非 16:9 画面比例（{width}×{height}）"
    edge = int(width * 0.08)
    y0, y1 = height // 6, (height * 5) // 6
    if edge <= 0 or y1 <= y0:
        return None
    left = frame[y0:y1, :edge]
    right = frame[y0:y1, width - edge :]
    center = frame[y0:y1, width // 4 : (width * 3) // 4]
    if (
        float((left < 12).mean()) >= 0.92
        and float((right < 12).mean()) >= 0.92
        and float(center.mean()) >= 25.0
    ):
        return f"画面存在左右黑边（{width}×{height}）"
    return None


async def _recover_widescreen_viewport(ctx: TaskContext, site: CloudSite, aspect_issue: str) -> bool:
    """Nudge the browser viewport and dispatch resize so Welink renegotiates 16:9."""
    page = ctx.browser.page
    size = getattr(ctx.browser.frames, "viewport", None) or {"width": 1920, "height": 1080}
    width, height = int(size["width"]), int(size["height"])
    ctx.log(f"检测到{aspect_issue}，正在尝试触发 16:9 视口尺寸同步（目标 {width}×{height}）")
    try:
        if hasattr(page, "set_viewport_size"):
            await page.set_viewport_size({"width": max(320, width - 2), "height": height})
            await asyncio.sleep(0.35)
            await page.set_viewport_size({"width": width, "height": height})
        if hasattr(page, "evaluate"):
            await page.evaluate("() => window.dispatchEvent(new Event('resize'))")
    except Exception:
        return False
    for _ in range(8):
        await asyncio.sleep(0.5)
        try:
            state = await site.video_status()
        except Exception:
            break
        vw, vh = int(state.get("width") or 0), int(state.get("height") or 0)
        if vw > 0 and vh > 0 and 1.65 <= vw / vh <= 1.90:
            ctx.log(f"云游戏画面已同步为 16:9（{vw}×{vh}），继续进场")
            return True
    dom_info = ""
    try:
        if hasattr(page, "evaluate"):
            geom = await page.evaluate("""() => {
                const v = document.querySelector('#gameVideo video');
                const r = v?.getBoundingClientRect();
                return {
                    vw: v?.videoWidth || 0, vh: v?.videoHeight || 0,
                    rw: Math.round(r?.width || 0), rh: Math.round(r?.height || 0),
                    iw: window.innerWidth, ih: window.innerHeight,
                };
            }""")
            dom_info = f"（video={geom['vw']}×{geom['vh']}，DOM={geom['rw']}×{geom['rh']}，视口={geom['iw']}×{geom['ih']}）"
    except Exception:
        pass
    ctx.log(
        f"视口同步后画面仍非 16:9{dom_info}，所有识别区域会偏移；请在云游戏内或左侧悬浮球设置中将分辨率设为 16:9（如 1920×1080 或 1280×720）"
    )
    return False


async def enter_world(ctx: TaskContext, *, allow_cleared_weekly=False, allow_detention=False,
                      read_only_entry=False):
    """Handle the title screen and confirm the game scene before running tasks."""
    vision = ctx.vision()
    site = CloudSite(ctx.browser)
    from cloud_nte.game.common.visual import GameFrame, VisualGame, normalized_text

    game = VisualGame(ctx)
    entry_started = time.monotonic()
    deadline = entry_started + ctx.title_timeout_seconds
    title_limit = overlay_limit = deadline + 30
    attempts, update_attempts, next_click = 0, 0, 0.0
    restarts = 0
    first_click_at = None
    title_visible_after_click = False
    loading_percent = None
    non_16_9_attempted = False
    ctx.log("等待识别标题画面的“进入游戏”按钮")
    while time.monotonic() < deadline:
        await site.require_identity(ctx.expected_uid)
        data = await ctx.browser.frames.capture(game_only=True)
        ctx._last_game_frame = data
        frame = vision.decode(data)
        if not non_16_9_attempted:
            aspect_issue = detect_non_16_9_frame(frame)
            if aspect_issue:
                non_16_9_attempted = True
                if await _recover_widescreen_viewport(ctx, site, aspect_issue):
                    continue
        if await recognize_map(vision, frame):
            ctx.log("已识别到地图 HUD 与生命值，进入游戏完成")
            return
        height, width = frame.shape[:2]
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
        if first_click_at is not None:
            for hit in await game.texts((.915, .907, .085, .08)):
                percent = normalized_text(hit.text)
                if hit.score >= .85 and re.fullmatch(r"(?:100|[1-9]?\d)%", percent):
                    if loading_percent is None:
                        ctx.log(f"已识别到进场加载画面（{percent}），等待地图")
                    loading_percent = int(percent[:-1])
                    title_visible_after_click = False
                    break
            else:
                percent = None
            if percent is not None:
                await asyncio.sleep(3 if ctx.ocr_profile == "low_cpu" else 2)
                continue
        # Read the title button and the central update dialog from one crop.
        # Only look for login overlays when this frame has no entry button.
        hits = await game.texts((.25, .30, .50, .65))
        # The title button remains visible underneath the maintenance notice.
        for hit in hits:
            if hit.score >= .9 and "服务器维护中" in normalized_text(hit.text):
                raise TaskError("server_maintenance", hit.text)
        if first_click_at is None and any(
            hit.score >= .9 and normalized_text(hit.text) == "需要重启应用" for hit in hits
        ):
            restart = next(
                (hit for hit in hits if hit.score >= .9 and normalized_text(hit.text) == "重启"),
                None,
            )
            if restart and time.monotonic() >= next_click:
                if restarts >= 2:
                    raise TaskError("cloud_restart_failed", "更新后已点击重启两次，仍显示重启提示")
                await ctx.browser.page.bring_to_front()
                await game.tap(restart.x, restart.y, hover_settle=.32, press_ms=160, settle=0)
                restarts += 1
                ctx.log(f"资源更新完成，已点击重启应用（第 {restarts} 次），等待标题画面")
                deadline = time.monotonic() + ctx.title_timeout_seconds
                title_limit = overlay_limit = deadline + 30
                # Cold restarts can leave the old prompt frozen for 13 s.
                await asyncio.sleep(18)
            else:
                await asyncio.sleep(1)
            continue
        update_failed = any(
            hit.score >= .9 and "更新失败" in normalized_text(hit.text) for hit in hits
        )
        wanted = "重试" if update_failed else "进入游戏"
        button = next(
            (hit for hit in hits if hit.score >= .85 and normalized_text(hit.text) == wanted),
            None,
        )
        title_visible = button is not None and not update_failed
        if first_click_at is not None:
            title_visible_after_click = title_visible
        # An OCR scan started in time can finish after the title deadline on a
        # slow host. Accept a first match while a full map wait still fits.
        action_deadline = title_limit if title_visible and first_click_at is None else deadline
        now = time.monotonic()
        if now >= action_deadline:
            break
        if update_failed and update_attempts >= 2 and now >= next_click:
            raise TaskError("cloud_update_failed", "云游戏客户端更新重试两次仍失败，已退出")
        if button is not None:
            if now >= next_click and (update_attempts < 2 if update_failed else attempts < 3):
                await ctx.browser.page.bring_to_front()
                await game.tap(button.x, button.y, settle=0)
                clicked_at = time.monotonic()
                next_click = clicked_at + 3
                if update_failed:
                    update_attempts += 1
                    ctx.log(f"识别到云游戏客户端更新失败，已重试（第 {update_attempts} 次）")
                else:
                    attempts += 1
                    if first_click_at is None:
                        first_click_at = clicked_at
                        deadline = clicked_at + ctx.world_load_timeout_seconds
                        overlay_limit = deadline + 30
                    loading_percent = None
                    title_visible_after_click = False
                    ctx.log(f"已发送“进入游戏”点击（第 {attempts} 次），等待新画面确认地图")
        elif read_only_entry:
            # The normal login handler also collects the mining pass. A preflight
            # must not claim that reward or dismiss an unknown confirmation.
            if any(h.score >= .85 and "点击领取" in normalized_text(h.text) for h in hits):
                raise TaskError("readonly_reward", "只读进场遇到待领取奖励，未确认或领取")
        elif await game.dismiss_reward(fresh=False):
            # A verified login permit can cover the first map HUD.
            deadline = min(overlay_limit, deadline + 15)
            if game.current is not None:
                ctx._last_game_frame = game.current.data
            continue
        await asyncio.sleep(1)
    if first_click_at is not None:
        if title_visible_after_click:
            message = "点击“进入游戏”后，新画面仍显示标题按钮。已停止后续输入"
        elif loading_percent is not None:
            message = f"等待进场加载超时，最后读到 {loading_percent}%。已停止后续输入"
        else:
            message = "点击“进入游戏”后，等待时限内未确认地图。已停止后续输入"
        raise TaskError(
            "world_load_timeout",
            message,
            details={
                "title_click_attempts": attempts,
                "title_wait_seconds": round(first_click_at - entry_started, 1),
                "map_wait_seconds": round(time.monotonic() - first_click_at, 1),
                "loading_percent": loading_percent,
            },
        )
    raise TaskError("title_not_found", "等待超时，未确认地图或“进入游戏”按钮。请查看现场截图")


def map_hotkeys_ready(top: dict) -> bool:
    hotkeys = {
        token
        for text in top["texts"]
        for token in re.findall(r"(?<![A-Z])(?:ESC|F[1-4]|[BC])(?![A-Z0-9])", text.upper())
    }
    actions = {"F1", "F2", "F3", "F4", "B", "C"}
    # Bright street scenery can hide ESC or a single key label while neighbouring
    # controls and the numeric health bar remain legible.
    count = len(hotkeys & actions)
    return count >= 5 or ("ESC" in hotkeys and count >= 3)


def map_hud_ready(top: dict, bottom: dict) -> bool:
    # Cloud compression can turn the health slash into "1"; the ROI excludes UID text.
    return map_hotkeys_ready(top) and any(
        re.search(r"\d+\s*[/|]\s*\d+", text) or len(re.sub(r"\D", "", text)) >= 6
        for text in bottom["texts"]
    )


async def recognize_map(vision: Vision, frame) -> bool:
    h, w = frame.shape[:2]
    top = await asyncio.to_thread(vision.text, frame, (w * 2 // 3, 0, w // 3, h // 6))
    if not map_hotkeys_ready(top):
        return False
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
    "cloud_balance": BROWSER_TASKS["cloud_balance"],
    "cloud_management": {
        "name": "云游戏检查", "description": "按账号配置领取官网免费时长、畅玩卡和礼包，每个自然日检查一次。",
        "params": CloudParams, "run": cloud_task, "schedulable": False,
    },
    "routine_plan": {
        "name": "任务清单", "description": "按清单中各模块的独立参数依次执行",
        "params": PlanRunParams, "run": daily_task, "schedulable": True,
    },
    "redeem_codes": {
        "name": "自动领兑换码", "description": "进入游戏逐条兑换本账号未领取的国服码，奖励请前往邮箱查收。",
        "params": RedeemParams, "run": redeem_task, "schedulable": False,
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
    "manual_play": BROWSER_TASKS["manual_play"],
    "login": BROWSER_TASKS["login"],
    "cloud_time": BROWSER_TASKS["cloud_time"],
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
