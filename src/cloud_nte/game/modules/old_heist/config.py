"""Stored and WebUI settings for the Pink Paws Heist."""

from typing import Annotated, Literal

from pydantic import Field, field_validator, model_validator

from cloud_nte.schemas import StrictModel


HeistPartySlot = Annotated[int, Field(ge=1, le=4, strict=True)]


class HeistConfig(StrictModel):
    team_slot: int = Field(default=1, ge=1, le=6)
    runner: str = "薄荷"
    avoider: str = ""
    runner_slot: HeistPartySlot | None = 3
    avoider_slot: HeistPartySlot | None = 1
    fighters: list[str] = Field(default_factory=list, max_length=4)
    fighter_slots: list[HeistPartySlot] | None = Field(default_factory=lambda: [2, 4], min_length=2, max_length=2)
    route: Literal["B", "C"] = "B"
    avoid_method: Literal["shift", "attack", "g"] = "shift"
    check_camera: bool = True
    restore_party: bool = True
    office_delay_seconds: int = Field(default=0, ge=0, le=30)
    gallery_delay_seconds: int = Field(default=0, ge=0, le=30)
    max_rounds: int = Field(default=1, ge=1, le=100)
    max_minutes: int = Field(default=30, ge=1, le=240)

    @field_validator("fighter_slots")
    @classmethod
    def distinct_fighter_slots(cls, slots):
        if slots is not None and len(slots) != len(set(slots)):
            raise ValueError("战斗号位不能重复")
        return slots

    @model_validator(mode="before")
    @classmethod
    def normalize_saved_heist(cls, value):
        if not isinstance(value, dict):
            return value
        settings = value.copy()
        # Older account settings included retries, optional presets and named roles.
        settings.pop("max_retries", None)
        settings.pop("gallery_exit_digit", None)
        settings["restore_party"] = True
        if settings.get("team_slot") is None:
            settings["team_slot"] = 1
        if "avoid_method" not in settings:
            legacy_method = {"翳": "shift", "浔": "attack", "残虹": "g"}
            settings["avoid_method"] = legacy_method.get(settings.get("avoider"), "shift")
        # Saved name-based roles still follow their character across party presets.
        if settings.get("runner"):
            settings.setdefault("runner_slot", None)
        if "avoider" in settings:
            settings.setdefault("avoider_slot", None)
        if settings.get("fighters"):
            settings.setdefault("fighter_slots", None)
        if settings.get("route") == "auto":
            settings["route"] = "C" if settings["avoid_method"] == "g" else "B"
        elif settings.get("route") == "A":
            settings.update(route="B", avoider_slot=None, avoider="")
        return settings
