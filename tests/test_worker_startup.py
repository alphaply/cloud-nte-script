"""Windows-style spawn failures must not block the HTTP loop or the next account."""

import multiprocessing as mp
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from starlette.websockets import WebSocketDisconnect

from cloud_nte.core import process_guard
from cloud_nte.core.config import Settings
from cloud_nte.core.models import Account, Run, RunEvent
from cloud_nte.orchestration import controller as dispatch
from cloud_nte.orchestration.worker_entry import error_label, run_worker
from cloud_nte.web.api import create_app
from desktop.windows_smoke import verify_offline_browser
from tests.fake_worker import fake_worker

ORIGIN = {"origin": "http://testserver"}


def test_only_windows_desktop_detaches_child_stdin(monkeypatch):
    kernel = Mock()
    monkeypatch.setattr(process_guard.ctypes, "WinDLL", Mock(return_value=kernel), raising=False)
    monkeypatch.setenv("CLOUD_NTE_DESKTOP_RUNTIME", "C:/用户 数据/runtime")
    with monkeypatch.context() as system:
        system.setattr(sys, "platform", "darwin")
        process_guard.isolate_desktop_input()
        system.setattr(sys, "platform", "win32")
        system.delenv("CLOUD_NTE_DESKTOP_RUNTIME")
        process_guard.isolate_desktop_input()
        kernel.SetStdHandle.assert_not_called()
        system.setenv("CLOUD_NTE_DESKTOP_RUNTIME", "C:/用户 数据/runtime")
        process_guard.isolate_desktop_input()
        kernel.SetStdHandle.assert_called_once_with(-10, None)


@pytest.mark.browser
def test_real_headless_login_stream_with_reconnect(tmp_path):
    runtime = Settings()
    if not runtime.chrome_path.is_file():
        pytest.skip("requires the pinned Chrome runtime")
    verify_offline_browser(tmp_path / "离线 测试", runtime.runtime_dir)


def test_login_spawn_does_not_load_game_or_native_vision_libraries(tmp_path):
    # The pytest process already imported the entire application through conftest.
    # Check the isolated interpreter used by the actual desktop worker.
    src = Path(dispatch.__file__).resolve().parents[2]
    subprocess.run(
        [sys.executable, "-I", "-B", "-X", "utf8", "-c", """
import sys
sys.path.insert(0, sys.argv[1])
from cloud_nte.orchestration.worker import BROWSER_TASKS
assert "login" in BROWSER_TASKS
unexpected = {"cv2", "numpy", "onnxruntime", "rapidocr", "sqlalchemy", "fastapi",
              "cloud_nte.game.runner", "cloud_nte.orchestration.tasks"}.intersection(sys.modules)
assert not unexpected, unexpected
""", str(src)],
        cwd=tmp_path, check=True, timeout=60,
    )


def test_missing_worker_configuration_is_reported_separately():
    events, commands = queue.Queue(), Mock()
    commands.get.side_effect = queue.Empty
    run_worker(None, events, commands, threading.Event(), None)
    assert events.get_nowait()["type"] == "worker_entered"
    result = events.get_nowait()["result"]
    assert result["code"] == "worker_ipc" and "未收到任务配置" in result["message"]


def login(client, account_id):
    response = client.post("/api/v1/runs", json={"account_id": account_id, "task_id": "login"})
    assert response.status_code == 202
    return "/api/v1/runs/" + response.json()["id"]


def advance(client, path, terminal="failed"):
    end = time.monotonic() + 20
    while time.monotonic() < end:
        client.portal.call(client.app.state.controller.tick)
        run = client.get(path).json()
        if run["status"] == terminal:
            return run
        time.sleep(.05)
    pytest.fail(f"expected {terminal}, got {run['status']}")


def test_slow_windows_spawn_does_not_block_logs_and_reports_winerror(client, account, monkeypatch):
    started, release = threading.Event(), threading.Event()

    def delayed_start(_):
        started.set()
        assert release.wait(5)
        exc = PermissionError(13, "private profile or token")
        exc.winerror = 5
        raise exc

    monkeypatch.setattr(mp.context.SpawnProcess, "start", delayed_start)
    path = login(client, account["id"])
    dispatching = client.portal.start_task_soon(client.app.state.controller.tick)
    try:
        assert started.wait(5)
        dispatching.result(timeout=2)
        assert client.get(path).json()["status"] == "running"
        page = client.get(path + "/event-page?channel=execution").json()
        assert [item["message"] for item in page["items"]] == ["任务已加入队列", "正在启动执行进程"]
    finally:
        release.set()
    assert advance(client, path)["result"]["code"] == "worker_start"
    event = client.get(path + "/events").json()[-1]
    assert event["level"] == "error" and "WinError 5" in event["message"]
    assert "private" not in str(event)


