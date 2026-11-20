"""Account settings for a single B/Sakiri heist attempt."""

from typing import Literal

from pydantic import Field, model_validator

from cloud_nte.schemas import StrictModel


class HeistConfig(StrictModel):
    team_slot: int | None = Field(default=None, ge=1, le=10)
    runner: Literal["薄荷"] = "薄荷"
    avoider: Literal["翳"] = "翳"
    runner_slot: Literal[3] = 3
    avoider_slot: Literal[1] = 1
    fighters: list[Literal["早雾"]] = Field(default_factory=lambda: ["早雾"], min_length=1, max_length=1)
    fighter_slots: list[Literal[4]] = Field(default_factory=lambda: [4], min_length=1, max_length=1)
    route: Literal["B"] = "B"
    avoid_method: Literal["shift"] = "shift"
    max_rounds: Literal[1] = 1
    check_camera: bool = True
    restore_party: bool = True
    max_minutes: int | None = Field(default=None, ge=1, le=240)

    @model_validator(mode="before")
    @classmethod
    def normalize_saved_heist(cls, value):
        if not isinstance(value, dict):
            return value
        # Existing plans can contain A/C, name-based roles, and unlimited rounds.
        # Keep the account's preset, camera, restoration and deadline preferences.
        obsolete = {"max_retries", "gallery_exit_digit", "office_delay_seconds", "gallery_delay_seconds",
                    "runner", "avoider", "runner_slot", "avoider_slot", "fighters", "fighter_slots",
                    "route", "avoid_method", "max_rounds"}
        return {key: item for key, item in value.items() if key not in obsolete}
