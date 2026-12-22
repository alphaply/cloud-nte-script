"""Persistent owner settings and conservative, container-aware capacity estimates."""

import math
import os
from pathlib import Path
from urllib.parse import urlparse

import psutil
from fastapi import Request, Response
from pydantic import Field, field_validator

from cloud_nte.core.auth import COOKIE
from cloud_nte.core.models import AppPreference
from cloud_nte.core.remote_catalog import (
    DEFAULT_SOURCES,
    PREFERENCE,
    RemoteCatalogSettings,
    load_sync_status,
    probe_sources,
    read_settings,
    sync_now,
)
from cloud_nte.core.schemas import StrictModel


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


class VisionLLMSettings(StrictModel):
    enabled: bool = False
    base_url: str = Field(default="", max_length=512)
    model: str = Field(default="gpt-4o-mini", min_length=1, max_length=128)
    api_key: str | None = Field(default=None, max_length=512)
    clear_api_key: bool = False
    timeout_seconds: float = Field(default=6.0, ge=2.0, le=20.0)

    @field_validator("base_url")
    @classmethod
    def valid_base_url(cls, value):
        value = value.strip().rstrip("/")
        if value:
            url = urlparse(value)
            if url.scheme not in {"http", "https"} or not url.netloc or url.query or url.fragment:
                raise ValueError("接口地址应为有效的 http(s):// 地址")
        return value


class VisionLLMView(StrictModel):
    enabled: bool
    base_url: str
    model: str
    timeout_seconds: float
    api_key_configured: bool


def read_vision_llm(db) -> dict:
    row = db.get(AppPreference, "vision_llm")
    raw = dict(row.value) if row and isinstance(row.value, dict) else {}
    return {
        "enabled": bool(raw.get("enabled", False)),
        "base_url": str(raw.get("base_url", "")),
        "model": str(raw.get("model") or "gpt-4o-mini"),
        "api_key": raw.get("api_key") or None,
        "timeout_seconds": float(raw.get("timeout_seconds", 6.0)),
    }


def vision_llm_view(raw: dict) -> dict:
    return {
        "enabled": raw["enabled"],
        "base_url": raw["base_url"],
        "model": raw["model"],
        "timeout_seconds": raw["timeout_seconds"],
        "api_key_configured": bool(raw.get("api_key")),
    }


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
    catalog = "/api/v1/settings/remote-catalog"

    def current_settings():
        with app.state.sessions() as db:
            return read_settings(db)

    @app.get(catalog)
    def get_catalog_settings():
        return {**current_settings().model_dump(), "presets": DEFAULT_SOURCES,
                "status": load_sync_status(app.state.settings.data_dir)}

    @app.put(catalog)
    def save_catalog_settings(body: RemoteCatalogSettings):
        with app.state.sessions.begin() as db:
            db.merge(AppPreference(key=PREFERENCE, value=body.model_dump()))
        return get_catalog_settings()

    @app.post(catalog + "/probe")
    def check_catalog_sources(body: RemoteCatalogSettings | None = None, check_codes: bool = False):
        return probe_sources(body or current_settings(), check_codes=check_codes)

    @app.post(catalog + "/sync")
    def sync_catalog():
        settings = current_settings()
        with app.state.sessions() as db:
            return sync_now(db, app.state.settings.data_dir, settings)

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
                "environment_credentials": auth.environment_credentials,
                "password_configured": bool(auth.environment_credentials or auth.config.get("password_hash")
                                            or auth.token_hash)}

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

    @app.get("/api/v1/settings/vision-llm", response_model=VisionLLMView)
    def vision_llm():
        with app.state.sessions() as db:
            return vision_llm_view(read_vision_llm(db))

    @app.put("/api/v1/settings/vision-llm", response_model=VisionLLMView)
    def save_vision_llm(body: VisionLLMSettings):
        with app.state.sessions.begin() as db:
            previous = read_vision_llm(db)
            api_key = (
                None
                if body.clear_api_key
                else (body.api_key.strip() if body.api_key and body.api_key.strip() else previous.get("api_key"))
            )
            if body.enabled and not body.base_url:
                raise ValueError("启用视觉大模型时请填写接口地址")
            stored = {
                "enabled": body.enabled,
                "base_url": body.base_url,
                "model": body.model.strip() or "gpt-4o-mini",
                "api_key": api_key,
                "timeout_seconds": body.timeout_seconds,
            }
            db.merge(AppPreference(key="vision_llm", value=stored))
            return vision_llm_view(stored)
