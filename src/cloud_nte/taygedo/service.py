import asyncio
import json
import time
from contextlib import contextmanager
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import select

from cloud_nte.core.auth import private_secret
from cloud_nte.core.models import TaygedoAccount as Account
from cloud_nte.core.models import TaygedoCheckinLog as Log

from .client import Client
from .tasks import TASKS, execute, result

ZONE = ZoneInfo("Asia/Shanghai")


def now():
    return datetime.now(ZONE)


def summary(details):
    statuses = {item["status"] for item in details.values()}
    if not statuses or statuses == {"skipped"}:
        return "skipped"
    if statuses == {"succeeded"}:
        return "succeeded"
    return "partial" if "succeeded" in statuses else "failed"


def today(row, day):
    if row.result_day != day:
        return {}
    return {k: row.results[k] for k, enabled in row.tasks.items() if enabled and k in row.results}


def daily_status(row, day):
    details = today(row, day)
    if not details:
        return "pending"
    if len(details) < sum(row.tasks.values()):
        return "partial"
    return summary(details)


def next_run(row, stamp):
    if not row.enabled or not row.credentials or not any(row.tasks.values()):
        return None
    hour, minute = map(int, row.daily_time.split(":"))
    start = stamp.replace(hour=hour, minute=minute, second=0, microsecond=0)
    day = stamp.date().isoformat()
    if row.scheduled_day == day or daily_status(row, day) == "succeeded":
        start += timedelta(days=1)
    return start


def view(row):
    stamp = now()
    day = stamp.date().isoformat()
    upcoming = next_run(row, stamp)
    return dict(
        id=row.id,
        name=row.name,
        note=row.note,
        phone=row.phone,
        auth_status=row.auth_status,
        tasks=row.tasks,
        enabled=row.enabled,
        daily_time=row.daily_time,
        timezone="Asia/Shanghai",
        next_run_at=max(stamp, upcoming).timestamp() if upcoming else None,
        today_status=daily_status(row, day),
        today=today(row, day),
        last_status=row.last_status,
        last_run_at=row.last_run_at,
        last_results=row.last_results,
    )


def log_view(log):
    return dict(
        id=log.id,
        taygedo_account_id=log.taygedo_account_id,
        source=log.source,
        day=log.day,
        status=log.status,
        details=log.details,
        error=log.error,
        started_at=log.started_at,
        finished_at=log.finished_at,
    )


class Busy(Exception):
    pass


class Service:
    """Owned by the single controller. Account reservations run on its event loop."""

    def __init__(self, sessions, data_dir):
        self.sessions = sessions
        self.key_path = data_dir / "taygedo-secret.key"
        self.active = set()
        self.maintenance = False
        self.transport = None

    @contextmanager
    def reserve(self, account_id):
        if self.maintenance or account_id in self.active:
            raise Busy
        self.active.add(account_id)
        try:
            with self.sessions() as db:
                row = db.get(Account, account_id)
                if row is None:
                    raise LookupError
                db.expunge(row)
            yield row
        finally:
            self.active.remove(account_id)

    def cipher(self):
        key = private_secret(self.key_path)
        self.key_path.chmod(0o600)
        return Fernet((key + "=").encode())

    def save(self, row, log=None):
        with self.sessions.begin() as db:
            db.add(row)
            if log:
                db.add(log)

    def http(self):
        return httpx.AsyncClient(transport=self.transport, timeout=15)

    async def login(self, account_id, phone, *, password=None, sms=None, remember=True):
        with self.reserve(account_id) as row:
            cipher = self.cipher()
            if row.credentials:
                try:
                    old_phone = json.loads(cipher.decrypt(row.credentials))["phone"]
                except InvalidToken:
                    if row.phone != phone[:3] + "****" + phone[-4:]:
                        raise ValueError from None
                else:
                    if old_phone != phone:
                        raise ValueError
            auth = {}
            async with self.http() as http:
                client = Client(http, row.device, auth)
                if password is None and sms is None:
                    await client.send_sms(phone)
                    return {"sent": True}
                await client.login(phone, password=password, sms=sms)
            if not remember:
                auth.pop("password", None)
            row.credentials = cipher.encrypt(json.dumps(auth).encode()).decode()
            row.phone = phone[:3] + "****" + phone[-4:]
            row.auth_status = "ready"
            self.save(row)
            return view(row)

    async def run(self, account_id, force=False, source="manual"):
        with self.reserve(account_id) as row:
            stamp = now()
            day = stamp.date().isoformat()
            if source == "schedule":
                due = next_run(row, stamp)
                if due is None or due > stamp:
                    return None
                row.scheduled_day = day
            previous = row.results.copy() if row.result_day == day else {}
            keys = [k for k in TASKS if row.tasks[k]]
            pending = [k for k in keys if force or previous.get(k, {}).get("status") != "succeeded"]
            details = {k: result("今日已完成", "skipped") for k in keys if k not in pending}
            if pending:
                details.update(await self.perform(row, pending))
            status = summary(details)
            if pending:
                for key in pending:
                    if (
                        details[key]["status"] == "succeeded"
                        or previous.get(key, {}).get("status") != "succeeded"
                    ):
                        previous[key] = details[key]
                row.results = previous
                row.result_day = day
                if status != "skipped":
                    status = summary(
                        {k: previous[k] if k not in pending else details[k] for k in keys}
                    )
            error = "；".join(
                dict.fromkeys(v["message"] for v in details.values() if v["status"] == "failed")
            )
            log = Log(
                taygedo_account_id=row.id,
                source=source,
                day=day,
                status=status,
                details=details,
                error=error,
                started_at=stamp.timestamp(),
                finished_at=time.time(),
            )
            row.last_results = details
            row.last_status = status
            row.last_run_at = log.finished_at
            self.save(row, log)
            return log_view(log)

    async def perform(self, row, keys):
        if not row.credentials:
            return {k: result("请先登录", "failed") for k in keys}
        try:
            cipher = self.cipher()
            auth = json.loads(cipher.decrypt(row.credentials))
        except (InvalidToken, OSError, ValueError):
            row.auth_status = "required"
            return {k: result("无法解密凭据，请重新登录", "failed") for k in keys}
        async with self.http() as http:
            client = Client(http, row.device, auth)
            details = {k: await execute(client, k) for k in keys}
        if client.invalid:
            row.auth_status = "required"
        elif client.renewed:
            row.auth_status = "ready"
        row.credentials = cipher.encrypt(json.dumps(auth).encode()).decode()
        return details

    async def batch(self, force=False, source="manual"):
        stamp = now()
        with self.sessions() as db:
            rows = db.scalars(select(Account).where(Account.enabled)).all()
            ids = [
                r.id
                for r in rows
                if source != "schedule" or ((due := next_run(r, stamp)) and due <= stamp)
            ]
        limit = asyncio.Semaphore(4)

        async def one(account_id):
            async with limit:
                try:
                    return await self.run(account_id, force, source)
                except (Busy, LookupError):
                    return {
                        "taygedo_account_id": account_id,
                        "status": "skipped",
                        "error": "账号正在操作或已删除",
                    }

        return await asyncio.gather(*(one(i) for i in ids))

    async def tick(self):
        await self.batch(source="schedule")
