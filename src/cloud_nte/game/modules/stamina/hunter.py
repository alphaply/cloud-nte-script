"""Verified world-Boss route with immediate containment and a shared budget."""

import asyncio
import time

from cloud_nte.game.common.recovery import teleport_nearby_tower
from cloud_nte.game.modules.city.city import teleport_owner_tower
from cloud_nte.game.modules.stamina.availability import can_skip
from cloud_nte.game.modules.stamina.catalog import production_target
from cloud_nte.game.modules.stamina.hunter_combat import (
    HunterObserver,
    combat_probe,
    fight_hunter,
    hunter_arena_visible,
    leave_hunter_arena,
)
from cloud_nte.game.modules.stamina.hunter_rewards import claim_reward, inspect_reward
from cloud_nte.game.modules.stamina.reward_panel import panel_visible
from cloud_nte.runtime.browser import TaskError

CONNECTION_ERRORS = {
    "account_mismatch",
    "video_stalled",
    "no_video",
    "video_layout_unstable",
    "provider_network_error",
    "network_offline",
    "insufficient_time",
    "time_budget",
}


def supported(target):
    return target.category == "hunter" and production_target(target)


async def retreat(game, details, *, unsubmitted_dialog=False, in_arena=False):
    try:
        async with asyncio.timeout(60):
            await game.browser.input.release()
            if unsubmitted_dialog and await panel_visible(game):
                cancel = await game.find("取消", (.29, .62, .19, .08), score=.85)
                confirm = await game.find("确认", (.52, .62, .18, .08), score=.85)
                if not (cancel and confirm):
                    raise TaskError("hunter_cancel_missing", "未识别到追猎领奖弹窗的取消和确认按钮")
                await game.tap(cancel.x, cancel.y)
                if await panel_visible(game):
                    raise TaskError("hunter_dialog_still_open", "取消后仍显示追猎领奖弹窗")
            if (in_arena or details.get("hunter_arena_entered")
                    or hunter_arena_visible(await game.frame(fresh=True))):
                await leave_hunter_arena(game)
                return
            try:
                await teleport_nearby_tower(game)
            except TaskError as error:
                if error.code != "recovery_tower_missing":
                    raise
                await teleport_owner_tower(game)
    except (TaskError, TimeoutError) as error:
        message = "追猎结束后未确认安全撤离，停止本账号"
        if reason := details.get("original_message"):
            message = f"{reason}。随后未确认安全撤离，停止本账号"
        raise TaskError(
            "hunter_exit_unconfirmed",
            message,
            details={**details, "retreat_error": getattr(error, "code", "timeout")},
        ) from error


async def wait_hunter_respawn(game, target_name, observer, *, timeout=35):
    """The observer belongs to this round and has no cached previous nameplate."""
    deadline = time.monotonic() + timeout
    await asyncio.sleep(min(2, timeout))
    while time.monotonic() < deadline:
        await game.checkpoint()
        if (await observer.read_encounter(game) and (observer.current_health or 0) >= .5
                and time.monotonic() < deadline):
            game.ctx.log(f"确认「{target_name}」已原地刷新，继续追猎")
            return True
        await asyncio.sleep(.4)
    game.ctx.log(f"等待 {timeout} 秒仍未确认「{target_name}」刷新，停止连刷并撤离")
    return False


def batch_result(rounds, planned, reason=None):
    if not rounds:
        return None
    if len(rounds) == 1 and not reason:
        return rounds[0]
    return {"rounds": rounds, "planned_rounds": planned, "stop_reason": reason}


def check_hunter_ready(game, target, config):
    if not supported(target):
        raise TaskError("hunter_unverified_target", "追猎目标名称为空或分类不符，本次不执行")
    if config.combat.mode != "automatic":
        raise TaskError("hunter_combat_mode", "追猎目前使用自动战斗，请将战斗方式设为自动")
    if (getattr(game.ctx, "hunter_claim_submission", None) or getattr(game.ctx, "pending_reward", None)
            or (getattr(game.ctx, "account_state", None) or {}).get("pending_reward")):
        raise TaskError("hunter_claim_pending", "已有收容结果待核对，停止新的体力消费")


async def hunter_round(game, target, config, ledger):
    check_hunter_ready(game, target, config)
    if not ledger.portions(60):
        return None
    rounds = []
    planned = ledger.planned_portions or target.runs
    reason = None
    in_arena = False
    result = None
    try:
        result = await combat_probe(game, target, config.combat, open_reward=True, ledger=ledger,
                                    team_slot=config.combat_team_slot)
        info = result["entry"]
        in_arena = bool(info.get("hunter_arena_entered"))
        planned = min(planned, ledger.portions(60), max(0, info["stamina"] - ledger.reserve) // 60)
        if not planned:
            raise TaskError("stamina_budget", "体力或预算不足，未提交收容")
        while len(rounds) < planned:
            receipt = await claim_reward(game, info, ledger, dialog_open=True)
            rounds.append({**receipt, "combat": result["combat"]})
            if len(rounds) >= planned or not ledger.affordable(ledger.current_stamina, 60):
                break
            name = info["target_name"]
            observer = HunterObserver(game, name)
            try:
                if not await wait_hunter_respawn(
                    game, name, observer, timeout=config.hunter_respawn_timeout_seconds
                ):
                    reason = "hunter_respawn_timeout"
                    break
                info.pop("confirmed_claim", None)
                info["stamina"] = ledger.current_stamina
                result["combat"] = await fight_hunter(game, name, config.combat, observer=observer)
            finally:
                await game.browser.input.release()
                await observer.close()
            await inspect_reward(game, in_arena=in_arena)
    except TaskError as error:
        if error.code == "stamina_budget" and error.details.get("before_travel"):
            return None
        if result:
            error.details.setdefault("combat", result["combat"])
            if "confirmed_claim" in result["entry"]:
                error.details["confirmed_claim"] = result["entry"]["confirmed_claim"]
        if can_skip(error) or error.status == "waiting_login" or error.code in CONNECTION_ERRORS:
            raise
        pending = (getattr(game.ctx, "hunter_claim_submission", None) or getattr(game.ctx, "pending_reward", None)
                   or (getattr(game.ctx, "account_state", None) or {}).get("pending_reward"))
        if pending:
            raise TaskError(
                "hunter_claim_unconfirmed",
                "已提交收容但结果尚未完整核对，停止后续消费",
                details={"original_code": error.code, "pending_claim": pending, **error.details},
            ) from error
        unsubmitted_dialog = bool(
            result and "confirmed_claim" not in result["entry"] and error.code != "hunter_drop_expired"
        )
        if unsubmitted_dialog:
            evidence = await game.capture_evidence("hunter_before_retreat", fresh=False, required=True)
            if evidence:
                error.details["reward_screenshot"] = evidence
        await retreat(game, {"original_code": error.code, "original_message": error.message, **error.details},
                      unsubmitted_dialog=unsubmitted_dialog, in_arena=in_arena)
        if error.code == "stamina_budget":
            return batch_result(rounds, planned, "stamina_or_budget_limit")
        raise
    # Record the receipt before retreat. A later navigation failure must never
    # lose a verified debit or cause another claim of the same drop.
    await retreat(game, {"confirmed_claim": info.get("confirmed_claim"), "combat": result["combat"]},
                  in_arena=in_arena)
    return batch_result(rounds, planned, reason)
