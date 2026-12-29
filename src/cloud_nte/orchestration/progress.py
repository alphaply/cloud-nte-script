"""Reconstruct missing run results from committed, verified operation events."""

from collections import Counter
from copy import deepcopy

from sqlalchemy import or_, select

from cloud_nte.core.models import RunEvent
from cloud_nte.core.stamina import stamina_debit_matches
from cloud_nte.planning.plans import MODULE_LABELS

STEP_NAMES = MODULE_LABELS
KINDS = {
    "stamina_claim": "stamina",
    "weekly_claim": "stamina",
    "gift_claim": "gifts",
    "city_round": "city",
}
RECORD_KEYS = {"stamina": "claims", "gifts": "gifts_sent", "city": "city_rounds"}
IDENTITY_FIELDS = {
    "stamina": ("target_name", "before", "after", "cost"),
    "gifts": (
        "character",
        "gift",
        "count",
        "daily_before",
        "daily_after",
        "character_before",
        "character_after",
    ),
    "city": ("stage_name", "before", "after", "cost"),
}


def identity(kind, record):
    return tuple(record.get(field) for field in IDENTITY_FIELDS[kind])


def verified_receipt(kind, record):
    if not isinstance(record, dict):
        return False
    if kind == "gifts":
        count = record.get("count")
        return (
            record.get("verified") is True
            and type(count) is int
            and 1 <= count <= 3
            and all(type(record.get(key)) is int for key in IDENTITY_FIELDS[kind][3:])
            and 0 <= record["daily_after"] < record["daily_before"] <= 10
            and 0 <= record["character_after"] < record["character_before"] <= 3
            and record["daily_before"] - record["daily_after"] == count
            and record["character_before"] - record["character_after"] == count
        )
    if (
        record.get("reward_verified") is not True
        or not all(type(record.get(key)) is int for key in ("before", "after", "cost"))
        or record["cost"] <= 0
    ):
        return False
    if kind == "stamina":
        return stamina_debit_matches(record["before"], record["after"], record["cost"])
    return kind != "city" or record.get("settlement_verified") is True


def represented_receipts(result, steps, kind):
    key = RECORD_KEYS[kind]
    represented = Counter(
        identity(kind, record) for step in steps for record in step.get("details", {}).get(key, [])
    )
    # Exception details may repeat the same receipts already present in steps.
    # Take multiplicities, not a set: two identical receipts can still describe
    # two distinct claims after regeneration during a long run.
    for source in (result, result.get("details", {})):
        represented |= Counter(identity(kind, record) for record in source.get(key, []))
    return represented


def recover_progress(db, run_id, result):
    """Preserve terminal status; restore only omitted snapshots and receipts.

    Input dispatch and unverified results are never promoted to reward claims.
    Existing worker results remain authoritative and are not mutated in place.
    """
    events = list(
        db.scalars(
            select(RunEvent)
            .where(
                RunEvent.run_id == run_id,
                or_(
                    RunEvent.details["step"].as_string().is_not(None),
                    RunEvent.details["runtime_metrics"].as_string().is_not(None),
                    RunEvent.details["combat_summary"].as_string().is_not(None),
                ),
            )
            .order_by(RunEvent.id)
        )
    )
    if not events:
        return result
    output = deepcopy(result)
    metrics = [
        event.details["runtime_metrics"] for event in events if "runtime_metrics" in event.details
    ]
    if metrics:
        output.setdefault("runtime_metrics", deepcopy(metrics[-1]))
    combat = [
        {
            "event_id": event.id,
            "created_at": event.created_at,
            "combat": deepcopy(event.details["combat_summary"]),
        }
        for event in events
        if "combat_summary" in event.details
    ]
    if combat:
        # Performance summaries are evidence of execution, never reward receipts.
        output.setdefault("combat_reports", combat)
    steps = output.get("steps", [])
    existing = {step.get("module_id") or step.get("step"): step for step in steps}
    latest = {}
    for event in events:
        snapshot = event.details
        if snapshot.get("step") in STEP_NAMES and snapshot.get("status") in {
            "succeeded",
            "partial",
            "skipped",
            "failed",
            "waiting_login",
        }:
            latest[snapshot.get("module_id") or snapshot["step"]] = event
    for event in sorted(latest.values(), key=lambda item: item.id):
        snapshot = deepcopy(event.details)
        key = snapshot.get("module_id") or snapshot["step"]
        if key not in existing:
            snapshot.setdefault("name", STEP_NAMES[snapshot["step"]])
            snapshot.setdefault("message", event.message)
            steps.append(snapshot)
        # The worker stamps the receipt at the module boundary, before queuing it.
        target = existing.get(key, snapshot)
        if target.get("status") == snapshot["status"] and snapshot.get("recorded_at") is not None:
            target["finished_at"] = snapshot["recorded_at"]

    counts = {kind: represented_receipts(output, steps, kind) for kind in RECORD_KEYS}
    missing = {kind: [] for kind in RECORD_KEYS}
    for event in events:
        detail = event.details
        kind = KINDS.get(detail.get("step"))
        record = detail.get("details", {})
        if not kind or detail.get("status") != "succeeded" or detail.get("verified") is not True:
            continue
        if not verified_receipt(kind, record):
            continue
        key = identity(kind, record)
        if counts[kind][key]:
            counts[kind][key] -= 1
        else:
            missing[kind].append(deepcopy(record))
    for kind, records in missing.items():
        if not records:
            continue
        details = {RECORD_KEYS[kind]: records}
        if kind == "stamina":
            spent = sum(record["cost"] for record in records)
            details["stamina_spent"] = spent
            name, message = "已确认副本领奖", f"已确认 {len(records)} 次领奖，消耗 {spent} 体力"
        elif kind == "city":
            spent = sum(record["cost"] for record in records)
            details["vitality_spent"] = spent
            name, message = "已确认店长结算", f"已确认 {len(records)} 轮奖励，消耗 {spent} 都市活力"
        else:
            names = "、".join(dict.fromkeys(record["character"] for record in records))
            total = sum(record["count"] for record in records)
            name, message = "已确认羁遇赠礼", f"已确认向 {names} 赠送 {total} 份礼物"
        steps.append(
            {
                "step": f"recovered_{kind}",
                "name": name,
                "status": "succeeded",
                "message": message,
                "verified": True,
                "details": details,
            }
        )
    if steps:
        output["steps"] = steps
    return output
