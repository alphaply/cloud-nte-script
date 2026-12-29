"""Run browser game modules with one shared frame/OCR context and bounded cloud time."""

import asyncio
import re
import time
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from playwright.async_api import TimeoutError as BrowserTimeoutError
from pydantic import Field, model_validator

from cloud_nte.core.schemas import StrictModel
from cloud_nte.game.common.visual import VisualGame
from cloud_nte.game.modules.city.city import city_operation
from cloud_nte.game.modules.daily import daily
from cloud_nte.game.modules.daily.courier import courier
from cloud_nte.game.modules.daily.fountain import fountain
from cloud_nte.game.modules.daily.house import furniture
from cloud_nte.game.modules.daily.pearls import pearls
from cloud_nte.game.modules.daily.redeem import NO_CODES, eligible_codes, redeem_codes
from cloud_nte.game.modules.gifts.gifts import capture_gifts, gifts
from cloud_nte.game.modules.stamina.cultivation import (
    read_cultivation,
    read_recommended_console,
    weekly_only,
)
from cloud_nte.game.modules.stamina.farming import stamina, stamina_operation
from cloud_nte.game.modules.stamina.weekly import read_allowance, weekly, weekly_operation
from cloud_nte.planning.advanced import DEFAULT_TIMEOUT_MINUTES
from cloud_nte.planning.plans import ModuleInstance
from cloud_nte.planning.routine import FarmTarget, RoutineConfig, resolve_plan
from cloud_nte.runtime.browser import (
    CloudSite,
    TaskError,
    browser_task_failure,
    ensure_png_bytes,
    game_session_failure,
)
from cloud_nte.runtime.vision import release_unused_working_memory


class RoutineParams(StrictModel):
    timeout_seconds: int = Field(default=DEFAULT_TIMEOUT_MINUTES * 60, ge=60, le=25200)
    queue_timeout_seconds: int = Field(default=3600, ge=10, le=21600)
    allow_paid_time: bool = False


class GiftScanParams(RoutineParams):
    character: str = Field(min_length=1, max_length=40)
    timeout_seconds: int = Field(default=1200, ge=120, le=3600)


