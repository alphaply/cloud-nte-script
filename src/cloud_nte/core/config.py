import json
import os
import platform
import re
import sys
from pathlib import Path
from typing import Literal

from platformdirs import user_data_path
from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

TITLE_TIMEOUT_SECONDS = 120
WORLD_LOAD_TIMEOUT_SECONDS = 180


def bundle_root() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS)
    return Path(__file__).resolve().parents[3]


def build_revision() -> str:
    root = bundle_root()
    metadata = root / "build-info.json"
    if metadata.exists():
        return json.loads(metadata.read_text(encoding="utf-8"))["build_sha"]
    release_meta = root / ".release_meta.json"
    if release_meta.exists():
        try:
            commit = str(json.loads(release_meta.read_text(encoding="utf-8")).get("commit") or "").strip()
            if commit and commit != "unknown":
                return commit
        except (OSError, ValueError):
            pass
    return "development"


def bundle_runtime() -> Path:
    if getattr(sys, "frozen", False) and sys.platform == "darwin":
        # Chrome is copied intact after PyInstaller; its nested app/framework
        # signatures and symlinks must not be rewritten as Python libraries.
        return Path(sys.executable).parent.parent / "Resources" / ".runtime"
    return bundle_root() / ".runtime"


def sqlite_url(data_dir: Path) -> str:
    # Let the installed SQLAlchemy version escape literal URL characters in the path.
    from sqlalchemy import URL

    path = (data_dir / "cloud-nte.db").resolve().as_posix()
    return str(URL.create("sqlite", database=path))


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="CLOUD_NTE_", extra="ignore", env_ignore_empty=True, hide_input_in_errors=True,
    )
    data_dir: Path = user_data_path("CloudNTE", appauthor=False)
    runtime_dir: Path = bundle_runtime()
    frontend_dir: Path = bundle_root() / "frontend" / "dist"
    host: str = "127.0.0.1"
    port: int = 8765
    headless: bool = True
    cookie_secure: bool = False
    auth_enabled: bool = False
    auth_password: SecretStr | None = Field(default=None, min_length=8, max_length=256)
    auth_token: SecretStr | None = Field(default=None, min_length=8, max_length=256)
    ocr_profile: Literal["balanced", "low_cpu"] = "balanced"
    title_timeout_seconds: int = Field(default=TITLE_TIMEOUT_SECONDS, ge=30, le=600)
    world_load_timeout_seconds: int = Field(default=WORLD_LOAD_TIMEOUT_SECONDS, ge=30, le=900)
    timezone: str = "Asia/Shanghai"
    log_retention_days: int = 7
    build_sha: str = build_revision()
    scheduler_enabled: bool = True

    @field_validator("auth_token")
    @classmethod
    def validate_auth_token(cls, value: SecretStr | None) -> SecretStr | None:
        if value and not re.fullmatch(r"[A-Za-z0-9._~+/-]+=*", value.get_secret_value()):
            raise ValueError("访问令牌必须使用可用于 Bearer 请求头的字符，且不能含空格")
        return value

    @property
    def database_url(self) -> str:
        return sqlite_url(self.data_dir)

    @property
    def chrome_path(self) -> Path:
        if sys.platform == "linux" and platform.machine().lower() in {"arm64", "aarch64"}:
            return Path(os.getenv("CLOUD_NTE_CHROME_PATH") or "/usr/bin/chromium")
        if sys.platform == "darwin":
            target = "mac-arm64" if platform.machine().lower() in {"arm64", "aarch64"} else "mac-x64"
            return (self.runtime_dir / f"chrome-{target}" / "Google Chrome for Testing.app"
                    / "Contents" / "MacOS" / "Google Chrome for Testing")
        platform_dir = "chrome-win64" if sys.platform == "win32" else "chrome-linux64"
        name = "chrome.exe" if sys.platform == "win32" else "chrome"
        return self.runtime_dir / platform_dir / name

    def prepare(self) -> None:
        for folder in (self.data_dir, self.data_dir / "profiles", self.data_dir / "artifacts"):
            folder.mkdir(parents=True, exist_ok=True)
            if os.name != "nt":
                folder.chmod(0o700)
