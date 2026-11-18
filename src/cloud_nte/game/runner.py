"""Run browser game modules with one shared frame/OCR context and bounded cloud time."""

import asyncio
import time
from dataclasses import asdict
from datetime import datetime, timezone

from playwright.async_api import TimeoutError as BrowserTimeoutError
from pydantic import Field

from cloud_nte.browser import CloudSite, TaskError
from cloud_nte.game import daily
from cloud_nte.game.city import city_operation
from cloud_nte.game.courier import courier
from cloud_nte.game.cultivation import read_cultivation, read_recommended_console, weekly_only
from cloud_nte.game.farming import stamina, stamina_operation
from cloud_nte.game.fountain import fountain
from cloud_nte.game.gifts import capture_gifts, gifts
from cloud_nte.game.house import furniture
from cloud_nte.game.pearls import pearls
from cloud_nte.game.visual import VisualGame
from cloud_nte.game.weekly import read_allowance, weekly, weekly_operation
from cloud_nte.routine import FarmTarget, RoutineConfig, resolve_plan
from cloud_nte.schemas import StrictModel


class RoutineParams(StrictModel):
    timeout_seconds: int = Field(default=7200, ge=120, le=25200)
    queue_timeout_seconds: int = Field(default=3600, ge=10, le=21600)
    allow_paid_time: bool = False


class GiftScanParams(RoutineParams):
    character: str = Field(min_length=1, max_length=40)
    timeout_seconds: int = Field(default=1200, ge=120, le=3600)


class PlanRunParams(RoutineParams):
    plan_id: str = Field(min_length=1, max_length=32)
    timing_id: str | None = Field(default=None, max_length=64)


class StatusParams(RoutineParams):
    timeout_seconds: int = Field(default=1200, ge=120, le=3600)


FATAL_CODES = {
    "overworld_dismount_unconfirmed",
    "overworld_drive_unconfirmed",
    "overworld_retreat_unconfirmed",
    "state_unconfirmed",
    "party_restore_unconfirmed",
    "heist_exit_unconfirmed",
    "heist_extract_unconfirmed",
    "witch_claim_unconfirmed",
    "mining_pass_not_closed",
    "video_stalled",
    "no_video",
    "video_layout_unstable",
    "provider_network_error",
    "network_offline",
    "account_mismatch",
    "insufficient_time",
    "time_budget",
    "domain_exit_unconfirmed",
    "hunter_exit_unconfirmed",
    "hunter_claim_pending",
    "hunter_claim_unconfirmed",
    "reward_debit_unconfirmed",
}


async def inspect_plan(game, config):
    read = await read_cultivation(game) if config.prefer_game_cultivation else None
    plan = resolve_plan(
        config,
        datetime.now(timezone.utc),
        cultivation_state=read.state if read else "empty",
        cultivation_targets=read.targets if read else None,
    )
    remaining, recommended = None, []
    if any(target.category == "weekly" for target in plan.targets):
        remaining = await read_allowance(game)
        if remaining == 0 and weekly_only(read):
            recommendation = await read_recommended_console(game)
            recommended.append(recommendation)
            plan = plan.model_copy(
                update={
                    "targets": [FarmTarget.model_validate(recommendation["target"])],
                    "explanation": "培养只剩周本材料且本周次数已用完，刷培养页推荐空幕",
                }
            )
    await game.capture_evidence("cultivation_plan")
    return {
        "status": "succeeded",
        "message": plan.explanation,
        "plan": plan.model_dump(),
        "materials": read.materials if read else [],
        "unsupported_materials": read.blocked if read else [],
        "weekly_remaining": remaining,
        "recommended_consoles": recommended,
        "stamina_spent": 0,
    }


