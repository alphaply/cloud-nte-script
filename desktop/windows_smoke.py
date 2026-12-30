"""Exercise the packaged NSIS build in a disposable Windows runner without a game account."""

import ctypes
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
import urllib.request
from ctypes import wintypes
from pathlib import Path

DISPLAY_NAME = "云异环助手"
HOST_EXE = "cloud-nte-desktop.exe"


def verify_gui_binary(path):
    """Check the installed host itself. The NSIS bootstrapper can be 32 bit."""
    with path.open("rb") as stream:
        if stream.read(2) != b"MZ":
            raise ValueError("缺少 Windows 可执行文件头")
        stream.seek(0x3C)
        header = int.from_bytes(stream.read(4), "little")
        stream.seek(header)
        signature, machine = struct.unpack("<4sH", stream.read(6))
        stream.seek(header + 24 + 68)
        subsystem = int.from_bytes(stream.read(2), "little")
    if (signature, machine, subsystem) != (b"PE\0\0", 0x8664, 2):
        raise ValueError("桌面宿主必须是 x64 Windows GUI 程序")


def is_main_window(title, window_class):
    return title == DISPLAY_NAME and window_class != "#32770"


def visible_window(pid):
    user = ctypes.windll.user32
    windows = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def visit(hwnd, _):
        owner = wintypes.DWORD()
        user.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(owner))
        if owner.value == pid and user.IsWindowVisible(wintypes.HWND(hwnd)):
            title = ctypes.create_unicode_buffer(256)
            user.GetWindowTextW(wintypes.HWND(hwnd), title, len(title))
            window_class = ctypes.create_unicode_buffer(256)
            user.GetClassNameW(wintypes.HWND(hwnd), window_class, len(window_class))
            if is_main_window(title.value, window_class.value):
                windows.append(hwnd)
        return True

    user.EnumWindows(visit, 0)
    return windows[0] if windows else None


