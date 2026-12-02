import asyncio

from fastapi import HTTPException

from cloud_nte.core.models import Account
from cloud_nte.orchestration.notifications import (
    NotificationEdit,
    NotificationView,
    effective_settings,
    message_fields,
    settings_for,
    store_settings,
    view,
)
from cloud_nte.runtime.notifications import deliver
from cloud_nte.web.sharing import share_scope


def install_notification_routes(app):
    def target(db, account_id):
        if account_id is None:
            return None
        account = db.get(Account, account_id)
        if account is None:
            raise HTTPException(404, "账号不存在")
        return account

    @app.get("/api/v1/settings/notifications", response_model=NotificationView)
    def global_settings():
        with app.state.sessions() as db:
            return view(settings_for(db, None))

    @app.get("/api/v1/accounts/{account_id}/notifications", response_model=NotificationView)
    def account_settings(account_id: str):
        with app.state.sessions() as db:
            return view(settings_for(db, target(db, account_id)), settings_for(db, None))

    def save(account_id, body):
        with app.state.sessions.begin() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            return store_settings(db, target(db, account_id), body, shared=bool(share_scope.get()))

    @app.put("/api/v1/settings/notifications", response_model=NotificationView)
    def save_global(body: NotificationEdit):
        return save(None, body)

    @app.put("/api/v1/accounts/{account_id}/notifications", response_model=NotificationView)
    def save_account(account_id: str, body: NotificationEdit):
        return save(account_id, body)

    async def send_test(account_id):
        with app.state.sessions() as db:
            account = target(db, account_id)
            if share_scope.get() and settings_for(db, account).get("mode") == "inherit":
                raise HTTPException(403, "全局渠道的测试通知由管理员发送")
            config = effective_settings(db, account)
            if config.get("mode") != "custom" or not config.get("channels"):
                raise HTTPException(422, "请先启用并保存通知渠道")
            fields = message_fields(account)
        channels = config["channels"]
        results = await asyncio.gather(
            *(asyncio.to_thread(deliver, ch, config, fields) for ch in channels)
        )
        return [
            {"channel": ch, "ok": ok, "message": detail}
            for ch, (ok, detail) in zip(channels, results)
        ]

    @app.post("/api/v1/settings/notifications/test")
    async def test_global():
        return await send_test(None)

    @app.post("/api/v1/accounts/{account_id}/notifications/test")
    async def test_account(account_id: str):
        return await send_test(account_id)
