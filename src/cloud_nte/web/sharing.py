"""Revocable account capabilities, isolated cookie paths and scoped ORM access."""

import base64
import hmac
import re
import uuid
from contextvars import ContextVar

from fastapi import HTTPException, Request, Response
from itsdangerous import BadSignature, SignatureExpired
from pydantic import Field
from sqlalchemy import event, select
from sqlalchemy.orm import Session, with_loader_criteria
from starlette.requests import HTTPConnection
from starlette.responses import JSONResponse

from cloud_nte.core.auth import COOKIE, private_secret
from cloud_nte.core.models import (
    Account,
    AccountAutomation,
    AccountShare,
    CloudReceipt,
    NotificationDelivery,
    RoutinePlan,
    Run,
    RunEvent,
    Schedule,
)
from cloud_nte.core.schemas import StrictModel
from cloud_nte.web.system_settings import read_execution

SHARE_COOKIE = "cloud_nte_account"
account_scope: ContextVar[str | None] = ContextVar("account_scope", default=None)
share_scope: ContextVar[dict | None] = ContextVar("share_scope", default=None)
SHARED_TASKS = {"login", "daily_routine", "routine_plan", "stamina_farm", "weekly_boss",
                "city_vitality", "cloud_time", "cloud_management", "cloud_balance", "account_status",
                "cultivation_plan", "gift_inventory"}


@event.listens_for(Session, "do_orm_execute")
def scope_queries(execute_state):
    account_id = account_scope.get()
    if not account_id:
        return
    options = [with_loader_criteria(Account, Account.id == account_id, include_aliases=True)]
    for model in (Run, Schedule, RoutinePlan, AccountAutomation, CloudReceipt):
        options.append(with_loader_criteria(model, model.account_id == account_id,
                                            include_aliases=True))
    options.append(with_loader_criteria(
        RunEvent, RunEvent.run_id.in_(select(Run.id).where(Run.account_id == account_id)),
        include_aliases=True))
    options.append(with_loader_criteria(
        NotificationDelivery, NotificationDelivery.run_id.in_(select(Run.id).where(Run.account_id == account_id)),
        include_aliases=True))
    execute_state.statement = execute_state.statement.options(*options)


@event.listens_for(Session, "before_flush")
def scope_writes(db, *_):
    account_id = account_scope.get()
    if not account_id:
        return
    for obj in db.new | db.dirty | db.deleted:
        if isinstance(obj, Account):
            allowed = obj.id == account_id and obj not in db.new and obj not in db.deleted
        elif isinstance(obj, (Run, Schedule, RoutinePlan, AccountAutomation, CloudReceipt)):
            allowed = obj.account_id == account_id
            if isinstance(obj, (Run, Schedule)):
                allowed = allowed and obj.task_id in SHARED_TASKS
        elif isinstance(obj, (RunEvent, NotificationDelivery)):
            allowed = db.get(Run, obj.run_id) is not None
        else:
            allowed = False
        if not allowed:
            raise HTTPException(403, "此链接只能管理指定账号")


def link_token(app, share):
    secret = private_secret(app.state.settings.data_dir / ".share-secret").encode()
    message = f"account-share:v1:{share.id}:{share.account_id}:{share.generation}".encode()
    return base64.urlsafe_b64encode(hmac.digest(secret, message, "sha256")).decode().rstrip("=")


def share_valid(app, principal=None):
    principal = principal or share_scope.get()
    if not principal:
        return False
    try:
        payload = app.state.auth.serializer().loads(principal["cookie"], max_age=30 * 86400)
    except (BadSignature, SignatureExpired):
        return False
    with app.state.sessions() as db:
        row = db.get(AccountShare, principal["id"])
        return bool(row and row.enabled and payload == {
            "role": "account", "share_id": row.id, "generation": row.generation,
            "account_id": row.account_id,
        })


def authorized(app, connection):
    if share_scope.get():
        return share_valid(app)
    auth = app.state.auth
    return auth.valid(connection.cookies.get(COOKIE)) or auth.valid_bearer(
        connection.headers.get("authorization", "")
    )


def allowed_path(path, method):
    route = path.removeprefix("/api/v1")
    if method == "GET" and route in {
        "/auth/status", "/accounts", "/runs", "/runs/history", "/runs/active", "/schedules", "/tasks", "/modules",
        "/routine/catalog", "/diagnostics", "/queue/stats", "/health",
    }:
        return True
    if re.fullmatch(r"/accounts/[a-f0-9]{32}(?:/(?:routine(?:/preview|/presets/[^/]+)?|activity|statistics|advanced-settings|stamina-preview|plans(?:/[^/]+(?:/[^/]+)?)?|week-plan|volleyball-players|cloud-management))?", route):
        return not (method in {"POST", "DELETE"} and route.count("/") == 2)
    if re.fullmatch(r"/runs/[a-f0-9]{32}", route) and method == "DELETE":
        return True
    if re.fullmatch(r"/accounts/[a-f0-9]{32}/notifications", route):
        return method in {"GET", "PUT"}
    if re.fullmatch(r"/accounts/[a-f0-9]{32}/(?:police-teams|auction-analysis)", route):
        return method == "GET"
    if re.fullmatch(r"/accounts/[a-f0-9]{32}/notifications/test", route):
        return method == "POST"
    if re.fullmatch(r"/runs/[a-f0-9]{32}/(?:event-page|files(?:/(?:recording|logs))?)", route):
        return method == "GET"
    if re.fullmatch(r"/runs(?:/[a-f0-9]{32}(?:/(?:cancel|retry|events|stream|artifact|control|preview|metrics|modules))?)?", route):
        return method in {"GET", "POST", "WEBSOCKET"}
    if re.fullmatch(r"/schedules(?:/[a-f0-9]{32})?", route):
        return method in {"GET", "POST", "PUT", "DELETE"}
    return route in {"/routine/combat-profiles/validate", "/routine/trackless-realm/preview"} and method == "POST"


