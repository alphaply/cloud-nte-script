"""System and account settings share validation and the planning resolver."""

from fastapi import HTTPException
from sqlalchemy import select

from cloud_nte.core.models import Account, AppPreference, RoutinePlan
from cloud_nte.planning.advanced import (
    Advanced,
    Overrides,
    effective_settings,
    global_defaults,
    overrides,
)
from cloud_nte.planning.plans import sync_schedules


def sync_clock(db, account, before, after):
    if before == after:
        return
    for plan in db.scalars(select(RoutinePlan).where(RoutinePlan.account_id == account.id)):
        if not (plan.content.get("inherit_advanced") or plan.content.get("inherit_timeout")):
            continue
        content = dict(plan.content)
        if before.timezone != after.timezone and content.get("inherit_advanced") and content.get("weekday"):
            content["timings"] = [
                {**t, "timezone": after.timezone} for t in content.get("timings", [])
            ]
        if content.get("inherit_timeout"):
            content["timeout_seconds"] = after.default_timeout_minutes * 60
        if plan.content != content:
            plan.content = content
            plan.revision += 1
            sync_schedules(db, plan)


def install_advanced_routes(app):
    def account_for(db, account_id):
        account = db.get(Account, account_id)
        if not account:
            raise HTTPException(404, "账号不存在")
        return account

    def view(db, account):
        defaults = global_defaults(db)
        return {
            "global_defaults": defaults,
            "override": overrides(account).document(),
            "effective": effective_settings(account, defaults),
        }

    @app.get("/api/v1/settings/advanced")
    def get_advanced():
        with app.state.sessions() as db:
            return global_defaults(db)

    @app.put("/api/v1/settings/advanced")
    def put_advanced(body: Advanced):
        with app.state.sessions.begin() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            old = global_defaults(db)
            if old.execution != body.execution:
                for account in db.scalars(select(Account)):
                    sync_clock(
                        db,
                        account,
                        effective_settings(account, old).execution,
                        effective_settings(account, body).execution,
                    )
            db.merge(AppPreference(key="advanced_defaults", value=body.model_dump(mode="json")))
            return body

    @app.get("/api/v1/accounts/{account_id}/advanced-settings")
    def get_overrides(account_id: str):
        with app.state.sessions() as db:
            return view(db, account_for(db, account_id))

    @app.put("/api/v1/accounts/{account_id}/advanced-settings")
    def put_overrides(account_id: str, body: Overrides):
        with app.state.sessions.begin() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            account = account_for(db, account_id)
            before = effective_settings(account).execution
            account.week_settings = {
                **(account.week_settings or {}),
                "advanced_override": body.document(),
            }
            sync_clock(db, account, before, effective_settings(account).execution)
            return view(db, account)
