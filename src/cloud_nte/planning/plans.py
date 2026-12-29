"""Validated, independent module instances and their recurring schedules."""

import time
import uuid
from copy import deepcopy
from datetime import datetime
from typing import Literal

from pydantic import Field, model_validator
from sqlalchemy import select

from cloud_nte.core.models import Account, RoutinePlan, Schedule
from cloud_nte.core.schemas import ScheduleInput, StrictModel
from cloud_nte.game.modules.anomaly_chess.config import EXPIRES_AT as CHESS_EXPIRY
from cloud_nte.planning.advanced import (
    DEFAULT_TIMEOUT_MINUTES,
    effective_routine,
    effective_settings,
    merge_fields,
)
from cloud_nte.planning.routine import STEP_LABELS, RoutineConfig

ModuleKind = Literal[
    "cloud_check",
    "mail",
    "redeem",
    "stamina",
    "coffee",
    "furniture",
    "courier",
    "pearls",
    "auction",
    "fountain",
    "gifts",
    "activity_rewards",
    "city_vitality",
    "witch",
    "heist",
    "overworld",
    "overworld_v2",
    "bagel",
    "volleyball",
    "anomaly_chess",
    "trackless_realm",
]
MODULE_LABELS = {
    **STEP_LABELS,
    "cloud_check": "云游戏检查",
    "courier": "物流派遣",
    "coffee": "一咖舍领钱",
    "stamina": "清体力",
    "auction": "即刻落槌竞价",
    "city_vitality": "店长特供 · 清都市活力",
    "witch": "魔女之家",
    "heist": "粉爪大劫案",
    "overworld": "锄大地",
    "overworld_v2": "锄大地 v2（警车版）",
    "bagel": "呗果日常",
    "volleyball": "排球联赛",
    "anomaly_chess": "异象竞逐",
    "trackless_realm": "轨外之境",
}
MODULE_FIELDS = {
    "cloud_check": {"cloud"},
    "stamina": {
        "auto_weekly_first",
        "combat_team_slot",
        "prefer_game_cultivation",
        "prefer_double_claim",
        "default_targets",
        "weekly",
        "stamina_reserve",
        "manual_stamina_limit",
        "stamina_budget",
        "hunter_respawn_timeout_seconds",
        "unavailable_target_policy",
        "after_cultivation",
        "cultivation_fallback",
        "clear_remaining",
        "remaining_target",
    },
    "coffee": {"coffee_wait_seconds"},
    "auction": {"auction"},
    "gifts": {"gifts", "auto_gift_recipients"},
    "city_vitality": {"city"},
    "witch": {"witch"},
    "volleyball": {"volleyball"},
    "bagel": {"bagel"},
    "heist": {"heist"},
    "overworld": {"overworld"},
    "overworld_v2": {"overworld_v2"},
    "anomaly_chess": {"anomaly_chess"},
    "trackless_realm": {"trackless_realm"},
}

PENDING_MODULES: dict[str, str] = {}

# Server-owned deadlines also apply to previously saved plans and queued runs.
MODULE_EXPIRY: dict[ModuleKind, datetime] = {
    "anomaly_chess": CHESS_EXPIRY,
}


def expired_at(kind: ModuleKind) -> datetime | None:
    deadline = MODULE_EXPIRY.get(kind)
    return deadline if deadline and time.time() >= deadline.timestamp() else None


def module_notice(kind: ModuleKind) -> str | None:
    if expired_at(kind):
        return f"「{MODULE_LABELS[kind]}」活动已结束，自动跳过"
    return PENDING_MODULES.get(kind)


class ModuleDefinition(StrictModel):
    kind: ModuleKind
    name: str
    fields: list[str]
    available: bool
    notice: str | None
    requirement: str
    help: dict[str, str]
    expires_at: datetime | None = None


class ModuleCatalog(StrictModel):
    modules: list[ModuleDefinition]
    defaults: RoutineConfig


def account_defaults(account):
    advanced = effective_settings(account)
    base = effective_routine(account, advanced)
    settings = account.week_settings or {}
    return base, base.timezone, settings.get("module_defaults", {})


