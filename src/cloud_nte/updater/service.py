"""High-level updater coordinator shared by startup launchers, CLI, and WebUI API."""

from __future__ import annotations

import os
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import httpx

from cloud_nte.updater.apply import (
    apply_git_update,
    apply_zip_archive,
    run_pending_self_check,
)
from cloud_nte.updater.environment import detect_install_mode, inspect_git_workspace
from cloud_nte.updater.mirrors import (
    ChecksumError,
    discover_latest_release,
    download_release_archive,
)
from cloud_nte.updater.models import (
    DOCKER_UPDATE_COMMAND,
    DownloadSource,
    ReleaseInfo,
    RollbackRecord,
    UpdateApplyResponse,
    UpdateSettingsInput,
    UpdateStatusView,
    env_auto_update_override,
    load_update_state,
    read_settings_from_sqlite,
    save_update_state,
    state_file_path,
)
from cloud_nte.updater.versioning import detect_current_version, is_newer

_APPLY_LOCK = threading.Lock()


@dataclass
class StartupUpdateOutcome:
    action: str
    needs_reexec: bool = False
    message: str = ""
    previous_version: str = ""
    current_version: str = ""


class UpdaterService:
    """Coordinate check, settings, apply, self-check, and rollback."""

    def __init__(
        self,
        app_root: Path,
        data_dir: Path | None = None,
        *,
        http_client: httpx.Client | None = None,
        check_timeout: float = 4.0,
        sync_deps_fn: Callable[[Path], bool] | None = None,
        self_check_fn: Callable[[Path], tuple[bool, str]] | None = None,
    ) -> None:
        self.app_root = Path(app_root).resolve()
        self.data_dir = Path(data_dir).resolve() if data_dir is not None else None
        self._http_client = http_client
        self._check_timeout = check_timeout
        self._sync_deps_fn = sync_deps_fn
        self._self_check_fn = self_check_fn
        self.download_progress: Callable[[int, int, int], None] | None = None
        self.transfer_progress: Callable[[DownloadSource, int, int], None] | None = None

    @property
    def mode(self):
        return detect_install_mode(self.app_root)

    @property
    def state_path(self) -> Path:
        return state_file_path(self.app_root, self.data_dir, self.mode)

    def current_version(self) -> str:
        return detect_current_version(self.app_root)

    def load_settings(self, override: UpdateSettingsInput | None = None) -> UpdateSettingsInput:
        if override is not None:
            return override
        return read_settings_from_sqlite(self.data_dir)

    def effective_auto_update(self, settings: UpdateSettingsInput | None = None) -> bool:
        env_override = env_auto_update_override()
        if env_override is not None:
            return env_override
        resolved = self.load_settings(settings)
        return resolved.auto_update_on_start

    def get_status(self, *, settings: UpdateSettingsInput | None = None) -> UpdateStatusView:
        return self._status(self.load_settings(settings), load_update_state(self.state_path))

    def _status(self, cfg: UpdateSettingsInput, state: dict) -> UpdateStatusView:
        mode = self.mode
        current = self.current_version()
        env_override = env_auto_update_override()

        release: ReleaseInfo | None = None
        if isinstance(state.get("last_release"), dict):
            try:
                release = ReleaseInfo.model_validate(state["last_release"])
            except ValueError:
                release = None

        has_update = bool(release and not state.get("last_check_error") and is_newer(release.version, current))
        skipped_failed = [str(v) for v in (state.get("skipped_failed_versions") or []) if v]

        rollback: RollbackRecord | None = None
        if isinstance(state.get("last_rollback"), dict):
            try:
                rollback = RollbackRecord.model_validate(state["last_rollback"])
            except ValueError:
                rollback = None

        git_branch: str | None = None
        workspace_clean: bool | None = None
        can_apply = False
        cannot_apply_reason: str | None = None
        docker_cmd: str | None = None

        if mode == "docker":
            can_apply = False
            cannot_apply_reason = "Docker 模式仅检查版本，请在宿主机拉取最新镜像并重建容器"
            docker_cmd = DOCKER_UPDATE_COMMAND
        elif mode == "git":
            ws = inspect_git_workspace(self.app_root)
            git_branch = ws.branch
            workspace_clean = not ws.dirty
            can_apply = ws.can_auto_update
            cannot_apply_reason = ws.detail if not ws.can_auto_update else None
        else:
            can_apply = True

        return UpdateStatusView(
            current_version=current,
            mode=mode,
            latest_version=release.version if release else None,
            latest_tag=release.tag if release else None,
            has_update=has_update,
            release_notes=release.notes if release else "",
            published_at=release.published_at if release else None,
            download_url=release.download_url if release else None,
            asset_size=release.size if release and release.size else None,
            last_checked_at=state.get("last_checked_at"),
            last_check_error=state.get("last_check_error"),
            last_mirror_used=state.get("last_mirror_used"),
            last_rollback=rollback,
            skipped_failed_versions=skipped_failed,
            git_branch=git_branch,
            workspace_clean=workspace_clean,
            can_apply=can_apply,
            cannot_apply_reason=cannot_apply_reason,
            docker_update_command=docker_cmd,
            auto_update_on_start=cfg.auto_update_on_start,
            update_mirror_url=cfg.update_mirror_url,
            docs_manifest_url=cfg.docs_manifest_url,
            env_auto_update_override=env_override,
        )

    def check_for_update(
        self,
        *,
        settings: UpdateSettingsInput | None = None,
        timeout: float | None = None,
    ) -> UpdateStatusView:
        cfg = self.load_settings(settings)
        return self._status(cfg, self._check_state(cfg, timeout))

    def _check_state(self, cfg: UpdateSettingsInput, timeout: float | None = None) -> dict:
        # Use this attempt even if persisting it fails. A cached release is display-only offline.
        discovery = discover_latest_release(
            custom_mirror=cfg.update_mirror_url,
            docs_manifest_url=cfg.docs_manifest_url,
            timeout=timeout or self._check_timeout,
            client=self._http_client,
        )
        state = load_update_state(self.state_path)
        state["last_checked_at"] = time.time()
        if discovery.dynamic_mirrors or discovery.direct_mirrors:
            state["dynamic_mirrors"] = discovery.dynamic_mirrors
            state["direct_mirrors"] = discovery.direct_mirrors
        if discovery.ok and discovery.release is not None:
            state["last_release"] = discovery.release.model_dump(mode="json")
            state["last_check_error"] = None
            state["last_mirror_used"] = discovery.mirror_used
        else:
            state["last_check_error"] = discovery.error or "检查更新失败"
        try:
            save_update_state(self.state_path, state)
        except OSError:
            pass
        return state

    def apply_update(
        self,
        *,
        settings: UpdateSettingsInput | None = None,
        allow_previously_failed: bool = True,
    ) -> UpdateApplyResponse:
        return self._apply_update(self.load_settings(settings), allow_previously_failed)

    def _apply_update(
        self, cfg: UpdateSettingsInput, allow_previously_failed: bool, checked_state: dict | None = None,
    ) -> UpdateApplyResponse:
        mode = self.mode
        current = self.current_version()

        if mode == "docker":
            return UpdateApplyResponse(
                ok=True,
                action="docker_manual",
                mode=mode,
                previous_version=current,
                target_version=self.get_status(settings=cfg).latest_version,
                restart_required=False,
                message="Docker 模式不会修改容器内代码，请在宿主机执行镜像拉取与重建命令。",
                docker_update_command=DOCKER_UPDATE_COMMAND,
            )

        if not _APPLY_LOCK.acquire(blocking=False):
            return UpdateApplyResponse(
                ok=False,
                action="failed",
                mode=mode,
                previous_version=current,
                message="已有更新任务正在执行，请稍后再试。",
            )
        try:
            if mode == "git":
                ws = inspect_git_workspace(self.app_root)
                if not ws.can_auto_update:
                    return UpdateApplyResponse(
                        ok=False,
                        action="skipped",
                        mode=mode,
                        previous_version=current,
                        message=ws.detail or "开发者工作区不满足自动更新条件，已跳过。",
                    )
                state = checked_state if checked_state is not None else load_update_state(self.state_path)
                dynamic_mirrors = list(state.get("dynamic_mirrors") or [])
                try:
                    updated, msg, _ = apply_git_update(
                        self.app_root,
                        custom_mirror=cfg.update_mirror_url,
                        dynamic_mirrors=dynamic_mirrors,
                        sync_deps_fn=self._sync_deps_fn,
                    )
                except Exception as exc:
                    return UpdateApplyResponse(
                        ok=False,
                        action="failed",
                        mode=mode,
                        previous_version=current,
                        message=f"Git 更新失败：{exc}",
                    )
                if not updated:
                    return UpdateApplyResponse(
                        ok=True,
                        action="up_to_date",
                        mode=mode,
                        previous_version=current,
                        target_version=current,
                        restart_required=False,
                        message=msg,
                    )
                new_ver = self.current_version()
                return UpdateApplyResponse(
                    ok=True,
                    action="updated",
                    mode=mode,
                    previous_version=current,
                    target_version=new_ver,
                    restart_required=True,
                    message=f"已通过 Git 更新（v{current} -> v{new_ver}），正在准备重启。",
                )

            # Zip track
            state = checked_state if checked_state is not None else self._check_state(cfg)
            raw_release = state.get("last_release")
            if state.get("last_check_error") or not isinstance(raw_release, dict):
                return UpdateApplyResponse(
                    ok=False,
                    action="failed",
                    mode=mode,
                    previous_version=current,
                    message=state.get("last_check_error") or "无法获取最新版本清单，请稍后重试。",
                )
            release = ReleaseInfo.model_validate(raw_release)
            if not is_newer(release.version, current):
                return UpdateApplyResponse(
                    ok=True,
                    action="up_to_date",
                    mode=mode,
                    previous_version=current,
                    target_version=current,
                    restart_required=False,
                    message=f"当前已是最新版本 v{current}。",
                )
            skipped_failed = list(state.get("skipped_failed_versions") or [])
            if not allow_previously_failed and release.version in skipped_failed:
                return UpdateApplyResponse(
                    ok=True,
                    action="skipped",
                    mode=mode,
                    previous_version=current,
                    target_version=release.version,
                    restart_required=False,
                    message=f"版本 v{release.version} 曾启动自检失败并已回滚，已自动跳过。",
                )

            dynamic_mirrors = list(state.get("dynamic_mirrors") or [])
            with tempfile.TemporaryDirectory(dir=self.app_root, prefix=".update-dl-") as tmp:
                # Never interpret a remote asset name or tag as a local file path.
                archive_path = Path(tmp) / "application.zip"
                try:
                    dl = download_release_archive(
                        release,
                        archive_path,
                        custom_mirror=cfg.update_mirror_url,
                        dynamic_mirrors=dynamic_mirrors,
                        direct_mirrors=state.get("direct_mirrors") or (),
                        client=self._http_client,
                        progress=self.download_progress,
                        transfer_progress=self.transfer_progress,
                    )
                    apply_zip_archive(
                        self.app_root,
                        dl.path,
                        state_path=self.state_path,
                        target_version=release.version,
                        sync_deps_fn=self._sync_deps_fn,
                    )
                except ChecksumError as exc:
                    return UpdateApplyResponse(
                        ok=False,
                        action="failed",
                        mode=mode,
                        previous_version=current,
                        target_version=release.version,
                        message=str(exc),
                    )
                except Exception as exc:
                    return UpdateApplyResponse(
                        ok=False,
                        action="failed",
                        mode=mode,
                        previous_version=current,
                        target_version=release.version,
                        message=f"更新应用失败：{exc}",
                    )

            # Immediate pre-restart verification catches broken packages before re-exec,
            # while keeping pending_version armed until the restarted process confirms startup.
            check = run_pending_self_check(
                self.app_root,
                self.state_path,
                self_check_fn=self._self_check_fn,
                confirm_on_pass=False,
            )
            if check.rolled_back:
                return UpdateApplyResponse(
                    ok=False,
                    action="rolled_back",
                    mode=mode,
                    previous_version=current,
                    target_version=release.version,
                    restart_required=False,
                    message=f"新版本 v{release.version} 自检失败，已自动回滚至 v{current}（{check.reason}）。",
                    mirror_used=dl.mirror_used,
                )

            return UpdateApplyResponse(
                ok=True,
                action="updated",
                mode=mode,
                previous_version=current,
                target_version=release.version,
                restart_required=True,
                message=f"已更新至 v{release.version}，需要重启以加载新版本。",
                mirror_used=dl.mirror_used,
            )
        finally:
            _APPLY_LOCK.release()

    def run_startup_update(
        self,
        *,
        no_update: bool = False,
        settings: UpdateSettingsInput | None = None,
    ) -> StartupUpdateOutcome:
        """Run startup self-check/rollback and fast non-blocking auto-update."""
        mode = self.mode
        current = self.current_version()

        # 1. Always verify pending updates first so a crashed update rolls back cleanly.
        if mode != "docker":
            check = run_pending_self_check(
                self.app_root,
                self.state_path,
                self_check_fn=self._self_check_fn,
            )
            if check.rolled_back:
                return StartupUpdateOutcome(
                    action="rolled_back",
                    needs_reexec=True,
                    message=(
                        f"检测到 v{check.from_version} 启动异常，已自动回滚至 v{check.to_version}（{check.reason}）。"
                    ),
                    previous_version=check.from_version or current,
                    current_version=check.to_version or self.current_version(),
                )

        # 2. Prevent re-exec loops.
        if os.environ.get("CLOUD_NTE_UPDATED_REEXEC") == "1":
            return StartupUpdateOutcome(
                action="reexec_guard",
                needs_reexec=False,
                previous_version=current,
                current_version=current,
            )

        # 3. Respect CLI flag, env override, and saved setting.
        cfg = self.load_settings(settings)
        if no_update or not self.effective_auto_update(cfg):
            return StartupUpdateOutcome(
                action="disabled",
                needs_reexec=False,
                message="已跳过启动自动更新。",
                previous_version=current,
                current_version=current,
            )

        # 4. Docker mode: check-only, never modify files.
        if mode == "docker":
            status = self.check_for_update(settings=cfg)
            if status.has_update and status.latest_version:
                msg = (
                    f"发现新版本 v{status.latest_version}（当前 v{current}），"
                    f"Docker 部署请执行：{DOCKER_UPDATE_COMMAND}"
                )
                return StartupUpdateOutcome(
                    action="docker_notice",
                    needs_reexec=False,
                    message=msg,
                    previous_version=current,
                    current_version=current,
                )
            return StartupUpdateOutcome(
                action="up_to_date",
                needs_reexec=False,
                previous_version=current,
                current_version=current,
            )

        # 5. Git mode: enforce developer workspace safety lock before touching network/git.
        if mode == "git":
            ws = inspect_git_workspace(self.app_root)
            if not ws.can_auto_update:
                state = load_update_state(self.state_path)
                state["last_skip_reason"] = ws.skip_reason
                try:
                    save_update_state(self.state_path, state)
                except OSError:
                    pass
                return StartupUpdateOutcome(
                    action="skipped_dev_workspace",
                    needs_reexec=False,
                    message=ws.detail or "开发者工作区已跳过自动更新。",
                    previous_version=current,
                    current_version=current,
                )

        # Reuse only this launch's successful discovery, never a cached offline release.
        checked_state = self._check_state(cfg)
        status = self._status(cfg, checked_state)
        if status.last_check_error:
            return StartupUpdateOutcome(
                action="check_failed",
                needs_reexec=False,
                message=f"更新检查超时或离线，继续启动 v{current}。",
                previous_version=current,
                current_version=current,
            )

        if not status.has_update or not status.latest_version:
            return StartupUpdateOutcome(
                action="up_to_date",
                needs_reexec=False,
                previous_version=current,
                current_version=current,
            )

        if status.latest_version in status.skipped_failed_versions:
            return StartupUpdateOutcome(
                action="skipped_failed_version",
                needs_reexec=False,
                message=f"已跳过曾回滚的异常版本 v{status.latest_version}。",
                previous_version=current,
                current_version=current,
            )

        # 7. Apply update (zip or clean git main).
        applied = self._apply_update(cfg, allow_previously_failed=False, checked_state=checked_state)
        if applied.ok and applied.action == "updated":
            return StartupUpdateOutcome(
                action="updated",
                needs_reexec=True,
                message=applied.message,
                previous_version=current,
                current_version=applied.target_version or self.current_version(),
            )
        return StartupUpdateOutcome(
            action=applied.action,
            needs_reexec=False,
            message=applied.message,
            previous_version=current,
            current_version=self.current_version(),
        )
