"""Stamina farming with cultivation precedence and confirmed, single-cost claims."""

from dataclasses import asdict
from datetime import datetime, timezone

from cloud_nte.browser import TaskError
from cloud_nte.game.availability import (
    can_skip,
    record_fallback,
    remember_unavailable,
    target_key,
    unavailable_targets,
)
from cloud_nte.game.budget import StaminaLedger, run_ledger
from cloud_nte.game.combat import fight
from cloud_nte.game.cultivation import read_cultivation, read_recommended_console, weekly_only
from cloud_nte.game.hunter import hunter_round
from cloud_nte.game.hunter import supported as hunter_supported
from cloud_nte.game.navigation import enter_domain, goto_domain, read_stamina
from cloud_nte.game.parsing import integer_amount
from cloud_nte.game.results import StepResult, complete, skip
from cloud_nte.game.targets import approach_treasure
from cloud_nte.game.weekly import read_allowance, weekly_round
from cloud_nte.routine import (
    FarmTarget,
    RoutineConfig,
    fallback_plan,
    regular_weekly_plan,
    resolve_plan,
)

NORMAL_DOMAINS = {"character_exp", "arc_exp", "coins", "ability", "arc", "console"}


async def inspect_claim_button(game, base_cost: int, ledger: StaminaLedger):
    """Return `(button_hit_or_None, expected_cost)` for single or double reward claim."""
    double_cost = base_cost * 2
    prefer_double = getattr(ledger, "prefer_double_claim", True)
    desired_portions = getattr(ledger, "desired_portions", 2)
    if (
        prefer_double
        and (desired_portions is None or desired_portions >= 2)
        and ledger.affordable(game._claim_stamina_before, double_cost)
    ):
        right_hits = await game.texts((0.50, 0.58, 0.25, 0.14), fresh=False)
        from cloud_nte.game.visual import normalized_text

        button = next(
            (
                hit
                for hit in right_hits
                if hit.score >= 0.8 and "双倍" in normalized_text(hit.text)
            ),
            None,
        )
        has_double_cost = any(
            hit.score >= 0.85 and integer_amount(hit.text) == double_cost for hit in right_hits
        )
        if button is not None and has_double_cost:
            return button, double_cost
    return None, base_cost


async def claim_domain(game, info, ledger: StaminaLedger):
    await approach_treasure(game)
    await game.press("f", settle=0.4)
    await game.wait_text("领取奖励", (0.38, 0.3, 0.25, 0.1))
    await game.wait_text("本性像素", (0.28, 0.44, 0.45, 0.12), contains=True)
    costs = [
        value
        for hit in await game.texts((0.29, 0.61, 0.035, 0.075))
        if hit.score >= 0.85 and (value := integer_amount(hit.text)) is not None
    ]
    base_cost = info["reward_cost"]
    if costs != [base_cost]:
        raise TaskError("reward_cost_changed", "领奖对话框的单次体力消耗未与副本信息一致")
    if not ledger.affordable(info["stamina"], base_cost):
        raise TaskError("stamina_budget", "剩余体力或配置预算不足，未点击领取")
    game._claim_stamina_before = info["stamina"]
    try:
        double_button, expected_cost = await inspect_claim_button(game, base_cost, ledger)
    finally:
        if hasattr(game, "_claim_stamina_before"):
            delattr(game, "_claim_stamina_before")
    if double_button is not None:
        await game.tap(double_button.x, double_button.y, settle=0.5)
    else:
        await game.click_text("领取", (0.33, 0.61, 0.16, 0.075), settle=0.5)
    # A single click is final until this result is confirmed. Never retry it on a
    # missing image, reconnect, or timeout: that could double-spend stamina.
    await game.wait_text("获得道具", (0.36, 0.18, 0.28, 0.12), timeout=20)
    after, capacity = await read_stamina(game, (0.56, 0.76, 0.14, 0.07))
    double_cost = base_cost * 2
    delta = info["stamina"] - after
    actual_cost = (
        double_cost
        if expected_cost == base_cost
        and double_cost - 2 <= delta <= double_cost
        and ledger.affordable(info["stamina"], double_cost)
        else expected_cost
    )
    portions = 2 if actual_cost == double_cost else 1
    ledger.confirm(info["stamina"], after, actual_cost, reward_seen=True)
    result = {
        "target_name": info["target_name"],
        "cost": actual_cost,
        "portions": portions,
        "double_claimed": portions == 2,
        "before": info["stamina"],
        "after": after,
        "capacity": capacity,
        "reward_verified": True,
    }
    info["confirmed_claim"] = result
    ledger.receipts.append(result)
    game.ctx.emit(
        {
            "type": "step_result",
            "message": "双倍副本奖励与体力扣除已确认" if portions == 2 else "副本奖励与体力扣除已确认",
            "details": {
                "step": "stamina_claim",
                "status": "succeeded",
                "verified": True,
                "details": result,
            },
        }
    )
    # Report the confirmed debit before optional disk/browser work can fail.
    await game.capture_evidence(f"domain_reward_{ledger.claims}")
    await game.click_text("退出", (0.29, 0.82, 0.2, 0.1), contains=True)
    await game.wait_map()
    return result


