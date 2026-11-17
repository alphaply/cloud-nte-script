"""Persistent owner settings and conservative, container-aware capacity estimates."""

import math
import os
from pathlib import Path
from urllib.parse import urlparse

import psutil
from fastapi import Request, Response
from pydantic import Field, field_validator

from cloud_nte.auth import COOKIE
from cloud_nte.models import AppPreference
from cloud_nte.schemas import StrictModel


class ExecutionSettings(StrictModel):
    concurrency: int = Field(default=1, ge=1, le=8)
    public_base_url: str = Field(default="", max_length=512)

    @field_validator("public_base_url")
    @classmethod
    def valid_url(cls, value):
        value = value.strip().rstrip("/")
        if value:
            url = urlparse(value)
            if (url.scheme not in {"http", "https"} or not url.netloc or url.username
                    or url.password or url.query or url.fragment or url.path):
                raise ValueError("外部地址应为 http(s)://域名[:端口]，不含路径或登录信息")
        return value


class AccessSettings(StrictModel):
    enabled: bool
    password: str | None = Field(default=None, min_length=8, max_length=256)


def read_execution(db):
    row = db.get(AppPreference, "execution")
    return ExecutionSettings.model_validate(row.value if row else {})


def _read(path):
    try:
        return Path(path).read_text().strip()
    except OSError:
        return ""


def resources(worker_memory_mb=0):
    memory = psutil.virtual_memory()
    cpus = psutil.cpu_count() or 1
    try:
        cpus = min(cpus, len(os.sched_getaffinity(0)))
    except AttributeError:
        pass
    quota = _read("/sys/fs/cgroup/cpu.max").split()
    if not quota:
        quota = [_read("/sys/fs/cgroup/cpu/cpu.cfs_quota_us"),
                 _read("/sys/fs/cgroup/cpu/cpu.cfs_period_us")]
    if len(quota) == 2 and all(s.isdigit() for s in quota) and int(quota[1]) > 0:
        cpus = min(cpus, int(quota[0]) / int(quota[1]))
    total, available = memory.total, memory.available
    limit = _read("/sys/fs/cgroup/memory.max") or _read(
        "/sys/fs/cgroup/memory/memory.limit_in_bytes")
    used = _read("/sys/fs/cgroup/memory.current") or _read(
        "/sys/fs/cgroup/memory/memory.usage_in_bytes")
    if limit.isdigit() and used.isdigit():
        total = min(total, int(limit))
        available = min(available, max(0, int(limit) - int(used)))
    gib = 1024 ** 3
    budget = max(0, available + worker_memory_mb * 1024 ** 2 - 2 * gib)
    recommended = max(1, min(4, math.floor(cpus / 4), math.floor(budget / (3 * gib))))
    return {"cpu_count": cpus, "memory_total_gib": round(total / gib, 1),
            "memory_available_gib": round(available / gib, 1), "recommended": recommended,
            "basis": "每路按 4 个逻辑 CPU、3 GiB 内存估算，保留 2 GiB 空闲；建议最多 4 路"}


def install_system_routes(app):
    @app.get("/api/v1/settings/execution", response_model=ExecutionSettings)
    def execution():
        with app.state.sessions() as db:
            return read_execution(db)

    @app.put("/api/v1/settings/execution", response_model=ExecutionSettings)
    def save_execution(body: ExecutionSettings):
        with app.state.sessions.begin() as db:
            db.merge(AppPreference(key="execution", value=body.model_dump()))
        return body

    @app.get("/api/v1/settings/access")
    def access():
        auth = app.state.auth
        return {"enabled": auth.enabled, "startup_override": auth.override,
                "password_configured": bool(auth.config.get("password_hash") or auth.token_hash)}

    @app.put("/api/v1/settings/access")
    def save_access(body: AccessSettings, response: Response):
        auth = app.state.auth
        auth.configure(body.enabled, body.password)
        app.state.settings.auth_enabled = auth.enabled
        if auth.enabled:
            response.set_cookie(COOKIE, auth.session(), httponly=True, samesite="strict",
                                secure=app.state.settings.cookie_secure, max_age=43200)
        else:
            response.delete_cookie(COOKIE)
        return access()

    @app.get("/api/v1/system/resources")
    def capacity(request: Request):
        return resources(sum(w.get("metrics", {}).get("tree_rss_mb", 0)
                             for w in request.app.state.controller.workers.values()))
