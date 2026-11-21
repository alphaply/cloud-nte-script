"""Validated, data-only character rules shared by the API and combat planner."""

import json
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator

from cloud_nte.core.schemas import StrictModel


class SkillMechanic(StrictModel):
    """Data declares a protocol; only a registered, visually verified adapter can operate it."""

    kind: Literal["selection", "staged", "directional"]
    interface: str = Field(min_length=1, max_length=60)
    timeout_seconds: float = Field(default=15, ge=2, le=40)
    max_stages: int = Field(default=1, ge=1, le=5)
    preferred_slots: list[int] = Field(default_factory=list, max_length=4)

    @field_validator("preferred_slots")
    @classmethod
    def validate_slots(cls, values):
        if any(slot not in range(1, 5) for slot in values) or len(set(values)) != len(values):
            raise ValueError("特殊技能队友顺序仅接受不重复的 1–4 号位")
        return values


class RoleTuning(StrictModel):
    role: Literal["balanced", "support", "sub_dps", "main_dps"] = "balanced"
    skill_order: list[Literal["e", "q"]] = Field(
        default_factory=lambda: ["e", "q"], min_length=1, max_length=2
    )
    priority: int = Field(default=10, ge=0, le=100)
    field_seconds: float = Field(default=4, ge=0.5, le=30)
    burst_seconds: float = Field(default=0, ge=0, le=30)
    ultimate_lock_seconds: float = Field(default=3, ge=0.5, le=60)
    cooldown_recheck_seconds: float = Field(default=4, ge=1, le=30)
    enhanced_e_after_q: bool = False
    repeat_e_during_burst: bool = False
    e_settle_seconds: float = Field(default=0.35, ge=0.1, le=5)
    q_settle_seconds: float = Field(default=0.7, ge=0.1, le=8)
    e_hold_seconds: float = Field(default=0.06, ge=0.01, le=2)
    q_hold_seconds: float = Field(default=0.06, ge=0.01, le=2)
    mechanics: dict[Literal["e", "q"], SkillMechanic] = Field(default_factory=dict)

    @field_validator("skill_order")
    @classmethod
    def unique_keys(cls, value):
        if len(value) != len(set(value)):
            raise ValueError("技能顺序不能重复")
        return value


class CharacterProfile(RoleTuning):
    character: str = Field(min_length=1, max_length=40)

    @field_validator("character")
    @classmethod
    def clean_name(cls, value):
        value = value.strip()
        if not value:
            raise ValueError("角色名不能为空")
        return "明音凛" if value == "明音" else value


class ProfilePack(StrictModel):
    version: str = Field(default="custom", min_length=1, max_length=80)
    profiles: list[CharacterProfile] = Field(default_factory=list, max_length=100)

    @field_validator("profiles")
    @classmethod
    def unique_characters(cls, values):
        if len({item.character for item in values}) != len(values):
            raise ValueError("同一角色只能配置一个策略档案")
        return values


def builtin_profiles():
    path = Path(__file__).resolve().parents[1] / "game" / "assets" / "combat-profiles.json"
    return ProfilePack.model_validate(json.loads(path.read_text(encoding="utf-8")))


def resolve_profiles(names, custom):
    pack = builtin_profiles()
    builtins = {profile.character: profile for profile in pack.profiles}
    overrides = {profile.character: profile for profile in custom.profiles}
    result, sources = {}, {}
    for slot, name in enumerate(names, 1):
        result[slot] = overrides.get(name) or builtins.get(name) or CharacterProfile(character=name)
        if name in overrides and name in builtins and builtins[name].mechanics:
            result[slot] = result[slot].model_copy(
                update={"mechanics": {**result[slot].mechanics, **builtins[name].mechanics}}
            )
        sources[slot] = (
            "account" if name in overrides else "builtin" if name in builtins else "generic"
        )
    return result, {
        "builtin_version": pack.version,
        "account_version": custom.version,
        "sources": sources,
        "resolved_profiles": [
            {"slot": slot, "source": sources[slot], **profile.model_dump(mode="json")}
            for slot, profile in result.items()
        ],
    }
