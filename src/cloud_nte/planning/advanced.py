"""Resolve strategy defaults without rewriting historical routines or run snapshots."""

from copy import deepcopy
from typing import Generic, Literal, TypeVar

from pydantic import ConfigDict, Field, field_validator, model_validator
from sqlalchemy.orm import object_session

from cloud_nte.core.models import AppPreference
from cloud_nte.core.schemas import ScheduleInput, StrictModel
from cloud_nte.planning.routine import CombatConfig, RoutineConfig

DEFAULT_TIMEOUT_MINUTES = 120


class SettingsGroup(StrictModel):
    model_config = ConfigDict(strict=True, allow_inf_nan=False)


class Execution(SettingsGroup):
    default_timeout_minutes: int = Field(DEFAULT_TIMEOUT_MINUTES, ge=1, le=420)
    continue_on_step_failure: bool = False
    refresh_hour: int = Field(4, ge=0, le=23)
    timezone: str = "Asia/Shanghai"

    @field_validator("timezone")
    @classmethod
    def zone(cls, value):
        return ScheduleInput.valid_timezone(value)


class Combat(CombatConfig, SettingsGroup):
    pass


class Stamina(SettingsGroup):
    hunter_respawn_timeout_seconds: int = Field(35, ge=10, le=120)
    weekly_mode: Literal["solo", "matchmaking"] = "solo"
    matchmaking_timeout_seconds: int = Field(120, ge=15, le=600)
    unavailable_target_policy: Literal["configured_fallback", "skip"] = "configured_fallback"


class Driving(SettingsGroup):
    max_pickup_retries: int = Field(2, ge=0, le=2)
    target_camp_hour: int = Field(10, ge=0, le=23)
    cruise_throttle_sec: float = Field(0.28, ge=0.05, le=2)
    cruise_coast_sec: float = Field(0.22, ge=0.05, le=2)
    max_stuck_retries: int = Field(5, ge=1, le=10)
    field_member_slot: int | None = Field(None, ge=1, le=4)


class Misc(SettingsGroup):
    coffee_wait_seconds: int = Field(30, ge=8, le=180)
    overworld_max_minutes: int = Field(60, ge=1, le=240)


class Advanced(StrictModel):
    execution: Execution = Field(default_factory=Execution)
    combat: Combat = Field(default_factory=Combat)
    stamina: Stamina = Field(default_factory=Stamina)
    overworld_v2: Driving = Field(default_factory=Driving)
    misc: Misc = Field(default_factory=Misc)

    def routine_fields(self):
        return {
            **self.execution.model_dump(exclude={"default_timeout_minutes"}),
            "combat": self.combat.model_dump(),
            "hunter_respawn_timeout_seconds": self.stamina.hunter_respawn_timeout_seconds,
            "unavailable_target_policy": self.stamina.unavailable_target_policy,
            "weekly": {
                "mode": self.stamina.weekly_mode,
                "matchmaking_timeout_seconds": self.stamina.matchmaking_timeout_seconds,
            },
            "overworld_v2": self.overworld_v2.model_dump(),
            "overworld": {"max_minutes": self.misc.overworld_max_minutes},
            "coffee_wait_seconds": self.misc.coffee_wait_seconds,
        }


T = TypeVar("T", bound=SettingsGroup)


class Override(StrictModel, Generic[T]):
    mode: Literal["inherit", "custom"] = "inherit"
    values: T | None = None

    @model_validator(mode="after")
    def check_values(self):
        if self.mode == "custom" and self.values is None:
            raise ValueError("独立覆盖需要提供参数")
        if self.mode == "inherit":
            self.values = None
        return self


class Overrides(StrictModel):
    execution: Override[Execution] = Field(default_factory=Override[Execution])
    combat: Override[Combat] = Field(default_factory=Override[Combat])
    stamina: Override[Stamina] = Field(default_factory=Override[Stamina])
    overworld_v2: Override[Driving] = Field(default_factory=Override[Driving])
    misc: Override[Misc] = Field(default_factory=Override[Misc])

    def document(self):
        return {
            key: {
                "mode": group.mode,
                **(
                    {"values": group.values.model_dump(mode="json", exclude_unset=True)}
                    if group.values
                    else {}
                ),
            }
            for key, group in self
        }


def global_defaults(db):
    row = db.get(AppPreference, "advanced_defaults") if db else None
    return Advanced.model_validate(row.value if row else {})


