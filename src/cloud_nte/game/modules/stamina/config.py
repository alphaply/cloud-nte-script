"""Stamina target and weekly allowance settings."""

from typing import Annotated, Literal

from pydantic import Field, field_validator

from cloud_nte.core.schemas import StrictModel

FarmCategory = Literal[
    "character_exp", "arc_exp", "coins", "ability", "arc", "console", "weekly", "hunter"
]
CATEGORY_LABELS = {
    "character_exp": "角色经验",
    "arc_exp": "弧盘经验",
    "coins": "甲硬币",
    "ability": "异能升级材料",
    "arc": "弧盘突破材料",
    "console": "空幕",
    "weekly": "异象巡礼",
    "hunter": "异象追猎",
}
class FarmTarget(StrictModel):
    category: FarmCategory = "character_exp"
    target_name: str = Field(default="", max_length=80)
    stage: int = Field(default=1, ge=1, le=30)
    runs: int = Field(default=1, ge=1, le=50)


class WeeklyConfig(StrictModel):
    mode: Literal["solo", "matchmaking"] = "solo"
    matchmaking_timeout_seconds: int = Field(default=120, ge=15, le=600)
    targets: list[str] = Field(default_factory=list, max_length=12)
    weekdays: list[Annotated[int, Field(ge=1, le=7)]] = Field(default_factory=lambda: list(range(1, 8)), max_length=7)
    weekly_limit: int = Field(default=3, ge=0, le=3)
    start_weekday: int = Field(default=1, ge=1, le=7)
    max_rewards: int = Field(default=3, ge=1, le=3)

    @field_validator("targets")
    @classmethod
    def names(cls, values):
        if any(not value.strip() or len(value) > 80 for value in values):
            raise ValueError("周本目标名称不能为空或超过 80 字")
        return [value.strip() for value in values]


class StaminaConfig(StrictModel):
    """Fields shared by saved routines, weekly module parameters and previews."""

    auto_weekly_first: bool | None = None
    after_cultivation: Literal["stop", "list", "console"] = "stop"
    cultivation_fallback: Literal["console", "keep"] = "console"
    clear_remaining: bool = False
    manual_stamina_limit: int | None = Field(default=None, ge=0, le=3000)
    remaining_target: FarmTarget | None = None
    prefer_game_cultivation: bool = True
    prefer_double_claim: bool = True
    use_weekday_plan: bool = False
    weekday_targets: dict[int, list[FarmTarget]] = Field(default_factory=dict)
    default_targets: list[FarmTarget] = Field(default_factory=list, max_length=20)
    unavailable_target_policy: Literal["skip", "configured_fallback"] = "configured_fallback"
    hunter_respawn_timeout_seconds: int = Field(default=35, ge=10, le=120)
    stamina_budget: int = Field(default=200, ge=0, le=3000)
    stamina_reserve: int = Field(default=0, ge=0, le=3000)
    weekly: WeeklyConfig = Field(default_factory=WeeklyConfig)
