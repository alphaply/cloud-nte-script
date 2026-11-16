"""Developer acceptance through the reward dialog, with no reward submission.

The successful probe deliberately leaves the verified dialog (or entry page)
open for inspection. It owns no stamina ledger and never imports a claim helper.
"""

import asyncio
import time

from cloud_nte.browser import TaskError
from cloud_nte.game import automatic_combat, combat, farming, navigation, targets, weekly
from cloud_nte.routine import FarmTarget, RoutineConfig

TRANSPORT_ERRORS = {
    "account_mismatch",
    "video_stalled",
    "provider_network_error",
    "no_video",
    "video_layout_unstable",
    "network_offline",
}


async def probe(
    game,
    target: FarmTarget,
    config: RoutineConfig,
    *,
    entry_only=False,
    combat_only=False,
    keep_cleared_on_failure=False,
):
    """Run one explicit target. ``entry_only`` stops after the first entry click."""
    if not target.target_name.strip():
        raise ValueError("Acceptance requires an explicitly named target")
    if entry_only and target.category == "hunter":
        raise ValueError("Hunter is an open-world encounter, not a party entry page")
    if combat_only and (entry_only or target.category == "hunter"):
        raise ValueError("Combat-only diagnostics require an ordinary or weekly instance")
    started = time.monotonic()
    result = {
        "target": target.model_dump(),
        "diagnostic_only": True,
        "claim_submitted": False,
        "reward_verified": False,
        "reward_dialog_verified": False,
        "combat": None,
        "combat_seconds": 0.0,
        "reward_dialog_seconds": 0.0,
    }
    phase_started = started
    phase = "entry"
    entered = False
    try:
        if target.category == "hunter":
            from cloud_nte.game.hunter_combat import combat_probe
            from cloud_nte.game.hunter_rewards import inspect_reward

            phase, phase_started, entered = "combat", time.monotonic(), True
            # Keep the completed combat receipt before approach/dialog can fail.
            receipt = await combat_probe(game, target, config.combat, open_reward=False)
            result.update(receipt)
            result["combat_seconds"] = receipt["combat"].get("elapsed_seconds")
            result["combat_and_navigation_seconds"] = round(time.monotonic() - phase_started, 2)
            phase, phase_started = "reward_dialog", time.monotonic()
            result["interaction"] = await inspect_reward(game)
        else:
            await automatic_combat.prepare(game, config.combat)
            remaining = await weekly.read_allowance(game) if target.category == "weekly" else None
            if target.category == "weekly":
                result["weekly_remaining"] = remaining
            info = await navigation.goto_domain(game, target)
            result["entry"] = info
            entered = True
            if target.category == "weekly":
                if info["reward_cost"] != 60:
                    raise TaskError("weekly_cost_unconfirmed", "验收入口未确认周本奖励消耗")
                if entry_only:
                    result["entry_allowance"] = await weekly.open_entry(
                        game, info, remaining, allow_zero=True
                    )
                    await game.click_text("进入", (0.8, 0.87, 0.14, 0.08))
                else:
                    result["entry_confirmation"] = await weekly.enter_weekly(
                        game, info, remaining, allow_zero=True, settings=config.weekly
                    )
                    # enter_weekly only returns after open_entry has read the
                    # actual allowance and required it to equal the guide.
                    result["entry_allowance"] = remaining
            elif entry_only:
                await navigation.open_domain_entry(game, info)
            else:
                result["entry_confirmation"] = await navigation.enter_domain(game, info)
            if entry_only:
                result["entry_only"] = True
                result["entry_evidence"] = await game.capture_evidence("acceptance_entry")
                result["total_seconds"] = round(time.monotonic() - started, 2)
                return result
            phase, phase_started = "combat", time.monotonic()
            navigation.entry_phase(
                game, "acceptance_combat", "正在验收战斗结束反馈", target.target_name
            )
            if target.category == "weekly":
                result["combat"] = await weekly.boss_encounter(game, target.target_name, config)
            else:
                result["combat"] = await combat.fight(game, config.combat)
            result["combat_seconds"] = round(time.monotonic() - phase_started, 2)
            if not result["combat"].get("cleared"):
                raise TaskError("combat_result_unconfirmed", "未确认战斗结束，不继续前往领奖")
            result["combat_evidence"] = await game.capture_evidence("acceptance_combat_finished")
            if target.category == "weekly" and result["entry_allowance"] == 0:
                result.update(
                    status="skipped",
                    reason="weekly_rewards_exhausted",
                    reward_dialog_available=False,
                    total_seconds=round(time.monotonic() - started, 2),
                )
                if combat_only:
                    result["combat_only"] = True
                navigation.entry_phase(
                    game,
                    "acceptance_reward_unavailable",
                    "周本战斗已确认结束，本周领奖次数为零，跳过奖励验收",
                    target.target_name,
                    result["total_seconds"],
                )
                return result
            if combat_only:
                result["combat_only"] = True
                result["total_seconds"] = round(time.monotonic() - started, 2)
                return result
            phase, phase_started = "reward_dialog", time.monotonic()
            navigation.entry_phase(
                game, "acceptance_reward_dialog", "正在接近掉落并核对领奖确认框", target.target_name
            )
            await targets.approach_treasure(game)
            result["reward_navigation"] = getattr(game, "treasure_navigation_performance", None)
            await game.press("f", settle=0.4)
        # These labels are present on observed ordinary/weekly/hunter reward
        # dialogs. They are only read; no confirm/claim button is ever submitted.
        await game.wait_text("领取奖励", (0.3, 0.28, 0.4, 0.14))
        await game.wait_text("本性像素", (0.2, 0.4, 0.6, 0.2), contains=True)
        result["reward_dialog_seconds"] = round(time.monotonic() - phase_started, 2)
        result["reward_dialog_verified"] = True
        result["reward_evidence"] = await game.capture_evidence("acceptance_reward_dialog")
        result["total_seconds"] = round(time.monotonic() - started, 2)
        navigation.entry_phase(
            game,
            "acceptance_reward_confirmed",
            "领奖确认框已核对，验收停在提交前",
            target.target_name,
            result["total_seconds"],
        )
        return result
    except TaskError as error:
        result["failed_phase"] = phase
        if phase in {"combat", "reward_dialog"}:
            result[f"{phase}_seconds"] = round(time.monotonic() - phase_started, 2)
        result["total_seconds"] = round(time.monotonic() - started, 2)
        if result["combat"] is None and error.details.get("combat"):
            result["combat"] = error.details["combat"]
        await game.browser.input.release()
        try:
            result["failure_evidence"] = await game.capture_evidence("acceptance_failed")
        except TaskError as capture_error:
            result["capture_error"] = capture_error.code
        error.details["acceptance"] = result
        if (
            keep_cleared_on_failure
            and target.category != "hunter"
            and phase == "reward_dialog"
            and result["combat"]
            and result["combat"].get("cleared")
            and error.status != "waiting_login"
            and error.code not in TRANSPORT_ERRORS
        ):
            # Explicit developer mode: retain a cleared instance for a separate
            # reward_probe. Report failure, never a successful reward receipt.
            result.update(
                status="failed",
                failure_code=error.code,
                failure_message=error.message,
                cleared_instance_retained=True,
                navigation_failure={k: v for k, v in error.details.items() if k != "acceptance"},
            )
            return result
        if entered and error.status != "waiting_login" and error.code not in TRANSPORT_ERRORS:
            try:
                async with asyncio.timeout(60):
                    if target.category == "hunter":
                        from cloud_nte.game.recovery import teleport_nearby_tower

                        await teleport_nearby_tower(game)
                    else:
                        await farming.abandon_domain(game)
            except (TaskError, TimeoutError) as cleanup_error:
                result["cleanup_error"] = getattr(cleanup_error, "code", "cleanup_timeout")
        raise
    finally:
        await game.browser.input.release()


async def run(game, command):
    return await probe(
        game,
        FarmTarget.model_validate(command["target"]),
        RoutineConfig.model_validate(command.get("config", {})),
        entry_only=command.get("entry_only") is True,
        combat_only=command.get("combat_only") is True,
        keep_cleared_on_failure=command.get("keep_cleared_on_failure") is True,
    )
