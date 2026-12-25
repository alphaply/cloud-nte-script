"""Atomic code overlay, strict user-data protection, dependency sync, and rollback."""

from __future__ import annotations

import hashlib
import json
import os
import posixpath
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable

from cloud_nte.updater.environment import inspect_git_workspace
from cloud_nte.updater.mirrors import apply_mirror_prefix
from cloud_nte.updater.models import DEFAULT_GITHUB_MIRRORS, load_update_state, save_update_state
from cloud_nte.updater.versioning import detect_current_version

BACKUP_DIRNAME = ".update_backup"
BACKUP_META_FILENAME = ".backup_meta.json"

# Top-level user data / local runtime paths that MUST NEVER be overwritten or deleted.
PROTECTED_TOP_LEVEL: frozenset[str] = frozenset(
    {
        "data",
        ".data",
        ".env",
        ".venv",
        "venv",
        "logs",
        "config",
        ".runtime",
        ".bootstrap",
        BACKUP_DIRNAME,
        ".update_state.json",
        ".git",
        "profiles",
        "artifacts",
        "admin-token",
    }
)

PROTECTED_SUFFIXES: tuple[str, ...] = (
    ".db",
    ".db-shm",
    ".db-wal",
    ".sqlite",
    ".sqlite3",
)

REQUIRED_ENTRYPOINTS: tuple[str, ...] = (
    "pyproject.toml",
    "src/cloud_nte/__init__.py",
    "src/cloud_nte/cli.py",
    "src/cloud_nte/web/api.py",
)


@dataclass
class OverlayResult:
    previous_version: str
    target_version: str
    backup_dir: Path
    deps_changed: bool
    deps_synced: bool


@dataclass
class SelfCheckResult:
    ok: bool
    rolled_back: bool = False
    from_version: str | None = None
    to_version: str | None = None
    reason: str | None = None


def is_protected_top_level(name: str) -> bool:
    if name in PROTECTED_TOP_LEVEL:
        return True
    if name == ".env" or name.startswith(".env."):
        return True
    if any(name.endswith(suffix) for suffix in PROTECTED_SUFFIXES):
        return True
    return False


def is_protected_relpath(rel_posix: str) -> bool:
    """Return True if a relative path belongs to protected user data or is unsafe."""
    if not rel_posix or rel_posix.startswith("/") or "\\" in rel_posix or ":" in rel_posix:
        return True
    normalized = posixpath.normpath(rel_posix)
    if normalized in {"", "."} or normalized == ".." or normalized.startswith("../"):
        return True
    parts = normalized.split("/")
    if is_protected_top_level(parts[0]):
        return True
    # Preserve local frontend/node_modules if the user previously built from source.
    if parts[0] == "frontend" and len(parts) >= 2 and parts[1] == "node_modules":
        return True
    return False


def dependency_manifest_hash(app_root: Path) -> str:
    """Return a deterministic SHA256 digest of pyproject.toml + uv.lock."""
    digest = hashlib.sha256()
    for name in ("pyproject.toml", "uv.lock"):
        path = Path(app_root) / name
        digest.update(name.encode("ascii") + b"\0")
        if path.is_file():
            digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


def extract_and_validate_zip(zip_path: Path, staging_dir: Path) -> Path:
    """Safely extract a release zip into staging_dir and validate required entrypoints."""
    staging_dir.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path, "r") as zf:
        infos = zf.infolist()
        if not infos:
            raise ValueError("更新压缩包为空")
        for info in infos:
            raw_name = info.filename
            if raw_name.endswith("/"):
                continue
            if "\\" in raw_name or raw_name.startswith("/") or ":" in raw_name:
                raise ValueError(f"更新压缩包包含非法路径: {raw_name}")
            parts = posixpath.normpath(raw_name).split("/")
            if ".." in parts:
                raise ValueError(f"更新压缩包包含路径穿越: {raw_name}")
            # Reject symlinks inside zip (Unix S_IFLNK = 0o120000).
            unix_mode = (info.external_attr >> 16) & 0o170000
            if unix_mode == 0o120000:
                raise ValueError(f"更新压缩包包含符号链接，已拒绝: {raw_name}")

            target = staging_dir.joinpath(*parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info, "r") as src, target.open("wb") as dst:
                shutil.copyfileobj(src, dst)
            perm = (info.external_attr >> 16) & 0o777
            if os.name != "nt" and perm & 0o111:
                try:
                    os.chmod(target, perm)
                except OSError:
                    pass

    # Support either flat root or single wrapper folder (e.g. cloud-nte-script-vX.Y.Z/).
    staged_root = staging_dir
    if not (staged_root / "pyproject.toml").is_file():
        top_dirs = [p for p in staging_dir.iterdir() if p.is_dir()]
        top_files = [p for p in staging_dir.iterdir() if p.is_file()]
        if len(top_dirs) == 1 and not top_files and (top_dirs[0] / "pyproject.toml").is_file():
            staged_root = top_dirs[0]

    missing = [rel for rel in REQUIRED_ENTRYPOINTS if not (staged_root / rel).is_file()]
    if missing:
        raise ValueError("更新包缺少核心入口文件: " + ", ".join(missing))

    meta_file = staged_root / ".release_meta.json"
    if meta_file.is_file():
        try:
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
        except ValueError as exc:
            raise ValueError("更新包内 .release_meta.json 格式无效") from exc
        if meta.get("prebuilt_frontend") and not (staged_root / "frontend" / "dist" / "index.html").is_file():
            raise ValueError("预构建更新包缺少 frontend/dist/index.html")

    return staged_root


