import math
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from apscheduler.triggers.cron import CronTrigger
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CloudParams(StrictModel):
    claim_daily: bool = True
    # Older accounts and saved slots only opted into the expiring-gift rule.
    # AccountInput explicitly enables immediate redemption for new accounts.
    redeem_play_card: bool = False
    redeem_expiring: bool = True
    expiry_days: int = Field(default=3, ge=1, le=30)
    timeout_seconds: int = Field(default=180, ge=30, le=600)


class CloudManagementView(CloudParams):
    timezone: str
    checked_today: bool
    waiting_for_binding: bool


class AuthStatus(StrictModel):
    authenticated: bool
    auth_required: bool
    account_id: str | None = None


class AccountInput(StrictModel):
    name: str = Field(min_length=1, max_length=80)
    note: str = Field(default="", max_length=200)
    protagonist_name: str | None = Field(default=None, max_length=40)
    expected_uid: str | None = Field(default=None, pattern=r"^\d{1,40}$")
    login_phone: str | None = Field(default=None, pattern=r"^1\d{10}$")
    enabled: bool = True
    redeem_play_card: bool = True

    @field_validator("protagonist_name")
    @classmethod
    def trim_nickname(cls, value):
        return (value or "").strip() or None


class CloudBalanceView(StrictModel):
    free_minutes: int | None = Field(default=None, ge=0)
    paid_minutes: int | None = Field(default=None, ge=0)
    membership_status: Literal["active", "inactive", "expired", "unknown"] = "unknown"
    membership_days: int | None = Field(default=None, ge=0)
    membership_expires_at: str | None = None
    observed_at: float | None = None
    checked_at: float
    refresh_error: str | None = None


class AccountView(AccountInput):
    protagonist_suggestion: str | None = None
    redeemable_count: int = 0
    stamina: dict | None = None
    model_config = ConfigDict(from_attributes=True)
    id: str
    auth_status: str
    cloud_balance: CloudBalanceView | None = None
    created_at: float


class RunInput(StrictModel):
    account_id: str
    task_id: str
    params: dict = Field(default_factory=dict)


class RunView(RunInput):
    model_config = ConfigDict(from_attributes=True)
    id: str
    plan_name: str | None = None
    status: str
    source: str
    cancel_requested: bool
    result: dict | None
    created_at: float
    started_at: float | None
    finished_at: float | None
    result_expires_at: float | None = None
    result_expired: bool = False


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
    plan_name: str | None = None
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


class ResourceObservation(StrictModel):
    resource: Literal["stamina", "weekly_remaining", "vitality", "activity", "tycoon_incentive"]
    value: int = Field(ge=0, le=999_999_999, strict=True)
    capacity: int = Field(gt=0, le=999_999_999, strict=True)
    source: str = Field(min_length=1, max_length=80)
    observed_at: float = Field(gt=0, allow_inf_nan=False)

    @model_validator(mode="after")
    def valid_capacity(self):
        if self.resource == "tycoon_incentive":
            if self.value > self.capacity:
                raise ValueError("激励金进度超过本期上限")
        elif max(self.value, self.capacity) > 3000:
            raise ValueError("资源读数超出范围")
        expected = {"weekly_remaining": 3, "vitality": 700, "activity": 100}.get(self.resource)
        if expected is not None and (self.capacity != expected or self.value > expected):
            raise ValueError("资源读数与容量不符")
        return self


class ResourceSnapshot(BaseModel):
    resource: str
    label: str
    value: int | None
    last_value: int | None
    capacity: int | None
    observed_at: float | None
    source: str | None
    run_id: str | None
    needs_refresh: bool
    period_start: float


class ActivityTotals(BaseModel):
    stamina_spent: int
    stamina_claims: int
    weekly_claims: int
    vitality_spent: int
    city_rounds: int
    gifts_sent: int


class ActivityDay(ActivityTotals):
    game_date: str
    material_drops: dict[str, int] = Field(default_factory=dict)


class ActivityWeek(BaseModel):
    week_start: str
    starts_at: float
    ends_at: float
    totals: ActivityTotals
    days: list[ActivityDay]


class AccountActivity(BaseModel):
    account_id: str
    timezone: str
    refresh_hour: int
    as_of: float
    game_date: str
    next_week_at: float
    resources: list[ResourceSnapshot]
    weeks: list[ActivityWeek]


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
