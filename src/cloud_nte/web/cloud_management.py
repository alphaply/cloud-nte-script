"""Official cloud-page checks, shared by manual and weekly runs."""

import asyncio
import re
import time
from datetime import datetime
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

from fastapi import HTTPException

from cloud_nte.core.models import Account, CloudReceipt
from cloud_nte.core.schemas import CloudParams
from cloud_nte.planning.plans import account_defaults
from cloud_nte.runtime.browser import CloudSite, TaskError


def cloud_defaults(account):
    base, _, settings = account_defaults(account)
    return CloudParams.model_validate(settings.get("cloud_check", {}).get("cloud", base.cloud))


def day_receipt(uid, zone):
    day = datetime.fromtimestamp(time.time(), ZoneInfo(zone)).date().isoformat()
    return f"day:{uid}:{day}"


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


async def check_official_site(ctx, params):
    site = CloudSite(ctx.browser)
    await site.open()
    await site.require_identity(ctx.expected_uid)
    balance = await site.ready_balance()
    recorder = getattr(ctx.browser, "recording", None)
    if recorder is not None:
        await recorder.official_frame(site.page, ".login-after-panel .duration-panel.free:visible", "已读取免费时长")
        if balance.get("award_notice_observed"):
            await recorder.official_frame(site.page, ".first-login-panel:visible .tips-panel", "官方赠时提示")
    daily = bool(params.claim_daily and balance.get("award_notice_observed"))
    claimed, uncertain = [], []
    if params.redeem_expiring:
        rows = await gift_pages(site)
        if recorder is not None:
            await recorder.official_frame(site.page, ".gift-popup:visible", "已打开并核对临期礼包")
        receipts = (ctx.account_state or {}).get("cloud_receipts", {})
        async def save_gift(key, details):
            await ctx.persist_state("cloud_receipt", key, dict(details))
            receipts[key] = dict(details)

        by_id = {str(r.get("id")): r for r in rows}
        for key, old in list(receipts.items()):
            if old.get("state") not in {"pending", "unknown"}:
                continue
            current = by_id.get(key, {})
            if current.get("giveStatus") == 1:
                await save_gift(key, {**old, "state": "confirmed"})
                claimed.append(key)
            elif old.get("expires_at", 0) > time.time():
                uncertain.append(key)
        for item in eligible_gifts(rows, params.expiry_days):
            if item["id"] in receipts:
                continue
            await site.require_identity(ctx.expected_uid)
            current = next((r for r in rows if str(r.get("id")) == item["id"]), None)
            if not current or not eligible_gifts([current], params.expiry_days):
                continue
            receipt = {"name": str(item.get("productName", "云游戏礼包"))[:200],
                       "expires_at": item["expires_at"], "state": "pending"}
            await save_gift(item["id"], receipt)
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
            if recorder is not None:
                await recorder.official_frame(site.page, ".gift-popup:visible", "重读礼包列表核对提交结果")
            result = next((r for r in rows if str(r.get("id")) == item["id"]), None)
            verified = result is not None and result.get("giveStatus") == 1
            receipt["state"] = "confirmed" if verified else "unknown"
            await save_gift(item["id"], receipt)
            (claimed if verified else uncertain).append({"id": item["id"], **receipt})
    return {"status": "partial" if uncertain else "succeeded" if daily or claimed else "skipped",
            "message": f"免费赠时{'已观察到发放' if daily else '未观察到新增发放'}；确认领取 {len(claimed)} 份临期礼包"
                       + (f"，{len(uncertain)} 份结果待确认" if uncertain else ""),
            "claim_verified": daily, "award_minutes": balance.get("award_minutes") if daily else None,
            "cloud_gifts": claimed, "cloud_gifts_uncertain": uncertain}


async def cloud_task(ctx, params):
    if not params.claim_daily and not params.redeem_expiring:
        return {"status": "skipped", "message": "两项云检查均已关闭"}
    zone = (getattr(ctx, "routine_config", None) or {}).get("timezone", "Asia/Shanghai")
    identity = day_receipt(ctx.expected_uid, zone)
    if ctx.account_state is None:
        ctx.account_state = {}
    receipts = ctx.account_state.setdefault("cloud_receipts", {})
    if receipts.get(identity, {}).get("state") == "confirmed":
        return {"status": "skipped", "message": "今日已检查"}
    async with asyncio.timeout(params.timeout_seconds):
        result = await check_official_site(ctx, params)
    if not result["cloud_gifts_uncertain"]:
        receipt = {"state": "confirmed"}
        await ctx.persist_state("cloud_receipt", identity, receipt)
        receipts[identity] = receipt
    return result


def install_cloud_routes(app):
    @app.get("/api/v1/accounts/{account_id}/cloud-management")
    def cloud_config(account_id: str):
        with app.state.sessions() as db:
            account = db.get(Account, account_id)
            if not account:
                raise HTTPException(404, "账号不存在")
            zone = account_defaults(account)[1]
            receipt = db.get(CloudReceipt, (account.id, day_receipt(account.expected_uid, zone)))
            return {**cloud_defaults(account).model_dump(), "timezone": zone,
                    "checked_today": bool(receipt and receipt.state == "confirmed"),
                    "waiting_for_binding": not (account.expected_uid and account.auth_status == "ready")}

    @app.put("/api/v1/accounts/{account_id}/cloud-management")
    def save_cloud(account_id: str, body: CloudParams):
        with app.state.sessions.begin() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            account = db.get(Account, account_id)
            if not account:
                raise HTTPException(404, "账号不存在")
            settings = account.week_settings or {}
            defaults = {**settings.get("module_defaults", {}), "cloud_check": {"cloud": body.model_dump()}}
            account.week_settings = {**settings, "module_defaults": defaults}
        return cloud_config(account_id)
