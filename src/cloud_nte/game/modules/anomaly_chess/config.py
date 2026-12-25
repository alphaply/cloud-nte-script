"""Configuration schema for the 「异象竞逐」 activity module."""

from datetime import datetime
from typing import Literal

from pydantic import Field

from cloud_nte.core.schemas import StrictModel

# 国服「异象竞逐」活动公告横幅精确到秒，非本地系统或账号时区。
EXPIRES_AT = datetime.fromisoformat("2027-01-28T05:59:59+08:00")

ArchetypeId = Literal["decomposer", "cotton_fluff"]
PlayMode = Literal["regular", "challenge", "auto"]
CharacterChoice = Literal["auto", "分解者", "棉绒绒"]
RotateMode = Literal["right_click_mid_drag", "click_rotate_button"]
EntryHotkey = Literal["F4", "F3", "phone"]

ARCHETYPE_LABELS: dict[ArchetypeId, str] = {
    "decomposer": "分解者 · 最强之盾",
    "cotton_fluff": "棉绒绒 · 最强之矛",
}

ARCHETYPE_DEFAULT_CHARACTER: dict[ArchetypeId, Literal["分解者", "棉绒绒"]] = {
    "decomposer": "分解者",
    "cotton_fluff": "棉绒绒",
}


class AnomalyChessConfig(StrictModel):
    """User-facing settings for 「异象竞逐」."""

    run_mode: Literal["clear_shop", "fixed_runs"] = "clear_shop"
    mode: PlayMode = "regular"
    archetype: ArchetypeId = "decomposer"
    character: CharacterChoice = "auto"
    max_matches: int = Field(default=1, strict=True, ge=1, le=20)
    max_rounds_per_match: int = Field(default=16, strict=True, ge=1, le=30)
    claim_rewards: bool = True
    rotate_mode: RotateMode = "right_click_mid_drag"
    allow_paid_refresh: bool = True
    refresh_reserve_gold: int = Field(default=2, strict=True, ge=0, le=50)
    battle_timeout_seconds: int = Field(default=180, strict=True, ge=30, le=600)
    entry_hotkey: EntryHotkey = "F4"

    @property
    def clear_shop(self) -> bool:
        # Older saved plans can explicitly opt out of collecting rewards.
        return self.run_mode == "clear_shop" and self.claim_rewards

    @property
    def target_character(self) -> str:
        if self.character != "auto":
            return self.character
        return ARCHETYPE_DEFAULT_CHARACTER[self.archetype]
