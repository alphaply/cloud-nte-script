"""Stamina farming with cultivation precedence and confirmed, single-cost claims."""

from dataclasses import asdict
from datetime import datetime, timezone

from cloud_nte.game.combat.combat import fight
from cloud_nte.game.common.exit_dialog import ExitDialog
from cloud_nte.game.common.navigation import enter_domain, goto_domain, read_stamina
from cloud_nte.game.common.results import StepResult, complete, skip
from cloud_nte.game.modules.stamina.availability import (
    can_skip,
    record_fallback,
    remember_unavailable,
    target_key,
    unavailable_targets,
)
from cloud_nte.game.modules.stamina.budget import StaminaLedger, run_ledger, settlement_balance
from cloud_nte.game.modules.stamina.cultivation import CultivationRead, read_cultivation
from cloud_nte.game.modules.stamina.hunter import hunter_round
from cloud_nte.game.modules.stamina.hunter import supported as hunter_supported
from cloud_nte.game.modules.stamina.planning import cultivation_decision
from cloud_nte.game.modules.stamina.reward_navigation import (
    approach_treasure,
    open_reward_panel,
    retry_reward_position,
)
from cloud_nte.game.modules.stamina.reward_trace import trace_claim
from cloud_nte.game.modules.stamina.weekly import read_allowance, weekly_round
from cloud_nte.planning.routine import (
    RoutineConfig,
    fallback_plan,
    regular_weekly_plan,
    resolve_plan,
)
from cloud_nte.runtime.browser import TaskError

NORMAL_DOMAINS = {"character_exp", "arc_exp", "coins", "ability", "arc", "console"}


async def try_opening_heal(game, target, config, ledger: StaminaLedger, remaining) -> bool:
    """Return whether the one opening attempt was used, even if no tower was found."""
    from cloud_nte.game.common.recovery import heal_party_at_tower
    from cloud_nte.game.modules.stamina.catalog import target_info
    from cloud_nte.game.modules.stamina.hunter import check_hunter_ready
    from cloud_nte.game.modules.stamina.weekly import weekly_available

    metadata = target_info(target)
    if not metadata or not metadata["runnable"]:
        return False
    if target.category == "weekly" and not weekly_available(game, config, ledger, remaining):
        return False
    if target.category == "hunter":
        check_hunter_ready(game, target, config)
    cost = metadata["stamina_cost"]
    if not ledger.portions(cost):
        return False
    # Move the first guide balance check ahead of travel. goto_domain reuses it.
    if ledger.current_stamina is None:
        await game.guide("domains")
        ledger.observe(*await read_stamina(game))
        if not ledger.portions(cost):
            await game.ensure_map()
            return False
    await heal_party_at_tower(game)
    return True


async def claim_domain(game, info, ledger: StaminaLedger):
    from cloud_nte.game.modules.stamina.reward_panel import finish_submission, panel_visible, submit

    async with trace_claim(game):
        for attempt in range(2):
            if await panel_visible(game):
                break
            interaction = (
                await approach_treasure(game, timeout=45)
                if attempt
                else await approach_treasure(game)
            )
            try:
                await open_reward_panel(
                    game,
                    interaction,
                    retry_domain_prompt=True,
                )
                break
            except TaskError as exc:
                if exc.code != "reward_prompt_lost":
                    raise
                if await panel_visible(game):
                    break
                if attempt:
                    raise
                await retry_reward_position(game)
                if hasattr(getattr(game, "ctx", None), "log"):
                    game.ctx.log("领奖交互未稳定，重新定位奖励")
        offer, bonus = await submit(game, "domain", info, ledger, info["stamina"])
        await game.wait_text("获得道具", (0.36, 0.18, 0.28, 0.12), timeout=20)
        after, capacity = await settlement_balance(
            game, info, offer.cost, (0.56, 0.76, 0.14, 0.07), read_stamina
        )
    actual_cost, portions = offer.cost, offer.portions
    ledger.record_reward(game, info["stamina"], actual_cost, capacity, after=after)
    result = {
        "activity_bonus": bonus,
        "expected_cost": actual_cost,
        "submissions": 1,
        "target_name": info["target_name"],
        "cost": actual_cost,
        "portions": portions,
        "double_claimed": portions == 2,
        "before": info["stamina"],
        "after": after,
        "capacity": ledger.capacity,
        "observed_at": ledger.observed_at,
        "reward_verified": True,
    }
    info["confirmed_claim"] = result
    ledger.receipts.append(result)
    game.ctx.emit(
        {
            "type": "step_result",
            "message": "实际领奖 · 双倍" if portions == 2 else "实际领奖 · 单倍",
            "details": {
                "step": "stamina_claim",
                "status": "succeeded",
                "verified": True,
                "details": result,
            },
        }
    )
    await finish_submission(game)
    # Report the confirmed debit before optional disk/browser work can fail.
    await game.capture_evidence(f"domain_reward_{ledger.claims}")
    remaining = info.get("planned_portions", 0) - portions
    if remaining > 0 and ledger.affordable(after, info["reward_cost"]):
        await game.click_text(["再次挑战", "重新挑战", "再次进入"], (0.56, 0.80, 0.22, 0.14))
        info["planned_portions"] = remaining
        info["repeat_started"] = True
        return result
    await game.click_text("退出", (0.29, 0.82, 0.2, 0.1), contains=True)
    await game.wait_map(exit_dialog=ExitDialog())
    return result


