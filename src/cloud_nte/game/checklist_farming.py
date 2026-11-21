"""Cultivation drains first; explicit chains keep independent per-invocation quotas."""

import time
from datetime import datetime, timezone

from cloud_nte.account_activity import game_day
from cloud_nte.browser import TaskError
from cloud_nte.game.budget import StaminaLedger
from cloud_nte.game.results import StepResult
from cloud_nte.routine import FarmTarget


async def checklist_stamina(game, config):
    from cloud_nte.game.availability import (
        can_skip,
        remember_unavailable,
        target_key,
        unavailable_targets,
    )
    from cloud_nte.game.cultivation import read_cultivation, read_recommended_console
    from cloud_nte.game.farming import NORMAL_DOMAINS, domain_round
    from cloud_nte.game.hunter import hunter_round, supported
    from cloud_nte.game.weekly import read_allowance, weekly_round

    ledger = StaminaLedger(3000, config.stamina_reserve)
    ledger.prefer_double_claim = config.prefer_double_claim
    ledger.desired_portions = 2
    game.stamina_ledger = ledger
    claims, material_rows, skipped, targets_used = [], [], [], []
    remaining = None
    allowance_week = None
    stop_reason = "completed"
    cultivated = False
    cultivation_snapshot = None
    requested = 0
    completed_chain = 0
    phase = "cultivation" if config.prefer_game_cultivation else "configured"
    unaffordable = set()

    async def allowance():
        nonlocal remaining, allowance_week
        current_week = game_day(time.time(), config).isocalendar()[:2]
        if remaining is None or allowance_week != current_week:
            # A positive historical balance is only a hint: check before fighting.
            cached = (getattr(game.ctx, "account_state", None) or {}).get("weekly_remaining", {})
            observed = cached.get("observed_at")
            same_week = (
                observed is not None
                and game_day(observed, config).isocalendar()[:2] == current_week
            )
            remaining = 0 if cached.get("value") == 0 and same_week else await read_allowance(game)
            allowance_week = current_week
        return remaining

    async def execute_target(target):
        nonlocal remaining, stop_reason
        if target.category == "weekly":
            if await allowance() == 0 or ledger.weekly_claims >= config.weekly.max_rewards:
                skipped.append({"target_name": target.target_name, "reason": "周本领奖次数已用完"})
                return False
            result = await weekly_round(game, target, config, ledger, remaining)
            if result:
                remaining = result["remaining"]
        elif target.category == "hunter" and supported(target):
            result = await hunter_round(game, target, config, ledger)
        elif target.category in NORMAL_DOMAINS:
            result = await domain_round(game, target, config, ledger)
        else:
            raise TaskError(
                "cultivation_source_unsupported",
                f"{target.target_name or target.category} 尚未适配，停止该清体力模块",
            )
        if result is None:
            unaffordable.add(target_key(target))
            stop_reason = (
                "stamina_or_budget_limit" if ledger.limit != 3000 else "insufficient_stamina"
            )
            skipped.append(
                {"target_name": target.target_name, "reason": "可用体力或预算不足一次领奖"}
            )
            return False
        claims.append(result)
        targets_used.append(target.model_dump())
        return True

    async def once(target):
        if target_key(target) in unaffordable or target_key(target) in unavailable_targets(game):
            return False
        try:
            return await execute_target(target)
        except TaskError as error:
            if not can_skip(error):
                raise
            skipped.append(await remember_unavailable(game, target, error))
            return False

    async def configured_weekly():
        previous_desired = getattr(ledger, "desired_portions", 2)
        ledger.desired_portions = 1
        try:
            for name in config.weekly.targets:
                for _ in range(config.weekly.max_rewards):
                    if not await once(FarmTarget(category="weekly", target_name=name)):
                        break
        finally:
            ledger.desired_portions = previous_desired

    def outcome():
        partial = bool(requested and completed_chain < requested)
        status = "partial" if partial else "succeeded" if claims else "skipped"
        message = f"配置链路完成 {completed_chain}/{requested} 次；" if requested else ""
        message += f"本轮确认 {len(claims)} 次领奖，消耗 {ledger.spent} 体力"
        if stop_reason == "insufficient_stamina":
            message += "，体力不足已正常结束"
        elif stop_reason == "stamina_or_budget_limit":
            message += "，达到可用体力或预算限制，已正常结束"
        return StepResult(
            status,
            message,
            True,
            {
                "claims": claims,
                "stamina_spent": ledger.spent,
                "materials": material_rows,
                "planned_count": requested or None,
                "completed_count": completed_chain if requested else len(claims),
                "stop_reason": stop_reason,
                "weekly_skipped": skipped,
                "cultivation_snapshot": cultivation_snapshot,
                "phase": phase,
                "plan": {
                    "source": "cultivation" if config.prefer_game_cultivation else "default",
                    "explanation": "培养优先，再按配置处理剩余体力"
                    if config.prefer_game_cultivation
                    else "按本轮配置次数执行",
                    "targets": targets_used,
                    "automatic_runs": config.prefer_game_cultivation,
                    "game_date": game_day(time.time(), config).isoformat(),
                },
            },
        )

    try:
        if config.prefer_game_cultivation:
            checked_manual_weekly = False
            for _ in range(150):
                read = await read_cultivation(game)
                material_rows = read.materials
                cultivation_snapshot = {
                    "state": read.state,
                    "materials": read.materials,
                    "observed_at": datetime.now(timezone.utc).timestamp(),
                }
                game.ctx.emit({"type": "cultivation_snapshot", "details": cultivation_snapshot})
                if (
                    not any(t.category == "weekly" for t in read.targets)
                    and not checked_manual_weekly
                ):
                    checked_manual_weekly = True
                    await configured_weekly()
                if read.state == "empty":
                    break
                cultivated = True
                candidates = []
                for target in sorted(
                    read.targets,
                    key=lambda t: (
                        0 if t.category == "weekly" else 2 if t.category == "console" else 1
                    ),
                ):
                    if target_key(target) in unaffordable or target_key(
                        target
                    ) in unavailable_targets(game):
                        continue
                    if target.category == "weekly" and (
                        await allowance() == 0 or ledger.weekly_claims >= config.weekly.max_rewards
                    ):
                        continue
                    candidates.append(target)
                if not candidates:
                    if read.blocked:
                        raise TaskError(
                            "cultivation_source_unsupported",
                            "剩余培养来源尚未适配，保留缺口并停止额外刷本",
                        )
                    break
                for target in candidates:
                    if await once(target):
                        break
                else:
                    # A cheaper material can still fit when the first one does not.
                    # After exhausting cultivation options, apply this invocation's chain.
                    break
            else:
                stop_reason = "round_limit"
                return outcome()
        else:
            await configured_weekly()

        phase = "configured"
        if config.manual_stamina_limit is not None:
            ledger.limit = ledger.spent + config.manual_stamina_limit
        requested = sum(t.runs for t in config.default_targets)
        for target in config.default_targets:
            target_done = 0
            while target_done < target.runs:
                ledger.desired_portions = 2 if target.runs - target_done >= 2 else 1
                if not await once(target):
                    break
                portions = int((claims[-1].get("portions") if claims else 1) or 1)
                target_done += portions
                completed_chain += min(portions, target.runs - (target_done - portions))

        # The optional cleanup is a separate choice after the quota; cultivation
        # and cleanup continue to honor the reserved balance, not this quota.
        ledger.limit = 3000
        ledger.desired_portions = 2
        if config.manual_stamina_limit is not None:
            unaffordable.clear()

        extra = config.remaining_target if config.clear_remaining else None
        if config.clear_remaining and extra is None and config.default_targets:
            extra = config.default_targets[-1]
        if not config.default_targets and cultivated and config.cultivation_fallback == "console":
            recommendation = await read_recommended_console(game)
            extra = FarmTarget.model_validate(recommendation["target"])
            phase = "cultivation_console"
        if extra:
            for _ in range(150):
                if not await once(extra):
                    break
            else:
                stop_reason = "round_limit"
        return outcome()
    except TaskError as error:
        error.details.update(
            claims=ledger.receipts,
            stamina_spent=ledger.spent,
            materials=material_rows,
            cultivation_snapshot=cultivation_snapshot,
        )
        raise