async def abandon_domain(game):
    exit_labels = ["退出挑战", "退出副本", "放弃挑战", "是否退出异象空间"]
    if await game.map_ready():
        return
    if await game.find("环期赏令", (0.7, 0.2, 0.28, 0.5), fresh=True):
        await game.ensure_map()
        return
    if not await game.find(exit_labels, (0.2, 0.25, 0.6, 0.45), contains=True, fresh=True):
        await game.press("Escape")
    if await game.map_ready():
        return
    await game.wait_text(exit_labels, (0.2, 0.25, 0.6, 0.45), contains=True, timeout=5)
    await game.click_text(["确定", "确认"], (0.5, 0.58, 0.28, 0.17), timeout=5)
    await game.wait_map()


async def domain_round(game, target, config, ledger):
    from cloud_nte.game.automatic_combat import prepare
    from cloud_nte.game.recovery import RECOVERABLE, revive_party

    # Opening the party screen can rotate the world camera on return. Do this
    # before teleporting, so the entrance approach uses the portal's spawn view.
    await prepare(game, config.combat, team_slot=config.combat_team_slot)
    info = await goto_domain(game, target)
    if not ledger.affordable(info["stamina"], info["reward_cost"]):
        return None
    entered = False
    combat = None
    try:
        entered = True
        recoveries = []
        for attempt in range(config.combat.max_retries + 1):
            await enter_domain(game, info)
            try:
                combat = await fight(game, config.combat)
                combat["retries"] = attempt
                combat["recoveries"] = recoveries
                break
            except TaskError as error:
                if error.code not in RECOVERABLE or not config.combat.revive_by_teleport:
                    raise
                try:
                    recoveries.append(await revive_party(game, target, info))
                except TaskError as recovery_error:
                    recovery_error.details["combat"] = error.details.get("combat", {})
                    recovery_error.details["original_code"] = error.code
                    raise
                error.details["recoveries"] = recoveries
                if attempt >= config.combat.max_retries:
                    raise
                if not ledger.affordable(info["stamina"], info["reward_cost"]):
                    raise TaskError(
                        "stamina_budget", "恢复后体力预算不足，未再次进入挑战"
                    ) from error
                game.ctx.log(f"全队已恢复，准备第 {attempt + 1} 次重新挑战")
        claim = await claim_domain(game, info, ledger)
        return {**claim, "combat": combat}
    except TaskError as exc:
        if combat is not None:
            exc.details.setdefault("combat", combat)
        if "confirmed_claim" in info:
            exc.details["confirmed_claim"] = info["confirmed_claim"]
        if exc.status == "waiting_login" or exc.code in {
            "account_mismatch",
            "video_stalled",
            "provider_network_error",
            "no_video",
            "video_layout_unstable",
            "network_offline",
        }:
            raise
        if entered:
            try:
                await abandon_domain(game)
            except TaskError:
                raise TaskError(
                    "domain_exit_unconfirmed",
                    "副本未完成且未确认返回大世界，停止本账号并保留画面",
                    details=exc.details,
                ) from exc
        raise