class ModuleInstance(StrictModel):
    id: str = Field(default_factory=lambda: uuid.uuid4().hex, pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    kind: ModuleKind
    enabled: bool = True
    weekdays: list[int] = Field(default_factory=lambda: list(range(1, 8)), max_length=7)
    params: dict = Field(default_factory=dict)

    @model_validator(mode="after")
    def valid_params(self):
        if len(set(self.weekdays)) != len(self.weekdays) or any(
            day not in range(1, 8) for day in self.weekdays
        ):
            raise ValueError("模块星期必须是互不重复的 1–7")
        if set(self.params) - MODULE_FIELDS.get(self.kind, set()):
            raise ValueError("模块含有不适用的参数")
        RoutineConfig.model_validate(self.params)
        return self


class PlanTiming(StrictModel):
    id: str = Field(default_factory=lambda: uuid.uuid4().hex, pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    cron: str = "0 6 * * *"
    timezone: str = "Asia/Shanghai"
    enabled: bool = False

    @model_validator(mode="after")
    def validate_timing(self):
        ScheduleInput(
            account_id="plan", task_id="routine_plan", cron=self.cron, timezone=self.timezone
        )
        return self


class PlanInput(StrictModel):
    inherit_advanced: bool = False
    inherit_timeout: bool = False
    version: Literal[2] = 2
    weekday: int | None = Field(default=None, ge=1, le=7)
    name: str = Field(min_length=1, max_length=80)
    enabled: bool = True
    timeout_seconds: int = Field(default=DEFAULT_TIMEOUT_MINUTES * 60, ge=60, le=25200)
    defaults: RoutineConfig = Field(default_factory=RoutineConfig)
    modules: list[ModuleInstance] = Field(default_factory=list, max_length=50)
    timings: list[PlanTiming] = Field(default_factory=list, max_length=28)
    expected_revision: int | None = Field(default=None, ge=1, exclude=True)

    @classmethod
    def from_stored(cls, content):
        # Retired entries can still occur in saved schedules and run snapshots.
        modules = current_modules(content.get("modules", []))
        return cls.model_validate({**content, "modules": modules})

    @model_validator(mode="after")
    def unique_instances(self):
        if not self.name.strip():
            raise ValueError("清单名称不能为空")
        for values in (self.modules, self.timings):
            if len({v.id for v in values}) != len(values):
                raise ValueError("清单中实例标识不能重复")
        for module in self.modules:
            if module.enabled and module.kind in PENDING_MODULES:
                raise ValueError(PENDING_MODULES[module.kind])
        enabled_times = [(t.cron, t.timezone) for t in self.timings if t.enabled]
        if len(set(enabled_times)) != len(enabled_times):
            raise ValueError("同一清单不能配置完全相同的启用时间")
        return self


def check_activity_schedule(plan: PlanInput, previous: PlanInput | None = None):
    """Allow retaining/removing historical entries, never creating or rescheduling them."""
    prior = {m.id: m for m in previous.modules} if previous else {}
    original = previous.timings if previous else []
    rescheduled = any(t.enabled and t not in original for t in plan.timings)
    for module in plan.modules:
        if not expired_at(module.kind):
            continue
        old = prior.get(module.id)
        if not old or module.kind != old.kind or (module.enabled and (
            not old.enabled or module.weekdays != old.weekdays
            or (plan.enabled and not previous.enabled)
            or plan.weekday != previous.weekday or rescheduled
        )):
            raise ValueError(f"「{MODULE_LABELS[module.kind]}」活动已结束，不能新增或排班")


def check_manual_plan(plan: PlanInput):
    """A saved plan may still run other modules. Block expired-only retries."""
    enabled = [m for m in plan.modules if m.enabled]
    if enabled and all(expired_at(m.kind) for m in enabled):
        raise ValueError("活动已结束，清单中没有可手动运行的模块")


def current_modules(modules):
    return [m for m in modules if m.get("kind") != "weekly_safes"]


def module_config(defaults, module):
    data = defaults.model_dump() if isinstance(defaults, RoutineConfig) else deepcopy(defaults)
    data = merge_fields(data, module.params)
    data.update(execution_style="checklist", use_weekday_plan=False)
    return RoutineConfig.model_validate(data)


def effective_timeout_seconds(plan: PlanInput, configured: int, weekday: int) -> int:
    """Include explicit play-time goals, not safety caps on other modules."""
    minutes = 0
    for module in plan.modules:
        if not module.enabled or module.kind not in {"auction", "volleyball"}:
            continue
        if plan.weekday is None and weekday not in module.weekdays:
            continue
        config = module_config(plan.defaults, module)
        if module.kind == "auction" and config.auction.run_by == "time":
            minutes += config.auction.minutes
        if (module.kind == "volleyball" and config.volleyball.mode == "challenge"
                and config.volleyball.limit == "minutes"):
            minutes += config.volleyball.minutes
    return max(configured, (minutes + 30) * 60) if minutes else configured


def run_once_plan(account, modules, timeout_seconds):
    defaults, zone, common = account_defaults(account)
    defaults = defaults.model_copy(update={"timezone": zone})
    instances = []
    for data in modules:
        module = ModuleInstance.model_validate(data)
        if expired_at(module.kind):
            raise ValueError(f"「{MODULE_LABELS[module.kind]}」活动已结束，无法临时运行")
        params = merge_fields(common.get(module.kind, {}), module.params)
        module = module.model_copy(update={"params": params})
        effective = module_config(defaults, module).model_dump(
            mode="json", include=MODULE_FIELDS.get(module.kind, set())
        )
        instances.append(module.model_copy(update={"params": effective}))
    instances.sort(key=lambda module: module.kind != "cloud_check")
    return PlanInput(name="临时编排", defaults=defaults, modules=instances,
                     timeout_seconds=timeout_seconds)


def plan_view(plan, account=None):
    body = PlanInput.from_stored(plan.content)
    if account is not None:
        from cloud_nte.planning.advanced import effective_plan
        body = effective_plan(account, body)
    return {
        "id": plan.id,
        "account_id": plan.account_id,
        "revision": plan.revision,
        "is_default": plan.is_default,
        **body.model_dump(mode="json"),
    }


def sync_schedules(db, plan):
    from cloud_nte.orchestration.controller import next_occurrence

    body = PlanInput.from_stored(plan.content)
    existing = {
        s.params.get("timing_id"): s
        for s in db.scalars(
            select(Schedule).where(
                Schedule.account_id == plan.account_id, Schedule.task_id == "routine_plan"
            )
        )
        if s.params.get("plan_id") == plan.id
    }
    keep = set()
    for timing in body.timings:
        schedule = existing.get(timing.id)
        enabled = body.enabled and timing.enabled
        if schedule is None:
            schedule = Schedule(
                account_id=plan.account_id,
                task_id="routine_plan",
                params={"plan_id": plan.id, "timing_id": timing.id},
            )
            db.add(schedule)
        changed = (
            schedule.cron != timing.cron
            or schedule.timezone != timing.timezone
            or schedule.enabled != enabled
        )
        schedule.cron, schedule.timezone, schedule.enabled = timing.cron, timing.timezone, enabled
        schedule.params = {**schedule.params, "timeout_seconds": body.timeout_seconds}
        if changed:
            schedule.next_run_at = (
                next_occurrence(timing.cron, timing.timezone, time.time()) if enabled else None
            )
        keep.add(timing.id)
    for identity, schedule in existing.items():
        if identity not in keep:
            db.delete(schedule)


def legacy_modules(config, *, only=None):
    """Preserve explicit weekday quotas and rest days without a hidden weekday editor."""
    modules = []
    for kind in [only] if only else config.steps:
        if kind == "stamina" and config.use_weekday_plan:
            for day in range(1, 8):
                targets = config.weekday_targets.get(day, config.default_targets)
                modules.append(
                    ModuleInstance(
                        kind=kind,
                        weekdays=[day],
                        params={
                            "prefer_game_cultivation": False,
                            "default_targets": [t.model_dump() for t in targets],
                            "weekly": {**config.weekly.model_dump(), "targets": []},
                            "clear_remaining": False,
                        },
                    )
                )
        else:
            params = {}
            if kind == "stamina" and not config.prefer_game_cultivation and config.default_targets:
                params = {
                    "clear_remaining": True,
                    "remaining_target": config.default_targets[0].model_dump(),
                }
            modules.append(ModuleInstance(kind=kind, params=params))
    return modules


def ensure_default_plan(db, account):
    existing = db.scalar(
        select(RoutinePlan).where(
            RoutinePlan.account_id == account.id, RoutinePlan.is_default.is_(True)
        )
    )
    if existing:
        return existing
    config = RoutineConfig.model_validate(account.routine_config or {})
    # Keep the old document as an upgrade backup; live runs carry their own snapshot.
    modules = legacy_modules(config)
    body = PlanInput(name="默认日常", defaults=config, modules=modules, inherit_advanced=True, inherit_timeout=True)
    plan = RoutinePlan(account_id=account.id, is_default=True, content=body.model_dump(mode="json"))
    db.add(plan)
    db.flush()
    return plan


def migrate_plans(db):
    kinds = {
        "daily_routine": None,
        "stamina_farm": "stamina",
        "weekly_boss": "stamina",
        "city_vitality": "city_vitality",
    }
    for account in db.scalars(select(Account)):
        plan = ensure_default_plan(db, account)
        config = RoutineConfig.model_validate(account.routine_config or {})
        legacy = select(Schedule).where(Schedule.account_id == account.id, Schedule.task_id.in_(kinds))
        for schedule in list(db.scalars(legacy)):
            target = plan
            if kinds[schedule.task_id]:
                kind = kinds[schedule.task_id]
                migrated = legacy_modules(config, only=kind)
                if schedule.task_id == "weekly_boss":
                    migrated = [
                        ModuleInstance(
                            kind="stamina",
                            params={
                                "prefer_game_cultivation": False,
                                "default_targets": [],
                                "clear_remaining": False,
                                "cultivation_fallback": "keep",
                            },
                        )
                    ]
                target = RoutinePlan(
                    account_id=account.id,
                    content=PlanInput(
                        name=MODULE_LABELS[kind], defaults=config, modules=migrated
                    ).model_dump(mode="json"),
                )
                db.add(target)
                db.flush()
            elif (("timeout_seconds" in schedule.params and schedule.params["timeout_seconds"]
                   != plan.content.get("timeout_seconds", DEFAULT_TIMEOUT_MINUTES * 60))
                  or len(plan.content["timings"]) >= 28 or any(
                t["enabled"] and schedule.enabled and (t["cron"], t["timezone"]) == (schedule.cron, schedule.timezone)
                for t in plan.content["timings"]
            )):
                target = RoutinePlan(account_id=account.id, content={**plan.content, "timings": []})
                db.add(target)
                db.flush()
            if "timeout_seconds" in schedule.params:
                target.content = {**target.content, "inherit_timeout": False, "timeout_seconds": schedule.params["timeout_seconds"]}
            timing = PlanTiming(
                id=schedule.id,
                cron=schedule.cron,
                timezone=schedule.timezone,
                enabled=schedule.enabled,
            )
            target.content = {
                **target.content,
                "timings": [*target.content["timings"], timing.model_dump()],
            }
            target.revision += 1
            schedule.task_id = "routine_plan"
            schedule.params = {**schedule.params, "plan_id": target.id, "timing_id": timing.id}


def preset(name, defaults=None):
    config = RoutineConfig.model_validate(defaults or {})
    if name == "saturday":
        kinds, title, cron = ["pearls"], "周六收菜", "0 6 * * sat"
    elif name == "evening":
        kinds, title, cron = ["stamina", "activity_rewards"], "晚间清体力", "0 20 * * *"
    else:
        kinds = [
            "mail",
            "coffee",
            "courier",
            "fountain",
            "gifts",
            "furniture",
            "witch",
            "stamina",
            "activity_rewards",
        ]
        title, cron = "早间日常", "0 6 * * *"
    return PlanInput(
        name=title,
        defaults=config,
        modules=[ModuleInstance(kind=k) for k in kinds],
        timings=[PlanTiming(cron=cron, timezone=config.timezone)],
    )