async def execute_steps(game, config, steps, *, modules=None):
    from cloud_nte.game.city import city_vitality
    from cloud_nte.plans import MODULE_LABELS, module_config

    defaults = config
    handlers = {
        "mail": daily.mail,
        "coffee": lambda game: daily.coffee(game, config),
        "furniture": furniture,
        "courier": courier,
        "pearls": pearls,
        "fountain": lambda game: fountain(game, config),
        "gifts": lambda game: gifts(game, config),
        "activity_rewards": daily.activity_rewards,
        "stamina": lambda game: stamina(game, config),
        "weekly": lambda game: weekly(game, config),
        "city_vitality": lambda game: city_vitality(game, config),
    }
    outcomes = []
    game.step_results = outcomes
    for index, step in enumerate(steps):
        module = modules[index] if modules is not None else None
        if module:
            config = module_config(defaults, module)
        game.current_module_id = module.id if module else step
        name = MODULE_LABELS.get(step, step)
        from cloud_nte.account_activity import game_day

        scheduled_today = (
            not module or game_day(time.time(), config).isoweekday() in module.weekdays
        )
        if module and (not module.enabled or not scheduled_today):
            outcomes.append(
                {
                    "step": step,
                    "module_id": module.id,
                    "name": name,
                    "status": "skipped",
                    "verified": True,
                    "message": "模块已停用" if not module.enabled else "今天不在此模块的执行星期内",
                }
            )
            continue
        started = time.monotonic()
        game.pending_step_results = []
        game.ctx.emit(
            {
                "type": "task_phase",
                "message": f"正在执行：{name}",
                "details": {"phase": "step_started", "step": step},
            }
        )
        try:
            if step in {"witch", "heist", "overworld"}:
                from cloud_nte.game.adventures import run_adventure

                result = asdict(await run_adventure(game, config, step))
            elif step not in handlers:
                raise TaskError("module_unavailable", f"{name}的浏览器执行模块尚未就绪")
            else:
                result = asdict(await handlers[step](game))
        except TaskError as exc:
            if exc.status == "waiting_login" or exc.code in FATAL_CODES:
                raise
            await game.capture_evidence(f"{step}_failed")
            result = {
                "status": "failed",
                "verified": False,
                "code": exc.code,
                "message": exc.message,
                "details": exc.details,
            }
        result.update({"step": step, "name": name})
        result["module_id"] = game.current_module_id
        result["elapsed_seconds"] = round(time.monotonic() - started, 2)
        outcomes.append(result)
        game.pending_step_results = []
        game.ctx.emit(
            {
                "type": "step_result",
                "message": f"{name}：{result['message']}",
                "details": result,
                "level": "error" if result["status"] == "failed" else "info",
            }
        )
        if result["status"] == "failed" and not config.continue_on_step_failure:
            break
        if result["status"] == "failed" and index + 1 < len(steps):
            game.ctx.emit(
                {
                    "type": "task_phase",
                    "message": f"{name}未完成，正在恢复主界面",
                    "details": {"phase": "recovering", "step": step},
                }
            )
            try:
                await game.browser.input.release()
                await game.ensure_map()
            except TaskError as recovery_error:
                if recovery_error.status == "waiting_login" or recovery_error.code in FATAL_CODES:
                    raise
                result["recovery_error"] = recovery_error.code
                # Preserve the causal failure instead of calling every remaining
                # module on the same obstructed screen and reporting false bugs.
                for pending_index, pending in enumerate(steps[index + 1 :], index + 1):
                    skipped = {
                        "step": pending,
                        "name": MODULE_LABELS.get(pending, pending),
                        "module_id": modules[pending_index].id if modules is not None else pending,
                        "status": "skipped",
                        "verified": False,
                        "code": "previous_screen_unrecovered",
                        "message": f"{name}后未能恢复主界面，本项未开始",
                        "details": {"blocked_by": step, "recovery_error": recovery_error.code},
                    }
                    outcomes.append(skipped)
                    game.ctx.emit(
                        {
                            "type": "step_result",
                            "message": skipped["message"],
                            "details": skipped,
                            "level": "warning",
                        }
                    )
                break
            game.ctx.emit(
                {
                    "type": "task_phase",
                    "message": "已恢复主界面，继续下一项日常",
                    "details": {"phase": "recovered", "step": step},
                }
            )
    counts = {
        status: sum(result["status"] == status for result in outcomes)
        for status in ("succeeded", "partial", "skipped", "failed")
    }
    return {
        "status": "failed" if counts["failed"] else "partial" if counts["partial"] else "succeeded",
        "steps": outcomes,
        "message": f"已处理 {len(outcomes)} 项日常：完成 {counts['succeeded']} 项，"
        f"部分完成 {counts['partial']} 项，跳过 {counts['skipped']} 项，失败 {counts['failed']} 项",
    }


