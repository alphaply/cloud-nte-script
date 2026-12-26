"""FastAPI routes for checking, configuring, and applying application updates."""

from __future__ import annotations

import os

from fastapi import HTTPException
from sqlalchemy import select

from cloud_nte.core.config import bundle_root
from cloud_nte.core.models import AppPreference, Run
from cloud_nte.orchestration.controller import ACTIVE
from cloud_nte.updater.models import (
    PREFERENCE_KEY,
    UpdateApplyResponse,
    UpdateSettingsInput,
    UpdateStatusView,
    validate_optional_http_url,
)
from cloud_nte.updater.service import UpdaterService


def read_updater_settings(db) -> UpdateSettingsInput:
    row = db.get(AppPreference, PREFERENCE_KEY)
    raw = dict(row.value) if row and isinstance(row.value, dict) else {}
    try:
        settings = UpdateSettingsInput.model_validate(raw)
    except ValueError:
        settings = UpdateSettingsInput()

    env_mirror = (os.environ.get("CLOUD_NTE_UPDATE_MIRROR") or "").strip()
    if env_mirror and not settings.update_mirror_url:
        try:
            settings = settings.model_copy(
                update={"update_mirror_url": validate_optional_http_url(env_mirror, allow_template=True)}
            )
        except ValueError:
            pass
    env_docs = (os.environ.get("CLOUD_NTE_UPDATE_DOCS_URL") or "").strip()
    if env_docs and not settings.docs_manifest_url:
        try:
            settings = settings.model_copy(
                update={"docs_manifest_url": validate_optional_http_url(env_docs, allow_template=False)}
            )
        except ValueError:
            pass
    return settings


def update_busy_reason(app) -> str | None:
    controller = app.state.controller
    if controller.workers:
        return "当前有正在运行的云游戏任务，请等待任务空闲后再执行更新"
    inspection_state = controller.inspection.status(include_link=False)
    if inspection_state and inspection_state.get("id"):
        return "当前有正在进行的云诊断台会话，请先结束诊断后再执行更新"
    with app.state.sessions() as db:
        active_run = db.scalar(select(Run.id).where(Run.status.in_(ACTIVE)).limit(1))
        if active_run:
            return "当前队列中仍有运行或排队中的任务，请等待任务空闲后再执行更新"
    return None


def install_updater_routes(app) -> None:
    def service() -> UpdaterService:
        existing = getattr(app.state, "updater_service", None)
        if existing is not None:
            return existing
        created = UpdaterService(bundle_root(), app.state.settings.data_dir)
        app.state.updater_service = created
        return created

    def current_settings() -> UpdateSettingsInput:
        with app.state.sessions() as db:
            return read_updater_settings(db)

    @app.get("/api/v1/system/update", response_model=UpdateStatusView)
    def get_update_status():
        return service().get_status(settings=current_settings())

    @app.post("/api/v1/system/update/check", response_model=UpdateStatusView)
    def check_update():
        return service().check_for_update(settings=current_settings())

    @app.post("/api/v1/system/update/settings", response_model=UpdateStatusView)
    def save_update_settings(body: UpdateSettingsInput):
        with app.state.sessions.begin() as db:
            db.merge(AppPreference(key=PREFERENCE_KEY, value=body.model_dump()))
        return service().get_status(settings=body)

    @app.post("/api/v1/system/update/apply", response_model=UpdateApplyResponse)
    def apply_update():
        updater = service()
        cfg = current_settings()
        if updater.mode == "docker":
            return updater.apply_update(settings=cfg)
        # Only the local desktop host can install this hook. It waits for idle and
        # exits the server before replacing files (including Windows native wheels).
        desktop_update = getattr(app.state, "request_desktop_update", None)
        if callable(desktop_update):
            return desktop_update(updater)
        blocked = update_busy_reason(app)
        if blocked:
            raise HTTPException(status_code=409, detail=blocked)
        result = updater.apply_update(settings=cfg)
        if result.action == "skipped":
            raise HTTPException(status_code=409, detail=result.message)
        if result.ok and result.restart_required:
            restart_hook = getattr(app.state, "request_restart", None)
            if callable(restart_hook):
                restart_hook(1.2)
        return result
