import time
import uuid
from typing import Literal

from pydantic import Field
from sqlalchemy import JSON, Boolean, CheckConstraint, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from cloud_nte.core.schemas import CloudParams, StrictModel


class OverworldV2Settings(StrictModel):
    """Configuration for police-car overworld patrol (overworld_v2)."""

    team_slot: int | None = Field(default=None, ge=1, le=6)
    has_canhong: bool = True
    canhong_slot: int = Field(default=1, ge=1, le=4)
    field_member_slot: int | None = Field(default=None, ge=1, le=4)
    max_rounds: int | None = Field(default=None, ge=1, le=50)
    wanted_method: Literal["npc_attack"] = "npc_attack"
    include_northwest: bool = False
    cruise_throttle_sec: float = Field(default=0.28, ge=0.05, le=2.0)
    cruise_coast_sec: float = Field(default=0.22, ge=0.05, le=2.0)
    max_stuck_retries: int = Field(default=5, ge=1, le=10)
    max_pickup_retries: int = Field(default=2, ge=0, le=2)
    target_camp_hour: int = Field(default=10, ge=0, le=23)


def uid() -> str:
    return uuid.uuid4().hex


class Base(DeclarativeBase):
    pass


class Account(Base):
    __tablename__ = "accounts"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=uid)
    name: Mapped[str] = mapped_column(String(80))
    note: Mapped[str] = mapped_column(String(200), default="", server_default="")
    expected_uid: Mapped[str | None] = mapped_column(String(80), nullable=True)
    protagonist_name: Mapped[str | None] = mapped_column(String(40), nullable=True)
    login_phone: Mapped[str | None] = mapped_column(String(11), nullable=True)
    routine_config: Mapped[dict] = mapped_column(JSON, default=dict)
    week_settings: Mapped[dict] = mapped_column(JSON, default=dict)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    auth_status: Mapped[str] = mapped_column(String(32), default="unknown")
    cloud_balance: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    notification_settings: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[float] = mapped_column(Float, default=time.time)

    @property
    def cloud_params(self) -> CloudParams:
        defaults = (self.week_settings or {}).get("module_defaults", {})
        return CloudParams.model_validate({
            **(self.routine_config or {}).get("cloud", {}),
            **defaults.get("cloud_check", {}).get("cloud", {}),
        })

    def update_cloud_params(self, **changes):
        settings = self.week_settings or {}
        defaults = settings.get("module_defaults", {})
        cloud = {**self.cloud_params.model_dump(), **changes}
        self.week_settings = {
            **settings, "module_defaults": {**defaults, "cloud_check": {"cloud": cloud}},
        }

    # Account forms edit the same module default as the week planner. Saved
    # slots and already queued runs keep their own snapshots.
    @property
    def redeem_play_card(self) -> bool:
        return self.cloud_params.redeem_play_card

    @redeem_play_card.setter
    def redeem_play_card(self, enabled: bool):
        self.update_cloud_params(redeem_play_card=enabled)


class RemoteRedeemCode(Base):
    __tablename__ = "remote_redeem_codes"
    __table_args__ = (
        CheckConstraint(
            "status IN ('checked', 'unconfirmed', 'expired')", name="ck_remote_code_status"
        ),
    )
    region: Mapped[str] = mapped_column(String(16), primary_key=True)
    code: Mapped[str] = mapped_column(String(64), primary_key=True)
    event: Mapped[str] = mapped_column(String(120))
    rewards: Mapped[str] = mapped_column(Text)
    expires_at: Mapped[str | None] = mapped_column(String(40), nullable=True)
    verified_at: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(24))
    sources: Mapped[list[dict[str, str]]] = mapped_column(JSON, default=list)
    first_seen_at: Mapped[float] = mapped_column(Float, default=time.time)
    updated_at: Mapped[float] = mapped_column(Float, default=time.time, onupdate=time.time)