async def abandon_domain(game):
    cleared = await game.find("挑战成功", (.17, .07, .67, .32), contains=True, fresh=True)
    if not cleared and await game.map_ready():
        return
    if await game.find("环期赏令", (0.7, 0.2, 0.28, 0.5), fresh=True):
        await game.ensure_map()
        return
    dialog = ExitDialog()
    if not await dialog.observe(game):
        await game.press("Escape")
    await game.wait_map(exit_dialog=dialog)


async def domain_round(game, target, config, ledger):
    from cloud_nte.game.combat.automatic_combat import prepare
    from cloud_nte.game.common.recovery import RECOVERABLE, revive_party
    from cloud_nte.game.modules.stamina.catalog import production_target

    if not production_target(target):
        raise TaskError("domain_unavailable", "该目标尚未开放生产执行",
                        details={"safe_to_skip": True})
    if not ledger.portions(40):
        return None
    info = await goto_domain(game, target, ledger=ledger)
    if info is None:
        return None
    if info["reward_cost"] != 40:
        raise TaskError("domain_cost_changed", "界域入口未确认单次 40 体力，未进入挑战")
    if ledger.current_stamina is None:
        ledger.observe(info["stamina"], info.get("capacity"))
    if not ledger.portions(40):
        return None
    # World combat can leave the phone usable while blocking the party panel.
    # Only read/switch the team at the verified portal, before any entry input.
    await prepare(game, config.combat, team_slot=config.combat_team_slot)
    planned = min(ledger.planned_portions or ledger.desired_portions, ledger.portions(40))
    ledger.desired_portions = min(ledger.desired_portions, planned)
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
        info["planned_portions"] = planned if ledger.planned_portions else 0
        rounds = []
        while True:
            try:
                game.ctx.log("战斗结束，开始定位界域奖励")
                claim = await claim_domain(game, info, ledger)
            except TaskError as error:
                if (not error.details.get("reward_trace") and not getattr(game.ctx, "pending_reward", None)
                        and error.code in {"reward_prompt_lost", "treasure_unreachable", "game_page_not_recognized",
                                           "reward_panel_unknown", "reward_cost_unreadable"}):
                    try:
                        shot = await game.capture_evidence("domain_reward_failed", fresh=False, required=True)
                    except OSError:
                        shot = None
                    if shot:
                        error.details.update(screenshot=shot, screenshot_source="before_domain_exit")
                raise
            rounds.append({**claim, "combat": combat})
            if not info.pop("repeat_started", False):
                break
            info["stamina"] = claim["after"]
            info.pop("confirmed_claim", None)
            ledger.desired_portions = min(2, info["planned_portions"])
            game.ctx.log("已点再次挑战，等待新一轮战斗")
            combat = await fight(game, config.combat)
        return rounds[0] if len(rounds) == 1 else {"rounds": rounds}
    except TaskError as exc:
        if combat is not None:
            exc.details.setdefault("combat", combat)
        if "confirmed_claim" in info:
            exc.details["confirmed_claim"] = info["confirmed_claim"]
        if getattr(game.ctx, "pending_reward", None):
            exc.details["pending_claim"] = game.ctx.pending_reward
            raise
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
        from cloud_nte.game.modules.stamina.task import checklist_stamina

        return await checklist_stamina(game, config)
    ledger = run_ledger(game, config)
    initial_spent, initial_claims = ledger.spent, len(ledger.receipts)
    try:
        result = await _stamina(game, config)
        summary, balance = ledger.summary(config)
        result.message += summary
        result.details.update(balance)
        return result
    except TaskError as exc:
        # Also preserve rewards when a later cultivation read/navigation fails,
        # outside the individual challenge's error handler.
        if ledger.receipts[initial_claims:]:
            exc.details["claims"] = ledger.receipts[initial_claims:]
        exc.details.setdefault("stamina_spent", ledger.spent - initial_spent)
        exc.details.update(ledger.summary(config)[1])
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
    opening_heal_pending = config.combat.revive_by_teleport
    unaffordable = {}
    blocked, relevant, fallbacks = unavailable_targets(game), {}, []
    for _ in range(75):
        read = None
        weekly_priority = (
            None
            if weekly_priority_done
            else regular_weekly_plan(config, datetime.now(timezone.utc))
        )
        if weekly_priority:
            plan = weekly_priority
        elif fallback is None:
            if config.prefer_game_cultivation and not config.use_weekday_plan:
                try:
                    read = await read_cultivation(game)
                except TaskError as error:
                    if error.code not in {"cultivation_unreadable", "cultivation_scan_incomplete", "cultivation_material_unreadable"}:
                        raise
                    read = CultivationRead("unreadable")
                decision, reason = cultivation_decision(config, read)
                if decision == "stop":
                    finish = complete if claims else skip
                    return finish(
                        "培养读取结束，按配置停止",
                        stop_reason=reason, claims=claims, stamina_spent=ledger.spent-initial_spent,
                        plan={"source": "cultivation"},
                    )
                if decision == "list":
                    read = None
            plan = resolve_plan(
                config if read or not config.prefer_game_cultivation else config.model_copy(update={"prefer_game_cultivation": False}),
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
        weekly_targets = [t.target_name for t in plan.targets if t.category == "weekly"]
        if weekly_targets:
            names = "、".join(weekly_targets)
            try:
                weekly_remaining = await read_allowance(game)
            except TaskError as error:
                if error.code != "weekly_allowance_unreadable":
                    raise
                message = f"周本「{names}」次数未读清，已保留体力"
                game.ctx.log(message)
                await game.ensure_map()
                return StepResult("partial" if claims else "skipped", message, False, {
                    **error.details, "claims": claims, "stamina_spent": ledger.spent - initial_spent,
                    "weekly_targets": weekly_targets, "stop_reason": error.code,
                })
            decision = "继续下一目标" if weekly_remaining == 0 or ledger.weekly_claims >= config.weekly.max_rewards else "按计划核对周本"
            game.ctx.log(f"周本「{names}」剩余次数 {weekly_remaining}/3，{decision}")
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
        if not candidates:
            if weekly_priority:
                weekly_priority_done = True
                continue
            if (
                plan.source != "cultivation"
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
        ledger.planned_portions = 0
        ledger.desired_portions = 2
        if plan.source != "cultivation":
            if config.manual_stamina_limit is not None:
                ledger.limit = min(ledger.limit, initial_spent + config.manual_stamina_limit)
            if not plan.automatic_runs:
                ledger.planned_portions = max(1, target.runs - consumed.get(count_key, 0))
                ledger.desired_portions = min(2, ledger.planned_portions)
            elif target.category in NORMAL_DOMAINS | {"hunter"}:
                from cloud_nte.game.modules.stamina.catalog import target_info

                metadata = target_info(target)
                if metadata and metadata["stamina_cost"] > 0:
                    ledger.planned_portions = ledger.portions(metadata["stamina_cost"])
        try:
            if opening_heal_pending and await try_opening_heal(game, target, config, ledger, weekly_remaining):
                opening_heal_pending = False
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
                    "weekly_skipped": list(skipped_weekly.values()),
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
        rounds = result.get("rounds") or [result]
        claims.extend(rounds)
        if target.category == "weekly":
            weekly_remaining = result["remaining"]
        consumed[count_key] = consumed.get(count_key, 0) + sum(int(item.get("portions", 1)) for item in rounds)
        if result.get("stop_reason") == "hunter_respawn_timeout":
            break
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
