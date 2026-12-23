"""A small plan is not a blanket permission: verify and gate each primitive independently."""

import asyncio
import time
from typing import Literal

from pydantic import Field

from cloud_nte.game.agent.model import AgentError, Parameters
from cloud_nte.game.agent.perception import FrameWatchdog, WatchdogTrip
from cloud_nte.runtime.browser import TaskError

from .registry import Preview, RiskLevel, ToolResult, ToolSpec, input_risk

DirectAction = Literal[
    "move_direction", "turn_camera", "turn_camera_angle", "press_key", "click_point", "wait_ms"
]


class DirectStep(Parameters):
    tool: DirectAction
    args: dict


class BatchStep(Parameters):
    tool: Literal[DirectAction, "click_mark", "click_text"]
    args: dict


class DirectBatch(Parameters):
    actions: list[DirectStep] = Field(min_length=2, max_length=5)
    stop_on_scene_change: bool = True


class ActionBatch(Parameters):
    actions: list[BatchStep] = Field(min_length=2, max_length=5)
    stop_on_scene_change: bool = True


async def _preflight(registry, ctx, args):
    # Validate even the last argument before the first preview or game input.
    calls = [registry.validate(step.tool, step.args, ctx.hud.scene) for step in args.actions]
    for spec, params in calls:
        if spec.level not in {"L0", "L1"} or spec.risk == RiskLevel.CONFIRM or spec.delegates:
            raise AgentError("微批只允许低、中风险原语")
        preview = await spec.preview(ctx, params) if spec.preview else Preview()
        if preview.error:
            raise AgentError(preview.error)
        if input_risk(spec, params, ctx.hud, preview):
            raise AgentError("微批禁止执行需确认的动作")


async def run_action_batch(registry, ctx, args):
    watchdog = FrameWatchdog(ctx, stop_on_scene_change=args.stop_on_scene_change)
    steps = []
    stopped = ""
    mutated = False
    total = len(args.actions)
    active = None
    cancelled = None
    started = time.monotonic()
    ctx.batch_watchdog = watchdog
    try:
        watchdog.check_control()
        await _preflight(registry, ctx, args)
        for step in args.actions:
            watchdog.check_control()
            active = (step.tool, time.monotonic())
            result = await registry.execute(step.tool, step.args, ctx, ctx.mode)
            active = None
            mutated |= result.mutated
            steps.append(
                dict(
                    tool=step.tool,
                    ok=result.ok,
                    summary=result.summary,
                    duration_ms=result.duration_ms,
                    mutated=result.mutated,
                )
            )
            if not result.ok:
                stopped = result.summary
                break
            # Bind the next verification to this newly confirmed observation.
            ctx.hud = await watchdog.check()
    except asyncio.CancelledError as exc:
        # Retain a partial receipt on F8 without turning cancellation into success.
        cancelled = exc
        stopped = "微批被中断，禁止重放"
    except (AgentError, TimeoutError, TaskError) as exc:
        stopped = str(exc) if isinstance(exc, AgentError) else "无法核对账号或新画面"
        # Preserve critical account errors for the outer session after it records the receipt.
        cause = exc.__cause__ if isinstance(exc, WatchdogTrip) else exc
        if isinstance(cause, TaskError):
            ctx.fatal_error = cause
    except Exception:
        # Browser exceptions can contain URLs, headers and page text. Never feed them back.
        stopped = "子步骤异常，效果未核实，禁止重放"
        ctx.fatal_error = TaskError("agent_batch_interrupted", stopped)
    finally:
        ctx.batch_watchdog = None
        await ctx.game.browser.input.release()
    if active:
        tool, start = active
        # A cancelled hold or click may already have reached the browser. Do not present it
        # as a completed step, nor as a safe-to-retry denial.
        if ctx.input_started:
            mutated = True
            stopped += "；可能已发送部分输入，请核对现场，禁止重放"
        steps.append(
            dict(
                tool=tool,
                ok=False,
                summary=stopped,
                mutated=ctx.input_started,
                duration_ms=round((time.monotonic() - start) * 1000),
            )
        )
    # A denial or failed preview has a receipt, but did not execute the requested action.
    executed = sum(step["ok"] for step in steps)
    summary = f"微批执行 {executed}/{total} 步" + (f"，已停止：{stopped}" if stopped else "")
    receipt = ToolResult(
        not stopped,
        summary,
        dict(executed_count=executed, total_count=total, stopped_reason=stopped, steps=steps),
        mutated=mutated,
    )
    if cancelled:
        receipt.duration_ms = round((time.monotonic() - started) * 1000)
        ctx.interrupted_result = receipt
        raise cancelled
    return receipt


def register(registry):
    async def run(ctx, args, preview):
        return await run_action_batch(registry, ctx, args)

    registry.register(
        ToolSpec(
            "run_action_batch",
            "L1",
            "按序执行 2–5 个原语，每步复核；禁止嵌套、敏感操作和技能",
            ActionBatch,
            run,
            RiskLevel.MODERATE,
            mutated=True,
            delegates=True,
            direct_params=DirectBatch,
        )
    )
