"""Account observations and calendar summaries of confirmed operation events."""

import math
import time
from collections import Counter
from datetime import datetime, timedelta
from datetime import time as day_time
from zoneinfo import ZoneInfo

from pydantic import ValidationError
from sqlalchemy import or_, select

from cloud_nte.core.models import OverworldPeriod, Run, RunEvent
from cloud_nte.core.schemas import ResourceObservation
from cloud_nte.orchestration.progress import KINDS, verified_receipt
from cloud_nte.planning.advanced import effective_routine

RESOURCE_LABELS = {
    "stamina": "体力",
    "weekly_remaining": "周本剩余领奖次数",
    "vitality": "都市活力",
    "activity": "每日活跃度",
}
TOTAL_KEYS = (
    "stamina_spent",
    "stamina_claims",
    "weekly_claims",
    "vitality_spent",
    "city_rounds",
    "gifts_sent",
)


def observe_resource(game, resource, value, capacity, source):
    """Publish an already validated read; never infer a refill or perform OCR."""
    ctx = getattr(game, "ctx", None)
    emit = getattr(ctx, "emit", None)
    if not callable(emit):
        return
    reading = ResourceObservation(
        resource=resource, value=value, capacity=capacity, source=source, observed_at=time.time()
    )
    if getattr(ctx, "account_state", None) is not None:
        ctx.account_state[resource] = {**reading.model_dump(), "needs_refresh": False}
    emit({"type": "account_observation", "details": reading.model_dump()})


def game_day(at, config):
    return (
        datetime.fromtimestamp(at, ZoneInfo(config.timezone)) - timedelta(hours=config.refresh_hour)
    ).date()


def day_start(day, config):
    return datetime.combine(
        day, day_time(config.refresh_hour), ZoneInfo(config.timezone)
    ).timestamp()


def witch_claims(db, account, config, *, now=None):
    """Keep submission journals across independent checklists and restarts."""
    now = time.time() if now is None else now
    date = game_day(now, config)
    result = {}
    rows = db.scalars(
        select(RunEvent)
        .join(Run, Run.id == RunEvent.run_id)
        .where(
            Run.account_id == account.id,
            RunEvent.created_at >= day_start(date, config),
            RunEvent.created_at <= now,
            RunEvent.details["step"].as_string() == "witch_divination",
        )
        .order_by(RunEvent.created_at, RunEvent.id)
    )
    for event in rows:
        receipt = event.details
        if receipt.get("account_uid") != account.expected_uid:
            continue
        detail = receipt.get("details", {})
        if detail.get("game_date") != date.isoformat() or detail.get("claim_state") not in {
            "pending",
            "confirmed",
        }:
            continue
        result[f"{date}:{detail.get('choice')}"] = receipt
    return result


def empty_totals():
    return dict.fromkeys(TOTAL_KEYS, 0)


def patrol_round_summary(record, police):
    stops = record.get("visited_legs" if police else "visited")
    visited = len(stops) if isinstance(stops, list) else None
    total = record.get("total_legs") if police else len(record.get("route_points") or []) or None
    if total is None and visited and record.get("finished") == "route":
        total = visited
    last = stops[-1] if stops and isinstance(stops[-1], str) else None
    return {
        "visited": visited, "total": total,
        "last_stop": last.rsplit("->", 1)[-1] if last else None,
        "finished": record.get("finished") or None, "revision": record.get("route_revision"),
    }


