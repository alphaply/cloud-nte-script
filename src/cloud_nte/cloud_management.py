"""Official cloud-page gifts and idempotent per-account daily provisioning."""

import re
import time
from datetime import datetime
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from pydantic import Field, field_validator
from sqlalchemy import select

from cloud_nte.browser import CloudSite, TaskError
from cloud_nte.models import Account, AccountAutomation, Schedule
from cloud_nte.schemas import ScheduleInput, StrictModel


class CloudParams(StrictModel):
    claim_daily: bool = True
    redeem_expiring: bool = True
    expiry_days: int = Field(default=3, ge=1, le=30)
    timeout_seconds: int = Field(default=180, ge=30, le=600)


class CloudConfig(CloudParams):
    enabled: bool = True
    cron: str = "0 9 * * *"
    timezone: str = "Asia/Shanghai"

    @field_validator("cron")
    @classmethod
    def cron_valid(cls, value):
        ScheduleInput.valid_cron(value)
        return value

    @field_validator("timezone")
    @classmethod
    def zone_valid(cls, value):
        return ScheduleInput.valid_timezone(value)


def ensure_cloud_schedule(db, account):
    from cloud_nte.controller import next_occurrence

    row = db.get(AccountAutomation, account.id)
    if row is None:
        row = AccountAutomation(account_id=account.id, cloud=CloudConfig().model_dump())
        db.add(row)
        db.flush()
    if row.cloud_provisioned or not account.expected_uid or account.auth_status != "ready":
        return row
    config = CloudConfig.model_validate({k: v for k, v in row.cloud.items() if k != "schedule_id"})
    existing = db.scalar(select(Schedule).where(Schedule.account_id == account.id,
                        Schedule.task_id.in_(["cloud_time", "cloud_management"])).order_by(
                            Schedule.created_at))
    if existing:
        config = config.model_copy(update={"cron": existing.cron, "timezone": existing.timezone,
                                          "enabled": existing.enabled})
    schedule = existing or Schedule(account_id=account.id)
    schedule.task_id = "cloud_management"
    schedule.params = CloudParams.model_validate(config.model_dump(include=set(CloudParams.model_fields))).model_dump()
    schedule.cron, schedule.timezone, schedule.enabled = config.cron, config.timezone, config.enabled
    schedule.next_run_at = next_occurrence(config.cron, config.timezone, time.time()) if config.enabled else None
    db.add(schedule)
    db.flush()
    row.cloud, row.cloud_provisioned = {**config.model_dump(), "schedule_id": schedule.id}, True
    return row


def expires_at(value):
    try:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return value / 1000  # The provider renders new Date(expireTime).
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=ZoneInfo("Asia/Shanghai"))
        return parsed.timestamp()
    except (ValueError, TypeError, OverflowError):
        return None


def eligible_gifts(rows, days, now=None):
    now = time.time() if now is None else now
    result = []
    seen = set()
    for row in rows:
        identity = str(row.get("id", ""))
        expiry = expires_at(row.get("expireTime"))
        if (not re.fullmatch(r"[a-zA-Z0-9_-]{1,160}", identity) or identity in seen
                or row.get("giveStatus") != 0 or expiry is None
                or not now < expiry <= now + days * 86400):
            continue
        seen.add(identity)
        result.append({**row, "id": identity, "expires_at": expiry})
    return sorted(result, key=lambda row: row["expires_at"])


async def gift_pages(site):
    page = site.page
    award = page.locator(".first-login-panel:visible")
    if await award.count():
        await award.locator(".tips-panel").click(timeout=3000)
        await award.wait_for(state="hidden", timeout=3000)

    def is_list(response):
        url = urlparse(response.url)
        return url.hostname == "id.wanmei.com" and url.path == "/cloud/game/query/duration/give"

    async with page.expect_response(is_list, timeout=15000) as response:
        await page.locator(".head-board .gift-btn").click(timeout=5000)
    rows = []
    for _ in range(50):
        payload = await (await response.value).json()
        result = payload.get("result")
        if payload.get("code") != 0 or not isinstance(result, dict) or not isinstance(result.get("data"), list):
            raise TaskError("cloud_gifts_unreadable", "官方礼包列表未能确认，未执行领取")
        rows.extend(result["data"])
        if not result.get("next"):
            return rows
        async with page.expect_response(is_list, timeout=15000) as response:
            await page.locator(".gift-popup .list-panel").evaluate(
                "el => {el.scrollTop=el.scrollHeight;el.dispatchEvent(new Event('scroll'))}")
    raise TaskError("cloud_gifts_pagination", "礼包列表超过本轮读取上限，未执行领取")