def overrides(account):
    settings = account.week_settings or {}
    if "advanced_override" in settings:
        return Overrides.model_validate(settings["advanced_override"])
    # Old account forms serialized all fields. Preserve their game clock and
    # customized strategies, without pinning untouched modules to their old values.
    raw = account.routine_config or {}
    old = RoutineConfig.model_validate(raw)
    base = RoutineConfig()
    legacy = {}
    clock = {
        k: getattr(old, k)
        for k in ("refresh_hour", "continue_on_step_failure", "timezone")
        if k in raw
    }
    if "timezone" in settings and not settings.get("inherit_timezone"):
        clock["timezone"] = settings["timezone"]
    if clock:
        legacy["execution"] = clock
    if old.combat != base.combat:
        legacy["combat"] = old.combat.model_dump()
    legacy["overworld_v2"] = old.overworld_v2.model_dump(
        include=set(Driving.model_fields), exclude_defaults=True
    )
    legacy["misc"] = Misc(
        coffee_wait_seconds=old.coffee_wait_seconds, overworld_max_minutes=old.overworld.max_minutes
    ).model_dump(exclude_defaults=True)
    legacy["stamina"] = Stamina(
        weekly_mode=old.weekly.mode,
        matchmaking_timeout_seconds=old.weekly.matchmaking_timeout_seconds,
        hunter_respawn_timeout_seconds=old.hunter_respawn_timeout_seconds,
        unavailable_target_policy=old.unavailable_target_policy,
    ).model_dump(exclude_defaults=True)
    return Overrides.model_validate(
        {k: {"mode": "custom", "values": v} for k, v in legacy.items() if v}
    )


def effective_settings(account, defaults=None):
    defaults = defaults or global_defaults(
        object_session(account) if hasattr(account, "_sa_instance_state") else None
    )
    data = defaults.model_dump()
    for key, group in overrides(account):
        if group.values:
            data[key].update(group.values.model_dump(exclude_unset=True))
    return Advanced.model_validate(data)


def merge_fields(base, updates):
    """Merge one level within module configs. Lists and profile packs replace atomically."""
    result = deepcopy(base)
    for key, value in updates.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            if key == "trackless_realm" and "route" in value and value["route"] != result[key].get("route", "limited"):
                # A new route has a different ticket cap, season and supply inventory.
                # Never inherit an unrelated route's spend/replace consent.
                result[key] = deepcopy(value)
                continue
            result[key] = {**result[key], **value}
        else:
            result[key] = value
    return result


def unpin(params, old):
    """Strip materialized advanced defaults, retaining explicit differences."""
    result = deepcopy(params)
    for key, value in old.items():
        if key not in result:
            continue
        if isinstance(value, dict):
            result[key] = {k: v for k, v in result[key].items() if k not in value or v != value[k]}
        elif result[key] == value:
            del result[key]
    return result


def effective_routine(account, advanced=None):
    fields = (advanced or effective_settings(account)).routine_fields()
    return RoutineConfig.model_validate(merge_fields(account.routine_config or {}, fields))


def effective_plan(account, body, advanced=None):
    """Only new inheriting slots rebase. Legacy slots keep saved worker options."""
    advanced = advanced or effective_settings(account)
    if not body.inherit_advanced:
        if body.inherit_timeout:
            return body.model_copy(
                update={"timeout_seconds": advanced.execution.default_timeout_minutes * 60}
            )
        return body
    old = body.defaults.model_dump()
    fields = advanced.routine_fields()
    baseline = {
        k: ({name: old[k][name] for name in v} if isinstance(v, dict) else old[k])
        for k, v in fields.items()
    }
    defaults = RoutineConfig.model_validate(merge_fields(old, fields))
    from cloud_nte.planning.plans import MODULE_FIELDS, module_config

    modules = []
    for item in body.modules:
        partial = item.model_copy(update={"params": unpin(item.params, baseline)})
        params = module_config(defaults, partial).model_dump(
            mode="json", include=MODULE_FIELDS.get(item.kind, set())
        )
        modules.append(item.model_copy(update={"params": params}))
    timeout = (
        advanced.execution.default_timeout_minutes * 60
        if body.inherit_timeout
        else body.timeout_seconds
    )
    return body.model_copy(
        update={"defaults": defaults, "modules": modules, "timeout_seconds": timeout}
    )
