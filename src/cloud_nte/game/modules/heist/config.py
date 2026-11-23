"""Account settings for the Sakiri and Cankou heist routes."""

from typing import Annotated, Literal

from pydantic import Field, field_validator, model_validator

from cloud_nte.core.schemas import StrictModel


class HeistConfig(StrictModel):
    team_slot: int | None = Field(default=None, ge=1, le=6)
    runner: str = Field(default="薄荷", max_length=20)
    avoider: str = Field(default="翳", max_length=20)
    runner_slot: int = Field(default=3, ge=1, le=4)
    avoider_slot: int | None = Field(default=1, ge=1, le=4)
    fighters: list[str] = Field(default_factory=lambda: ["早雾"], min_length=1, max_length=2)
    fighter_slots: list[Annotated[int, Field(ge=1, le=4)]] = Field(
        default_factory=lambda: [4], min_length=1, max_length=2
    )
    route: Literal["B", "C"] = "B"
    avoid_method: Literal["shift", "attack", "g"] = "shift"
    max_rounds: int | None = Field(default=1, ge=1)
    continue_on_failure: bool = False
    check_camera: bool = True
    restore_party: bool = True
    max_minutes: int | None = Field(default=None, ge=1, le=240)

    @field_validator("fighter_slots")
    @classmethod
    def unique_fighter_slots(cls, values):
        return list(dict.fromkeys(values))

    @model_validator(mode="before")
    @classmethod
    def normalize_saved_heist(cls, value):
        if not isinstance(value, dict):
            return value
        legacy_only = {"max_retries", "gallery_exit_digit", "office_delay_seconds", "gallery_delay_seconds"}
        requested = value.get("route", "B")
        if requested not in {"A", "B", "C", "残虹"}:
            raise ValueError("可选路线为 B（早雾）和 C（残虹）")
        settings = {key: item for key, item in value.items() if key not in legacy_only}
        if value.get("max_rounds") == 0:
            settings.update(
                route="B",
                avoid_method="shift",
                avoider="翳",
                avoider_slot=1,
                runner="薄荷",
                runner_slot=3,
                fighters=["早雾"],
                fighter_slots=[4],
                max_rounds=1,
            )
            return settings
        if requested in {"C", "残虹"}:
            settings["route"] = "C"
            settings.setdefault("avoid_method", "g")
            settings.setdefault("avoider", "残虹")
            settings.setdefault("fighters", ["残虹", "早雾"])
            settings.setdefault("fighter_slots", [1, 4])
        elif requested == "A":
            settings["route"] = "B"
        return settings
