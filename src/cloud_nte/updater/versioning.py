"""Version parsing, comparison, and local version detection."""

from __future__ import annotations

import json
import os
import re
import tomllib
from pathlib import Path

from cloud_nte import __version__ as PACKAGE_VERSION

_VERSION_CORE = re.compile(r"^[vV]?(\d+(?:\.\d+)*)")


def parse_version(raw: str) -> tuple[int, ...]:
    """Parse numeric dot-separated version strings like 'v0.1.5.8' or '0.2.0'."""
    match = _VERSION_CORE.match(str(raw or "").strip())
    if not match:
        raise ValueError(f"无效版本号: {raw!r}")
    return tuple(int(part) for part in match.group(1).split("."))


def compare_versions(left: str, right: str) -> int:
    """Return 1 if left > right, -1 if left < right, 0 if equal (zero-padded)."""
    a = parse_version(left)
    b = parse_version(right)
    width = max(len(a), len(b))
    pa = a + (0,) * (width - len(a))
    pb = b + (0,) * (width - len(b))
    if pa > pb:
        return 1
    if pa < pb:
        return -1
    return 0


def is_newer(candidate: str, current: str) -> bool:
    try:
        return compare_versions(candidate, current) > 0
    except ValueError:
        return False


def read_release_meta(app_root: Path) -> dict:
    meta_path = Path(app_root) / ".release_meta.json"
    if not meta_path.is_file():
        return {}
    try:
        data = json.loads(meta_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def detect_current_version(app_root: Path | None = None) -> str:
    """Resolve current application version across docker, zip, and git installs."""
    env_ver = (os.environ.get("CLOUD_NTE_APP_VERSION") or "").strip().removeprefix("v")
    if env_ver:
        return env_ver
    if app_root is not None:
        root = Path(app_root)
        meta = read_release_meta(root)
        meta_ver = str(meta.get("version") or "").strip().removeprefix("v")
        if meta_ver:
            return meta_ver
        pyproject = root / "pyproject.toml"
        if pyproject.is_file():
            try:
                with pyproject.open("rb") as fh:
                    parsed = tomllib.load(fh)
                version = str(parsed.get("project", {}).get("version") or "").strip().removeprefix("v")
                if version:
                    return version
            except (OSError, ValueError):
                pass
    return str(PACKAGE_VERSION).removeprefix("v")