def _managed_targets(staged_root: Path) -> list[str]:
    """Return relative top-level (or frontend/dist) paths managed by this staged release."""
    targets: list[str] = []
    for entry in sorted(staged_root.iterdir(), key=lambda p: p.name):
        if is_protected_top_level(entry.name):
            continue
        if entry.name == "frontend" and entry.is_dir():
            for child in sorted(entry.iterdir(), key=lambda p: p.name):
                rel = f"frontend/{child.name}"
                if not is_protected_relpath(rel):
                    targets.append(rel)
        else:
            if not is_protected_relpath(entry.name):
                targets.append(entry.name)
    return targets


def _copy_entry(src: Path, dst: Path) -> None:
    if src.is_dir():
        shutil.copytree(src, dst, symlinks=False)
    else:
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)


def _remove_entry(path: Path) -> None:
    if not path.exists() and not path.is_symlink():
        return
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink()


def prune_old_backups(app_root: Path, *, keep: int = 1) -> None:
    backup_root = Path(app_root) / BACKUP_DIRNAME
    if not backup_root.is_dir():
        return
    entries = sorted(
        (p for p in backup_root.iterdir() if p.is_dir()),
        key=lambda p: (p.stat().st_mtime_ns, p.name),
        reverse=True,
    )
    for stale in entries[keep:]:
        shutil.rmtree(stale, ignore_errors=True)


