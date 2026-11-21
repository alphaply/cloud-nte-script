"""Forecasts are observation-based hints, never authorization for a claim."""

import time

from sqlalchemy import select

from cloud_nte.core.models import Run, RunEvent
from cloud_nte.planning.plans import module_config
from cloud_nte.planning.routine import RoutineConfig
from cloud_nte.web.account_activity import activity_summary, day_start, game_day


def forecast(db, account, plan, *, now=None):
    from cloud_nte.game.common.navigation import EXP_TARGETS
    from cloud_nte.orchestration.controller import next_occurrence

    now = time.time() if now is None else now
    state = activity_summary(db, account, now=now)
    reading = next(r for r in state["resources"] if r["resource"] == "stamina")
    next_at = min(
        (next_occurrence(t.cron, t.timezone, now) for t in plan.timings if t.enabled), default=now
    )
    available = None
    if reading["value"] is not None:
        elapsed = max(0, next_at - reading["observed_at"])
        available = max(
            reading["value"], min(reading["capacity"], reading["value"] + int(elapsed // 360))
        )
    costs = {}
    for event in db.scalars(
        select(RunEvent)
        .join(Run)
        .where(
            Run.account_id == account.id,
            RunEvent.details["step"].as_string().in_(["stamina_claim", "weekly_claim"]),
        )
        .order_by(RunEvent.id)
    ):
        if event.details.get("account_uid") not in (None, account.expected_uid):
            continue
        detail = event.details.get("details", {})
        if event.details.get("verified") and detail.get("reward_verified"):
            portions = detail.get("portions", 1)
            if isinstance(detail.get("cost"), int) and portions in (1, 2):
                costs[detail.get("target_name")] = detail["cost"] // portions
    modules = []
    for module in plan.modules:
        if not module.enabled or module.kind != "stamina":
            continue
        config = module_config(plan.defaults, module)
        if game_day(next_at, config).isoweekday() not in module.weekdays:
            continue
        if config.prefer_game_cultivation:
            modules.append(
                {
                    "module_id": module.id,
                    "requires_game_read": True,
                    "message": "培养优先，执行时读取缺口并清理可用体力",
                }
            )
            available = None
            continue
        count, possible, spend, unknown = 0, 0, 0, False
        if config.weekly.targets or any(t.category == "weekly" for t in config.default_targets):
            # Weekly allowance and cost must be read before a credible quota forecast.
            available = None
        for target in config.default_targets:
            cost = costs.get(target.target_name or EXP_TARGETS.get(target.category))
            count += target.runs
            if not isinstance(cost, int) or cost <= 0:
                unknown = True
                available = None
                continue
            if available is not None:
                affordable = min(
                    target.runs,
                    max(0, config.stamina_budget - spend) // cost,
                    max(0, int(available - config.stamina_reserve) // cost),
                    max(0, config.manual_stamina_limit - spend) // cost
                    if config.manual_stamina_limit is not None
                    else target.runs,
                )
                possible += affordable
                spend += affordable * cost
                available -= affordable * cost
        modules.append(
            {
                "module_id": module.id,
                "planned_count": count,
                "estimated_count": None if available is None or unknown else possible,
                "estimated_cost": None if unknown or available is None else spend,
                "requires_game_read": unknown or available is None,
                "message": "执行时复核，手动消费或补充可能改变结果",
            }
        )
        if config.clear_remaining:
            available = None
    return {
        "next_at": next_at,
        "observed_at": reading["observed_at"],
        "modules": modules,
        "notice": "首次无记录或目标消耗未知时，在执行中采样；预测不会阻止任务运行",
    }


def statistics_summary(db, account):
    summary = activity_summary(db, account)
    config = RoutineConfig.model_validate(account.routine_config or {})
    today = day_start(game_day(time.time(), config), config)
    cultivation = None
    combats = []
    for event in db.scalars(
        select(RunEvent)
        .join(Run)
        .where(
            Run.account_id == account.id, RunEvent.created_at >= summary["weeks"][-1]["starts_at"]
        )
        .order_by(RunEvent.id)
    ):
        if event.details.get("account_uid") not in (None, account.expected_uid):
            continue
        snapshot = event.details.get("cultivation_snapshot")
        if snapshot and event.created_at >= today:
            cultivation = snapshot
        combat = event.details.get("combat_summary")
        if combat:
            combats.append({"at": event.created_at, "run_id": event.run_id, **combat})
    for week in summary["weeks"]:
        entries = [c for c in combats if week["starts_at"] <= c["at"] < week["ends_at"]]
        successful = [
            c
            for c in entries
            if c.get("cleared") is True
            or c.get("outcome") in {"victory", "succeeded", "success"}
            or c.get("result") in {"victory", "succeeded", "success"}
        ]
        elapsed = [
            c["elapsed_seconds"]
            for c in successful
            if isinstance(c.get("elapsed_seconds"), (int, float))
        ]
        week["combat_count"] = len(entries)
        week["combat_successes"] = len(successful)
        week["average_combat_seconds"] = round(sum(elapsed) / len(elapsed), 1) if elapsed else None
    summary.pop("resources", None)
    summary["cultivation"] = cultivation
    return summary
