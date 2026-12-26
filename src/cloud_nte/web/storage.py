"""Owner-only storage controls. A preview authorizes one matching snapshot for five minutes."""

import asyncio
import secrets
import time

from fastapi import HTTPException
from fastapi.responses import JSONResponse
from pydantic import Field, StrictBool, field_validator

from cloud_nte.core.schemas import StrictModel
from cloud_nte.orchestration.storage import (
    ACTIVE_RUN,
    Category,
    CleanupResult,
    StorageConflict,
    StorageReport,
    cleanup,
    snapshot,
)


class Selection(StrictModel):
    categories: list[Category] = Field(min_length=1, max_length=3)

    @field_validator("categories")
    @classmethod
    def unique(cls, values):
        if len(set(values)) != len(values):
            raise ValueError("清理项目重复")
        return values


class Preview(Selection):
    token: str
    estimated_bytes: int
    files: int
    history_count: int


class ConfirmCleanup(StrictModel):
    token: str = Field(min_length=32, max_length=64)
    confirm: StrictBool


class StorageGate:
    def __init__(self):
        self.cleaning = False
        self.writers = 0

    async def guard(self, request, call_next):
        # No awaits between checking and reserving. Other mutating routes may be sync
        # endpoints in a thread pool. Count them until the handler has returned.
        if request.method in ("GET", "HEAD", "OPTIONS"):
            return await call_next(request)
        if self.cleaning:
            return JSONResponse({"detail": "正在清理存储，请稍后再试。"}, status_code=409)
        self.writers += 1
        try:
            return await call_next(request)
        finally:
            self.writers -= 1


def busy_reason(app):
    controller = app.state.controller
    if controller.inspection.active:
        return "诊断台正在使用，请结束诊断后再清理。"
    if controller.taygedo.active:
        return "塔吉多签到正在运行，请完成后再清理。"
    with app.state.sessions() as db:
        if controller.workers or db.scalar(ACTIVE_RUN):
            return "有任务正在运行或排队，请空闲后再清理。"
    return None


def install_storage_routes(app):
    gate = StorageGate()
    previews = {}

    def locations():
        return app.state.settings.data_dir, getattr(app.state, "desktop_runtime", None)

    def read(**kwargs):
        with app.state.sessions() as db:
            return snapshot(db, *locations(), **kwargs)

    @app.get("/api/v1/system/storage")
    async def usage() -> StorageReport:
        status = "正在清理，请稍后刷新。" if gate.cleaning else busy_reason(app)
        return (await asyncio.to_thread(read, busy_reason=status)).report

    @app.post("/api/v1/system/storage/preview")
    async def preview(body: Selection) -> Preview:
        if reason := busy_reason(app):
            raise HTTPException(409, reason)
        current = await asyncio.to_thread(read, categories=body.categories)
        token = secrets.token_urlsafe(32)
        if len(previews) >= 8:
            del previews[next(iter(previews))]
        previews[token] = (time.monotonic() + 300, body.categories, current.fingerprint)
        return Preview(
            token=token,
            categories=body.categories,
            estimated_bytes=sum(
                getattr(current.report, k).reclaimable_bytes for k in body.categories
            ),
            files=len(current.files),
            history_count=current.report.history.count,
        )

    @app.post("/api/v1/system/storage/cleanup")
    async def clear(body: ConfirmCleanup) -> CleanupResult:
        if not body.confirm:
            raise HTTPException(422, "请先确认清理所选内容。")
        record = previews.pop(body.token, None)
        if not record or record[0] < time.monotonic():
            raise HTTPException(409, "清理预览已过期，请重新预览。")
        controller = app.state.controller
        if reason := busy_reason(app):
            raise HTTPException(409, reason)
        if (
            gate.writers != 1
            or controller.tick_lock.locked()
            or controller.maintenance_lock.locked()
        ):
            raise HTTPException(409, "正在处理其他操作，请稍后重试。")
        async with controller.tick_lock, controller.maintenance_lock:
            gate.cleaning = controller.taygedo.maintenance = True
            try:
                work = asyncio.create_task(
                    asyncio.to_thread(
                        cleanup,
                        app.state.sessions,
                        *locations(),
                        record[1],
                        record[2],
                    )
                )
                try:
                    return await asyncio.shield(work)
                except asyncio.CancelledError:
                    await work
                    raise
            except StorageConflict as exc:
                raise HTTPException(409, str(exc)) from exc
            finally:
                gate.cleaning = controller.taygedo.maintenance = False

    return gate