def wait_for(process, check, seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if process.poll() is not None:
            raise RuntimeError(f"桌面进程提前退出，退出码 {process.returncode}")
        if result := check():
            return result
        time.sleep(1)
    raise TimeoutError("等待桌面应用就绪超时")


def offline_login(spec, events, commands, cancel):
    """Spawn target for the second probe. No request to the game or a real account."""
    from urllib.parse import quote

    # A login must still open and stream even if native game libraries cannot load.
    for name in ("cv2", "numpy", "onnxruntime", "rapidocr", "cloud_nte.game.runner"):
        sys.modules[name] = None
    from cloud_nte.orchestration.worker import worker_main
    from cloud_nte.runtime import browser

    browser.GAME_URL = "data:text/html;charset=utf-8," + quote(
        '<div class="login-before-panel"><button class="start-btn">Offline</button></div>'
        '<div id="pop-login"><div class="pop-login-cont" style="width:360px;height:280px">'
        'Local login fixture</div></div>'
    )
    worker_main(spec, events, commands, cancel)


def verify_offline_browser(data, assets):
    from unittest.mock import patch

    from fastapi.testclient import TestClient

    from cloud_nte.core.config import Settings
    from cloud_nte.orchestration.controller import Controller
    from cloud_nte.web.api import create_app

    settings = Settings(
        data_dir=data, runtime_dir=assets, scheduler_enabled=True, auth_enabled=False, headless=True,
    )
    app = create_app(settings, worker_target=offline_login)
    with patch.object(Controller, "sync_catalog", lambda self: None), TestClient(app) as client:
        account = client.post("/api/v1/accounts", json={"name": "离线验证"}).json()
        run = client.post("/api/v1/runs", json={"account_id": account["id"], "task_id": "login"})
        path = "/api/v1/runs/" + run.json()["id"]

        def status(expected):
            end = time.monotonic() + 30
            while time.monotonic() < end:
                current = client.get(path).json()
                if current["status"] == expected:
                    return
                assert current["status"] in ("queued", "running"), current.get("result")
                time.sleep(.1)
            raise TimeoutError(f"等待任务状态 {expected} 超时")

        status("running")
        for _ in range(2):
            try:
                with client.websocket_connect(path + "/control", headers={"origin": "http://testserver"}) as ws:
                    assert ws.receive_json()["type"] == "view_geometry"
                    assert ws.receive_bytes().startswith(b"\xff\xd8\xff")
            except Exception:
                print("离线登录异常", client.get(path).json().get("result"), flush=True)
                raise
        client.post(path + "/cancel").raise_for_status()
        status("cancelled")
        assert not app.state.controller.workers
        items = client.get(path + "/event-page?channel=execution").json()["items"]
        assert any("请在实时画面" in item["message"] for item in items)
        print("已验证登录任务调度、无头 Chrome、JPEG 画面、重连和取消")


def verify_offline_vision(directory):
    """Exercise shipped templates and both diagnostic video codecs under a Unicode path."""
    import cv2
    import numpy as np

    from cloud_nte.game.common.visual import load_template
    from cloud_nte.game.modules.auction import templates, warehouse
    from cloud_nte.game.modules.heist.routes import vision
    from cloud_nte.game.modules.overworld_v2.vision import yolo_vehicle_model_available
    from cloud_nte.game.modules.stamina.weekly_reward import detector
    from cloud_nte.runtime.vision import try_write_png, video_writer

    assert templates.target_templates().keys() == templates.TARGETS.keys()
    assert templates.keepsake_templates().keys() == warehouse._keepsake_templates().keys()
    assert vision.templates()
    assert yolo_vehicle_model_available(), "无法加载车辆识别 ONNX 模型"
    assert detector().inputs, "无法加载每周奖励 OpenVINO 模型"
    directory.mkdir(parents=True, exist_ok=True)
    frame = np.full((90, 160, 3), (40, 100, 180), dtype=np.uint8)
    shot = directory / "诊断截图.png"
    assert try_write_png(shot, frame)
    assert np.array_equal(load_template(shot), frame)
    for filename, codec in (("预览.webm", "VP80"), ("分段.mp4", "mp4v")):
        path = directory / filename
        writer = video_writer(path, codec, 12, (160, 90))
        try:
            assert writer.isOpened(), codec
            writer.write(frame)
        finally:
            writer.release()
        assert path.stat().st_size > 0
        capture = cv2.VideoCapture(str(path), cv2.CAP_FFMPEG)
        try:
            assert capture.read()[0], codec
        finally:
            capture.release()


def smoke(installer, root):
    install = root / DISPLAY_NAME
    home = root / "中文 用户" / "AppData" / "Local" / "CloudNTE"
    # NSIS requires /D to be unquoted and last, including when a directory contains spaces.
    subprocess.run(f'"{installer}" /S /D={install}', check=True, timeout=360)
    host = install / HOST_EXE
    verify_gui_binary(host)
    data = home / "data"
    data.mkdir(parents=True)
    (data / ".quit-on-close").touch()
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    env = {k: v for k, v in os.environ.items() if not k.startswith("CLOUD_NTE_")}
    env.update(
        CLOUD_NTE_DESKTOP_HOME=str(home),
        CLOUD_NTE_SCHEDULER_ENABLED="1",
        CLOUD_NTE_AUTO_UPDATE="0",
        CLOUD_NTE_PORT=str(port),
    )
    origin = f"http://127.0.0.1:{port}/api/v1/"
    http = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def get(route, *, timeout=3):
        with http.open(origin + route, timeout=timeout) as response:
            return json.load(response)

    def post(route, payload):
        request = urllib.request.Request(
            origin + route, json.dumps(payload).encode(), {"Content-Type": "application/json"}
        )
        with http.open(request, timeout=180) as response:
            return json.load(response)

    def ready():
        try:
            return get("health")
        except OSError:
            return None

    process = subprocess.Popen([host, "--autostart", "--minimized"], env=env)
    try:
        health = wait_for(process, ready, 900)
        commit = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
        assert health["status"] == "ok" and health["build_sha"] == commit
        assert get("accounts") == [] and get("diagnostics")["browser_installed"]
        assert get("catalog/presets")["presets"]
        assert get("system/storage", timeout=120)["managed"]
        assert not visible_window(process.pid)
        subprocess.run([host, "--no-update"], env=env, check=True, timeout=20)
        hwnd = wait_for(process, lambda: visible_window(process.pid), 30)
        assert ready() == health
        account = post("accounts", {"name": "离线迁移验收"})
        # Exercise the unmodified packaged service and its real Job Object. A file
        # instead of a profile directory fails before Chrome can reach the network.
        profile = data / "profiles" / account["id"]
        profile.touch()
        try:
            run = post("runs", {"account_id": account["id"], "task_id": "login"})
            path = "runs/" + run["id"]
            wait_for(process, lambda: get(path)["status"] not in ("queued", "running"), 120)
            result = get(path)["result"]
            assert result["code"] == "browser_start", result
            items = get(path + "/event-page?channel=execution")["items"]
            assert items[-1]["level"] == "error" and "FileExistsError" in items[-1]["message"]
        finally:
            profile.unlink(missing_ok=True)
        sentinel = Path("profiles") / account["id"] / "Default" / "Cookies"
        (data / sentinel).parent.mkdir(parents=True, exist_ok=True)
        (data / sentinel).write_bytes(b"offline fixture")
        assert ctypes.windll.user32.PostMessageW(wintypes.HWND(hwnd), 0x0010, 0, 0)  # WM_CLOSE
        assert process.wait(timeout=60) == 0
        assert not ready()
        assert (data / "cloud-nte.db").is_file()
        print("Windows NSIS · 中文路径、静默启动、单实例恢复、服务健康与退出回收通过", health)
        with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as out:
            out.write("### Windows x64 首次启动实测\n\n|项目|逻辑大小（MiB）|\n|---|---:|\n")
            for path in (installer, install, *sorted((home / "runtime").iterdir()), data):
                if path.name.startswith("."):
                    continue
                files = [path] if path.is_file() else path.rglob("*")
                size = sum(f.stat().st_size for f in files if f.is_file() and not f.is_symlink())
                out.write(f"|{path.name}|{size / 2**20:.1f}|\n")
                print("Windows bytes", path.name, size)
            out.write("\n缓存和依赖可能使用硬链接共享磁盘空间。安装包可在安装后移除。\n")
        source = root / "旧应用 数据" / ".data"
        shutil.copytree(data, source)
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        origin = f"http://127.0.0.1:{port}/api/v1/"
        env["CLOUD_NTE_PORT"] = str(port)
        process = subprocess.Popen([host, "--import-data", source, "--no-update"], env=env)
        marker = home / ".active-data"
        wait_for(process, lambda: marker.exists() and ready() == health, 150)
        copied = home / marker.read_text("ascii")
        assert copied != data and get("accounts")[0]["id"] == account["id"]
        shot = copied / "artifacts" / ("b" * 32 + ".png")
        shot.write_bytes(b"offline image")
        usage = get("system/storage", timeout=120)
        assert usage["downloads"]["count"] > 0 and usage["diagnostics"]["count"] == 1
        preview = post("system/storage/preview", {"categories": ["diagnostics"]})
        assert shot.exists() and preview["estimated_bytes"] == shot.stat().st_size
        result = post("system/storage/cleanup", {"token": preview["token"], "confirm": True})
        assert result["removed_files"] == 1 and not shot.exists()
        for directory in (source, data, copied):
            assert (directory / sentinel).read_bytes() == b"offline fixture"
        hwnd = wait_for(process, lambda: visible_window(process.pid), 30)
        assert (data / ".quit-on-close").exists()
        assert ctypes.windll.user32.IsWindowEnabled(wintypes.HWND(hwnd)), "导入后主窗口被阻塞"
        print("Windows NSIS · 导入后主窗口可响应，正在验证关窗退出", flush=True)
        assert ctypes.windll.user32.PostMessageW(wintypes.HWND(hwnd), 0x0010, 0, 0)
        assert process.wait(timeout=60) == 0 and not ready()
        print("Windows NSIS · .data 安全副本、受管缓存统计、诊断清理与登录文件保护通过")
        # Run the installed interpreter, code and Chrome with an isolated offline page.
        work = home / "runtime"
        (python,) = (work / "envs").glob("*/.venv/Scripts/python.exe")
        subprocess.run(
            [python, "-I", "-B", "-u", "-X", "utf8", Path(__file__).resolve(),
             "--offline-browser", work, root / "离线 会话"],
            env=env, timeout=150, check=True,
        )
        subprocess.run(
            ["pwsh", "-NoProfile", "-NonInteractive", "-File",
             Path(__file__).parent / "windows/verify-names.ps1", host, installer.parent, DISPLAY_NAME],
            check=True, timeout=60,
        )
    except Exception:
        log = data / "logs" / "desktop.log"
        if log.is_file():
            print(log.read_text(encoding="utf-8", errors="replace")[-4000:])
        raise
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=15)


if __name__ == "__main__":
    if (
        sys.platform != "win32"
        or os.environ.get("GITHUB_ACTIONS") != "true"
        or os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted"
    ):
        raise SystemExit("安装验收仅在 GitHub 托管的临时 Windows 运行器上执行")
    if sys.argv[1:2] == ["--offline-browser"]:
        work = Path(sys.argv[2])
        sys.path.insert(0, str(work / "app" / "src"))
        verify_offline_browser(Path(sys.argv[3]), work / "assets")
        verify_offline_vision(Path(sys.argv[3]) / "诊断 产物")
        raise SystemExit(0)
    (package,) = Path("desktop-output").glob("Cloud-NTE-*-windows-x64.exe")
    test_root = Path(tempfile.mkdtemp(prefix="桌面安装 验收 ", dir=os.environ["RUNNER_TEMP"]))
    smoke(package.resolve(), test_root)