async def run_game(ctx, params, operation):
    from cloud_nte.tasks import available_budget, enter_world

    config = RoutineConfig.model_validate(ctx.routine_config or {})
    site = CloudSite(ctx.browser)
    game = None
    await site.open()
    await site.require_identity(ctx.expected_uid)
    budget = available_budget(
        await site.ready_balance(), params.timeout_seconds, params.allow_paid_time
    )
    stage = "enter_stream"
    try:
        async with asyncio.timeout(budget):
            await site.enter_game(min(params.queue_timeout_seconds, budget), ctx.log, ctx.emit)
            stage = "enter_world"
            await enter_world(ctx)
            stage = "execute_task"
            game = VisualGame(ctx)
            if (ctx.account_state or {}).get("party_recovery"):
                from cloud_nte.game.party import finish_restore

                await finish_restore(game)
            base_emit = ctx.emit

            def scoped_emit(event):
                if event.get("type") in {"step_result", "task_phase", "combat_summary"}:
                    event = {
                        **event,
                        "details": {
                            **event.get("details", {}),
                            "module_id": event.get("details", {}).get("module_id")
                            or getattr(game, "current_module_id", None),
                        },
                    }
                base_emit(event)

            ctx.emit = scoped_emit
            if getattr(ctx, "plan_config", None):
                from cloud_nte.game.navigation import read_stamina

                await game.guide("domains")
                try:
                    await read_stamina(game)
                except TaskError as exc:
                    if exc.code != "stamina_unreadable":
                        raise
                    ctx.log("本次体力采样未读清，领取奖励前会重新核对")
                await game.ensure_map()
            result = await operation(game, config)
            result["evidence"] = game.evidence
            return result
    except Exception as exc:
        evidence = {}
        if game:
            try:
                await game.capture_evidence("game_task_failed")
                evidence = game.evidence
            except Exception:
                pass
        if (
            not evidence
            and ctx.artifact_dir
            and ctx._last_game_frame
            and (getattr(ctx, "diagnostics", None) or {}).get(
                "screenshots", getattr(ctx, "diagnostics", None) is None
            )
        ):
            filename = f"{ctx.run_id}_last_game_frame.png"
            try:
                (ctx.artifact_dir / filename).write_bytes(ctx._last_game_frame)
                evidence["last_game_frame"] = filename
            except OSError:
                pass
        return {
            "status": exc.status if isinstance(exc, TaskError) else "failed",
            "code": exc.code
            if isinstance(exc, TaskError)
            else "browser_timeout"
            if isinstance(exc, BrowserTimeoutError)
            else "time_budget"
            if isinstance(exc, TimeoutError)
            else type(exc).__name__,
            "message": exc.message
            if isinstance(exc, TaskError)
            else "浏览器等待响应超时，已停止任务"
            if isinstance(exc, BrowserTimeoutError)
            else "达到云时长预算，已退出游戏"
            if isinstance(exc, TimeoutError)
            else "游戏模块执行异常，已停止并保留诊断画面",
            "evidence": evidence,
            "steps": (game.step_results + getattr(game, "pending_step_results", []))
            if game
            else [],
            "details": {"stage": stage, **(exc.details if isinstance(exc, TaskError) else {})},
        }
    finally:
        await ctx.browser.input.release()
        await site.exit_game()


async def daily_task(ctx, params):
    async def operation(game, config):
        if getattr(ctx, "plan_config", None):
            from cloud_nte.plans import PlanInput

            plan = PlanInput.model_validate(ctx.plan_config)
            result = await execute_steps(
                game, plan.defaults, [m.kind for m in plan.modules], modules=plan.modules
            )
            result["plan_name"] = plan.name
            return result
        return await execute_steps(game, config, config.steps)

    return await run_game(ctx, params, operation)


async def plan_task(ctx, params):
    return await run_game(ctx, params, inspect_plan)


async def inspect_account_status(game, config):
    from cloud_nte.game.city import read_city_vitality
    from cloud_nte.game.navigation import read_stamina

    remaining = await read_allowance(game)
    stamina_value, capacity = await read_stamina(game)
    await game.guide("activity")
    activity_value = await daily.read_activity(game)
    vitality = await read_city_vitality(game)
    await game.capture_evidence("account_resources")
    return {
        "status": "succeeded",
        "message": "已读取账户资源；未开战、领奖或消耗体力",
        "resources": {
            "stamina": stamina_value,
            "stamina_capacity": capacity,
            "weekly_remaining": remaining,
            "activity": activity_value,
            "vitality": vitality,
        },
    }


async def status_task(ctx, params):
    return await run_game(ctx, params, inspect_account_status)


async def stamina_task(ctx, params):
    return await run_game(ctx, params, stamina_operation)


async def weekly_task(ctx, params):
    return await run_game(ctx, params, weekly_operation)


async def city_task(ctx, params):
    return await run_game(ctx, params, city_operation)


async def gift_scan_task(ctx, params):
    async def operation(game, config):
        return await capture_gifts(game, params.character)

    return await run_game(ctx, params, operation)