def activity_summary(db, account, *, now=None, weeks=8):
    now = time.time() if now is None else now
    config = effective_routine(account)
    today = game_day(now, config)
    monday = today - timedelta(days=today.weekday())
    oldest = monday - timedelta(weeks=weeks - 1)
    days = {oldest + timedelta(days=n): empty_totals() for n in range(weeks * 7)}
    from cloud_nte.game.modules.overworld.overworld_progress import total_drops

    patrol_rows = db.scalars(select(OverworldPeriod).where(
        OverworldPeriod.account_id == account.id, OverworldPeriod.game_uid == account.expected_uid,
        or_(*(OverworldPeriod.period.between(prefix + oldest.isoformat(), prefix + today.isoformat())
              for prefix in ("day:", "v2:")))))
    daily_materials, daily_patrols = {}, {}
    for row in patrol_rows:
        prefix, day_key = row.period.split(":", 1)
        rounds = row.progress.get("rounds", [])
        drops = total_drops(row.progress)
        daily_materials.setdefault(day_key, Counter()).update(drops)
        daily_patrols.setdefault(day_key, {})["v2" if prefix == "v2" else "v1"] = {
            "completed": sum(item.get("finished") == "route" for item in rounds),
            "materials": drops,
            "rounds": [patrol_round_summary(item, prefix == "v2") for item in rounds],
            "unread": sum(len(item.get("unread") or []) for item in rounds),
            "audited_rows": sum(len(item.get("material_audits") or {}) for item in rounds),
        }
    observations, receipts_seen = {}, set()
    weekly_incentives = {}
    # Ordinary logs can expire. These compact events are retained by the controller.
    rows = db.execute(
        select(RunEvent, Run.status)
        .join(Run, Run.id == RunEvent.run_id)
        .where(
            Run.account_id == account.id,
            or_(
                RunEvent.details["account_observation"].as_string().is_not(None),
                RunEvent.details["step"].as_string().in_(tuple(KINDS)),
            ),
        )
        .order_by(RunEvent.created_at, RunEvent.id)
    )
    for event, _ in rows:
        detail = event.details
        if detail.get("account_uid") and detail["account_uid"] != account.expected_uid:
            continue
        raw = detail.get("account_observation")
        if isinstance(raw, dict):
            try:
                read = ResourceObservation.model_validate(raw)
            except ValidationError:
                continue
            if read.observed_at > now:
                continue
            if read.resource == "tycoon_incentive":
                date = game_day(read.observed_at, config)
                first = date - timedelta(days=date.weekday())
                previous = weekly_incentives.get(first)
                if date in days and (previous is None or read.observed_at >= previous["observed_at"]):
                    weekly_incentives[first] = {**read.model_dump(), "run_id": event.run_id}
                continue
            previous = observations.get(read.resource)
            if previous is None or read.observed_at >= previous[0].observed_at:
                observations[read.resource] = (read, event.run_id)
            continue
        step = detail.get("step")
        record = detail.get("details", {})
        kind = KINDS.get(step)
        at = detail.get("recorded_at", event.created_at)
        if (
            not isinstance(at, (int, float))
            or not math.isfinite(at)
            or not day_start(oldest, config) <= at <= now
        ):
            continue
        day = game_day(at, config)
        if (
            day not in days
            or detail.get("status") != "succeeded"
            or detail.get("verified") is not True
        ):
            continue
        if not kind or not verified_receipt(kind, record):
            continue
        identity = detail.get("event_id")
        event_key = (event.run_id, identity if isinstance(identity, str) else event.id)
        if event_key in receipts_seen:
            continue
        receipts_seen.add(event_key)
        if kind == "stamina":
            if (
                min(record["before"], record["after"]) < 0
                or not record["cost"] - 2 <= record["before"] - record["after"] <= record["cost"]
            ):
                continue
            days[day]["stamina_spent"] += record["cost"]
            days[day]["stamina_claims"] += 1
            days[day]["weekly_claims"] += int(step == "weekly_claim")
        elif kind == "city":
            if (
                record.get("zero_vitality_probe")
                or record["before"] - record["after"] != record["cost"]
                or record["after"] < 0
            ):
                continue
            days[day]["vitality_spent"] += record["cost"]
            days[day]["city_rounds"] += 1
        else:
            days[day]["gifts_sent"] += record["count"]
    resources = []
    for key, label in RESOURCE_LABELS.items():
        read, run_id = observations.get(key, (None, None))
        expired = bool(
            read
            and (
                key == "weekly_remaining"
                and read.observed_at < day_start(monday, config)
                or key == "activity"
                and read.observed_at < day_start(today, config)
            )
        )
        resources.append(
            {
                "resource": key,
                "label": label,
                "value": read.value if read and not expired else None,
                "last_value": read.value if read else None,
                "capacity": read.capacity if read else None,
                "observed_at": read.observed_at if read else None,
                "source": read.source if read else None,
                "run_id": run_id,
                "needs_refresh": expired,
                "period_start": day_start(monday if key == "weekly_remaining" else today, config),
            }
        )
    history = []
    for offset in range(weeks):
        first = monday - timedelta(weeks=offset)
        entries = [
            {
                "game_date": (first + timedelta(days=i)).isoformat(),
                "material_drops": daily_materials.get((first + timedelta(days=i)).isoformat(), {}),
                "patrols": daily_patrols.get((first + timedelta(days=i)).isoformat(), {}),
                **days[first + timedelta(days=i)],
            }
            for i in range(7)
        ]
        history.append(
            {
                "week_start": first.isoformat(),
                "tycoon_incentive": weekly_incentives.get(first),
                "starts_at": day_start(first, config),
                "ends_at": day_start(first + timedelta(days=7), config),
                "totals": {key: sum(row[key] for row in entries) for key in TOTAL_KEYS},
                "days": entries,
            }
        )
    return {
        "account_id": account.id,
        "timezone": config.timezone,
        "refresh_hour": config.refresh_hour,
        "as_of": now,
        "game_date": today.isoformat(),
        "next_week_at": day_start(monday + timedelta(days=7), config),
        "resources": resources,
        "weeks": history,
    }

def latest_stamina(db, account):
    from cloud_nte.core.stamina import stamina_recovery_info

    observation = RunEvent.details["account_observation"]
    row = db.scalar(select(observation).join(Run).where(
        Run.account_id == account.id,
        or_(RunEvent.details["account_uid"].as_string().is_(None),
            RunEvent.details["account_uid"].as_string() == account.expected_uid),
        observation["resource"].as_string() == "stamina",
        observation["observed_at"].as_float() <= time.time(),
    ).order_by(observation["observed_at"].as_float().desc(), RunEvent.id.desc()).limit(1))
    if row:
        return stamina_recovery_info(row.get("value"), row.get("capacity"), row.get("observed_at"),
                                     effective_routine(account).timezone)