class AccountScopeMiddleware:
    """The prefix is mandatory: owner cookies never elevate a shared request."""

    def __init__(self, app, owner_app):
        self.app, self.owner_app = app, owner_app

    async def __call__(self, scope, receive, send):
        if scope["type"] not in {"http", "websocket"}:
            return await self.app(scope, receive, send)
        match = re.match(r"^/api/v1/s/([a-f0-9]{32})(/.*)$", scope["path"])
        if not match:
            return await self.app(scope, receive, send)
        connection = HTTPConnection(scope)
        cookie = connection.cookies.get(SHARE_COOKIE, "")
        principal = {"id": match[1], "cookie": cookie}
        path = "/api/v1" + match[2]
        valid = share_valid(self.owner_app, principal)
        allowed = allowed_path(path, "WEBSOCKET" if scope["type"] == "websocket"
                               else scope["method"])
        if not valid or not allowed:
            if scope["type"] == "websocket":
                return await send({"type": "websocket.close", "code": 1008})
            return await JSONResponse({"detail": "分享链接已失效，请使用有效链接" if not valid
                                      else "此链接不能访问总管理设置"},
                                     status_code=401 if not valid else 403,
                                     headers={"Cache-Control": "no-store"})(scope, receive, send)
        with self.owner_app.state.sessions() as db:
            row = db.get(AccountShare, match[1])
            account_id = row.account_id
        scoped = dict(scope, path=path, raw_path=path.encode())
        token = account_scope.set(account_id)
        capability = share_scope.set(principal)
        try:
            await self.app(scoped, receive, send)
        finally:
            share_scope.reset(capability)
            account_scope.reset(token)


class ShareLogin(StrictModel):
    token: str = Field(min_length=32, max_length=256)


def install_sharing(app):
    app.add_middleware(AccountScopeMiddleware, owner_app=app)

    def share_view(db, request, row):
        if row is None:
            return {"enabled": False, "url": None}
        base = read_execution(db).public_base_url or str(request.base_url).rstrip("/")
        return {"enabled": row.enabled, "id": row.id,
                "url": f"{base}/s/{row.id}#key={link_token(app, row)}" if row.enabled else None}

    @app.get("/api/v1/accounts/{account_id}/share")
    def get_share(account_id: str, request: Request):
        with app.state.sessions() as db:
            if not db.get(Account, account_id):
                raise HTTPException(404, "账号不存在")
            return share_view(db, request, db.scalar(select(AccountShare).where(
                AccountShare.account_id == account_id)))

    @app.post("/api/v1/accounts/{account_id}/share")
    def create_share(account_id: str, request: Request):
        with app.state.sessions.begin() as db:
            if not db.get(Account, account_id):
                raise HTTPException(404, "账号不存在")
            row = db.scalar(select(AccountShare).where(AccountShare.account_id == account_id))
            if row is None:
                row = AccountShare(account_id=account_id)
                db.add(row)
            elif not row.enabled:
                row.enabled, row.generation = True, uuid.uuid4().hex
            db.flush()
            return share_view(db, request, row)

    @app.delete("/api/v1/accounts/{account_id}/share")
    def revoke_share(account_id: str):
        with app.state.sessions.begin() as db:
            row = db.scalar(select(AccountShare).where(AccountShare.account_id == account_id))
            if row:
                row.enabled, row.generation = False, uuid.uuid4().hex
        return {"ok": True}

    @app.post("/api/v1/shares/{share_id}/session")
    def share_login(share_id: str, body: ShareLogin, response: Response):
        with app.state.sessions() as db:
            row = db.get(AccountShare, share_id)
            if not row or not row.enabled or not hmac.compare_digest(body.token, link_token(app, row)):
                raise HTTPException(401, "分享链接已失效")
            cookie = app.state.auth.serializer().dumps({"role": "account", "share_id": row.id,
                "generation": row.generation, "account_id": row.account_id})
            response.set_cookie(SHARE_COOKIE, cookie, httponly=True, samesite="strict",
                                secure=app.state.settings.cookie_secure, max_age=30 * 86400,
                                path=f"/api/v1/s/{share_id}")
            return {"account_id": row.account_id, "authenticated": True}