async def cloud_task(ctx, params):
    site = CloudSite(ctx.browser)
    await site.open()
    await site.require_identity(ctx.expected_uid)
    balance = await site.ready_balance()
    daily = bool(params.claim_daily and balance.get("award_notice_observed"))
    claimed, uncertain = [], []
    if params.redeem_expiring:
        rows = await gift_pages(site)
        receipts = (ctx.account_state or {}).get("cloud_receipts", {})
        candidates = eligible_gifts(rows, params.expiry_days)
        for item in candidates:
            if receipts.get(item["id"], {}).get("state") == "confirmed":
                continue
            await site.require_identity(ctx.expected_uid)
            current = next((r for r in rows if str(r.get("id")) == item["id"]), None)
            if not current or not eligible_gifts([current], params.expiry_days):
                continue
            receipt = {"name": str(item.get("productName", "云游戏礼包"))[:200],
                       "expires_at": item["expires_at"], "state": "pending"}
            await ctx.persist_state("cloud_receipt", item["id"], dict(receipt))
            ctx.log(f"领取临期礼包：{receipt['name']}")
            try:
                button = site.page.locator(f'.gift-popup .item-panel[data-id="{item["id"]}"] .btn')
                async with site.page.expect_response(lambda r: urlparse(r.url).hostname == "id.wanmei.com"
                        and urlparse(r.url).path == "/cloud/game/receive/duration/give", timeout=15000) as received:
                    await button.click(timeout=5000)
                await (await received.value).finished()
            except Exception:
                ctx.log("领取响应未确认，重新读取官方列表核对结果")
            # Always query the provider again, including after a response timeout.
            await site.open()
            await site.require_identity(ctx.expected_uid)
            rows = await gift_pages(site)
            result = next((r for r in rows if str(r.get("id")) == item["id"]), None)
            verified = result is not None and result.get("giveStatus") == 1
            receipt["state"] = "confirmed" if verified else "unknown"
            await ctx.persist_state("cloud_receipt", item["id"], receipt)
            (claimed if verified else uncertain).append({"id": item["id"], **receipt})
    return {"status": "partial" if uncertain else "succeeded" if daily or claimed else "skipped",
            "message": f"免费赠时{'已观察到发放' if daily else '未观察到新增发放'}；确认领取 {len(claimed)} 份临期礼包"
                       + (f"，{len(uncertain)} 份结果待确认" if uncertain else ""),
            "claim_verified": daily, "award_minutes": balance.get("award_minutes") if daily else None,
            "cloud_gifts": claimed, "cloud_gifts_uncertain": uncertain}


def install_cloud_routes(app):
    @app.get("/api/v1/accounts/{account_id}/cloud-management")
    def cloud_config(account_id: str):
        with app.state.sessions() as db:
            account = db.get(Account, account_id)
            if not account:
                raise HTTPException(404, "账号不存在")
            row = db.get(AccountAutomation, account_id)
            content = row.cloud if row else {}
            config = CloudConfig.model_validate({k: v for k, v in content.items() if k != "schedule_id"})
            schedule = db.get(Schedule, content.get("schedule_id")) if content.get("schedule_id") else None
            if schedule:
                config = config.model_copy(update={"cron": schedule.cron, "timezone": schedule.timezone,
                    "enabled": schedule.enabled, **{k: v for k, v in schedule.params.items() if k in CloudParams.model_fields}})
            elif row and row.cloud_provisioned:
                config.enabled = False
            return {**config.model_dump(), "waiting_for_binding": not (account.expected_uid and account.auth_status == "ready"),
                    "schedule_id": schedule.id if schedule else None,
                    "next_run_at": schedule.next_run_at if schedule else None}

    @app.put("/api/v1/accounts/{account_id}/cloud-management")
    def save_cloud(account_id: str, body: CloudConfig):
        from cloud_nte.controller import next_occurrence

        with app.state.sessions.begin() as db:
            account = db.get(Account, account_id)
            if not account:
                raise HTTPException(404, "账号不存在")
            row = db.get(AccountAutomation, account_id)
            if row is None:
                row = AccountAutomation(account_id=account_id)
                db.add(row)
                db.flush()
            old_id = (row.cloud or {}).get("schedule_id")
            schedule = db.get(Schedule, old_id) if old_id else None
            if schedule is None:
                schedule = Schedule(account_id=account_id, task_id="cloud_management")
                db.add(schedule)
            schedule.params = body.model_dump(include=set(CloudParams.model_fields))
            schedule.cron, schedule.timezone, schedule.enabled = body.cron, body.timezone, body.enabled
            schedule.next_run_at = next_occurrence(body.cron, body.timezone, time.time()) if body.enabled else None
            db.flush()
            row.cloud, row.cloud_provisioned = {**body.model_dump(), "schedule_id": schedule.id}, True
        return cloud_config(account_id)