class AccountRedeemCodeState(Base):
    """Keep account history even when a code disappears from the remote catalog."""

    __tablename__ = "account_redeem_code_states"
    __table_args__ = (
        CheckConstraint(
            "status IN ('unredeemed', 'redeemed', 'already_used', 'expired', 'failed', 'ignored')",
            name="ck_account_code_status",
        ),
        CheckConstraint(
            "source IN ('auto_game', 'manual_mark', 'sync')", name="ck_account_code_source"
        ),
    )
    account_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("accounts.id", ondelete="CASCADE"), primary_key=True
    )
    region: Mapped[str] = mapped_column(String(16), primary_key=True)
    code: Mapped[str] = mapped_column(String(64), primary_key=True)
    status: Mapped[str] = mapped_column(String(24), default="unredeemed")
    source: Mapped[str] = mapped_column(String(24), default="sync")
    game_feedback: Mapped[str] = mapped_column(Text, default="")
    redeemed_at: Mapped[float | None] = mapped_column(Float, nullable=True)
    last_attempt_at: Mapped[float | None] = mapped_column(Float, nullable=True)
    updated_at: Mapped[float] = mapped_column(Float, default=time.time, onupdate=time.time)


class Schedule(Base):
    __tablename__ = "schedules"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=uid)
    account_id: Mapped[str] = mapped_column(ForeignKey("accounts.id"))
    task_id: Mapped[str] = mapped_column(String(80))
    params: Mapped[dict] = mapped_column(JSON, default=dict)
    cron: Mapped[str] = mapped_column(String(80))
    timezone: Mapped[str] = mapped_column(String(80), default="Asia/Shanghai")
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    next_run_at: Mapped[float | None] = mapped_column(Float, nullable=True)
    created_at: Mapped[float] = mapped_column(Float, default=time.time)


class Run(Base):
    __tablename__ = "runs"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=uid)
    account_id: Mapped[str] = mapped_column(ForeignKey("accounts.id"), index=True)
    task_id: Mapped[str] = mapped_column(String(80))
    params: Mapped[dict] = mapped_column(JSON, default=dict)
    config_snapshot: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(32), default="queued", index=True)
    source: Mapped[str] = mapped_column(String(80), default="manual")
    dedupe_key: Mapped[str | None] = mapped_column(String(160), nullable=True, unique=True)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    result: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[float] = mapped_column(Float, default=time.time)
    started_at: Mapped[float | None] = mapped_column(Float, nullable=True)
    finished_at: Mapped[float | None] = mapped_column(Float, nullable=True)
    diagnostics_purged_at: Mapped[float | None] = mapped_column(Float, nullable=True)
    recording_purged_at: Mapped[float | None] = mapped_column(Float, nullable=True)
    result_purged_at: Mapped[float | None] = mapped_column(Float, nullable=True)

    @property
    def plan_name(self):
        return (self.config_snapshot or {}).get("plan", {}).get("name")


class RunEvent(Base):
    __tablename__ = "run_events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("runs.id"), index=True)
    created_at: Mapped[float] = mapped_column(Float, default=time.time)
    level: Mapped[str] = mapped_column(String(16), default="info")
    message: Mapped[str] = mapped_column(Text)
    details: Mapped[dict] = mapped_column(JSON, default=dict)


class NotificationDelivery(Base):
    __tablename__ = "notification_deliveries"
    run_id: Mapped[str] = mapped_column(ForeignKey("runs.id", ondelete="CASCADE"), primary_key=True)
    channel: Mapped[str] = mapped_column(String(16), primary_key=True)
    revision: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(16), index=True)
    payload: Mapped[dict | None] = mapped_column(JSON, nullable=True)


class RoutinePlan(Base):
    __tablename__ = "routine_plans"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=uid)
    account_id: Mapped[str] = mapped_column(ForeignKey("accounts.id"), index=True)
    revision: Mapped[int] = mapped_column(Integer, default=1)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False)
    content: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[float] = mapped_column(Float, default=time.time)


