import json
import os
import platform
import sys
from pathlib import Path

from platformdirs import user_data_path
from pydantic_settings import BaseSettings, SettingsConfigDict


def bundle_root() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS)
    return Path(__file__).resolve().parents[3]


def build_revision() -> str:
    metadata = bundle_root() / "build-info.json"
    return (
        json.loads(metadata.read_text(encoding="utf-8"))["build_sha"]
        if metadata.exists()
        else "development"
    )


def bundle_runtime() -> Path:
    if getattr(sys, "frozen", False) and sys.platform == "darwin":
        # Chrome is copied intact after PyInstaller; its nested app/framework
        # signatures and symlinks must not be rewritten as Python libraries.
        return Path(sys.executable).parent.parent / "Resources" / ".runtime"
    return bundle_root() / ".runtime"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="CLOUD_NTE_", extra="ignore", env_ignore_empty=True)
    data_dir: Path = user_data_path("CloudNTE", appauthor=False)
    runtime_dir: Path = bundle_runtime()
    frontend_dir: Path = bundle_root() / "frontend" / "dist"
    host: str = "127.0.0.1"
    port: int = 8765
    headless: bool = True
    cookie_secure: bool = False
    auth_enabled: bool = False
    timezone: str = "Asia/Shanghai"
    log_retention_days: int = 7
    build_sha: str = build_revision()
    scheduler_enabled: bool = True

    @property
    def database_url(self) -> str:
        return "sqlite:///" + (self.data_dir / "cloud-nte.db").resolve().as_posix()

    @property
    def chrome_path(self) -> Path:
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
