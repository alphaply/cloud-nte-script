"""Draft preview uses the same cultivation decision and catalogue as the runner."""

import time
from types import SimpleNamespace

from cloud_nte.core.stamina import stamina_recovery_info
from cloud_nte.game.modules.stamina.catalog import production_target, target_info
from cloud_nte.game.modules.stamina.config import FarmTarget
from cloud_nte.web.account_activity import game_day


def configured_chain(config):
    weekly = [
        FarmTarget(category="weekly", target_name=name, runs=config.weekly.max_rewards)
        for name in config.weekly.targets
    ]
    return [*weekly, *config.default_targets]


def remaining_target(config):
    if not config.clear_remaining:
        return None
    return config.remaining_target or (config.default_targets[-1] if config.default_targets else None)


def cultivation_order(targets):
    return sorted(targets, key=lambda target: {"weekly": 0, "console": 2}.get(target.category, 1))


def weekly_stop(config, weekday, remaining, confirmed, run_claims=0):
    if weekday not in config.weekly.weekdays or weekday < config.weekly.start_weekday:
        return "今天未安排巡礼"
    if confirmed >= config.weekly.weekly_limit or run_claims >= config.weekly.max_rewards:
        return "已达配置的巡礼上限"
    if remaining is None:
        return "巡礼次数待读取"
    if remaining <= 0:
        return "本周巡礼次数已用完"
    return None


def configured_budget(config, spent=0):
    """The list cap starts after any cultivation spending, within the total ceiling."""
    limit = config.manual_stamina_limit
    return config.stamina_budget if limit is None else min(config.stamina_budget, spent + limit)


def total_budget(config):
    if config.prefer_game_cultivation and not config.auto_weekly_first:
        return config.stamina_budget
    return configured_budget(config)


def preview(config, snapshot, *, resources=None, confirmed_weekly=0, now=None, weekday=None):
    now = time.time() if now is None else now
    result = _preview(config, snapshot, resources=resources, confirmed_weekly=confirmed_weekly,
                      now=now, weekday=weekday)
    reading = result["resources"].get("stamina") or {}
    balance = reading.get("value")
    if balance is not None:
        limit = total_budget(config)
        ceiling = min(limit, max(0, balance - config.stamina_reserve))
        uncertain = bool(config.auto_weekly_first or config.prefer_game_cultivation
                         or config.clear_remaining or result.get("weekly_pending"))
        spent = ceiling if uncertain else sum(item["cost"] or 0 for item in result["items"])
        result["estimate"] = {
            "upper_bound": uncertain,
            "spent": spent,
            "remaining": stamina_recovery_info(balance - spent, reading.get("capacity"), now, config.timezone),
        }
    return result


