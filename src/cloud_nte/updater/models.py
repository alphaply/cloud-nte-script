"""Data models, defaults, and persistence helpers for the auto-updater."""

from __future__ import annotations

import json
import os
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from urllib.parse import quote, urlsplit

from pydantic import BaseModel, Field, HttpUrl, field_validator

from cloud_nte.core.docs_sites import DOCS_SITES, RETIRED_DOCS_BASE
from cloud_nte.core.schemas import StrictModel

InstallMode = Literal["docker", "git", "zip"]

PREFERENCE_KEY = "auto_update"
DEFAULT_REPO = "alphaply/cloud-nte-script"
GITHUB_LATEST_JSON_URL = (
    f"https://github.com/{DEFAULT_REPO}/releases/latest/download/latest.json"
)
GITHUB_API_LATEST_URL = (
    f"https://api.github.com/repos/{DEFAULT_REPO}/releases/latest"
)
DEFAULT_GITHUB_MIRRORS: tuple[str, ...] = (
    "https://gh-proxy.org/",
    "https://v6.gh-proxy.org/",
    "https://gh-proxy.com/",
    "https://ghproxy.net/",
)
DEFAULT_DOCS_BASES: tuple[str, ...] = tuple(url for _, url in DOCS_SITES)
DOCS_MIRRORS_PATH = "downloads/updater/mirrors.json"
DOCS_LATEST_PATH = "downloads/updater/latest.json"
DOCKER_UPDATE_COMMAND = "docker compose pull app && docker compose up -d --wait app"


def validate_optional_http_url(value: str, *, allow_template: bool = False) -> str:
    """Validate an optional HTTP(S) URL or mirror prefix."""
    cleaned = value.strip()
    if not cleaned:
        return ""
    sample = cleaned.replace("{url}", "https://github.com/example") if allow_template else cleaned
    parts = urlsplit(sample)
    if (
        parts.scheme not in {"http", "https"}
        or not parts.netloc
        or parts.username is not None
        or parts.password is not None
        or parts.fragment
        or "\\" in cleaned
    ):
        raise ValueError("请填写有效的 http(s):// 地址，不含认证信息或锚点")
    if not allow_template and "{url}" in cleaned:
        raise ValueError("此处不支持 {url} 模板占位符")
    if "{url}" in cleaned:
        return cleaned
    return cleaned.rstrip("/") + ("/" if not cleaned.endswith(".json") else "")


def normalize_docs_override(value: str) -> str:
    """Canonicalize equivalent site URLs and ignore the retired root and files below it."""
    url = validate_optional_http_url(value)
    if not url:
        return ""
    normalized = str(HttpUrl(url))
    return "" if normalized.startswith(RETIRED_DOCS_BASE) else normalized


class UpdateSettingsInput(StrictModel):
    auto_update_on_start: bool = True
    update_mirror_url: str = Field(default="", max_length=512)
    docs_manifest_url: str = Field(default="", max_length=512)

    @field_validator("update_mirror_url")
    @classmethod
    def _validate_mirror(cls, value: str) -> str:
        return validate_optional_http_url(value, allow_template=True)

    @field_validator("docs_manifest_url")
    @classmethod
    def _validate_docs_url(cls, value: str) -> str:
        return normalize_docs_override(value)


class ReleaseInfo(BaseModel):
    version: str
    tag: str
    published_at: str | None = None
    asset_name: str = ""
    sha256: str = ""
    size: int = 0
    download_url: str = ""
    notes: str = ""
    requires_python: str = ""

    @property
    def archive_name(self) -> str:
        return self.asset_name or urlsplit(self.download_url).path.rsplit("/", 1)[-1]

    def direct_archive_url(self, root: str) -> str:
        # A release root stores files under <tag>/, never under a nested GitHub URL.
        name = self.archive_name
        if any(not part or part in {".", ".."} or "/" in part or "\\" in part
               for part in (self.tag, name)):
            return ""
        return f"{root.rstrip('/')}/{quote(self.tag)}/{quote(name)}"

    @field_validator("version", mode="before")
    @classmethod
    def _clean_version(cls, value: str) -> str:
        return str(value or "").strip().removeprefix("v").removeprefix("V")

    @field_validator("tag", mode="before")
    @classmethod
    def _clean_tag(cls, value: str) -> str:
        text = str(value or "").strip()
        if text and not text.startswith("v"):
            return f"v{text}"
        return text