class PlanRunParams(RoutineParams):
    plan_id: str | None = Field(default=None, min_length=1, max_length=32)
    modules: list[ModuleInstance] | None = Field(default=None, min_length=1, max_length=50)
    request_id: str | None = Field(default=None, pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    timing_id: str | None = Field(default=None, max_length=64)
    slot_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    week_revision: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")

    @model_validator(mode="after")
    def choose_source(self):
        if (self.plan_id is None) == (self.modules is None):
            raise ValueError("请选择已存清单或本次要运行的模块")
        if self.modules is not None:
            if self.timing_id or self.slot_id or self.week_revision:
                raise ValueError("临时编排不能带有时段或排期参数")
            if any(not m.enabled or m.weekdays != list(range(1, 8)) for m in self.modules):
                raise ValueError("立即执行只接受本次启用的模块")
        elif self.request_id:
            raise ValueError("本次提交标识仅用于临时编排")
        return self


class StatusParams(RoutineParams):
    timeout_seconds: int = Field(default=1200, ge=120, le=3600)


class RedeemParams(StatusParams):
    retry_failed: bool = Field(default=False, strict=True)
    # An exact selector on the account's catalog, never a free-form submission.
    only_code: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{2,64}$")


FATAL_CODES = {
    "overworld_dismount_unconfirmed",
    "overworld_drive_unconfirmed",
    "overworld_retreat_unconfirmed",
    "state_unconfirmed",
    "party_restore_unconfirmed",
    "heist_exit_unconfirmed",
    "heist_extract_unconfirmed",
    "witch_claim_unconfirmed",
    "owner_claim_pending",
    "owner_claim_unconfirmed",
    "owner_reward_unconfirmed",
    "mining_pass_not_closed",
    "video_stalled",
    "browser_page_crashed",
    "browser_disconnected",
    "browser_timeout",
    "browser_command_failed",
    "game_frame_capture_failed",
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
    "hunter_drop_expired",
    "reward_pending",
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


async def _capture_failure_evidence(game: Any, base_label: str, *, details: dict | None = None) -> str | None:
    """Capture a required failure screenshot, falling back to cached frame bytes."""
    evidence = getattr(game, "evidence", None)
    evidence_dict = evidence if isinstance(evidence, dict) else None
    label = re.sub(r"[^a-z0-9_]", "_", base_label.lower()).strip("_")[:55] or "failure"
    if evidence_dict and label in evidence_dict:
        for idx in range(2, 100):
            candidate = f"{label}_{idx}"
            if candidate not in evidence_dict:
                label = candidate
                break
        else:
            label = f"{label}_{int(time.monotonic())}"[:60]

    capture = getattr(game, "capture_evidence", None)
    if callable(capture) and not game_session_failure(getattr(game, "browser", None)):
        try:
            filename = await capture(label, fresh=True, required=True)
        except TypeError:
            try:
                filename = await capture(label)
            except Exception:
                filename = None
        except Exception:
            filename = None
        if isinstance(filename, str) and filename:
            if details is not None:
                details["screenshot_source"] = "captured_after_failure"
            return filename

    ctx = getattr(game, "ctx", None)
    artifact_dir = getattr(ctx, "artifact_dir", None)
    run_id = getattr(ctx, "run_id", None)
    frame_data = getattr(getattr(game, "current", None), "data", None) or getattr(
        ctx, "_last_game_frame", None
    )
    if (
        artifact_dir
        and isinstance(run_id, str)
        and run_id
        and isinstance(frame_data, (bytes, bytearray))
        and frame_data
    ):
        filename = f"{run_id}_{label}.png"
        try:
            target_dir = Path(artifact_dir)
            target_dir.mkdir(parents=True, exist_ok=True)
            (target_dir / filename).write_bytes(ensure_png_bytes(bytes(frame_data)))
        except OSError:
            return None
        if evidence_dict is not None:
            evidence_dict[label] = filename
        if details is not None:
            details["screenshot_source"] = "last_verified_frame"
        return filename
    return None


def _expiry_skip(kind: str) -> dict | None:
    from cloud_nte.game.common.results import skip
    from cloud_nte.planning.plans import expired_at, module_notice

    deadline = expired_at(kind)
    if deadline is None:
        return None
    return asdict(skip(
        module_notice(kind),
        verified=True, reason="activity_expired", expires_at=deadline.isoformat(),
    ))


async def execute_steps(game, config, steps, *, modules=None, step_offset=0):
    from cloud_nte.game.modules.bagel.bagel import bagel
    from cloud_nte.game.modules.city.city import city_vitality
    from cloud_nte.planning.plans import MODULE_LABELS, module_config

    defaults = config
    handlers = {
        "bagel": lambda game: bagel(game, config.bagel),
        "mail": daily.mail,
        "redeem": redeem_codes,
        "furniture": lambda game: furniture(game, config.combat),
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

    def skip_remaining(index, message, code, **details):
        for n in range(index + 1, len(steps)):
            pending = steps[n]
            skipped = {
                "step": pending, "name": MODULE_LABELS.get(pending, pending),
                "module_id": modules[n].id if modules is not None else pending,
                "index": step_offset + n + 1, "total": step_offset + len(steps),
                "status": "skipped", "verified": False, "elapsed_seconds": 0,
                "code": code, "message": message,
                "details": {"blocked_by": steps[index], **details},
            }
            outcomes.append(skipped)
            game.ctx.emit({"type": "step_result", "message": message,
                           "details": skipped, "level": "warning"})

    for index, step in enumerate(steps):
        module = modules[index] if modules is not None else None
        if module:
            config = module_config(defaults, module)
        game.current_module_id = module.id if module else step
        name = MODULE_LABELS.get(step, step)
        position = {"module_id": game.current_module_id, "step": step, "name": name,
                    "index": step_offset + index + 1, "total": step_offset + len(steps)}
        from cloud_nte.web.account_activity import game_day

        scheduled_today = (
            not module or game_day(time.time(), config).isoweekday() in module.weekdays
        )
        # A long preceding step can cross the deadline after login.
        if expired := _expiry_skip(step):
            skipped = {**position, **expired, "elapsed_seconds": 0}
        elif module and (not module.enabled or not scheduled_today):
            skipped = {**position, "status": "skipped", "verified": True, "elapsed_seconds": 0,
                       "message": "模块已停用" if not module.enabled else "今天不在此模块的执行星期内"}
        else:
            skipped = None
        if skipped:
            outcomes.append(skipped)
            game.ctx.emit({"type": "step_result", "message": skipped["message"], "details": skipped})
            continue
        started = time.monotonic()
        game.pending_step_results = []
        inputs_released = False
        game.ctx.emit(
            {
                "type": "task_phase",
                "message": f"正在执行：{name}",
                "details": {"phase": "step_started", **position},
            }
        )
        try:
            if step in {"stamina", "weekly"} and (getattr(game.ctx, "account_state", None) or {}).get("pending_reward"):
                raise TaskError("reward_pending", "上次领奖结果待核对，停止后续消费")
            if step in {"witch", "heist", "overworld", "overworld_v2"}:
                from cloud_nte.game.modules.daily.adventures import run_adventure

                result = asdict(await run_adventure(game, config, step))
            elif step == "coffee":
                previous = outcomes[-1] if outcomes else {}
                reuse_map = previous.get("step") == "bagel" and previous.get("status") in {"succeeded", "partial"}
                result = asdict(await daily.coffee(game, config, reuse_map=reuse_map))
            elif step == "volleyball":
                from cloud_nte.game.modules.volleyball.task import volleyball

                result = asdict(await volleyball(game, config))
            elif step == "auction":
                from cloud_nte.game.modules.auction.task import auction

                result = asdict(await auction(game, config))
            elif step == "anomaly_chess":
                from cloud_nte.game.modules.anomaly_chess.task import anomaly_chess

                result = asdict(await anomaly_chess(game, config))
            elif step == "trackless_realm":
                from cloud_nte.game.modules.trackless_realm.task import trackless_realm

                result = asdict(await trackless_realm(game, config))
            elif step not in handlers:
                raise TaskError("module_unavailable", f"{name}的浏览器执行模块尚未就绪")
            else:
                result = asdict(await handlers[step](game))
        except Exception as problem:
            browser = getattr(game, "browser", None)
            exc = browser_task_failure(browser, problem) or problem
            if not isinstance(exc, TaskError):
                raise
            details = dict(exc.details or {})
            if exc.status != "waiting_login":
                controller = getattr(browser, "input", None)
                release = getattr(controller, "release", None)
                if release is not None:
                    await release()
                    inputs_released = True
                preserved = details.get("screenshot_source") in {
                    "before_domain_exit", "party_open_failed", "before_wanted_recovery",
                }
                if not (preserved and details.get("screenshot")):
                    shot = await _capture_failure_evidence(game, f"{step}_failed", details=details)
                    if shot:
                        details["screenshot"] = shot
            pending_owner = step == "city_vitality" and (getattr(game.ctx, "account_state", None) or {}).get(
                "pending_owner_reward"
            )
            # Never blindly recover through a bid, sale or redemption dialog.
            if step in {"auction", "redeem", "trackless_realm"} or exc.status == "waiting_login" or exc.code in FATAL_CODES or getattr(game.ctx, "pending_reward", None) or pending_owner:
                failed = {**position, "status": exc.status, "code": exc.code, "message": str(exc),
                          "details": details, "verified": False,
                          "elapsed_seconds": round(time.monotonic() - started, 2)}
                outcomes.append(failed)
                game.ctx.emit({"type": "step_result", "message": str(exc), "details": failed, "level": "error"})
                if exc is problem:
                    raise
                raise exc from problem
            result = {
                "status": "failed",
                "verified": False,
                "code": exc.code,
                "message": exc.message,
                "details": details,
            }
        result.update(position)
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
        if (step == "overworld_v2" and result["details"].get("stop_reason") == "time_limit"
                and not result["details"].get("world_verified")):
            skip_remaining(index, "警车巡线到达时限后未确认返场，本项未开始", "overworld_drive_unconfirmed")
            break
        if step == "trackless_realm" and (
            config.trackless_realm.stop_after == "preview" or not result["details"].get("world_verified")
        ):
            # A terminal preview or a guarded pause may leave the party screen open.
            # Never let generic map recovery or the next module click through it.
            if index + 1 < len(steps):
                skip_remaining(index, "轨外之境已停止供核对，后续模块未开始", "trackless_review")
                return {"status": "partial", "steps": outcomes,
                        "message": "轨外之境等待核对，已停止后续模块"}
            break
        if step == "volleyball" and result["status"] == "succeeded" and index + 1 < len(steps):
            from cloud_nte.game.modules.volleyball.task import return_from_match

            try:
                await return_from_match(game, result["details"].get("stop_reason"))
            except TaskError as exc:
                if exc.status == "waiting_login" or exc.code in FATAL_CODES:
                    raise
                shot = await _capture_failure_evidence(game, "volleyball_return_failed")
                return {"status": "partial", "steps": outcomes, "code": exc.code,
                        "message": "排球已结束，未确认返回大世界，后续模块未开始",
                        "details": {"screenshot": shot}}
        if step == "heist" and result["details"].get("restore_warning") and index + 1 < len(steps):
            # The heist receipt remains valid. Later modules need the original party.
            return {"status": "partial", "steps": outcomes, "message": "粉爪已结束，原队伍恢复待确认，后续模块未开始"}
        if result["status"] == "failed" and not config.continue_on_step_failure:
            skip_remaining(index, f"{name}失败，按设置停止后续模块，本项未开始", "previous_step_failed")
            break
        if index + 1 < len(steps):
            release_unused_working_memory()
        if result["status"] == "failed" and index + 1 < len(steps):
            game.ctx.emit(
                {
                    "type": "task_phase",
                    "message": f"{name}未完成，正在恢复主界面",
                    "details": {"phase": "recovering", "step": step},
                }
            )
            try:
                if not inputs_released:
                    await game.browser.input.release()
                await game.ensure_map()
            except TaskError as recovery_error:
                if recovery_error.status == "waiting_login":
                    raise
                recovery_shot = await _capture_failure_evidence(game, f"{step}_recovery_failed")
                if recovery_shot:
                    result["details"]["recovery_screenshot"] = recovery_shot
                if recovery_error.code in FATAL_CODES:
                    game.ctx.emit(
                        {
                            "type": "task_phase",
                            "level": "error",
                            "message": f"{name}后恢复主界面失败：{recovery_error}",
                            "details": {
                                "phase": "recovery_failed",
                                "step": step,
                                "code": recovery_error.code,
                                **({"recovery_screenshot": recovery_shot} if recovery_shot else {}),
                            },
                        }
                    )
                    raise
                result["recovery_error"] = recovery_error.code
                game.ctx.emit(
                    {
                        "type": "task_phase",
                        "level": "warning",
                        "message": f"{name}后未能恢复主界面（{recovery_error}）",
                        "details": {
                            "phase": "recovery_failed",
                            "step": step,
                            "code": recovery_error.code,
                            **({"recovery_screenshot": recovery_shot} if recovery_shot else {}),
                        },
                    }
                )
                # Preserve the causal failure instead of calling every remaining
                # module on the same obstructed screen and reporting false bugs.
                skip_remaining(index, f"{name}后未能恢复主界面，本项未开始",
                               "previous_screen_unrecovered", recovery_error=recovery_error.code)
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


async def run_game(ctx, params, operation, *, recover_detention=False, sample_stamina=False,
                   read_only_entry=False):
    from cloud_nte.orchestration.tasks import available_budget, enter_world

    config = RoutineConfig.model_validate(ctx.routine_config or {})
    if read_only_entry and (ctx.account_state or {}).get("party_recovery"):
        raise TaskError("readonly_recovery", "存在待恢复的编队，已停止只读进场")
    site = CloudSite(ctx.browser)
    game = None
    await site.open()
    await site.require_identity(ctx.expected_uid)
    budget = available_budget(
        await site.ready_balance(), params.timeout_seconds, params.allow_paid_time and not read_only_entry
    )
    stage = "enter_stream"
    phase = None
    inputs_released = False
    try:
        async with asyncio.timeout(budget) as running:
            await site.enter_game(min(params.queue_timeout_seconds, budget), ctx.log, ctx.emit)
            stage = "enter_world"
            if read_only_entry:
                entry_scene = await enter_world(ctx, read_only_entry=True)
            elif recover_detention:
                entry_scene = await enter_world(ctx, allow_detention=True)
            else:
                entry_scene = await enter_world(ctx)
            stage = "execute_task"
            game = VisualGame(ctx)
            game.session_deadline = running.when()
            if entry_scene == "detention":
                from cloud_nte.game.modules.overworld_v2.detention import leave_detention

                release = await leave_detention(game, teleport=True)
                if release["fine"] is None:
                    ctx.log("已通过缴费后的管教对白确认离开拘留所")
                else:
                    ctx.log(f"已缴纳 {release['fine']} 方斯并确认离开拘留所")
            if (ctx.account_state or {}).get("party_recovery"):
                from cloud_nte.game.common.party import finish_restore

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
            if sample_stamina:
                from cloud_nte.game.common.navigation import read_stamina

                phase = "sample_stamina"
                try:
                    await game.guide("domains")
                    await read_stamina(game)
                except TaskError as exc:
                    if exc.code not in {"stamina_unreadable", "game_page_not_recognized"}:
                        raise
                    ctx.log("本次体力采样未读清，先返回大世界；领取奖励前会重新核对")
                phase = "return_from_stamina_screen"
                await game.ensure_map()
            phase = "run_modules"
            result = await operation(game, config)
            result["evidence"] = game.evidence
            return result
    except Exception as problem:
        exc = browser_task_failure(ctx.browser, problem) or problem
        await ctx.browser.input.release()
        inputs_released = True
        details = {"stage": stage, **(exc.details if isinstance(exc, TaskError) else {})}
        if phase:
            details["execution_phase"] = phase
        evidence = {}
        waiting_login = isinstance(exc, TaskError) and exc.status == "waiting_login"
        if game and not waiting_login:
            await _capture_failure_evidence(game, "game_task_failed", details=details)
            if isinstance(getattr(game, "evidence", None), dict):
                evidence = game.evidence
        if (
            not waiting_login
            and not evidence
            and ctx.artifact_dir
            and ctx._last_game_frame
        ):
            filename = f"{ctx.run_id}_last_game_frame.png"
            try:
                (ctx.artifact_dir / filename).write_bytes(ensure_png_bytes(ctx._last_game_frame))
                evidence["last_game_frame"] = filename
                details["screenshot_source"] = "last_verified_frame"
            except OSError:
                pass
        return {
            "status": exc.status if isinstance(exc, TaskError) else "failed",
            "code": exc.code
            if isinstance(exc, TaskError)
            else "time_budget"
            if isinstance(exc, TimeoutError)
            else type(exc).__name__,
            "message": exc.message
            if isinstance(exc, TaskError)
            else "达到云时长预算，已退出游戏"
            if isinstance(exc, TimeoutError)
            else "游戏模块执行异常，已停止并保留诊断画面",
            "evidence": evidence,
            "steps": (game.step_results + getattr(game, "pending_step_results", []))
            if game
            else [],
            "details": details,
        }
    finally:
        try:
            if not inputs_released:
                await ctx.browser.input.release()
        finally:
            await site.exit_game()


async def redeem_task(ctx, params):
    from cloud_nte.game.common.results import skip

    if not eligible_codes(ctx.pending_redeem_codes, retry_failed=params.retry_failed):
        return asdict(skip(NO_CODES, verified=True))

    async def operation(game, config):
        return asdict(await redeem_codes(game, params))

    return await run_game(ctx, params, operation, read_only_entry=params.only_code is not None)


async def daily_task(ctx, params):
    from cloud_nte.game.common.results import skip
    from cloud_nte.planning.plans import MODULE_LABELS, PlanInput, module_config
    from cloud_nte.web.cloud_management import cloud_task

    plan = PlanInput.from_stored(ctx.plan_config) if getattr(ctx, "plan_config", None) else None
    if not plan:
        config = RoutineConfig.model_validate(ctx.routine_config or {})
        if config.steps == ["redeem"] and not eligible_codes(getattr(ctx, "pending_redeem_codes", None)):
            return asdict(skip(NO_CODES, verified=True))
        if "overworld_v2" in config.steps:
            return await run_game(
                ctx, params, lambda game, config: execute_steps(game, config, config.steps),
                recover_detention=True,
            )
        return await run_game(ctx, params, lambda game, config: execute_steps(game, config, config.steps))

    from cloud_nte.web.account_activity import game_day

    selected_day = game_day(time.time(), plan.defaults).isoweekday()
    cloud_results = []
    game_modules = [m for m in plan.modules if m.kind != "cloud_check"]
    for index, module in enumerate(m for m in plan.modules if m.kind == "cloud_check"):
        started = time.monotonic()
        position = {"step": module.kind, "name": MODULE_LABELS[module.kind], "module_id": module.id,
                    "index": index + 1, "total": len(plan.modules)}
        ctx.emit({"type": "task_phase", "message": f"正在执行：{position['name']}",
                  "details": {"phase": "step_started", **position}})
        if not module.enabled or (plan.weekday is None and selected_day not in module.weekdays):
            outcome = {"status": "skipped", "message": "本次未启用云游戏检查"}
        else:
            try:
                outcome = await cloud_task(ctx, module_config(plan.defaults, module).cloud)
            except (TaskError, TimeoutError, BrowserTimeoutError) as exc:
                outcome = {"status": getattr(exc, "status", "failed"),
                           "code": getattr(exc, "code", "cloud_timeout"),
                           "message": str(exc) or "官网检查超时"}
        step = {**outcome, **position, "elapsed_seconds": round(time.monotonic() - started, 2),
                "verified": outcome["status"] in {"succeeded", "skipped"}}
        cloud_results.append(step)
        ctx.emit({"type": "step_result", "message": step["message"], "details": step})
        if (step["status"] == "waiting_login" or step.get("code") in FATAL_CODES
                or (step["status"] == "failed" and not plan.defaults.continue_on_step_failure)):
            return {**outcome, "steps": cloud_results, "plan_name": plan.name}

    enabled_ids = {m.id for m in game_modules
                   if m.enabled and (plan.weekday is not None or selected_day in m.weekdays)}
    local_skips = {m.id: asdict(skip("未配置赠礼目标，按配置跳过")) for m in game_modules
                   if m.id in enabled_ids and m.kind == "gifts" and not (cfg := module_config(plan.defaults, m)).gifts
                   and not cfg.auto_gift_recipients}
    # Resolve an entirely local plan before run_game opens the cloud session.
    local_skips.update({m.id: expired for m in game_modules
                        if m.id in enabled_ids and (expired := _expiry_skip(m.kind))})
    if not eligible_codes(getattr(ctx, "pending_redeem_codes", None)):
        local_skips.update({m.id: asdict(skip(NO_CODES, verified=True)) for m in game_modules
                            if m.id in enabled_ids and m.kind == "redeem"})
    bagel_modules = [m for m in game_modules if m.id in enabled_ids and m.kind == "bagel"]
    if bagel_modules and ({m.id for m in bagel_modules} | local_skips.keys()) == enabled_ids:
        from cloud_nte.game.modules.bagel.bagel_progress import BagelJournal, configured_actions

        for module in bagel_modules:
            actions = configured_actions(module_config(plan.defaults, module).bagel)
            journal = BagelJournal(ctx, actions=actions)
            if journal.complete:
                local_skips[module.id] = asdict(journal.result("skipped", "今天的呗果日常已完成"))
    if enabled_ids == local_skips.keys():
        skipped = [{"step": m.kind, "name": MODULE_LABELS[m.kind], "module_id": m.id,
                    "status": "skipped", "verified": True, "message": "本次未启用此模块"}
                   for m in game_modules]
        for step in skipped:
            if step["module_id"] in local_skips:
                step.update(local_skips[step["module_id"]])
                ctx.emit({"type": "step_result", "message": step["message"], "details": step})
        statuses = {step["status"] for step in cloud_results}
        status = next((s for s in ("failed", "partial", "succeeded") if s in statuses), "skipped")
        return {"status": status, "plan_name": plan.name, "steps": cloud_results + skipped,
                "message": " · ".join(s["message"] for s in cloud_results)
                or " · ".join(dict.fromkeys(row["message"] for row in local_skips.values()))
                or "此时段没有待执行模块"}

    async def operation(game, config):
        return await execute_steps(game, plan.defaults, [m.kind for m in game_modules],
                                   modules=game_modules, step_offset=len(cloud_results))

    enabled_kinds = {module.kind for module in game_modules if module.id in enabled_ids}
    first = next(m for m in game_modules if m.id in enabled_ids and m.id not in local_skips)
    realm_first = first.kind == "trackless_realm"
    result = await run_game(
        ctx, params, operation, recover_detention="overworld_v2" in enabled_kinds,
        sample_stamina=not realm_first and bool({"stamina", "weekly"} & enabled_kinds),
        **({"read_only_entry": True} if realm_first else {}),
    )
    result["steps"] = cloud_results + result.get("steps", [])
    result["plan_name"] = plan.name
    if result["status"] == "succeeded" and any(s["status"] in {"failed", "partial"} for s in cloud_results):
        result["status"] = "partial"
        result["message"] = "云检查未全部完成。" + result["message"]
    return result


async def plan_task(ctx, params):
    return await run_game(ctx, params, inspect_plan)


async def inspect_account_status(game, config):
    from cloud_nte.game.common.navigation import read_stamina
    from cloud_nte.game.modules.city.city import read_city_vitality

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
