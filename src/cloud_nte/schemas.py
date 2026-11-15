import math
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from apscheduler.triggers.cron import CronTrigger
from pydantic import BaseModel, ConfigDict, Field, field_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AuthStatus(StrictModel):
    authenticated: bool
    auth_required: bool


class AccountInput(StrictModel):
    name: str = Field(min_length=1, max_length=80)
    expected_uid: str | None = Field(default=None, pattern=r"^\d{1,40}$")
    login_phone: str | None = Field(default=None, pattern=r"^1\d{10}$")
    enabled: bool = True


class AccountView(AccountInput):
    model_config = ConfigDict(from_attributes=True)
    id: str
    auth_status: str
    created_at: float


class RunInput(StrictModel):
    account_id: str
    task_id: str
    params: dict = Field(default_factory=dict)


class RunView(RunInput):
    model_config = ConfigDict(from_attributes=True)
    id: str
    status: str
    source: str
    cancel_requested: bool
    result: dict | None
    created_at: float
    started_at: float | None
    finished_at: float | None


class ScheduleInput(RunInput):
    cron: str = Field(default="0 9 * * *", max_length=80)
    timezone: str = "Asia/Shanghai"
    enabled: bool = False

    @field_validator("cron")
    @classmethod
    def valid_cron(cls, value):
        CronTrigger.from_crontab(value)
        return value

    @field_validator("timezone")
    @classmethod
    def valid_timezone(cls, value):
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError("无效的 IANA 时区") from exc
        return value


class ScheduleView(ScheduleInput):
    model_config = ConfigDict(from_attributes=True)
    id: str
    next_run_at: float | None
    created_at: float


class EventView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    run_id: str
    created_at: float
    level: str
    message: str
    details: dict


class LoginInput(StrictModel):
    token: str = Field(min_length=1, max_length=256)


class CloudQueueEntry(BaseModel):
    run_id: str
    account_name: str
    node: str
    position: int | None
    total: int | None
    estimate_minutes: int | None
    wait_seconds: float
    phase: str
    run_status: str
    created_at: float
    updated_at: float


class CloudQueueStats(BaseModel):
    retention_days: int
    sample_limit: int
    attempts: int
    entered: int
    timeouts: int
    average_wait_seconds: float | None
    current: CloudQueueEntry | None
    history: list[CloudQueueEntry]


class ControlInput(StrictModel):
    type: Literal[
        "frame",
        "click",
        "pointer_down",
        "pointer_move",
        "pointer_up",
        "key_down",
        "key_up",
        "text",
        "wheel",
        "move",
        "release",
    ]
    x: float = Field(default=0, ge=0, le=1)
    y: float = Field(default=0, ge=0, le=1)
    key: str = Field(default="", max_length=40)
    text: str = Field(default="", max_length=128)
    dx: float = Field(default=0, ge=-1000, le=1000)
    dy: float = Field(default=0, ge=-1000, le=1000)
    focus_login: bool = True

    @field_validator("x", "y", "dx", "dy")
    @classmethod
    def finite(cls, value):
        if not math.isfinite(value):
            raise ValueError("坐标必须是有限数值")
        return value