def test_broken_ipc_is_terminal_and_next_account_advances(client, account, monkeypatch):
    ctrl = client.app.state.controller
    ctrl.target = fake_worker
    other = client.post("/api/v1/accounts", json={"name": "下一位"}).json()
    first, second = login(client, account["id"]), login(client, other["id"])
    context = mp.get_context("spawn")
    with monkeypatch.context() as patch:
        channel = Mock()
        patch.setattr(context, "Queue", Mock(side_effect=[channel, PermissionError(13, "secret")]))
        client.portal.call(ctrl.tick)
        assert isinstance(ctrl.active["launch"].exception(timeout=5), PermissionError)
        channel.close.assert_called_once()
    result = advance(client, first)["result"]
    assert result["code"] == "worker_start" and "通信通道" in result["message"]
    assert advance(client, second, "succeeded")["result"]["identity"] == "12345"
    assert not ctrl.workers


@pytest.mark.parametrize("action", ["delete", "cancel"])
def test_stale_queued_run_cannot_start_after_another_writer_wins(client, account, monkeypatch, action):
    ctrl = client.app.state.controller
    launch = Mock()
    monkeypatch.setattr(dispatch, "_spawn_worker", launch)
    path = login(client, account["id"])
    with ctrl.sessions.begin() as db:
        run = db.get(Run, path.split("/")[-1])
        owner = db.get(Account, account["id"])
        if action == "delete":
            client.delete(path).raise_for_status()
        else:
            client.post(path + "/cancel").raise_for_status()
        ctrl._start_worker(db, run, owner, time.time())
    assert not ctrl.workers
    launch.assert_not_called()
    if action == "delete":
        assert client.get(path).status_code == 404
    else:
        assert client.get(path).json()["status"] == "cancelled"


@pytest.mark.parametrize("reason", ["rollback", "missing"])
def test_missing_or_rolled_back_launch_does_not_hold_queue(client, account, monkeypatch, reason):
    ctrl = client.app.state.controller
    path = login(client, account["id"])
    run_id = path.split("/")[-1]
    # Keep the pending launch inert to check that the gate never gets opened.
    monkeypatch.setattr(dispatch.WorkerLaunch, "run", lambda *_: None)
    with ctrl.sessions() as db:
        ctrl._start_worker(db, db.get(Run, run_id), db.get(Account, account["id"]), time.time())
        launch = ctrl.active["launch"]
        if reason == "rollback":
            db.rollback()
            assert not ctrl.workers
            client.delete(path).raise_for_status()
        else:
            db.commit()
            with ctrl.sessions.begin() as other:
                other.query(RunEvent).filter_by(run_id=run_id).delete()
                other.delete(other.get(Run, run_id))
    next_path = login(client, account["id"])
    client.portal.call(ctrl.tick)
    assert set(ctrl.workers) == {next_path.split("/")[-1]}
    process, gate = Mock(), threading.Event()
    launch.set_result(dict(gate=gate, process=process, guard=Mock(), commands=Mock(), events=Mock()))
    process.kill.assert_called_once()
    assert not gate.is_set()


@pytest.mark.parametrize("reason", ["cancelled", "timeout", "shutdown"])
def test_late_launch_never_opens_gate_after_slot_released(client, account, monkeypatch, reason):
    ctrl = client.app.state.controller
    release, discarded = threading.Event(), threading.Event()
    gate = threading.Event()
    process, guard = Mock(), Mock()
    process.is_alive.return_value = True
    process.join.side_effect = lambda timeout: discarded.set()

    def launch(*_):
        assert release.wait(8)
        return dict(gate=gate, process=process, guard=guard, commands=Mock(), events=Mock())

    monkeypatch.setattr(dispatch, "_spawn_worker", launch)
    path = login(client, account["id"])
    client.portal.call(ctrl.tick)
    try:
        if reason == "shutdown":
            client.portal.call(ctrl.stop)
            assert client.get(path).json()["status"] == "interrupted"
        else:
            if reason == "cancelled":
                client.post(path + "/cancel").raise_for_status()
            else:
                ctrl.active["startup_deadline"] = 0
            client.portal.call(ctrl.tick)
            run = client.get(path).json()
            if reason == "cancelled":
                assert run["status"] == "cancelled"
            else:
                assert run["result"]["code"] == "worker_start_timeout"
        assert not ctrl.workers
    finally:
        release.set()
    assert discarded.wait(3)
    assert not gate.is_set()
    guard.close.assert_called_once()
    process.kill.assert_called_once()


def import_failure(*_):
    raise ModuleNotFoundError("browser token=private", name="cv2")


def test_spawn_reports_module_name_without_exception_text(client, account):
    client.app.state.controller.target = import_failure
    path = login(client, account["id"])
    result = advance(client, path)["result"]
    assert result["code"] == "worker_import"
    assert "cv2" in result["message"] and "private" not in str(result)
    assert error_label(ImportError("secret", name="/private/home")) == "ImportError"


def test_real_spawn_missing_runtime_has_stage_logs_on_unicode_paths(tmp_path):
    settings = Settings(data_dir=tmp_path / "用户 数据", runtime_dir=tmp_path / "缺失 运行时",
                        scheduler_enabled=False, auth_enabled=False)
    if settings.chrome_path.is_file():
        pytest.skip("host uses system Chromium instead of a private browser runtime")
    with TestClient(create_app(settings)) as client:
        account = client.post("/api/v1/accounts", json={"name": "离线测试"}).json()
        path = login(client, account["id"])
        assert advance(client, path)["result"]["code"] == "runtime_missing"
        items = client.get(path + "/event-page?channel=execution").json()["items"]
        assert any("加载任务模块" in item["message"] for item in items)
        assert any("正在启动浏览器" in item["message"] for item in items)
        assert items[-1]["level"] == "error"