def create_backup(
    app_root: Path,
    old_version: str,
    managed_paths: Iterable[str],
) -> tuple[Path, list[str], list[str]]:
    """Back up existing managed paths before overlay, keeping only the latest backup."""
    root = Path(app_root)
    backup_root = root / BACKUP_DIRNAME
    backup_root.mkdir(parents=True, exist_ok=True)
    safe_ver = "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in old_version) or "unknown"
    stamp = int(time.time() * 1000)
    backup_dir = backup_root / f"{safe_ver}-{stamp}"
    backup_dir.mkdir(parents=True, exist_ok=True)

    backed_up: list[str] = []
    added_only: list[str] = []
    for rel in managed_paths:
        if is_protected_relpath(rel):
            continue
        src = root / rel
        if src.exists():
            dst = backup_dir / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            _copy_entry(src, dst)
            backed_up.append(rel)
        else:
            added_only.append(rel)

    meta = {
        "version": old_version,
        "created_at": time.time(),
        "backed_up": backed_up,
        "added_paths": added_only,
    }
    (backup_dir / BACKUP_META_FILENAME).write_text(
        json.dumps(meta, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    prune_old_backups(root, keep=1)
    return backup_dir, backed_up, added_only


def restore_backup(app_root: Path, backup_dir: Path) -> None:
    """Restore previously backed-up code without touching any protected user data."""
    root = Path(app_root)
    backup = Path(backup_dir)
    if not backup.is_dir():
        raise FileNotFoundError(f"回滚备份目录不存在: {backup}")
    meta_path = backup / BACKUP_META_FILENAME
    meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.is_file() else {}
    backed_up = list(meta.get("backed_up") or [])
    added_paths = list(meta.get("added_paths") or [])

    for rel in added_paths:
        if not is_protected_relpath(rel):
            _remove_entry(root / rel)

    for rel in backed_up:
        if is_protected_relpath(rel):
            continue
        src = backup / rel
        dst = root / rel
        if not src.exists():
            continue
        _replace_entry(src, dst)


def _replace_entry(src: Path, dst: Path) -> None:
    """Replace dst with a copy of src atomically where possible."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    if src.is_dir():
        tmp_new = dst.parent / f".{dst.name}.new-{os.getpid()}-{int(time.time() * 1000)}"
        tmp_old = dst.parent / f".{dst.name}.old-{os.getpid()}-{int(time.time() * 1000)}"
        try:
            shutil.copytree(src, tmp_new, symlinks=False)
            had_old = dst.exists()
            if had_old:
                dst.rename(tmp_old)
            try:
                tmp_new.rename(dst)
            except BaseException:
                if had_old and tmp_old.exists() and not dst.exists():
                    tmp_old.rename(dst)
                raise
            if had_old and tmp_old.exists():
                shutil.rmtree(tmp_old, ignore_errors=True)
        finally:
            if tmp_new.exists():
                shutil.rmtree(tmp_new, ignore_errors=True)
    else:
        tmp_file = dst.parent / f".{dst.name}.new-{os.getpid()}-{int(time.time() * 1000)}"
        try:
            shutil.copy2(src, tmp_file)
            os.replace(tmp_file, dst)
        finally:
            if tmp_file.exists():
                tmp_file.unlink(missing_ok=True)


def sync_python_dependencies(app_root: Path, *, timeout: float = 300.0) -> bool:
    """Sync Python dependencies using uv if available, falling back to pip."""
    root = Path(app_root)
    uv_name = "uv.exe" if sys.platform == "win32" else "uv"
    local_uv = root / ".bootstrap" / "uv" / uv_name
    uv = str(local_uv) if local_uv.is_file() else shutil.which("uv")
    if uv:
        cmd = [uv, "sync", "--frozen", "--inexact", "--no-dev", "--extra", "vision"]
        if not (root / "uv.lock").is_file():
            cmd = [uv, "sync", "--inexact", "--no-dev", "--extra", "vision"]
        subprocess.run(cmd, cwd=root, check=True, timeout=timeout)
        return True
    subprocess.run(
        [sys.executable, "-m", "pip", "install", "--no-build-isolation", "-e", "."],
        cwd=root,
        check=True,
        timeout=timeout,
    )
    return True


def verify_core_imports(app_root: Path, *, timeout: float = 15.0) -> tuple[bool, str]:
    """Run an isolated subprocess import probe against app_root/src."""
    src_dir = str((Path(app_root) / "src").resolve())
    env = dict(os.environ)
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = src_dir if not existing else src_dir + os.pathsep + existing
    probe = (
        "import cloud_nte; "
        "import cloud_nte.core.config; "
        "import cloud_nte.cli; "
        "import cloud_nte.web.api as api; "
        "assert callable(api.create_app)"
    )
    try:
        proc = subprocess.run(
            [sys.executable, "-c", probe],
            cwd=app_root,
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"自检执行失败: {exc}"
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip().splitlines()
        summary = detail[-1] if detail else f"exit code {proc.returncode}"
        return False, f"核心模块导入失败: {summary[:200]}"
    return True, "ok"


def apply_zip_archive(
    app_root: Path,
    zip_path: Path,
    *,
    state_path: Path,
    target_version: str | None = None,
    sync_deps_fn: Callable[[Path], bool] | None = None,
) -> OverlayResult:
    """Extract, backup, overlay a verified release zip, and mark pending verification."""
    root = Path(app_root).resolve()
    previous_version = detect_current_version(root)
    dep_hash_before = dependency_manifest_hash(root)

    with tempfile.TemporaryDirectory(dir=root, prefix=".update-stage-") as tmp:
        staged_root = extract_and_validate_zip(zip_path, Path(tmp))
        resolved_target = target_version or detect_current_version(staged_root)
        managed = _managed_targets(staged_root)
        backup_dir, _, _ = create_backup(root, previous_version, managed)

        state = load_update_state(state_path)
        state.update(
            {
                "pending_version": resolved_target,
                "previous_version": previous_version,
                "backup_dir": str(backup_dir),
                "pending_attempts": 0,
                "last_applied_at": time.time(),
            }
        )
        save_update_state(state_path, state)

        try:
            for rel in managed:
                if is_protected_relpath(rel):
                    continue
                _replace_entry(staged_root / rel, root / rel)
        except BaseException:
            restore_backup(root, backup_dir)
            state["pending_version"] = None
            state["last_rollback"] = {
                "from_version": resolved_target,
                "to_version": previous_version,
                "reason": "文件覆盖阶段发生错误，已自动回滚",
                "at": time.time(),
            }
            save_update_state(state_path, state)
            raise

    dep_hash_after = dependency_manifest_hash(root)
    deps_changed = dep_hash_before != dep_hash_after
    deps_synced = False
    if deps_changed:
        syncer = sync_deps_fn or sync_python_dependencies
        try:
            deps_synced = bool(syncer(root))
        except Exception as exc:
            restore_backup(root, backup_dir)
            state = load_update_state(state_path)
            skipped = list(state.get("skipped_failed_versions") or [])
            if resolved_target and resolved_target not in skipped:
                skipped.append(resolved_target)
            state.update(
                {
                    "pending_version": None,
                    "skipped_failed_versions": skipped,
                    "last_rollback": {
                        "from_version": resolved_target,
                        "to_version": previous_version,
                        "reason": f"Python 依赖同步失败，已回滚: {type(exc).__name__}",
                        "at": time.time(),
                    },
                }
            )
            save_update_state(state_path, state)
            raise

    return OverlayResult(
        previous_version=previous_version,
        target_version=resolved_target,
        backup_dir=backup_dir,
        deps_changed=deps_changed,
        deps_synced=deps_synced,
    )


def run_pending_self_check(
    app_root: Path,
    state_path: Path,
    *,
    self_check_fn: Callable[[Path], tuple[bool, str]] | None = None,
    confirm_on_pass: bool = True,
) -> SelfCheckResult:
    """Confirm a pending update after startup, or roll back automatically on failure."""
    state = load_update_state(state_path)
    pending = state.get("pending_version")
    if not pending:
        return SelfCheckResult(ok=True)

    previous = str(state.get("previous_version") or "")
    backup_raw = state.get("backup_dir")
    attempts = int(state.get("pending_attempts") or 0)

    def _rollback(reason: str) -> SelfCheckResult:
        if backup_raw and Path(backup_raw).is_dir():
            restore_backup(app_root, Path(backup_raw))
        skipped = list(state.get("skipped_failed_versions") or [])
        if pending not in skipped:
            skipped.append(str(pending))
        state.update(
            {
                "pending_version": None,
                "pending_attempts": 0,
                "skipped_failed_versions": skipped,
                "last_rollback": {
                    "from_version": str(pending),
                    "to_version": previous,
                    "reason": reason,
                    "at": time.time(),
                },
            }
        )
        save_update_state(state_path, state)
        return SelfCheckResult(
            ok=False,
            rolled_back=True,
            from_version=str(pending),
            to_version=previous,
            reason=reason,
        )

    # A previous launch carrying this pending marker crashed before confirmation.
    if confirm_on_pass and attempts >= 1:
        return _rollback("新版本上次启动未完成自检确认，已自动回滚至旧版本")

    if confirm_on_pass:
        state["pending_attempts"] = attempts + 1
        save_update_state(state_path, state)

    checker = self_check_fn or verify_core_imports
    ok, detail = checker(Path(app_root))
    if ok:
        if confirm_on_pass:
            state["pending_version"] = None
            state["pending_attempts"] = 0
            state["last_confirmed_version"] = str(pending)
            state["last_confirmed_at"] = time.time()
            save_update_state(state_path, state)
        return SelfCheckResult(ok=True)

    return _rollback(detail or "新版本启动自检失败，已自动回滚")


def apply_git_update(
    app_root: Path,
    *,
    custom_mirror: str = "",
    dynamic_mirrors: Iterable[str] = (),
    timeout: float = 30.0,
    sync_deps_fn: Callable[[Path], bool] | None = None,
) -> tuple[bool, str, bool]:
    """Pull fast-forward updates on a clean `main` branch.

    Returns (updated, message, deps_synced).
    """
    root = Path(app_root).resolve()
    ws = inspect_git_workspace(root)
    if not ws.can_auto_update:
        return False, ws.detail or "工作区不满足自动更新条件", False

    dep_before = dependency_manifest_hash(root)
    head_before = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=5,
        check=True,
    ).stdout.strip()

    origin_url = subprocess.run(
        ["git", "remote", "get-url", "origin"],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    ).stdout.strip()

    fetch_targets: list[str] = []
    if origin_url.startswith("https://github.com/"):
        seen: set[str] = set()
        for prefix in [custom_mirror, *dynamic_mirrors, *DEFAULT_GITHUB_MIRRORS]:
            p = (prefix or "").strip()
            if p and p not in seen:
                seen.add(p)
                fetch_targets.append(apply_mirror_prefix(p, origin_url))
    fetch_targets.append("origin")

    fetched = False
    last_err = ""
    git_env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    for target in fetch_targets:
        proc = subprocess.run(
            ["git", "fetch", target, "main"],
            cwd=root,
            env=git_env,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        if proc.returncode == 0:
            fetched = True
            break
        last_err = (proc.stderr or proc.stdout or "").strip()

    if not fetched:
        raise RuntimeError(f"git fetch 失败: {last_err[:200]}")

    merge_proc = subprocess.run(
        ["git", "merge", "--ff-only", "FETCH_HEAD"],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    if merge_proc.returncode != 0:
        detail = (merge_proc.stderr or merge_proc.stdout or "").strip()
        raise RuntimeError(f"git merge --ff-only 失败（本地与远端分叉）: {detail[:200]}")

    head_after = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=5,
        check=True,
    ).stdout.strip()

    if head_after == head_before:
        return False, "当前已是最新版本", False

    dep_after = dependency_manifest_hash(root)
    deps_synced = False
    if dep_before != dep_after:
        syncer = sync_deps_fn or sync_python_dependencies
        deps_synced = bool(syncer(root))

    return True, f"已通过 git fast-forward 更新至 {head_after[:8]}", deps_synced
