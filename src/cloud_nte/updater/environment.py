"""Runtime installation mode and Git developer workspace safety detection."""

from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from cloud_nte.updater.models import InstallMode


@dataclass(frozen=True)
class GitWorkspaceInfo:
    branch: str | None
    dirty: bool
    can_auto_update: bool
    skip_reason: str | None = None
    detail: str | None = None


def is_docker_runtime() -> bool:
    runtime = (os.environ.get("CLOUD_NTE_RUNTIME") or "").strip().lower()
    if runtime == "docker":
        return True
    if runtime in {"git", "zip"}:
        return False
    if Path("/.dockerenv").exists():
        return True
    container = (os.environ.get("container") or "").strip().lower()
    if container in {"docker", "podman", "oci", "lxc"}:
        return True
    return False


def detect_install_mode(app_root: Path) -> InstallMode:
    """Detect whether the current installation is docker, git, or zip."""
    runtime = (os.environ.get("CLOUD_NTE_RUNTIME") or "").strip().lower()
    if runtime in {"docker", "git", "zip"}:
        return runtime  # type: ignore[return-value]
    if is_docker_runtime():
        return "docker"
    root = Path(app_root)
    if (root / ".git").exists() and shutil.which("git"):
        return "git"
    return "zip"


def inspect_git_workspace(app_root: Path, *, timeout: float = 3.0) -> GitWorkspaceInfo:
    """Inspect a git checkout and enforce the developer safety lock."""
    root = Path(app_root)
    if not (root / ".git").exists() or not shutil.which("git"):
        return GitWorkspaceInfo(
            branch=None,
            dirty=False,
            can_auto_update=False,
            skip_reason="skipped_dev_workspace",
            detail="未检测到可用的 Git 仓库环境",
        )
    try:
        branch_proc = subprocess.run(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        status_proc = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return GitWorkspaceInfo(
            branch=None,
            dirty=True,
            can_auto_update=False,
            skip_reason="skipped_dev_workspace",
            detail="无法读取 Git 工作区状态，已跳过自动更新",
        )

    if branch_proc.returncode != 0 or status_proc.returncode != 0:
        return GitWorkspaceInfo(
            branch=None,
            dirty=True,
            can_auto_update=False,
            skip_reason="skipped_dev_workspace",
            detail="Git 状态检查失败，已跳过自动更新",
        )

    branch = branch_proc.stdout.strip()
    dirty = bool(status_proc.stdout.strip())

    if branch != "main":
        return GitWorkspaceInfo(
            branch=branch,
            dirty=dirty,
            can_auto_update=False,
            skip_reason="skipped_dev_workspace",
            detail=f"当前位于 {branch} 分支（非 main），已跳过自动更新",
        )
    if dirty:
        return GitWorkspaceInfo(
            branch=branch,
            dirty=True,
            can_auto_update=False,
            skip_reason="skipped_dev_workspace",
            detail="当前 Git 工作区存在未提交改动，已跳过自动更新",
        )
    return GitWorkspaceInfo(branch=branch, dirty=False, can_auto_update=True)
