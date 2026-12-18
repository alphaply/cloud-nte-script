"""Resolve account notification preferences and deliver committed task outcomes."""

import asyncio
import re
from typing import Literal
from uuid import uuid4

from pydantic import Field, SecretStr
from sqlalchemy import select

from cloud_nte.core.models import Account, AppPreference, NotificationDelivery, Run, RunEvent
from cloud_nte.core.schemas import StrictModel
from cloud_nte.orchestration.run_report import message_fields, report_snapshot
from cloud_nte.runtime.notifications import (
    CHANNEL_NAMES,
    deliver,
    webhook_address,
    webhook_body,
    webhook_headers,
)

Status = Literal[
    "succeeded", "partial", "failed", "waiting_login", "interrupted", "cancelled", "skipped"
]
Channel = Literal["serverchan", "pushplus", "webhook"]
CREDENTIALS = ("serverchan_key", "pushplus_token", "webhook_url", "webhook_headers", "webhook_body")


class NotificationOptions(StrictModel):
    mode: Literal["inherit", "off", "custom"] = "off"
    channels: list[Channel] = Field(default_factory=list, max_length=3)
    events: list[Status] = Field(
        default_factory=lambda: ["succeeded", "partial", "failed", "waiting_login", "interrupted"],
        max_length=7,
    )
    webhook_method: Literal["POST", "PUT", "PATCH"] = "POST"
    webhook_format: Literal["json", "text"] = "json"


class NotificationEdit(NotificationOptions):
    serverchan_key: SecretStr | None = None
    pushplus_token: SecretStr | None = None
    webhook_url: SecretStr | None = None
    webhook_headers: SecretStr | None = None
    webhook_body: SecretStr | None = None


class NotificationView(NotificationOptions):
    configured: dict[str, bool]
    global_channels: list[Channel]


def settings_for(db, account):
    if account is None:
        row = db.get(AppPreference, "notifications")
        return row.value if row else {}
    return account.notification_settings or {"mode": "inherit"}


def view(config, global_config=None):
    global_config = global_config or {}
    return NotificationView(
        **{k: v for k, v in config.items() if k in NotificationOptions.model_fields},
        configured={k: bool(config.get(k)) for k in CREDENTIALS},
        global_channels=global_config.get("channels", []) if global_config.get("mode") == "custom" else [],
    )


def store_settings(db, account, edit, *, shared):
    previous = settings_for(db, account)
    if account is None and edit.mode == "inherit":
        raise ValueError("全局通知请选择启用或关闭")
    config = {**previous, **edit.model_dump(exclude=set(CREDENTIALS))}
    if edit.webhook_format != previous.get("webhook_format", "json"):
        config.pop("webhook_body", None)
    if len(set(edit.channels)) != len(edit.channels) or len(set(edit.events)) != len(edit.events):
        raise ValueError("通知渠道和状态不能重复")
    for key in CREDENTIALS:
        incoming = getattr(edit, key)
        if incoming is None:
            continue
        value = incoming.get_secret_value().strip()
        if len(value) > (8192 if key.startswith("webhook_") else 512):
            raise ValueError("通知配置内容过长")
        if key == "webhook_url" and value != previous.get(key):
            config.pop("webhook_headers", None)
            config.pop("webhook_body", None)
        config[key] = value
    if shared:
        config["public_webhook"] = True
    elif edit.webhook_url is not None:
        config["public_webhook"] = False
    if config.get("serverchan_key") and not re.fullmatch(
        r"(?:SCT[A-Za-z0-9_-]+|sctp\d+t[A-Za-z0-9_-]+)", config["serverchan_key"]
    ):
        raise ValueError("请填写有效的 Server 酱 Turbo 或 Server 酱³ SendKey")
    if config.get("webhook_url"):
        webhook_address(config["webhook_url"])
    webhook_headers(config.get("webhook_headers"))
    webhook_body(config.get("webhook_body"), edit.webhook_format)
    if edit.mode == "custom":
        if not edit.channels or not edit.events:
            raise ValueError("请至少选择一个通知渠道和一种任务状态")
        for channel, key in (
            ("serverchan", "serverchan_key"),
            ("pushplus", "pushplus_token"),
            ("webhook", "webhook_url"),
        ):
            if channel in edit.channels and not config.get(key):
                raise ValueError(f"请填写 {CHANNEL_NAMES[channel]} 的接收配置")
    if config != previous:
        config["revision"] = uuid4().hex
    if account is None:
        db.merge(AppPreference(key="notifications", value=config))
    else:
        account.notification_settings = config
    return view(config, settings_for(db, None) if account else None)


def effective_settings(db, account):
    config = settings_for(db, account)
    return settings_for(db, None) if config.get("mode") == "inherit" else config


def enqueue_notifications(db, run):
    account = db.get(Account, run.account_id)
    config = effective_settings(db, account)
    if config.get("mode") != "custom" or run.status not in config.get("events", ()):
        return
    # Resource observations live in RunEvent, not in the Account row. Freeze
    # the reading here so a delayed notification cannot pick up a later run.
    observation = RunEvent.details["account_observation"]
    uid = RunEvent.details["account_uid"].as_string()
    at = observation["observed_at"].as_float()
    latest = db.scalar(
        select(observation).join(Run, Run.id == RunEvent.run_id)
        .where(Run.account_id == account.id, observation["resource"].as_string() == "stamina",
               at <= run.finished_at, uid.is_(None) | (uid == account.expected_uid))
        .order_by(at.desc(), RunEvent.id.desc()).limit(1)
    )
    report = report_snapshot(account, run, account_state={"stamina": latest})
    for channel in config["channels"]:
        if db.get(NotificationDelivery, (run.id, channel)) is None:
            db.add(
                NotificationDelivery(
                    run_id=run.id,
                    channel=channel,
                    status="pending",
                    revision=config["revision"],
                    payload=report,
                )
            )


def record_outcome(db, row, state, detail):
    row.status = state
    db.add(
        RunEvent(
            run_id=row.run_id,
            level="info" if state == "sent" else "warning",
            message=f"{CHANNEL_NAMES[row.channel]} 通知 · {detail}",
            details={"notification": state, "channel": row.channel},
        )
    )


def recover_deliveries(db):
    for row in db.scalars(
        select(NotificationDelivery).where(NotificationDelivery.status == "sending")
    ):
        record_outcome(db, row, "unknown", "发送期间服务重启，接收结果待核对")


async def dispatch_notifications(sessions):
    with sessions() as db:
        pending = db.execute(
            select(NotificationDelivery.run_id, NotificationDelivery.channel)
            .where(NotificationDelivery.status == "pending")
            .limit(8)
        ).all()

    async def send_one(key):
        with sessions.begin() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            row = db.get(NotificationDelivery, tuple(key))
            if row is None or row.status != "pending":
                return
            run = db.get(Run, row.run_id)
            account = db.get(Account, run.account_id)
            config = effective_settings(db, account)
            if row.revision != config.get("revision") or config.get("mode") != "custom":
                record_outcome(db, row, "skipped", "通知配置已变更")
                return
            fields = message_fields(account, run, snapshot=row.payload)
            row.status = "sending"
        ok, detail = await asyncio.to_thread(deliver, key.channel, config, fields)
        with sessions.begin() as db:
            row = db.get(NotificationDelivery, tuple(key))
            if row is not None:
                record_outcome(db, row, "sent" if ok else "failed", detail)

    await asyncio.gather(*(send_one(key) for key in pending))
