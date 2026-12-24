"""Cultivation drains first; explicit chains keep independent per-invocation quotas."""

import random
import time
from datetime import datetime, timezone

from cloud_nte.game.common.results import StepResult
from cloud_nte.game.modules.stamina.budget import StaminaLedger
from cloud_nte.game.modules.stamina.catalog import TARGET_INFO, target_info
from cloud_nte.game.modules.stamina.config import FarmTarget
from cloud_nte.game.modules.stamina.planning import (
    configured_chain,
    cultivation_decision,
    cultivation_order,
    remaining_target,
    weekly_stop,
)
from cloud_nte.runtime.browser import TaskError
from cloud_nte.web.account_activity import game_day


async def checklist_stamina(game, config):
    from cloud_nte.game.modules.stamina.availability import (
        can_skip,
        remember_unavailable,
        target_key,
        unavailable_targets,
    )
    from cloud_nte.game.modules.stamina.cultivation import (
        read_cultivation,
        read_recommended_console,
    )
    from cloud_nte.game.modules.stamina.farming import (
        NORMAL_DOMAINS,
        domain_round,
        try_opening_heal,
    )
    from cloud_nte.game.modules.stamina.hunter import hunter_round, supported
    from cloud_nte.game.modules.stamina.weekly import read_allowance, receipt_week, weekly_round

    ledger = StaminaLedger(config.stamina_budget, config.stamina_reserve)
    ledger.prefer_double_claim = config.prefer_double_claim
    ledger.desired_portions = 2
    game.stamina_ledger = ledger
    claims, material_rows, skipped, targets_used = [], [], [], []
    remaining = None
    allowance_week = None
    stop_reason = "completed"
    cultivation_snapshot = None
    requested = 0
    completed_chain = 0
    phase = "cultivation" if config.prefer_game_cultivation else "configured"
    unaffordable = set()
    opening_heal_pending = config.combat.revive_by_teleport
    weekly_decisions = []
    weekly_skipped = []

    def record_skip(target, detail):
        skipped.append(detail)
        if target.category == "weekly":
            weekly_skipped.append(detail)

    async def allowance():
        nonlocal remaining, allowance_week
        current_week = game_day(time.time(), config).isocalendar()[:2]
        if allowance_week != current_week:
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
        nonlocal remaining, stop_reason, requested, opening_heal_pending
        metadata = target_info(target)
        if not metadata or not metadata["runnable"]:
            record_skip(target, {"target_name": target.target_name, "reason":
                            metadata["status_note"] if metadata else "历史配置目标待核对"})
            return False
        if not ledger.portions(metadata["stamina_cost"]):
            stop_reason = "stamina_or_budget_limit"
            return False
        if target.category == "weekly":
            weekday = game_day(time.time(), config).isoweekday()
            confirmed = (getattr(game.ctx, "account_state", None) or {}).get(
                "weekly_receipts", {}).get(receipt_week(config), 0)
            reason = weekly_stop(config, weekday, None, confirmed, ledger.weekly_claims)
            if reason == "巡礼次数待读取":
                try:
                    reason = weekly_stop(config, weekday, await allowance(), confirmed, ledger.weekly_claims)
                except TaskError as error:
                    if error.code == "weekly_allowance_unreadable":
                        error.details["target_name"] = target.target_name
                    raise
            decision = {"target_name": target.target_name, "remaining": remaining, "reason": reason or "进入周本"}
            weekly_decisions.append(decision)
            count = f"{remaining}/3" if remaining is not None else "未读取"
            game.ctx.log(f"周本「{target.target_name}」剩余次数 {count}，{decision['reason']}")
            if reason:
                # Match preview: exhausted weekly runs have no executable quota.
                if phase == "configured" and remaining == 0 and ledger.planned_portions:
                    decision["skipped_portions"] = ledger.planned_portions
                    requested -= ledger.planned_portions
                record_skip(target, decision)
                return False
        if opening_heal_pending and await try_opening_heal(game, target, config, ledger, remaining):
            opening_heal_pending = False
        if target.category == "weekly":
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
            record_skip(
                target, {"target_name": target.target_name, "reason": "可用体力或预算不足一次领奖"}
            )
            return False
        rounds = result.get("rounds") or [result]
        if result.get("stop_reason"):
            stop_reason = result["stop_reason"]
            unaffordable.add(target_key(target))
        claims.extend(rounds)
        targets_used.extend(target.model_dump() for _ in rounds)
        return True

    async def once(target):
        if target_key(target) in unaffordable or target_key(target) in unavailable_targets(game):
            return False
        try:
            return await execute_target(target)
        except TaskError as error:
            if not can_skip(error):
                raise
            record_skip(target, await remember_unavailable(game, target, error))
            return False

    def outcome():
        partial = bool(requested and completed_chain < requested)
        status = "partial" if partial else "succeeded" if claims else "skipped"
        message = f"配置链路完成 {completed_chain}/{requested} 次；" if requested else ""
        message += f"本轮确认 {len(claims)} 次领奖，消耗 {ledger.spent} 体力"
        if stop_reason == "hunter_respawn_timeout":
            message += "，未确认追猎目标刷新，已停止连刷"
        elif stop_reason == "insufficient_stamina":
            message += "，体力不足已正常结束"
        elif stop_reason == "stamina_or_budget_limit":
            message += "，达到可用体力或预算限制，已正常结束"
        elif not claims and stop_reason == "cultivation_blocked" and skipped:
            reasons = "；".join(
                f"{item['target_name']}（{item['reason']}）"
                for item in skipped
                if item.get("target_name") and item.get("reason")
            )
            if reasons:
                message += f"；培养缺口目标暂不可刷：{reasons}"
        elif stop_reason == "cultivation_console_unreadable":
            message += "；未读到培养计划推荐空幕"
        for item in weekly_skipped:
            if item.get("observed_text") == "追踪" and item["reason"] not in message:
                message += f"。{item['reason']}"
        if config.auto_weekly_first:
            source, explanation = "auto_weekly_first", "周本优先，剩余体力刷随机界域"
        elif config.prefer_game_cultivation:
            source, explanation = "cultivation", "培养优先，再按配置处理剩余体力"
        else:
            source, explanation = "default", "按本轮配置次数执行"
        summary, balance = ledger.summary(config)
        return StepResult(
            status,
            message + summary,
            True,
            {
                "claims": claims,
                "stamina_spent": ledger.spent,
                **balance,
                "materials": material_rows,
                "planned_count": requested or None,
                "completed_count": completed_chain if requested else len(claims),
                "stop_reason": stop_reason,
                "weekly_skipped": weekly_skipped,
                "skipped_targets": skipped,
                "weekly_decisions": weekly_decisions,
                "cultivation_snapshot": cultivation_snapshot,
                "phase": phase,
                "plan": {
                    "source": source,
                    "explanation": explanation,
                    "targets": targets_used,
                    "automatic_runs": config.auto_weekly_first or config.prefer_game_cultivation,
                    "game_date": game_day(time.time(), config).isoformat(),
                },
            },
        )

    async def run_recommended_console():
        nonlocal stop_reason
        try:
            rec = await read_recommended_console(game)
        except TaskError as error:
            if error.code not in {"cultivation_console_unreadable", "game_page_not_recognized"}:
                raise
            shot = error.details.get("screenshot") if isinstance(error.details, dict) else None
            if not shot:
                capture = getattr(game, "capture_evidence", None)
                if callable(capture):
                    try:
                        captured = await capture("cultivation_console_unreadable", required=True)
                    except TypeError:
                        captured = await capture("cultivation_console_unreadable")
                    except Exception:
                        captured = None
                    if isinstance(captured, str) and captured:
                        shot = captured
            emit = getattr(getattr(game, "ctx", None), "emit", None)
            if callable(emit):
                emit_details = {
                    "code": error.code,
                    **{
                        k: error.details[k]
                        for k in ("observed_names", "observed_sources")
                        if isinstance(error.details, dict) and k in error.details
                    },
                    **({"screenshot": shot} if isinstance(shot, str) and shot else {}),
                }
                emit(
                    {
                        "type": "log",
                        "level": "warning",
                        "message": f"未读到培养计划推荐空幕，停止继续刷取（{error}）",
                        "details": emit_details,
                    }
                )
            stop_reason = "cultivation_console_unreadable"
            return
        if cultivation_snapshot is not None:
            cultivation_snapshot["recommended_console"] = rec
            game.ctx.emit({"type": "cultivation_snapshot", "details": cultivation_snapshot})
        console_target = FarmTarget.model_validate(rec["target"])
        ledger.planned_portions = 0
        ledger.desired_portions = 2
        for _ in range(150):
            if not await once(console_target):
                break
        else:
            stop_reason = "round_limit"

    has_fallback_list = bool(
        config.default_targets or config.weekly.targets or config.clear_remaining
    )
    want_console_fallback = config.after_cultivation == "console" or (
        config.after_cultivation == "list" and not has_fallback_list
    )

    try:
        if config.auto_weekly_first:
            phase = "auto_weekly_first"
            if config.manual_stamina_limit is not None:
                ledger.limit = min(ledger.limit, config.manual_stamina_limit)
            for categories, cost in (({"weekly"}, 60), (NORMAL_DOMAINS, 40)):
                pool = [FarmTarget(category=category, target_name=name)
                        for category, rows in TARGET_INFO.items() if category in categories
                        for name, info in rows.items() if info["runnable"]]
                random.shuffle(pool)
                for target in pool:
                    if ledger.limit - ledger.spent < cost:
                        break
                    if target_key(target) in unavailable_targets(game):
                        continue
                    game.ctx.log(f"自动清体力选中「{target.target_name}」")
                    for _ in range(1 + ledger.limit // cost):
                        available = ledger.portions(cost)
                        if not available:
                            break
                        ledger.planned_portions = available if target.category in NORMAL_DOMAINS else 1
                        ledger.desired_portions = min(2, ledger.planned_portions)
                        if not await once(target):
                            break
                    if target_key(target) not in unavailable_targets(game):
                        break
            if ledger.limit - ledger.spent < 40:
                stop_reason = "stamina_or_budget_limit"
            return outcome()

        if config.prefer_game_cultivation:
            for _ in range(150):
                if ledger.spent >= ledger.limit:
                    stop_reason = "stamina_or_budget_limit"
                    return outcome()
                try:
                    read = await read_cultivation(game)
                except TaskError as error:
                    if error.code not in {"cultivation_unreadable", "cultivation_material_unreadable", "cultivation_scan_incomplete"}:
                        raise
                    from cloud_nte.game.modules.stamina.cultivation import CultivationRead

                    read = CultivationRead("unreadable")
                material_rows = read.materials
                cultivation_snapshot = {
                    "state": read.state,
                    "character": getattr(read, "character", None),
                    "materials": read.materials,
                    "observed_at": datetime.now(timezone.utc).timestamp(),
                }
                game.ctx.emit({"type": "cultivation_snapshot", "details": cultivation_snapshot})
                decision, reason = cultivation_decision(config, read)
                if decision != "cultivate":
                    stop_reason = reason
                    if decision == "stop":
                        return outcome()
                    if decision == "console" or (decision == "list" and not has_fallback_list):
                        phase = "console_fallback"
                        await run_recommended_console()
                        return outcome()
                    break
                candidates = []
                for target in cultivation_order(read.targets):
                    if target_key(target) in unaffordable or target_key(
                        target
                    ) in unavailable_targets(game):
                        continue
                    candidates.append(target)
                for target in candidates:
                    if await once(target):
                        break
                else:
                    stop_reason = "cultivation_blocked"
                    if want_console_fallback:
                        phase = "console_fallback"
                        await run_recommended_console()
                        return outcome()
                    if config.after_cultivation == "list" and has_fallback_list:
                        break
                    return outcome()
            else:
                stop_reason = "round_limit"
                return outcome()

        phase = "configured"
        if not config.default_targets and not config.weekly.targets and not config.clear_remaining:
            return outcome()
        if config.manual_stamina_limit is not None:
            ledger.limit = min(ledger.limit, ledger.spent + config.manual_stamina_limit)
        chain = configured_chain(config)
        requested = sum(t.runs for t in chain)
        for target in chain:
            target_done = 0
            while target_done < target.runs:
                ledger.desired_portions = 2 if target.category in NORMAL_DOMAINS and target.runs - target_done >= 2 else 1
                ledger.planned_portions = target.runs - target_done
                before = len(claims)
                if not await once(target):
                    break
                portions = sum(int(item.get("portions") or 1) for item in claims[before:])
                target_done += portions
                completed_chain += min(portions, target.runs - (target_done - portions))

        ledger.planned_portions = 0
        ledger.desired_portions = 2
        extra = remaining_target(config)
        if extra:
            if extra.category == "hunter":
                ledger.planned_portions = ledger.portions(60)
            for _ in range(150):
                if not await once(extra):
                    break
            else:
                stop_reason = "round_limit"
        return outcome()
    except TaskError as error:
        if error.code == "weekly_allowance_unreadable" and "target_name" in error.details and not error.details.get("pending_claim"):
            stop_reason = error.code
            decision = {**error.details, "remaining": None, "reason": "次数未读清，保留体力"}
            weekly_decisions.append(decision)
            game.ctx.emit({"type": "log", "level": "warning", "message":
                f"周本「{decision.get('target_name', '')}」次数未读清，保留体力并继续后续日常", "details": decision})
            await game.ensure_map()
            result = outcome()
            result.status = "partial" if claims else "skipped"
            result.verified = False
            result.message += "，周本次数未读清，已保留体力"
            return result
        error.details.update(ledger.summary(config)[1])
        error.details.update(
            weekly_decisions=weekly_decisions,
            weekly_skipped=weekly_skipped,
            skipped_targets=skipped,
            claims=ledger.receipts,
            stamina_spent=ledger.spent,
            materials=material_rows,
            cultivation_snapshot=cultivation_snapshot,
        )
        raise
