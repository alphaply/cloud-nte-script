"""Weekly editing over the existing independently queued routine plans."""

import hashlib
import json
from copy import deepcopy
from datetime import datetime
from uuid import NAMESPACE_URL, uuid5
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from pydantic import Field, field_validator, model_validator
from sqlalchemy import select

from cloud_nte.cloud_management import day_receipt
from cloud_nte.models import Account, CloudReceipt, RoutinePlan, Schedule
from cloud_nte.plans import (
    MODULE_FIELDS,
    ModuleInstance,
    ModuleKind,
    PlanInput,
    PlanTiming,
    account_defaults,
    module_config,
    sync_schedules,
)
from cloud_nte.routine import RoutineConfig
from cloud_nte.schemas import ScheduleInput, StrictModel

DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


class WeekSlot(StrictModel):
    id: str = Field(pattern=r"^[a-f0-9]{32}$")
    weekday: int = Field(ge=1, le=7)
    name: str = Field(min_length=1, max_length=80)
    time: str | None = Field(default=None, pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    automatic: bool = False
    enabled: bool = True
    timeout_seconds: int = Field(default=3900, ge=60, le=25200)
    defaults: RoutineConfig
    modules: list[ModuleInstance] = Field(max_length=50)

    def as_plan(self, zone):
        timings = []
        if self.time:
            hour, minute = map(int, self.time.split(":"))
            timings.append(
                PlanTiming(
                    id=self.id,
                    cron=f"{minute} {hour} * * {DAYS[self.weekday - 1]}",
                    timezone=zone,
                    enabled=self.automatic,
                )
            )
        elif self.automatic:
            raise ValueError("定时时段需要运行时间")
        if any(m.weekdays != list(range(1, 8)) for m in self.modules):
            raise ValueError("模块的执行星期由时段决定")
        game_seen = False
        for module in self.modules:
            if module.kind == "cloud_check" and game_seen:
                raise ValueError("云游戏检查应放在游戏内模块之前")
            game_seen |= module.kind != "cloud_check"
        return PlanInput(
            name=self.name,
            weekday=self.weekday,
            enabled=self.enabled,
            timeout_seconds=self.timeout_seconds,
            timings=timings,
            defaults=self.defaults.model_copy(update={"timezone": zone}),
            modules=self.modules,
        )


class WeekEdit(StrictModel):
    revision: str
    timezone: str
    module_defaults: dict[ModuleKind, dict]
    slots: list[WeekSlot]

    @field_validator("timezone")
    @classmethod
    def check_zone(cls, value):
        return ScheduleInput.valid_timezone(value)

    @model_validator(mode="after")
    def validate_contents(self):
        if len({slot.id for slot in self.slots}) != len(self.slots):
            raise ValueError("时段标识重复")
        for kind, params in self.module_defaults.items():
            ModuleInstance(kind=kind, params=params)
        return self


class SlotSource(StrictModel):
    plan_id: str
    timing_id: str | None


class ExtraPlan(StrictModel):
    id: str
    name: str
    manual: bool


class WeekView(WeekEdit):
    base: RoutineConfig
    sources: dict[str, SlotSource]
    more: list[ExtraPlan]
    cloud_checked_today: bool


def effective_params(defaults, module):
    return module_config(defaults, module).model_dump(
        mode="json", include=MODULE_FIELDS.get(module.kind, set())
    )


def weekly_time(cron):
    """Return local wall time and ISO weekdays for a fixed weekly trigger."""
    fields = cron.lower().split()
    if len(fields) != 5 or fields[2:4] != ["*", "*"]:
        return None
    minute, hour, _, _, weekdays = fields
    if not minute.isdigit() or not hour.isdigit() or int(minute) > 59 or int(hour) > 23:
        return None
    numbers = {**{d: i for i, d in enumerate(DAYS)}, **{str(i): i for i in range(7)}}
    result = set()
    for group in weekdays.split(","):
        if group == "*":
            result.update(range(1, 8))
            continue
        ends = group.split("-")
        if len(ends) > 2 or any(end not in numbers for end in ends):
            return None
        first, last = numbers[ends[0]], numbers[ends[-1]]
        if first > last:
            return None
        result.update(range(first + 1, last + 2))
    return f"{int(hour):02}:{int(minute):02}", sorted(result)


def project_plan(plan, body, zone, advanced=frozenset()):
    """Yield a slot and its original timing without changing existing schedules."""
    if body.weekday is not None:
        timing = next(iter(body.timings), None)
        clock = weekly_time(timing.cron)[0] if timing else None
        yield (
            WeekSlot(
                id=plan.id,
                weekday=body.weekday,
                name=body.name,
                time=clock,
                automatic=bool(timing and timing.enabled),
                enabled=body.enabled,
                timeout_seconds=body.timeout_seconds,
                defaults=body.defaults,
                modules=body.modules,
            ),
            timing,
        )
        return
    for timing in body.timings:
        if (plan.id, timing.id) in advanced:
            continue
        parsed = weekly_time(timing.cron)
        if not parsed or timing.timezone != zone or body.defaults.timezone != zone:
            continue
        clock, days = parsed
        for day in days:
            game_weekday = (day - 2) % 7 + 1 if int(clock[:2]) < body.defaults.refresh_hour else day
            modules = [
                ModuleInstance(
                    id=m.id,
                    kind=m.kind,
                    enabled=m.enabled,
                    params=effective_params(body.defaults, m),
                )
                for m in body.modules
                if game_weekday in m.weekdays
            ]
            modules.sort(key=lambda m: m.kind != "cloud_check")
            identity = uuid5(NAMESPACE_URL, f"cloud-nte/{plan.id}/{timing.id}/{day}").hex
            yield (
                WeekSlot(
                    id=identity,
                    weekday=day,
                    name=body.name,
                    time=clock,
                    automatic=timing.enabled,
                    enabled=body.enabled,
                    modules=modules,
                    timeout_seconds=body.timeout_seconds,
                    defaults=body.defaults,
                ),
                timing,
            )


def resolve_slot(account, plan, body, *, slot_id=None, timing_id=None, due=None):
    if body.weekday is not None:
        if slot_id and slot_id != plan.id:
            raise ValueError("时段已变更，请刷新周计划")
        return body
    _, zone, _ = account_defaults(account)
    day = datetime.fromtimestamp(due, ZoneInfo(zone)).isoweekday() if due is not None else None
    for slot, timing in project_plan(plan, body, zone):
        if slot.id == slot_id or (timing and timing.id == timing_id and slot.weekday == day):
            return slot.as_plan(zone)
    if slot_id:
        raise ValueError("时段已变更，请刷新周计划")
    return body


class AccountWeek:
    def __init__(self, db, account):
        self.account = account
        base, self.zone, configured = account_defaults(account)
        self.base = base
        marker = db.get(CloudReceipt, (account.id, day_receipt(account.expected_uid, self.zone)))
        self.cloud_checked = bool(marker and marker.state == "confirmed")
        self.defaults = {
            kind: effective_params(base, ModuleInstance(kind=kind, params=configured.get(kind, {})))
            for kind in MODULE_FIELDS
        }
        self.plans = list(
            db.scalars(
                select(RoutinePlan)
                .where(RoutinePlan.account_id == account.id)
                .order_by(RoutinePlan.created_at, RoutinePlan.id)
            )
        )
        self.slots = {}
        self.sources = {}
        self.timing_ids = {}
        self.more = []
        # Preserve legacy worker options that a weekly wall-time slot cannot express.
        options = db.scalars(
            select(Schedule.params).where(
                Schedule.account_id == account.id, Schedule.task_id == "routine_plan"
            )
        )
        advanced = {
            (p.get("plan_id"), p.get("timing_id"))
            for p in options
            if p.get("allow_paid_time") or p.get("queue_timeout_seconds", 3600) != 3600
        }
        for plan in self.plans:
            body = PlanInput.model_validate(plan.content)
            used = set()
            for slot, timing in project_plan(plan, body, self.zone, advanced):
                self.slots[slot.id] = slot
                self.sources[slot.id] = {
                    "plan_id": plan.id,
                    "timing_id": timing.id if timing else None,
                }
                if timing:
                    used.add(timing.id)
            if body.weekday is None:
                self.timing_ids[plan.id] = used
                if not body.timings or any(t.id not in used for t in body.timings):
                    self.more.append({"id": plan.id, "name": body.name, "manual": not body.timings})
        revision_data = [
            account.routine_config,
            account.week_settings,
            [(p.id, p.revision) for p in self.plans],
        ]
        self.revision = hashlib.sha256(
            json.dumps(revision_data, sort_keys=True).encode()
        ).hexdigest()

    def view(self):
        return {
            "revision": self.revision,
            "timezone": self.zone,
            "module_defaults": self.defaults,
            "base": self.base,
            "slots": list(self.slots.values()),
            "sources": self.sources,
            "more": self.more,
            "cloud_checked_today": self.cloud_checked,
        }

    def check_revision(self, expected):
        if expected != self.revision:
            raise HTTPException(409, "周计划已在其他页面修改，请重新加载后编辑")

    def save(self, db, edit):
        self.check_revision(edit.revision)
        incoming = {s.id: s for s in edit.slots}
        # Keep an untouched historical timing (and its next occurrence) until one of
        # its days is edited. Detach all its days together inside this transaction.
        preserved = set()
        for plan in self.plans:
            legacy_times = self.timing_ids.get(plan.id)
            if legacy_times is None:
                if plan.id not in incoming:
                    plan.content = {**plan.content, "timings": []}
                    sync_schedules(db, plan)
                    db.delete(plan)
                continue
            detached = set()
            for timing_id in legacy_times:
                ids = [
                    key
                    for key, source in self.sources.items()
                    if source["plan_id"] == plan.id and source["timing_id"] == timing_id
                ]
                if self.zone == edit.timezone and all(
                    incoming.get(key) == self.slots[key] for key in ids
                ):
                    preserved.update(ids)
                else:
                    detached.add(timing_id)
            if detached:
                plan.content = {
                    **plan.content,
                    "timings": [t for t in plan.content["timings"] if t["id"] not in detached],
                }
                plan.revision += 1
                sync_schedules(db, plan)
        native = {p.id: p for p in self.plans if p.content.get("weekday") is not None}
        for slot in edit.slots:
            if slot.id in preserved:
                continue
            document = slot.as_plan(edit.timezone)
            old_slot = self.slots.get(slot.id)
            previous = {(m.id, m.kind): m.params for m in old_slot.modules} if old_slot else {}
            for module in document.modules:
                initial = previous.get(
                    (module.id, module.kind), edit.module_defaults.get(module.kind, {})
                )
                module.params = {**initial, **module.params}
                module.params = effective_params(document.defaults, module)
            content = document.model_dump(mode="json")
            plan = native.get(slot.id)
            if plan is None:
                if db.get(RoutinePlan, slot.id) is not None:
                    raise HTTPException(409, "时段标识冲突，请重新加载")
                plan = RoutinePlan(id=slot.id, account_id=self.account.id, content=content)
                db.add(plan)
                db.flush()
            elif plan.content == content:
                continue
            else:
                plan.content = content
                plan.revision += 1
            sync_schedules(db, plan)
        self.account.week_settings = {
            "timezone": edit.timezone,
            "module_defaults": deepcopy(edit.module_defaults),
        }
        db.flush()


def install_week_routes(app):
    def account(db, account_id):
        item = db.get(Account, account_id)
        if not item:
            raise HTTPException(404, "账号不存在")
        return item

    @app.get("/api/v1/accounts/{account_id}/week-plan", response_model=WeekView)
    def get_week(account_id: str):
        with app.state.sessions() as db:
            return AccountWeek(db, account(db, account_id)).view()

    @app.put("/api/v1/accounts/{account_id}/week-plan", response_model=WeekView)
    def put_week(account_id: str, body: WeekEdit):
        with app.state.sessions.begin() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            item = account(db, account_id)
            AccountWeek(db, item).save(db, body)
            return AccountWeek(db, item).view()