async def stamina(game, config: RoutineConfig):
    if config.execution_style == "checklist":
        from cloud_nte.game.checklist_farming import checklist_stamina

        return await checklist_stamina(game, config)
    ledger = run_ledger(game, config)
    initial_spent, initial_claims = ledger.spent, len(ledger.receipts)
    try:
        return await _stamina(game, config)
    except TaskError as exc:
        # Also preserve rewards when a later cultivation read/navigation fails,
        # outside the individual challenge's error handler.
        exc.details.setdefault("claims", ledger.receipts[initial_claims:])
        exc.details.setdefault("stamina_spent", ledger.spent - initial_spent)
        exc.details["run_stamina_spent"] = ledger.spent
        raise


async def _stamina(game, config: RoutineConfig):
    if config.stamina_budget == 0:
        return skip("体力预算为 0，按配置跳过")
    ledger = run_ledger(game, config)
    ledger.prefer_double_claim = config.prefer_double_claim
    initial_spent = ledger.spent
    claims, consumed, unsupported = [], {}, []
    weekly_remaining, skipped_weekly = None, {}
    plan, fallback = None, None
    materials = []
    recommendations = []
    weekly_priority_done = False
    unaffordable = {}
    blocked, relevant, fallbacks = unavailable_targets(game), {}, []
    for _ in range(75):
        read = None
        console_fallback = False
        weekly_priority = (
            None
            if weekly_priority_done
            else regular_weekly_plan(config, datetime.now(timezone.utc))
        )
        if weekly_priority:
            plan = weekly_priority
            weekly_remaining = await read_allowance(game)
            if weekly_remaining == 0 or ledger.weekly_claims >= config.weekly.max_rewards:
                weekly_priority_done = True
                for target in plan.targets:
                    skipped_weekly[target_key(target)] = {
                        "target_name": target.target_name,
                        "reason": "本周领奖次数已用完"
                        if weekly_remaining == 0
                        else "达到本次周本领奖上限",
                        "remaining": weekly_remaining,
                    }
                continue
        elif fallback is None:
            read = (
                await read_cultivation(game)
                if config.prefer_game_cultivation and not config.use_weekday_plan
                else None
            )
            plan = resolve_plan(
                config,
                datetime.now(timezone.utc),
                cultivation_state=read.state if read else "empty",
                cultivation_targets=read.targets if read else None,
            )
            materials = read.materials if read else []
            unsupported = list(read.blocked) if read else []
        else:
            plan = fallback
        # Read the actual account every round. A zero is never persisted across
        # runs or a Monday reset, including a long job spanning that reset.
        if not weekly_priority and any(target.category == "weekly" for target in plan.targets):
            weekly_remaining = await read_allowance(game)
        candidates, pending = [], []
        for index, target in enumerate(plan.targets):
            key = target_key(target)
            if key in unaffordable:
                continue
            if (
                plan.source != "cultivation"
                and not plan.automatic_runs
                and consumed.get((plan.source, index, key), 0) >= target.runs
            ):
                continue
            if key in blocked:
                relevant[key] = blocked[key]
                pending.append(target)
                continue
            if target.category == "weekly":
                if weekly_remaining == 0 or ledger.weekly_claims >= config.weekly.max_rewards:
                    skipped_weekly[key] = {
                        "target_name": target.target_name,
                        "reason": "本周领奖次数已用完"
                        if weekly_remaining == 0
                        else "达到本次周本领奖上限",
                        "remaining": weekly_remaining,
                    }
                    continue
            if target.category not in NORMAL_DOMAINS | {"weekly"} and not hunter_supported(target):
                name = target.target_name or target.category
                if name not in unsupported:
                    unsupported.append(name)
                continue
            pending.append(target)
            candidates.append((index, target))
        if not candidates and weekly_only(read) and weekly_remaining == 0:
            recommendation = await read_recommended_console(game)
            target = FarmTarget.model_validate(recommendation["target"])
            console_fallback = True
            plan = plan.model_copy(
                update={
                    "targets": [target],
                    "explanation": "培养只剩周本材料且本周次数已用完，刷培养页推荐空幕",
                }
            )
            if recommendation not in recommendations:
                recommendations.append(recommendation)
                item = {
                    "from": "cultivation",
                    "to": "cultivation_console",
                    "reason": "只剩周本材料，本周领奖次数为 0",
                    "remaining": 0,
                    **recommendation,
                }
                fallbacks.append(item)
                game.ctx.log(
                    f"周本次数已用完，转刷推荐空幕 {recommendation['set_name']}：{target.target_name}"
                )
                game.ctx.emit({"type": "plan_fallback", "details": item})
            if target_key(target) in blocked:
                relevant[target_key(target)] = blocked[target_key(target)]
            elif target_key(target) not in unaffordable:
                candidates.append((-1, target))
        if not candidates:
            if weekly_priority:
                weekly_priority_done = True
                continue
            if (
                not console_fallback
                and pending
                and not unsupported
                and all(target_key(item) in blocked for item in pending)
            ):
                fallback = fallback_plan(config, datetime.now(timezone.utc), plan)
                if fallback is not None:
                    record_fallback(game, plan.source, fallback.source, fallbacks)
                    continue
            break
        target_index, target = candidates[0]
        count_key = (plan.source, target_index, target_key(target))
        if plan.source != "cultivation" and not plan.automatic_runs:
            remaining_runs = max(1, target.runs - consumed.get(count_key, 0))
            ledger.desired_portions = 2 if remaining_runs >= 2 else 1
        else:
            ledger.desired_portions = 2
        try:
            if target.category == "weekly":
                result = await weekly_round(game, target, config, ledger, weekly_remaining)
            elif target.category == "hunter":
                result = await hunter_round(game, target, config, ledger)
            else:
                result = await domain_round(game, target, config, ledger)
        except TaskError as exc:
            if can_skip(exc):
                relevant[target_key(target)] = await remember_unavailable(game, target, exc)
                continue
            final_claim = exc.details.get("confirmed_claim")
            exc.details.update(
                {
                    "plan": plan.model_dump(),
                    "materials": materials,
                    "claims": claims + ([final_claim] if final_claim else []),
                    "stamina_spent": ledger.spent - initial_spent,
                    "unavailable_targets": list(relevant.values()),
                    "fallbacks": fallbacks,
                    "recommended_consoles": recommendations,
                    "weekly_remaining": weekly_remaining,
                }
            )
            raise
        if result is None:
            unaffordable[target_key(target)] = {
                "target_name": target.target_name,
                "category": target.category,
                "reason": "当前体力或剩余预算不足一次领奖",
            }
            continue
        claims.append(result)
        if target.category == "weekly":
            weekly_remaining = result["remaining"]
        consumed[count_key] = consumed.get(count_key, 0) + int(result.get("portions", 1))
        if ledger.spent >= ledger.limit:
            break
    details = {
        "plan": plan.model_dump() if plan else None,
        "materials": materials,
        "claims": claims,
        "stamina_spent": ledger.spent - initial_spent,
        "run_stamina_spent": ledger.spent,
        "unsupported_targets": unsupported,
        "weekly_skipped": list(skipped_weekly.values()),
        "budget_skipped": list(unaffordable.values()),
        "weekly_remaining": weekly_remaining,
        "unavailable_targets": list(relevant.values()),
        "fallbacks": fallbacks,
        "recommended_consoles": recommendations,
    }
    if unsupported:
        return StepResult(
            "failed", "已处理可执行目标；部分培养来源尚未适配，未改刷其他材料", False, details
        )
    if not claims:
        message = (
            "目标不可用，已跳过；没有其他可执行的配置目标"
            if relevant
            else "没有待执行目标，或剩余体力与预算不足一次领奖"
        )
        return skip(message, verified=True, **details)
    return complete(
        f"已确认 {len(claims)} 次副本领奖，消耗 {ledger.spent - initial_spent} 体力", **details
    )


async def stamina_operation(game, config):
    result = asdict(await stamina(game, config))
    return {
        "status": result["status"],
        "message": result["message"],
        "steps": [{**result, "step": "stamina", "name": "体力与周本安排"}],
    }
