"""Verified world-Boss route with immediate containment and a shared budget."""

import asyncio

from cloud_nte.game.common.recovery import teleport_nearby_tower
from cloud_nte.game.modules.city.city import teleport_owner_tower
from cloud_nte.game.modules.stamina.availability import can_skip
from cloud_nte.game.modules.stamina.catalog import production_target
from cloud_nte.game.modules.stamina.hunter_combat import combat_probe
from cloud_nte.game.modules.stamina.hunter_rewards import claim_reward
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


async def retreat(game, details):
    try:
        async with asyncio.timeout(60):
            await game.browser.input.release()
            try:
                await teleport_nearby_tower(game)
            except TaskError as error:
                if error.code != "recovery_tower_missing":
                    raise
                await teleport_owner_tower(game)
    except (TaskError, TimeoutError) as error:
        raise TaskError(
            "hunter_exit_unconfirmed",
            "追猎结束后未确认安全撤离，停止本账号",
            details={**details, "retreat_error": getattr(error, "code", "timeout")},
        ) from error


async def hunter_round(game, target, config, ledger):
    if not supported(target):
        raise TaskError("hunter_unverified_target", "这个追猎目标尚未完成收容实测，本次不执行")
    if config.combat.mode != "automatic":
        raise TaskError("hunter_combat_mode", "追猎目前使用自动战斗，请将战斗方式设为自动")
    if getattr(game.ctx, "hunter_claim_submission", None):
        raise TaskError("hunter_claim_pending", "已有收容结果待核对，停止新的体力消费")
    result = None
    try:
        result = await combat_probe(game, target, config.combat, open_reward=True, ledger=ledger,
                                    team_slot=config.combat_team_slot)
        receipt = await claim_reward(game, result["entry"], ledger, dialog_open=True)
    except TaskError as error:
        if result:
            error.details.setdefault("combat", result["combat"])
            if "confirmed_claim" in result["entry"]:
                error.details["confirmed_claim"] = result["entry"]["confirmed_claim"]
        if can_skip(error) or error.status == "waiting_login" or error.code in CONNECTION_ERRORS:
            raise
        pending = getattr(game.ctx, "hunter_claim_submission", None) or getattr(game.ctx, "pending_reward", None)
        if pending:
            raise TaskError(
                "hunter_claim_unconfirmed",
                "已提交收容但结果尚未完整核对，停止后续消费",
                details={"original_code": error.code, "pending_claim": pending, **error.details},
            ) from error
        await retreat(game, {"original_code": error.code, **error.details})
        if error.code == "stamina_budget":
            return None
        raise
    # Record the receipt before retreat. A later navigation failure must never
    # lose a verified debit or cause another claim of the same drop.
    await retreat(game, {"confirmed_claim": receipt, "combat": result["combat"]})
    return {**receipt, "combat": result["combat"]}