class AppPreference(Base):
    __tablename__ = "app_preferences"
    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    value: Mapped[dict] = mapped_column(JSON, default=dict)


class AccountShare(Base):
    __tablename__ = "account_shares"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=uid)
    account_id: Mapped[str] = mapped_column(ForeignKey("accounts.id"), unique=True)
    generation: Mapped[str] = mapped_column(String(32), default=uid)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[float] = mapped_column(Float, default=time.time)


class AccountAutomation(Base):
    __tablename__ = "account_automation"
    account_id: Mapped[str] = mapped_column(ForeignKey("accounts.id"), primary_key=True)
    cloud: Mapped[dict] = mapped_column(JSON, default=dict)
    cloud_provisioned: Mapped[bool] = mapped_column(Boolean, default=False)
    recovery: Mapped[dict] = mapped_column(JSON, default=dict)
    heist_camera: Mapped[dict] = mapped_column(JSON, default=dict)


class CloudReceipt(Base):
    __tablename__ = "cloud_receipts"
    account_id: Mapped[str] = mapped_column(ForeignKey("accounts.id"), primary_key=True)
    receipt_id: Mapped[str] = mapped_column(String(160), primary_key=True)
    state: Mapped[str] = mapped_column(String(20))
    details: Mapped[dict] = mapped_column(JSON, default=dict)
    updated_at: Mapped[float] = mapped_column(Float, default=time.time)


class BagelDay(Base):
    __tablename__ = "bagel_days"
    account_id: Mapped[str] = mapped_column(ForeignKey("accounts.id"), primary_key=True)
    game_uid: Mapped[str] = mapped_column(String(64), primary_key=True)
    game_date: Mapped[str] = mapped_column(String(10), primary_key=True)
    progress: Mapped[dict] = mapped_column(JSON, default=dict)


class OverworldPeriod(Base):
    __tablename__ = "overworld_periods"
    account_id: Mapped[str] = mapped_column(ForeignKey("accounts.id"), primary_key=True)
    game_uid: Mapped[str] = mapped_column(String(64), primary_key=True)
    period: Mapped[str] = mapped_column(String(20), primary_key=True)
    progress: Mapped[dict] = mapped_column(JSON, default=dict)


class TaygedoAccount(Base):
    __tablename__ = "taygedo_accounts"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=uid)
    name: Mapped[str] = mapped_column(String(80))
    note: Mapped[str] = mapped_column(String(200), default="")
    phone: Mapped[str] = mapped_column(String(16), default="")
    credentials: Mapped[str] = mapped_column(Text, default="")
    device: Mapped[dict] = mapped_column(JSON)
    auth_status: Mapped[str] = mapped_column(String(16), default="unknown")
    tasks: Mapped[dict] = mapped_column(JSON)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    daily_time: Mapped[str] = mapped_column(String(5), default="09:00")
    scheduled_day: Mapped[str] = mapped_column(String(10), default="")
    result_day: Mapped[str] = mapped_column(String(10), default="")
    results: Mapped[dict] = mapped_column(JSON, default=dict)
    last_results: Mapped[dict] = mapped_column(JSON, default=dict)
    last_status: Mapped[str] = mapped_column(String(16), default="")
    last_run_at: Mapped[float | None] = mapped_column(Float)
    created_at: Mapped[float] = mapped_column(Float, default=time.time)


class TaygedoCheckinLog(Base):
    __tablename__ = "taygedo_checkin_logs"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=uid)
    taygedo_account_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("taygedo_accounts.id", ondelete="CASCADE")
    )
    source: Mapped[str] = mapped_column(String(16))
    day: Mapped[str] = mapped_column(String(10))
    status: Mapped[str] = mapped_column(String(16))
    details: Mapped[dict] = mapped_column(JSON)
    error: Mapped[str] = mapped_column(Text, default="")
    started_at: Mapped[float] = mapped_column(Float)
    finished_at: Mapped[float] = mapped_column(Float)
