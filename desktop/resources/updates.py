"""Lightweight ZIP updates run in a separate process after the web server drains."""

import json
import os
import re
import sys
import traceback
import urllib.request
from pathlib import Path

from launcher import emit, progress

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
        sync_deps_fn=lambda _: runtime.sync(),
        self_check_fn=runtime.verify,
    )
    if updater.mode != "zip":
        raise ValueError("桌面托管服务只允许更新独立应用目录")
    try:
        if mode == "auto":
            if not updater.effective_auto_update():
                return
            emit("updating", message="正在检查轻量更新，离线时继续使用本地版本", percent=46)
            outcome = updater.run_startup_update()
            if outcome.action in {"rolled_back", "failed"}:
                emit("problem", message=outcome.message)
            elif outcome.needs_reexec:
                progress(51, "轻量更新已安装，正在验证新版本")
        else:
            result = updater.apply_update()
            if not result.ok:
                emit("problem", message=result.message[:260])
            else:
                progress(51, result.message[:260])
    except Exception:
        traceback.print_exc()
        emit("problem", message="轻量更新失败，正在恢复本地服务。")
