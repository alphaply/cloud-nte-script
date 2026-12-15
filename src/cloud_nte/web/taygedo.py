"""Admin-only Taygedo routes. Never echo request inputs in validation errors."""

import re
from typing import Annotated

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator
from sqlalchemy import select

from cloud_nte.core.models import TaygedoAccount as Account
from cloud_nte.core.models import TaygedoCheckinLog as Log
from cloud_nte.taygedo.client import Rejected, fingerprint
from cloud_nte.taygedo.service import Busy, Service, log_view, view
from cloud_nte.web.sharing import account_scope


class SafeRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def handle(request: Request):
            if account_scope.get():
                raise HTTPException(403, "仅主控台可管理塔吉多账号")
            try:
                return await handler(request)
            except RequestValidationError:
                raise HTTPException(422, "请检查账号信息、手机号、验证码或时间格式") from None
            except Busy:
                raise HTTPException(409, "账号正在操作，请稍后重试") from None
            except LookupError:
                raise HTTPException(404, "未找到塔吉多账号") from None
            except (Rejected, httpx.HTTPError, ValueError, OSError, TypeError):
                raise HTTPException(400, "塔吉多请求失败，请检查登录信息或稍后重试") from None

        return handle


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Tasks(Input):
    app_signin: bool = True
    game_signin: bool = True
    coin_tasks: bool = False
    cloud_duration: bool = True


class Config(Input):
    name: str = Field(min_length=1, max_length=80)
    note: str = Field(default="", max_length=200)
    enabled: bool = True
    daily_time: str = Field(default="09:00", pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")
    tasks: Tasks = Field(default_factory=Tasks)

    @field_validator("name", "note")
    @classmethod
    def safe_text(cls, value, info):
        value = value.strip()
        if (not value and info.field_name == "name") or re.search(
            r"(?i)authorization|bearer ", value
        ):
            raise ValueError
        return re.sub(r"(1[0-9]{2})[0-9]{4}([0-9]{4})", r"\1****\2", value)


class Phone(Input):
    phone: str = Field(pattern=r"^1[0-9]{10}$")


class Password(Phone):
    password: SecretStr = Field(min_length=1, max_length=256)
    remember: bool = True


class Verify(Phone):
    code: str = Field(pattern=r"^[0-9]{4,8}$")


class Checkin(Input):
    force: bool = False


async def service(request: Request):
    return request.app.state.controller.taygedo


Backend = Annotated[Service, Depends(service)]
router = APIRouter(prefix="/api/v1/taygedo", route_class=SafeRoute)


@router.get("/accounts")
async def accounts(svc: Backend):
    with svc.sessions() as db:
        return [view(r) for r in db.scalars(select(Account).order_by(Account.created_at))]


@router.post("/accounts")
async def create(svc: Backend, body: Config):
    row = Account(**body.model_dump(), device=fingerprint())
    svc.save(row)
    return view(row)


@router.put("/accounts/{account_id}")
async def update(svc: Backend, account_id: str, body: Config):
    with svc.reserve(account_id) as row:
        for key, value in body.model_dump(exclude_unset=True).items():
            setattr(row, key, {**row.tasks, **value} if key == "tasks" else value)
        svc.save(row)
        return view(row)


@router.delete("/accounts/{account_id}")
async def remove(svc: Backend, account_id: str):
    with svc.reserve(account_id) as row, svc.sessions.begin() as db:
        db.delete(row)
    return {"deleted": True}


@router.post("/accounts/{account_id}/login/password")
async def password(svc: Backend, account_id: str, body: Password):
    return await svc.login(
        account_id, body.phone, password=body.password.get_secret_value(), remember=body.remember
    )


@router.post("/accounts/{account_id}/login/sms/send")
async def send(svc: Backend, account_id: str, body: Phone):
    return await svc.login(account_id, body.phone)


@router.post("/accounts/{account_id}/login/sms/verify")
async def verify(svc: Backend, account_id: str, body: Verify):
    return await svc.login(account_id, body.phone, sms=body.code)


@router.post("/accounts/{account_id}/checkin")
async def checkin(svc: Backend, account_id: str, body: Checkin = Checkin()):
    return await svc.run(account_id, body.force)


@router.post("/checkin-all")
async def checkin_all(svc: Backend, body: Checkin = Checkin()):
    return await svc.batch(body.force)


@router.get("/logs")
@router.get("/accounts/{account_id}/logs")
async def logs(
    svc: Backend,
    account_id: str | None = None,
    limit: int = Query(30, ge=1, le=100),
    offset: int = Query(0, ge=0),
):
    query = select(Log).order_by(Log.started_at.desc(), Log.id.desc())
    if account_id is not None:
        query = query.where(Log.taygedo_account_id == account_id)
    with svc.sessions() as db:
        return [log_view(row) for row in db.scalars(query.offset(offset).limit(limit))]
