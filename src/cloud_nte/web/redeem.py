"""Per-account redemption ledger. Manual marks never send input to the game."""

import time
from typing import Literal

from fastapi import HTTPException
from pydantic import Field
from sqlalchemy import and_, event, func, select
from sqlalchemy.orm import Session

from cloud_nte.core.models import (
    Account,
    AccountRedeemCodeState,
    RemoteRedeemCode,
    RoutinePlan,
    Run,
    Schedule,
)
from cloud_nte.core.remote_catalog import code_expired, read_settings, sync_now
from cloud_nte.core.schemas import RunView, StrictModel
from cloud_nte.game.modules.daily.redeem import eligible_codes
from cloud_nte.web.sharing import account_scope


@event.listens_for(Session, "before_flush")
def prevent_shared_redemption(db, *_):
    # Shared links may edit plans and start routine_plan, but they may not
    # bypass the owner-only ledger by embedding redemption in a checklist.
    if not account_scope.get():
        return
    for obj in db.new | db.dirty:
        if isinstance(obj, RoutinePlan):
            plan = obj.content
        elif isinstance(obj, Run) and obj in db.new:
            plan = (obj.config_snapshot or {}).get("plan")
        elif isinstance(obj, Schedule) and obj.enabled and obj.task_id == "daily_routine":
            plan = db.scalar(select(RoutinePlan.content).where(
                RoutinePlan.account_id == obj.account_id, RoutinePlan.is_default.is_(True),
            ))
        else:
            continue
        if any(m["kind"] == "redeem" and m.get("enabled", True) for m in (plan or {}).get("modules", [])):
            raise HTTPException(403, "分享链接不能安排或启动自动领兑换码")


class ManualMark(StrictModel):
    region: Literal["国服", "国际服"]
    code: str = Field(pattern=r"^[A-Za-z0-9_-]{2,64}$")
    status: Literal["redeemed", "ignored", "unredeemed"]


def _account(db, account_id):
    if not db.get(Account, account_id):
        raise HTTPException(404, "账号不存在")


def redeem_counts(db, account_ids):
    now = time.time()
    remote = RemoteRedeemCode
    available = {
        (item.region, item.code.lower())
        for item in db.execute(select(remote.region, remote.code, remote.status, remote.expires_at))
        if not code_expired(item, now)
    }
    counts = dict.fromkeys(account_ids, len(available))
    state = AccountRedeemCodeState
    if available:
        for account_id, region, code in db.execute(
            select(state.account_id, state.region, state.code).where(
                state.account_id.in_(account_ids), state.status.not_in(("unredeemed", "failed"))
            )
        ):
            if (region, code.lower()) in available:
                counts[account_id] -= 1
    return counts


def account_codes(db, account_id):
    _account(db, account_id)
    remote, local = RemoteRedeemCode, AccountRedeemCodeState
    query = (
        select(remote, local)
        .outerjoin(
            local,
            and_(
                local.account_id == account_id,
                local.region == remote.region,
                func.lower(local.code) == func.lower(remote.code),
            ),
        )
        .order_by(remote.verified_at.desc(), remote.region, remote.code)
    )
    now = time.time()
    items = []
    for item, state in db.execute(query):
        status = state.status if state else "unredeemed"
        if status in ("unredeemed", "failed") and code_expired(item, now):
            status = "expired"
        items.append(
            {
                "region": item.region,
                "code": item.code,
                "event": item.event,
                "rewards": item.rewards,
                "verified_at": item.verified_at,
                "expires_at": item.expires_at,
                "sources": item.sources,
                "remote_status": item.status,
                "status": status,
                "redeemable": status in ("unredeemed", "failed"),
                "source": state.source if state else "sync",
                "game_feedback": state.game_feedback if state else "",
                "last_attempt_at": state.last_attempt_at if state else None,
                "redeemed_at": state.redeemed_at if state else None,
            }
        )
    return {"codes": items, "redeemable_count": sum(row["redeemable"] for row in items)}


def pending_redeem_codes(db, account_id, *, retry_failed=False):
    rows = eligible_codes(account_codes(db, account_id)["codes"], retry_failed=retry_failed)
    return [{key: row[key] for key in ("region", "code", "status", "expires_at")} for row in rows]


def code_state(db, account_id, region, code):
    state = AccountRedeemCodeState
    return db.scalar(select(state).where(
        state.account_id == account_id, state.region == region, func.lower(state.code) == code.lower(),
    ))


def install_redeem_routes(app):
    base = "/api/v1/accounts/{account_id}/redeem-codes"

    @app.get(base)
    def list_codes(account_id: str):
        with app.state.sessions() as db:
            return account_codes(db, account_id)

    @app.post(base + "/run", response_model=RunView, status_code=202)
    def run_codes(account_id: str):
        with app.state.sessions.begin() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            if not pending_redeem_codes(db, account_id):
                raise HTTPException(409, "没有可领取的国服兑换码")
            run = app.state.controller.enqueue(db, account_id, "redeem_codes", {})
            return RunView.model_validate(run)

    @app.post(base + "/mark")
    def mark_code(account_id: str, body: ManualMark):
        with app.state.sessions.begin() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            _account(db, account_id)
            item = db.scalar(
                select(RemoteRedeemCode).where(
                    RemoteRedeemCode.region == body.region,
                    func.lower(RemoteRedeemCode.code) == body.code.lower(),
                )
            )
            if item is None:
                raise HTTPException(404, "当前目录中没有此兑换码")
            state = code_state(db, account_id, body.region, body.code)
            if not state:
                state = AccountRedeemCodeState(account_id=account_id, region=item.region, code=item.code)
                db.add(state)
            state.status = body.status
            state.source = "manual_mark"
            state.redeemed_at = time.time() if body.status == "redeemed" else None
            return account_codes(db, account_id)

    @app.post(base + "/sync")
    def sync_codes(account_id: str):
        with app.state.sessions.begin() as db:
            _account(db, account_id)
            settings = read_settings(db)
        with app.state.sessions() as db:
            return sync_now(db, app.state.settings.data_dir, settings)