def test_import_and_browser_start_timeouts_close_process(client, account, monkeypatch):
    ctrl = client.app.state.controller
    for stage, phase in (
        (None, "等待 Python 子进程响应"),
        ("worker_entered", "接收任务配置"),
        ("worker_configured", "加载任务模块"),
        ("task_loaded", "初始化异步运行环境"),
        ("browser_starting", "启动浏览器"),
    ):
        process = Mock()
        process.is_alive.return_value = True
        events = Mock()
        events.get_nowait.side_effect = queue.Empty
        started = dict(events=events, commands=Mock(), guard=Mock(), process=process,
                       gate=threading.Event(), cancel=threading.Event())
        monkeypatch.setattr(dispatch, "_spawn_worker", lambda *_: started)
        path = login(client, account["id"])
        client.portal.call(ctrl.tick)
        ctrl.active["launch"].result(timeout=3)
        client.portal.call(ctrl.tick)
        if stage:
            events.get_nowait.side_effect = [{"type": stage}, queue.Empty, queue.Empty]
            client.portal.call(ctrl.tick)
        ctrl.active["startup_deadline"] = 0
        result = advance(client, path)["result"]
        assert result["code"] == "worker_ready_timeout" and phase in result["message"]
        assert result["details"]["stage"] == phase
        assert not ctrl.active
        process.kill.assert_called_once()


def test_only_successful_captures_extend_control_even_if_pixels_are_unchanged(client, account, monkeypatch):
    from cloud_nte.runtime import preview
    from cloud_nte.web import api

    ctrl = client.app.state.controller
    with ctrl.sessions.begin() as db:
        row = Run(account_id=account["id"], task_id="manual_play", status="running")
        db.add(row)
        db.flush()
        run_id = row.id
    worker = {
        "run_id": run_id, "commands": queue.Queue(), "preview_channels": (queue.Queue(), queue.Queue()),
        "view_geometry": {"type": "view_geometry", "width": 960, "height": 540, "ready": True},
    }
    now = 100.
    clock = Mock(monotonic=lambda: now, time=time.time)
    monkeypatch.setattr(api, "time", clock)
    timestamps = iter([99., 102., 103., 103., 103.])

    async def pull(_):
        nonlocal now
        now += 1 if now < 103 else 8
        return preview.PreviewFrame(b"unchanged", next(timestamps))

    monkeypatch.setattr(preview, "preview_frame", pull)
    ctrl.active = worker
    try:
        with client.websocket_connect(f"/api/v1/runs/{run_id}/control", headers=ORIGIN) as ws:
            assert ws.receive_json()["type"] == "view_geometry"
            assert ws.receive_bytes() == b"unchanged"
            assert ws.receive_json() == {"type": "keepalive", "static": True}
            assert ws.receive()["code"] == 1011
        probes = [c["captured_at"] for c in worker["commands"].queue if c["type"] == "view_geometry"]
        assert probes == [0, 0, 102, 103, 103]
        assert any(c["type"] == "release" for c in worker["commands"].queue)
    finally:
        ctrl.active = None


def test_control_sessions_distinguish_conflict_and_cleanup_on_sender_error(client, account, monkeypatch):
    ctrl = client.app.state.controller
    with ctrl.sessions.begin() as db:
        row = Run(account_id=account["id"], task_id="login", status="running")
        db.add(row)
        db.flush()
        run_id = row.id
    path = f"/api/v1/runs/{run_id}/control"
    worker = {"run_id": run_id, "commands": queue.Queue()}
    ctrl.active = worker
    try:
        with client.websocket_connect(path, headers=ORIGIN):
            with client.websocket_connect(path, headers=ORIGIN) as second:
                assert second.receive()["code"] == 4409
            assert worker["control_owner"]
        assert worker["control_owner"] is None
        worker["preview_channels"] = (queue.Queue(), queue.Queue())

        async def broken(_):
            raise OSError("private data")

        monkeypatch.setattr("cloud_nte.runtime.preview.preview_frame", broken)
        with client.websocket_connect(path, headers=ORIGIN):
            for _ in range(100):
                if worker["control_owner"] is None:
                    break
                time.sleep(.01)
            assert worker["control_owner"] is None
        with ctrl.sessions() as db:
            warning = db.scalar(select(RunEvent).where(RunEvent.run_id == run_id))
            assert warning.level == "warning" and "连接异常" in warning.message
            assert "private" not in warning.message
    finally:
        ctrl.active = None
    with client.websocket_connect(path, headers=ORIGIN) as missing:
        assert missing.receive()["code"] == 4404
    with pytest.raises(WebSocketDisconnect) as error:
        with client.websocket_connect(path, headers={"origin": "https://invalid.example"}):
            pass
    assert error.value.code == 1008