def _preview(config, snapshot, *, resources, confirmed_weekly, now, weekday):
    resources = resources or {}
    weekday = weekday or game_day(now, config).isoweekday()
    context = {"weekday": weekday, "confirmed_weekly": confirmed_weekly}
    weekly_observed = resources.get("weekly_remaining", {}).get("value")
    if config.auto_weekly_first:
        budget = configured_budget(config)
        reason = weekly_stop(config, weekday, weekly_observed, confirmed_weekly)
        return {**context, "snapshot": snapshot, "decision": "auto_weekly_first", "items": [], "resources": resources,
                "current": reason or "按巡礼星期和上限检查本周剩余次数，有次数时优先挑战随机周本",
                "weekly_pending": reason == "巡礼次数待读取",
                "next": "剩余体力用于随机界域，执行时记录选中的关卡",
                "stop": f"本次上限 {budget}，至少保留 {config.stamina_reserve} 体力"}
    materials = (snapshot or {}).get("materials", [])
    read = SimpleNamespace(state=(snapshot or {}).get("state", "unreadable"),
                           materials=materials, targets=[], blocked=[])
    decision, reason = cultivation_decision(config, read) if config.prefer_game_cultivation else ("list", "fixed")
    balance = resources.get("stamina", {}).get("value")
    budget = configured_budget(config)
    if balance is not None:
        budget = min(budget, max(0, balance - config.stamina_reserve))
    items = []
    planned_weekly = 0
    weekly_pending = False
    if not config.prefer_game_cultivation or config.after_cultivation == "list":
        for target in configured_chain(config):
            info = target_info(target)
            unit = info["stamina_cost"] if info else None
            status = None
            count = 0
            if weekly_pending:
                status = "待前面的巡礼次数确认后再估算"
            elif not info or not info["runnable"]:
                status = info["status_note"] if info else "历史配置，目标待核对"
            elif target.category == "weekly":
                remaining = (max(0, weekly_observed - planned_weekly)
                             if weekly_observed is not None else None)
                status = weekly_stop(config, weekday, remaining,
                                     confirmed_weekly + planned_weekly, planned_weekly)
                # Unknown allowance blocks the rest of the chain. Zero permits other targets.
                weekly_pending = status == "巡礼次数待读取"
                if status is None:
                    count = min(target.runs, budget // unit, remaining,
                                config.weekly.weekly_limit - confirmed_weekly - planned_weekly,
                                config.weekly.max_rewards - planned_weekly)
                    planned_weekly += count
            else:
                count = min(target.runs, budget // unit)
            if count < target.runs and status is None:
                status = "部分份数受剩余额度限制" if count else "可用体力或预算不足"
            cost = count * unit if unit is not None else None
            budget -= cost or 0
            items.append({
                "name": info["name"] if info else target.target_name or f"列表第 {target.stage} 项",
                "icon": info["icon"] if info else target.category,
                "portions": target.runs, "planned_portions": count,
                "unit_cost": unit, "cost": cost, "status": status, "pending": weekly_pending,
                "materials": info["materials"] if info else [],
            })
    reasons = {"cultivation_satisfied": "培养缺口已满足", "cultivation_unset": "未设置培养目标",
               "cultivation_unreadable": "培养缺口待读取", "cultivation_deficit": "仍有材料缺口",
               "cultivation_blocked": "培养缺口的获取途径暂不可用"}
    has_fallback_list = bool(configured_chain(config) or remaining_target(config))
    use_console_fallback = config.prefer_game_cultivation and (
        config.after_cultivation == "console"
        or (config.after_cultivation == "list" and not has_fallback_list)
    )
    current = reasons.get(reason, "按清单顺序执行")
    if not snapshot and config.prefer_game_cultivation:
        current = "执行时先读取游戏内培养目标"
    elif decision == "console" or (decision == "list" and use_console_fallback):
        rec_name = ((snapshot or {}).get("recommended_console") or {}).get("target", {}).get("target_name")
        current = f"{reasons.get(reason, '培养完成')} · {rec_name or '培养推荐空幕'}"
        decision = "console"
    elif decision == "list":
        first = next((item["name"] for item in items if item["planned_portions"]), None)
        current += " · " + (first or ("需核对巡礼次数" if weekly_pending else "当前无预计可执行目标"))
    elif decision == "cultivate":
        targets = cultivation_order(
            FarmTarget.model_validate(row["source"]) for row in materials if row.get("source")
        )
        first = next((target_info(target) for target in targets if production_target(target)), None)
        if first is None:
            if use_console_fallback:
                current = "培养缺口暂不可刷 · 改刷培养推荐空幕"
                decision = "console"
            elif config.after_cultivation == "list" and has_fallback_list:
                first_item = next((item["name"] for item in items if item["planned_portions"]), None)
                current = f"培养缺口暂不可刷 · {first_item or '执行后备清单'}"
                decision = "list"
            else:
                current = reasons["cultivation_blocked"]
                decision = "stop"
        else:
            current += " · " + first["name"]
    if config.prefer_game_cultivation:
        if config.after_cultivation == "console":
            next_step = "培养满足或无缺口时，自动刷取培养计划推荐空幕"
        elif config.after_cultivation == "list" and not has_fallback_list:
            next_step = "后备清单未设置，培养满足或无缺口时将自动刷取培养计划推荐空幕"
        elif config.after_cultivation == "list":
            next_step = "按顺序执行后备清单"
        else:
            next_step = "培养满足或读不到缺口时停止"
    else:
        next_step = "按优先级完成各项目标份数"
    if extra := remaining_target(config):
        if not config.prefer_game_cultivation or config.after_cultivation == "list":
            next_step += "，随后按剩余额度执行" + (extra.target_name or "已配置目标")
    if balance is None:
        next_step += "。实际份数取决于开跑时可用体力"
    return {**context, "weekly_pending": weekly_pending,
            "snapshot": snapshot, "decision": decision, "current": current, "next": next_step,
            "items": items, "resources": resources,
            "stop": f"本次上限 {total_budget(config)}，至少保留 {config.stamina_reserve} 体力。无可执行项目或领奖结果待核对时停止"}


def cultivation_decision(config, read):
    if read.state == "unreadable":
        reason = "cultivation_unreadable"
    elif read.state == "empty":
        reason = "cultivation_unset"
    elif read.targets or read.blocked or read.materials:
        return "cultivate", "cultivation_deficit"
    elif read.state == "configured":
        reason = "cultivation_satisfied"
    else:
        reason = "cultivation_unreadable"
    fallback = {"console": "console", "list": "list"}.get(config.after_cultivation, "stop")
    return fallback, reason
