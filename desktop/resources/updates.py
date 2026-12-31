"""Lightweight ZIP updates run in a separate process after the web server drains."""

import json
import os
import re
import sys
import traceback
import urllib.request
import zipfile
from pathlib import Path

from launcher import ENGINE, DownloadProgress, emit, file_sha, progress

RELEASES = "https://github.com/alphaply/cloud-nte-script/releases/"


def shell_update():
    """A shell release is advisory only. Never run an installer from online metadata."""
    from cloud_nte.updater.versioning import is_newer

    try:
        url = RELEASES + "latest/download/desktop-latest.json"
        with urllib.request.urlopen(url, timeout=4) as response:
            raw = response.read(4097)
        if len(raw) > 4096:
            return None
        version = json.loads(raw)["version"]
        if re.fullmatch(r"[0-9]{1,5}\.[0-9]{1,5}\.[0-9]{1,5}", version) and is_newer(
            version, os.environ["CLOUD_NTE_DESKTOP_VERSION"]
        ):
            return version
    except (KeyError, TypeError, ValueError, OSError):
        pass
    return None


def upgrade_from_installer(runtime, updater):
    """A repaired installation may have seeded the old ZIP but never reached auto-update."""
    from cloud_nte.updater.apply import apply_zip_archive
    from cloud_nte.updater.models import load_update_state
    from cloud_nte.updater.versioning import is_newer

    archive = ENGINE / "dist/application.zip"
    with zipfile.ZipFile(archive) as package:
        version = json.loads(package.read(".release_meta.json"))["version"]
    if not is_newer(version, updater.current_version()):
        return False
    state = load_update_state(updater.state_path)
    if version in state.get("skipped_failed_versions", []):
        return False
    if file_sha(archive) != archive.with_suffix(".sha256").read_text("ascii").strip():
        raise ValueError("安装包中的应用文件校验失败，请重新下载安装包。")
    emit("updating", message=f"正在从安装包更新至 v{version}", percent=31)
    apply_zip_archive(
        runtime.app, archive, state_path=updater.state_path, target_version=version,
        sync_deps_fn=lambda _: runtime.sync(updating=True),
    )
    return True


def download_progress(start, end):
    meter = DownloadProgress("release", "正在下载轻量更新", start, end)

    def report(source, received, size):
        if not received:
            if isinstance(source, int):  # Older cores only report the attempt number.
                meter.begin("application.zip", "下载源", source, 0, total=size)
            else:
                meter.begin(source.file, source.name, source.index, source.count,
                            reason=source.retry_reason, total=size)
        else:
            meter.report(received, size, done=received == size)

    return report


def update(runtime, mode):
    state_path = runtime.app / ".update_state.json"
    if mode == "rollback":
        # Import the last known working updater even if the current source cannot be imported.
        backup = runtime.backup()
        sys.path.insert(0, str(backup / "src"))
        from cloud_nte.updater.apply import run_pending_self_check

        result = run_pending_self_check(
            runtime.app, state_path, self_check_fn=lambda _: (False, "桌面启动或健康检查失败")
        )
        if not result.rolled_back:
            raise RuntimeError("当前没有可恢复的更新")
        return

    from cloud_nte.updater.service import UpdaterService

    updater = UpdaterService(
        runtime.app,
        Path(os.environ["CLOUD_NTE_DATA_DIR"]),
        check_timeout=1.8 if mode == "auto" else 4,
        sync_deps_fn=lambda _: runtime.sync(updating=True),
        self_check_fn=runtime.verify,
    )
    if updater.mode != "zip":
        raise ValueError("桌面托管服务只允许更新独立应用目录")
    report = download_progress(31 if mode == "auto" else 16, 55)
    if hasattr(updater, "transfer_progress"):
        updater.transfer_progress = report
    else:
        updater.download_progress = report
    try:
        if mode == "auto":
            if not updater.effective_auto_update():
                return
            if upgrade_from_installer(runtime, updater):
                # Keep pending_version armed until the real service passes its health check.
                return
            emit("updating", message="正在检查轻量更新，离线时继续使用本地版本", percent=31)
            outcome = updater.run_startup_update()
            if outcome.action in {"rolled_back", "failed"}:
                emit("problem", message=outcome.message)
            elif outcome.needs_reexec:
                progress(63, "轻量更新已安装，正在验证新版本")
        else:
            progress(16, "正在获取轻量更新清单")
            result = updater.apply_update()
            if not result.ok:
                emit("problem", message=result.message[:260])
            else:
                progress(63, result.message[:260])
    except Exception:
        traceback.print_exc()
        emit("problem", message="轻量更新失败，正在恢复本地服务。")
