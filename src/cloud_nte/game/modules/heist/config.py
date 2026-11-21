"""Account settings for the Sakiri and Cankou heist routes."""

from typing import Literal

from pydantic import Field, model_validator

from cloud_nte.core.schemas import StrictModel


class HeistConfig(StrictModel):
    team_slot: int | None = Field(default=None, ge=1, le=10)
    runner: Literal["薄荷"] = "薄荷"
    avoider: Literal["翳", "残虹"] = "翳"
    runner_slot: Literal[3] = 3
    avoider_slot: Literal[1] = 1
    fighters: list[Literal["早雾", "残虹"]] = Field(default_factory=lambda: ["早雾"], min_length=1, max_length=2)
    fighter_slots: list[Literal[1, 4]] = Field(default_factory=lambda: [4], min_length=1, max_length=2)
    route: Literal["B", "C"] = "B"
    avoid_method: Literal["shift", "g"] = "shift"
    max_rounds: int | None = Field(default=1, ge=1)
    continue_on_failure: bool = False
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
                    "route", "avoid_method"}
        requested = value.get("route", "B")
        if requested not in {"A", "B", "C", "残虹"}:
            raise ValueError("可选路线为 B（早雾）和 C（残虹）")
        legacy = value.get("max_rounds") == 0
        if legacy:
            value = {**value, "max_rounds": 1}  # Legacy unlimited setting predates route B.
        settings = {key: item for key, item in value.items() if key not in obsolete}
        if requested in {"C", "残虹"} and not legacy:
            settings.update(route="C", avoid_method="g", avoider="残虹",
                            fighters=["残虹", "早雾"], fighter_slots=[1, 4])
        return settings