@dataclass(frozen=True)
class DownloadSource:
    """Display metadata only. Custom URLs never go over the desktop pipe."""

    name: str
    index: int
    count: int
    file: str
    retry_reason: str = ""


class RollbackRecord(StrictModel):
    from_version: str
    to_version: str
    reason: str
    at: float


class UpdateStatusView(StrictModel):
    current_version: str
    mode: InstallMode
    latest_version: str | None = None
    latest_tag: str | None = None
    has_update: bool = False
    release_notes: str = ""
    published_at: str | None = None
    download_url: str | None = None
    asset_size: int | None = None
    last_checked_at: float | None = None
    last_check_error: str | None = None
    last_mirror_used: str | None = None
    last_rollback: RollbackRecord | None = None
    skipped_failed_versions: list[str] = Field(default_factory=list)
    git_branch: str | None = None
    workspace_clean: bool | None = None
    can_apply: bool = False
    cannot_apply_reason: str | None = None
    docker_update_command: str | None = None
    auto_update_on_start: bool = True
    update_mirror_url: str = ""
    docs_manifest_url: str = ""
    env_auto_update_override: bool | None = None


class UpdateApplyResponse(StrictModel):
    ok: bool
    action: Literal["updated", "queued", "up_to_date", "docker_manual", "skipped", "rolled_back", "failed"]
    mode: InstallMode
    previous_version: str
    target_version: str | None = None
    restart_required: bool = False
    message: str
    docker_update_command: str | None = None
    mirror_used: str | None = None


def env_auto_update_override() -> bool | None:
    raw = os.environ.get("CLOUD_NTE_AUTO_UPDATE")
    if raw is None or raw.strip() == "":
        return None
    normalized = raw.strip().lower()
    if normalized in {"0", "false", "no", "off"}:
        return False
    if normalized in {"1", "true", "yes", "on"}:
        return True
    return None


def read_settings_from_sqlite(data_dir: Path | None) -> UpdateSettingsInput:
    """Read persisted updater settings from SQLite without requiring SQLAlchemy."""
    raw: dict = {}
    if data_dir is not None:
        db_path = Path(data_dir) / "cloud-nte.db"
        if db_path.is_file():
            try:
                conn = sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=1.0)
                try:
                    row = conn.execute(
                        "SELECT value FROM app_preferences WHERE key = ?",
                        (PREFERENCE_KEY,),
                    ).fetchone()
                    if row and row[0]:
                        parsed = json.loads(row[0]) if isinstance(row[0], str) else row[0]
                        if isinstance(parsed, dict):
                            raw = parsed
                finally:
                    conn.close()
            except (sqlite3.Error, OSError, ValueError, TypeError):
                raw = {}
    return resolve_update_settings(raw)


def resolve_update_settings(raw: dict) -> UpdateSettingsInput:
    """Use the same validation and environment fallbacks at startup and in the WebUI."""
    try:
        settings = UpdateSettingsInput.model_validate(raw)
    except ValueError:
        settings = UpdateSettingsInput()

    for field, key in (
        ("update_mirror_url", "CLOUD_NTE_UPDATE_MIRROR"),
        ("docs_manifest_url", "CLOUD_NTE_UPDATE_DOCS_URL"),
    ):
        value = os.environ.get(key, "").strip()
        if not value or getattr(settings, field):
            continue
        try:
            settings = UpdateSettingsInput.model_validate({**settings.model_dump(), field: value})
        except ValueError:
            pass
    return settings


def state_file_path(app_root: Path, data_dir: Path | None, mode: InstallMode) -> Path:
    """Return where .update_state.json should be stored for the current runtime mode."""
    if mode == "docker" and data_dir is not None:
        return Path(data_dir) / ".update_state.json"
    candidate = Path(app_root) / ".update_state.json"
    if data_dir is not None and not os.access(app_root, os.W_OK):
        return Path(data_dir) / ".update_state.json"
    return candidate


def load_update_state(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_update_state(path: Path, state: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)
