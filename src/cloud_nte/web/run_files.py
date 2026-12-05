"""Authenticated, account-scoped exports of a single run's diagnostic files."""

import re
import stat
import time
from typing import Literal

from fastapi import HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel
from sqlalchemy import select

from cloud_nte.core.models import Run, RunEvent
from cloud_nte.core.schemas import EventView
from cloud_nte.orchestration.preferences import read_preferences

FileState = Literal["available", "pending", "disabled", "expired", "no_stream", "unavailable"]


class RunFiles(BaseModel):
    recording: FileState
    logs: FileState
    recording_bytes: int | None = None
    expires_at: float | None = None
    retention_days: int
    recording_expires_at: float | None = None
    recording_retention_days: int


def install_run_file_routes(app):
    root = app.state.settings.data_dir / "artifacts"

    def inspect(db, run_id):
        run = db.get(Run, run_id) if re.fullmatch(r"[0-9a-f]{32}", run_id) else None
        if run is None:
            raise HTTPException(404, "运行记录不存在")
        prefs = (run.config_snapshot or {}).get("diagnostics") or {}
        preferences = read_preferences(db)
        days = preferences.retention_days
        recording_days = preferences.recording_retention_days
        pending = run.status in ("queued", "running")
        ended = run.finished_at if run.finished_at is not None else run.created_at
        expires = None if pending else ended + days * 86400
        recording_expires = None if pending else ended + recording_days * 86400
        now = time.time()

        def state(deadline, purged):
            if deadline is None:
                return "pending"
            return "expired" if purged is not None or deadline <= now else "available"

        path = root / (run.id + ".webm")
        size = None
        recording = state(recording_expires, run.recording_purged_at)
        if not prefs.get("save_recordings"):
            recording = "disabled"
        elif run.task_id in {"login", "cloud_time", "cloud_balance", "cloud_management"}:
            recording = "no_stream"
        elif recording == "available":
            try:
                info = path.lstat()
                if stat.S_ISREG(info.st_mode):
                    size = info.st_size
            except OSError:
                pass
            if not size:
                reason = (run.result or {}).get("recording_status")
                recording = "no_stream" if reason == "no_stream" else "unavailable"

        logs = state(expires, run.diagnostics_purged_at) if prefs.get("save_logs", True) else "disabled"
        if (
            logs == "available"
            and db.scalar(select(RunEvent.id).where(RunEvent.run_id == run_id).limit(1)) is None
        ):
            logs = "unavailable"
        return RunFiles(
            recording=recording,
            logs=logs,
            recording_bytes=size,
            expires_at=expires,
            retention_days=days,
            recording_expires_at=recording_expires,
            recording_retention_days=recording_days,
        ), path

    @app.get("/api/v1/runs/{run_id}/files", response_model=RunFiles)
    def files(run_id: str):
        with app.state.sessions() as db:
            return inspect(db, run_id)[0]

    @app.get(
        "/api/v1/runs/{run_id}/files/{kind}",
        response_class=FileResponse,
        responses={
            200: {
                "content": {
                    "video/webm": {"schema": {"type": "string", "format": "binary"}},
                    "application/x-ndjson": {"schema": {"type": "string"}},
                }
            },
            206: {
                "description": "Partial WebM download",
                "content": {
                    "video/webm": {"schema": {"type": "string", "format": "binary"}},
                },
            },
            410: {"description": "Diagnostic file expired"},
        },
    )
    def download(run_id: str, kind: Literal["recording", "logs"]):
        with app.state.sessions() as db:
            metadata, path = inspect(db, run_id)
            state = getattr(metadata, kind)
            if state != "available":
                raise HTTPException(
                    410 if state == "expired" else 404,
                    "文件已超过保留期" if state == "expired" else "本次运行没有可下载的文件",
                )

        headers = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}
        if kind == "recording":
            return FileResponse(
                path, media_type="video/webm", filename=f"cloud-nte-{run_id}.webm", headers=headers
            )

        def lines():
            with app.state.sessions() as db:
                rows = select(RunEvent).where(RunEvent.run_id == run_id).order_by(RunEvent.id)
                for event in db.scalars(rows.execution_options(yield_per=128)):
                    yield EventView.model_validate(event).model_dump_json() + "\n"

        headers["Content-Disposition"] = f'attachment; filename="cloud-nte-{run_id}-log.jsonl"'
        return StreamingResponse(
            lines(), media_type="application/x-ndjson; charset=utf-8", headers=headers
        )
