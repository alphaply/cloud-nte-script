"""Forecasts are observation-based hints, never authorization for a claim."""

import time

from sqlalchemy import or_, select

from cloud_nte.core.models import BagelDay, Run, RunEvent
from cloud_nte.planning.advanced import effective_routine
from cloud_nte.planning.plans import MODULE_LABELS, module_config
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
        if config.auto_weekly_first or config.prefer_game_cultivation:
            modules.append(
                {
                    "module_id": module.id,
                    "requires_game_read": True,
                    "message": "运行时核对周本次数，优先周本，余量刷随机界域" if config.auto_weekly_first else "培养优先，执行时读取缺口并清理可用体力",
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


def module_activity(db, account, summary, config):
    from cloud_nte.game.modules.bagel.bagel_progress import confirmed_bagel_counts

    days = {day["game_date"]: day for week in summary["weeks"] for day in week["days"]}
    for day in days.values():
        day.update(modules={}, bagel=None)
    for row in db.scalars(select(BagelDay).where(
        BagelDay.account_id == account.id, BagelDay.game_uid == account.expected_uid,
        BagelDay.game_date.between(min(days), summary["game_date"]),
    )):
        days[row.game_date]["bagel"] = confirmed_bagel_counts(row.progress)

    # Only project final step headers and verified counters. Police step details
    # can contain hours of accumulated driving telemetry.
    event = RunEvent.details
    metrics = {
        "pearls": ("pearls_claimed",), "coffee": ("observed_pending",),
        "auction": ("matches", "won_matches", "red_acquired", "spent", "net_income", "cash_change", "inventory_value"),
        "courier": ("dispatched", "settled_visible"),
        "volleyball": ("matches",), "activity_rewards": ("reward_batches",),
        "anomaly_chess": ("matches", "wins", "rounds", "stage_reached"),
        "trackless_realm": ("stations_cleared",),
    }
    fields = list(dict.fromkeys(name for names in metrics.values() for name in names))
    rows = db.execute(select(
        RunEvent.run_id, RunEvent.created_at, event["recorded_at"].as_float(),
        event["index"].as_integer(), event["step"].as_string(), event["module_id"].as_string(),
        event["status"].as_string(), event["verified"].as_boolean(),
        event["details"]["game_day"].as_string(), event["details"]["route_revision"].as_string(),
        event["details"]["total_legs"].as_integer(),
        *(event["details"][key].as_integer() for key in fields),
    ).join(Run).where(
        Run.account_id == account.id, RunEvent.created_at >= summary["weeks"][-1]["starts_at"],
        event["index"].as_integer().is_not(None), event["status"].as_string().is_not(None),
        or_(event["account_uid"].as_string() == account.expected_uid,
            event["account_uid"].as_string().is_(None)),
    ).order_by(RunEvent.id))
    seen = set()
    settled_auctions = set()
    for run_id, created, recorded, index, kind, module_id, status, verified, patrol_date, revision, total_legs, *values in rows:
        key = (run_id, index, module_id or kind)
        if kind not in MODULE_LABELS or key in seen:
            continue
        when = recorded if isinstance(recorded, (float, int)) else created
        day = days.get(game_day(when, config).isoformat()) if when <= summary["as_of"] else None
        if day is None:
            continue
        # Older journals stored the route length only in the final module receipt.
        if kind == "overworld_v2" and revision and type(total_legs) is int and total_legs > 0:
            patrol_day = days.get(patrol_date or day["game_date"], {})
            for record in patrol_day.get("patrols", {}).get("v2", {}).get("rounds", []):
                if record["total"] is None and record["revision"] == revision:
                    record["total"] = total_legs
        seen.add(key)
        item = day["modules"].setdefault(kind, {"name": MODULE_LABELS[kind], "outcomes": {}, "confirmed": {}})
        counts = item["outcomes"]
        counts[status] = counts.get(status, 0) + 1
        if status == "succeeded" and verified:
            if kind == "auction":
                # The auction step aggregates all its matches. Do not count a restored receipt twice.
                if run_id in settled_auctions:
                    continue
                settled_auctions.add(run_id)
            confirmed = item["confirmed"]
            for name, value in zip(fields, values):
                signed = kind == "auction" and name in {"net_income", "cash_change"}
                if name in metrics.get(kind, ()) and type(value) is int and (signed or value > 0):
                    previous = confirmed.get(name, 0)
                    confirmed[name] = max(previous, value) if name == "stage_reached" else previous + value


def statistics_summary(db, account):
    summary = activity_summary(db, account)
    config = effective_routine(account)
    module_activity(db, account, summary, config)
    today = day_start(game_day(time.time(), config), config)
    cultivation = None
    combats = []
    for event in db.scalars(
        select(RunEvent)
        .join(Run)
        .where(
            Run.account_id == account.id, RunEvent.created_at >= summary["weeks"][-1]["starts_at"],
            or_(RunEvent.details["cultivation_snapshot"].as_string().is_not(None),
                RunEvent.details["combat_summary"].as_string().is_not(None)),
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
