import asyncio
import base64
import os
import queue
import time
import uuid
from pathlib import Path

import psutil
from filelock import Timeout as ProfileBusy

from cloud_nte.core.resources import cgroup_memory
from cloud_nte.core.schemas import ControlInput
from cloud_nte.orchestration.browser_tasks import BROWSER_TASKS, TaskContext
from cloud_nte.orchestration.worker_entry import error_label
from cloud_nte.runtime.browser import (
    BrowserSession,
    CloudSite,
    TaskError,
    browser_task_failure,
    ensure_png_bytes,
    game_session_failure,
)
from cloud_nte.runtime.preview import preview_capture_interval
from cloud_nte.runtime.vision import configure_vision_worker


def worker_main(spec: dict, events, commands, cancel):
    """Spawn-safe worker entry point. Only the controller writes SQLite."""

    # Importing the full catalog also loads OpenCV and the game modules. A new
    # Windows interpreter must be able to open the login page without them.
    task_id = spec["task_id"]
    if task_id in BROWSER_TASKS:
        task_definition = BROWSER_TASKS[task_id]
    else:
        from cloud_nte.orchestration.tasks import TASKS

        task_definition = TASKS[task_id]
    suggestions = set()

    def emit(event):
        if event.get("type") == "combat_summary" and (name := event["details"].get("protagonist_suggestion")):
            suggestions.add(name)
        receipt = event.get("type") in {
            "step_result", "account_observation", "cultivation_snapshot", "combat_summary", "redeem_outcome",
        }
        critical = receipt or event.get("type") in {
            "result", "automation_state", "cleanup", "heist_round", "task_loaded",
            "browser_starting", "worker_ready",
        }
        if receipt:
            event = {
                **event,
                "recorded_at": time.time(),
                "account_uid": spec["expected_uid"],
                "event_id": uuid.uuid4().hex,
            }
        deadline = time.monotonic() + (10 if critical else 0.1)
        while True:
            try:
                events.put(event, timeout=0.1)
                return
            except queue.Full:
                if time.monotonic() >= deadline:
                    if critical:
                        raise RuntimeError("业务事件未能持久化，停止后续操作")
                    return

    artifact = None
    acknowledgements = {}
    balance_update = None
    collecting_balance = False
    recording = None
    browser_ready = False

    params = task_definition["params"].model_validate(spec["params"])
    if "effective_timeout_seconds" in spec:
        params = params.model_copy(update={"timeout_seconds": spec["effective_timeout_seconds"]})
    profile = spec.get("vision_settings", {}).get("ocr_profile", "balanced")
    if task_id not in BROWSER_TASKS and task_id != "cloud_management":
        configure_vision_worker(profile)
    emit({"type": "task_loaded"})

    async def execute():
        nonlocal artifact, balance_update, collecting_balance, recording, browser_ready
        emit({"type": "browser_starting"})
        async with BrowserSession(
            Path(spec["chrome"]), Path(spec["profile"]), spec["headless"],
            fast_game_capture=spec["headless"],
            low_cpu=profile == "low_cpu",
        ) as browser:
            browser_ready = True
            emit({"type": "worker_ready"})

            from cloud_nte.game.modules.heist.handoff import HeistHandoff
            from cloud_nte.runtime.recording import GameRecording

            if (
                (spec.get("diagnostics") or {}).get("save_recordings")
                and spec.get("expected_uid")
                and spec["task_id"] != "login"
            ):
                recording = GameRecording(
                    Path(spec["artifacts"]) / (spec["run_id"] + ".webm"), spec["expected_uid"],
                    audit_inputs=os.environ.get("CLOUD_NTE_ACCEPTANCE_INPUT_TRACE") == "1",
                )
                browser.recording = recording

            handoff = HeistHandoff(emit)
            manual = {"ready": False, "seen": 0.}
            frame_interval = preview_capture_interval(profile == "low_cpu")

            async def monitor():
                last_frame, last_metric = 0.0, 0.0
                focus_login = True
                dragging = False
                process = psutil.Process()
                process.cpu_percent()
                sampled_processes = {process.pid: process}
                while True:
                    now = time.monotonic()
                    # Control data is deliberately never emitted as a log/event.
                    try:
                        command = commands.get_nowait()
                    except queue.Empty:
                        command = None
                    await handoff.expire()
                    if command and command.get("type") == "view_geometry":
                        if spec["task_id"] == "manual_play":
                            manual["seen"] = max(manual["seen"], command.get("captured_at", 0.))
                        size = browser.frames.viewport
                        region = {"x": 0, "y": 0, **size}
                        if spec["task_id"] == "login" and command.get("focus_login") and not dragging:
                            try:
                                region = await browser.frames.login_region()
                            except Exception:
                                pass  # Keep the full viewport during login page transitions.
                        if not dragging:
                            emit({"type": "view_geometry", **size, "region": region,
                                  "ready": spec["task_id"] == "login" or manual["ready"]})
                        command = None
                    if command and command.get("type") == "heist_handoff":
                        try:
                            await handoff.dispatch(command["owner"], command["action"], command.get("data"))
                        except Exception:
                            await handoff.dispatch(command["owner"], "drop")
                        command = None
                    if command and command.get("type") == "state_ack":
                        signal = acknowledgements.get(command.get("id"))
                        if signal and not signal.done():
                            signal.set_result(command.get("accepted", True))
                        command = None
                    if command:
                        command = ControlInput.model_validate(command).model_dump()
                        try:
                            if command["type"] == "frame":
                                focus_login = command["focus_login"]
                                if now - last_frame >= frame_interval:
                                    data = await browser.frames.capture(
                                        focus_login=spec["task_id"] == "login" and focus_login,
                                        freeze_region=dragging,
                                    )
                                    emit(
                                        {
                                            "type": "frame",
                                            "data": base64.b64encode(data).decode(),
                                            **browser.frames.viewport,
                                            "region": browser.frames.last_region,
                                        }
                                    )
                                    last_frame = now
                            else:
                                if command["type"] == "pointer_down":
                                    dragging = True
                                elif command["type"] in ("pointer_up", "release"):
                                    dragging = False
                                if spec["task_id"] != "manual_play" or manual["ready"] or command["type"] == "release":
                                    await browser.input.command(command)
                        except Exception:
                            emit(
                                {
                                    "type": "log",
                                    "level": "warning",
                                    "message": "当前页面未能接受画面或输入请求",
                                }
                            )
                    if now - last_metric >= 5:
                        rss = process.memory_info().rss
                        cpu = process.cpu_percent()
                        alive = {process.pid}
                        for child in process.children(recursive=True):
                            try:
                                rss += child.memory_info().rss
                                sample = sampled_processes.setdefault(child.pid, child)
                                cpu += sample.cpu_percent()
                                alive.add(child.pid)
                            except psutil.Error:
                                pass
                        sampled_processes = {
                            pid: item for pid, item in sampled_processes.items() if pid in alive
                        }
                        used, limit = cgroup_memory()
                        group = {}
                        if used is not None:
                            group["cgroup_memory_mb"] = round(used / 1024**2, 1)
                        if limit is not None:
                            group["cgroup_limit_mb"] = round(limit / 1024**2, 1)
                        emit(
                            {
                                "type": "metric",
                                "details": {
                                    "tree_cpu_percent": round(cpu, 1),
                                    "tree_rss_mb": round(rss / 1024**2, 1),
                                    **group,
                                    "screenshot_ms": round(browser.frames.last_latency_ms, 1),
                                    "capture_source": getattr(browser.frames, "last_capture_source", "screenshot"),
                                    "game_capture_retries": getattr(browser.frames, "game_capture_retries", 0),
                                },
                            }
                        )
                        last_metric = now
                    await asyncio.sleep(0 if command else .008)

            async def persist_state(kind, identity, details):
                nonce = uuid.uuid4().hex
                signal = asyncio.get_running_loop().create_future()
                acknowledgements[nonce] = signal
                try:
                    event_type = "redeem_outcome" if kind == "redeem_outcome" else "automation_state"
                    emit({"type": event_type, "id": nonce, "kind": kind,
                          "identity": identity, "details": details})
                    if not await asyncio.wait_for(signal, 12):
                        raise TaskError("redeem_selection_changed", "账号或兑换码状态已变化，已停止后续兑换")
                except TimeoutError as exc:
                    raise TaskError("state_unconfirmed", "状态保存未确认，已停止后续操作") from exc
                finally:
                    acknowledgements.pop(nonce, None)

            ctx = TaskContext(
                browser,
                spec["expected_uid"],
                lambda msg: emit({"type": "log", "message": msg}),
                emit,
                login_phone=spec.get("login_phone"),
                artifact_dir=Path(spec["artifacts"]),
                run_id=spec["run_id"],
                routine_config=spec.get("routine_config"),
                plan_config=spec.get("plan_config"),
                pending_redeem_codes=spec.get("pending_redeem_codes"),
                diagnostics=spec.get("diagnostics"),
                vision_llm=spec.get("vision_llm"),
                account_state=spec.get("account_state"),
                protagonist_name=spec.get("protagonist_name"),
                remote_catalog=Path(spec["remote_catalog"]) if spec.get("remote_catalog") else None,
                runtime_dir=Path(spec["runtime"]) if spec.get("runtime") else None,
                persist_state=persist_state,
                cancel_requested=cancel.is_set,
                heist_handoff=handoff,
                manual_session=manual,
                **spec.get("vision_settings", {}),
            )
            from cloud_nte.runtime.preview import serve_frames

            services = [asyncio.create_task(monitor())]
            if spec.get("preview_channels"):
                services.append(asyncio.create_task(serve_frames(
                    browser, *spec["preview_channels"], low_cpu=ctx.ocr_profile == "low_cpu",
                )))
            identity = ctx.expected_uid
            try:
                result = await task_definition["run"](ctx, params)
                if spec["task_id"] == "login":
                    identity = result.get("identity")
                if result.get("status") in {"waiting_login", "cancelled", "interrupted"}:
                    identity = None
                return result
            except Exception as exc:
                if isinstance(exc, TaskError) and exc.status == "waiting_login":
                    identity = None
                # Only game pixels belonging to the verified account may be saved.
                # Login pages, input fields and CAPTCHA frames are never retained.
                if (spec["task_id"] not in {"login", "manual_play", "cloud_balance"} and identity
                        and not game_session_failure(browser, exc)):
                    try:
                        site = CloudSite(browser)
                        if await site.identity() == spec["expected_uid"]:
                            target = Path(spec["artifacts"]) / (spec["run_id"] + ".png")
                            if not target.exists():
                                target.write_bytes(ensure_png_bytes(await browser.frames.capture(game_only=True)))
                            artifact = target.name
                    except Exception:
                        pass
                if not isinstance(exc, TaskError) and (failure := browser_task_failure(browser, exc)):
                    raise failure from exc
                raise
            finally:
                if recording is not None:
                    await recording.stop()
                if (identity and spec["task_id"] != "cloud_balance" and not cancel.is_set()
                        and not asyncio.current_task().cancelling() and not game_session_failure(browser)):
                    collecting_balance = True
                    try:
                        async with asyncio.timeout(7):
                            site = CloudSite(browser)
                            if browser.page.url != "about:blank":
                                await site.page.locator(".login-after-panel:visible").first.wait_for(timeout=2500)
                                await site.require_identity(identity)
                            # Reload the lobby after logout from the game stream.
                            # Its hidden pre-run DOM may still carry the opening balance.
                            await site.open()
                            balance_update = await site.account_balance(identity)
                    except Exception:
                        balance_update = {"uid": identity, "checked_at": time.time(),
                                          "refresh_error": "本次未能从官网更新账户数据"}
                for service in services:
                    service.cancel()
                await asyncio.gather(*services, return_exceptions=True)

    async def main():
        task = asyncio.create_task(execute())
        timeout = params.timeout_seconds
        deadline = time.monotonic() + timeout
        reason = None
        cooperative_cancel = spec["task_id"] == "routine_plan" and any(
            module.get("kind") == "auction"
            for module in (spec["params"].get("modules") or [])
        )
        cancel_seen = None
        while not task.done():
            if cancel.is_set():
                if not cooperative_cancel:
                    reason = "cancelled"
                    break
                if cancel_seen is None:
                    cancel_seen = time.monotonic()
                    emit({"type": "cleanup", "message": "收到取消请求，等待当前竞拍结算后停止"})
                # AuctionSession checks this flag at the boundary before the
                # next paid admission. Let the current match settle, with a
                # hard upper bound for a stalled browser.
                if time.monotonic() - cancel_seen > 360:
                    reason = "cancelled"
                    break
            if time.monotonic() >= deadline and not collecting_balance:
                reason = "timeout"
                break
            await asyncio.sleep(0.1)
        if reason:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            return {
                "status": "cancelled" if reason == "cancelled" else "failed",
                "code": reason,
                "message": "任务已取消" if reason == "cancelled" else "任务执行超时",
            }
        return await task

    try:
        result = asyncio.run(main())
    except TaskError as exc:
        result = {"status": exc.status, "code": exc.code, "message": exc.message}
        if exc.details:
            result["details"] = exc.details
    except ProfileBusy:
        result = {"status": "failed", "code": "profile_busy",
                  "message": "该账号的浏览器资料目录被占用，请关闭上次会话后重试"}
    except BaseException as exc:
        # Never leak browser exception URLs, page contents or authentication data.
        reason = "浏览器执行异常" if browser_ready else "浏览器启动失败"
        result = {
            "status": "failed",
            "code": type(exc).__name__ if browser_ready else "browser_start",
            "message": f"{reason}（{error_label(exc)}），请检查运行时、网络和系统诊断",
        }
    if len(suggestions) == 1 and not spec.get("protagonist_name"):
        result["protagonist_suggestion"] = suggestions.pop()
    if artifact:
        result["artifact"] = artifact
    if recording is not None:
        result["recording_status"] = recording.status
    if balance_update is not None:
        result["_cloud_balance"] = balance_update
    elif spec.get("expected_uid") and "_cloud_balance" not in result:
        result["_cloud_balance"] = {
            "uid": spec["expected_uid"], "checked_at": time.time(),
            "refresh_error": "本次未能从官网更新账户数据",
        }
    emit({"type": "result", "result": result})
