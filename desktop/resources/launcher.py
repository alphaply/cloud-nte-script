"""Immutable desktop bootstrap. Only the managed app/ subtree is ever updated in place."""

import concurrent.futures
import contextlib
import hashlib
import json
import os
import platform
import stat
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.request
import zipfile
from collections import deque
from dataclasses import dataclass, replace
from http.client import HTTPException
from pathlib import Path

ENGINE = Path(__file__).resolve().parent
UPDATE = 75
IMPORT = 76
PYPI = {
    "清华镜像": "https://pypi.tuna.tsinghua.edu.cn/simple/",
    "阿里云镜像": "https://mirrors.aliyun.com/pypi/simple/",
    "PyPI": "https://pypi.org/simple/",
}
HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def emit(event, **fields):
    # Keep the pipe distinct from uv, browser and framework diagnostics.
    # A system logout may close the native reader before uvicorn has finished draining.
    with contextlib.suppress(BrokenPipeError):
        print(
            "@cloud-nte " + json.dumps({"event": event, **fields}), file=sys.__stdout__, flush=True
        )


def progress(percent, message, transfer=None):
    emit("progress", percent=percent, message=message, **({"transfer": transfer} if transfer else {}))


class DownloadProgress:
    """Sample each stream at most every 300 ms, except for its first and last bytes."""

    def __init__(self, stage, message, start, end):
        self.stage, self.message = stage, message
        self.start, self.end = start, end
        self.percent = start

    def begin(self, file, source, index=1, count=1, *, reason="", total=0):
        self.info = dict(stage=self.stage, file=file, source=source, index=index,
                         count=count, retry=index > 1, reason=reason)
        self.started = time.monotonic()
        self.samples = deque()
        self.report(0, total)

    def report(self, received, total, *, done=False):
        now = time.monotonic()
        if self.samples and not done and now - self.samples[-1][0] < .3:
            return
        # Keep the sample straddling the beginning of a two-second window.
        while len(self.samples) > 1 and self.samples[1][0] <= now - 2:
            self.samples.popleft()
        self.samples.append((now, received))
        since, previous = self.samples[0]
        rate = round((received - previous) / (now - since)) if now > since else 0
        if total > 0:
            value = self.start + (self.end - self.start) * min(received, total) // total
            self.percent = max(self.percent, value)
        if done:
            self.percent = self.end
        progress(self.percent, self.message, {
            **self.info, "received": received, "total": total, "bytes_per_second": rate,
            "elapsed": int(now - self.started),
        })


@contextlib.contextmanager
def sync_heartbeat(percent, label, index, count):
    """uv owns its network traffic. Report wall time, never estimate its byte count."""
    started = time.monotonic()
    stop = threading.Event()

    def tick():
        progress(percent, "正在安装并校验依赖", {
            "stage": "dependencies", "source": label, "index": index, "count": count,
            "elapsed": int(time.monotonic() - started), "retry": index > 1,
        })

    def heartbeat():
        while not stop.wait(1):
            tick()

    tick()
    thread = threading.Thread(target=heartbeat, daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join()


def file_sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def stage_seed(source, app):
    if app.exists():
        # A newer lightweight update must survive reinstalling an older shell.
        if not (app / ".release_meta.json").is_file():
            raise ValueError("受管代码目录异常，已保留原文件。请检查日志。")
        return
    archive = source / "application.zip"
    if file_sha(archive) != (source / "application.sha256").read_text("ascii").strip():
        raise ValueError("应用安装包校验失败，请重新下载安装包。")
    with tempfile.TemporaryDirectory(dir=app.parent, prefix=".seed-") as directory:
        stage = Path(directory) / "app"
        with zipfile.ZipFile(archive) as bundle:
            for item in bundle.infolist():
                parts = item.filename.split("/")
                if (
                    item.is_dir()
                    or any(part in ("", ".", "..") for part in parts)
                    or "\\" in item.filename
                    or ":" in item.filename
                    or stat.S_ISLNK(item.external_attr >> 16)
                    or parts[0] in {".data", "data", ".env", ".venv", "profiles"}
                ):
                    raise ValueError("应用安装包包含不允许的路径。")
                bundle.extract(item, stage)
        for name in (
            "uv.lock",
            ".release_meta.json",
            "frontend/dist/index.html",
            "scripts/prepare_runtime.py",
            "src/cloud_nte/web/api.py",
        ):
            if not (stage / name).is_file():
                raise ValueError("应用安装包不完整。")
        stage.rename(app)


def ranked_sources(sources, probe_path=""):
    """Race bounded HTTPS HEAD requests, retaining failed candidates as last resorts."""

    def probe(pair):
        name, url = pair
        start = time.monotonic()
        try:
            request = urllib.request.Request(url + probe_path, method="HEAD")
            with urllib.request.urlopen(request, timeout=2) as response:
                if response.status == 200 and response.url.startswith("https://"):
                    return round((time.monotonic() - start) * 1000), name, url
        except (OSError, ValueError, HTTPException):
            pass
        return 99999, name, url

    with concurrent.futures.ThreadPoolExecutor(max_workers=len(sources)) as pool:
        return sorted(pool.map(probe, sources.items()))


def intel_requirements(requirements):
    overrides = (ENGINE / "macos-intel.txt").read_text("utf-8")
    names = {line.partition("==")[0] for line in overrides.splitlines() if "==" in line}
    lines = requirements.replace("\\\n", "").splitlines()
    return (
        "\n".join(line for line in lines if line.partition("==")[0] not in names) + "\n" + overrides
    )


@dataclass(frozen=True)
class Runtime:
    app: Path
    work: Path
    assets: Path
    uv: Path
    dev: bool = False

    @classmethod
    def from_env(cls):
        work = Path(os.environ["CLOUD_NTE_DESKTOP_RUNTIME"]).resolve()
        assets = Path(os.environ["CLOUD_NTE_RUNTIME_DIR"]).resolve()
        data = Path(os.environ["CLOUD_NTE_DATA_DIR"]).resolve()
        source = os.getenv("CLOUD_NTE_DESKTOP_SOURCE")
        app = Path(source).resolve() if source else (work / "app").resolve()
        for path, label, key in (
            (work, "运行环境", "CLOUD_NTE_DESKTOP_RUNTIME"),
            (assets, "浏览器缓存", "CLOUD_NTE_RUNTIME_DIR"),
        ):
            if data.is_relative_to(path) or path.is_relative_to(data):
                raise ValueError(
                    f"账号数据目录「{data}」和{label}目录「{path}」相同或互相包含。"
                    f"请取消设置 {key}，或把它改到账号数据目录之外，再重新打开云异环助手。"
                )
        if not source and (
            app.parent != work or assets.is_relative_to(app) or app.is_relative_to(assets)
        ):
            raise ValueError(
                f"程序目录「{app}」和浏览器缓存目录「{assets}」不能重叠或通过链接跳转。"
                "请取消设置 CLOUD_NTE_RUNTIME_DIR，并检查运行环境中的 app 目录。"
            )
        return cls(app, work, assets, Path(os.environ["CLOUD_NTE_DESKTOP_UV"]), bool(source))

    @property
    def environment(self):
        if self.dev:
            return self.app / ".venv"
        # Parallel environments let Windows update native dependencies without replacing
        # the interpreter doing the update. The previous hash remains usable for rollback.
        digest = hashlib.sha256()
        for path in (self.app / "uv.lock", ENGINE / "macos-intel.txt"):
            digest.update(path.read_bytes())
        digest.update(f"{sys.platform}/{platform.machine()}/{sys.version_info[:2]}".encode())
        return self.work / "envs" / digest.hexdigest()[:20] / ".venv"

    @property
    def python(self):
        return self.environment / ("Scripts/python.exe" if os.name == "nt" else "bin/python")

    def run(self, args, *, timeout=600, capture=False):
        return subprocess.run(
            args,
            cwd=self.app,
            stdin=subprocess.DEVNULL,
            check=True,
            timeout=timeout,
            stdout=subprocess.PIPE if capture else sys.stderr,
            creationflags=HIDDEN,
        )

    def sync(self, *, repair=False, updating=False):
        if self.dev:
            if not self.python.is_file():
                raise ValueError("开发环境缺少 .venv，请先运行 uv sync --frozen --extra vision。")
            return True
        venv = self.environment
        complete = venv.parent / "ready"
        if complete.exists() and self.python.is_file() and not repair:
            return True
        progress(56 if updating else 21, "正在选择依赖下载源")
        sources = ranked_sources(PYPI, "fastapi/")
        venv.parent.mkdir(parents=True, exist_ok=True)
        complete.unlink(missing_ok=True)
        if not self.python.is_file():
            self.run([self.uv, "venv", "--python", sys._base_executable, "--no-project", venv])
        # Export from the exact release lock. --require-hashes enforces those same
        # wheel hashes even when fetching from a faster domestic package index.
        result = self.run(
            [
                self.uv,
                "export",
                "--frozen",
                "--no-dev",
                "--extra",
                "vision",
                "--no-emit-project",
                "--no-header",
                "--no-annotate",
            ],
            capture=True,
        )
        requirements = result.stdout.decode("utf-8").replace("\r\n", "\n")
        if sys.platform == "darwin" and platform.machine() == "x86_64":
            requirements = intel_requirements(requirements)
        locked = venv.parent / "locked.txt"
        locked.write_text(requirements, encoding="utf-8")
        for index, (_, label, url) in enumerate(sources, 1):
            try:
                with sync_heartbeat(58 if updating else 25, label, index, len(sources)):
                    self.run(
                        [
                            self.uv, "pip", "sync", "--python", self.python,
                            "--require-hashes", "--only-binary", ":all:",
                            "--default-index", url, "--strict", locked,
                        ],
                        timeout=900,
                    )
                    self.run([
                        self.python, "-I", "-c",
                        "import rapidocr, onnxruntime, cv2, playwright, fastapi",
                    ])
            except (subprocess.SubprocessError, OSError):
                continue
            complete.touch()
            return True
        raise RuntimeError("依赖安装失败，请检查网络、磁盘空间或代理设置后重试。")

    def verify(self, _root):
        try:
            self.sync(updating=True)
            progress(61, "正在验证新版本的服务和依赖")
            self.run(
                [self.python, "-c", "from cloud_nte.web.api import create_app; create_app()"],
                timeout=60,
            )
            if not (self.app / "frontend/dist/index.html").is_file():
                return False, "缺少主界面文件"
            return True, "ok"
        except Exception:
            traceback.print_exc()
            return False, "服务或依赖检查未通过"

    def child(self, mode):
        python = self.python if mode != "rollback" else self.recovery_python()
        return subprocess.call(
            [python, "-I", "-B", "-u", "-X", "utf8", __file__, mode],
            cwd=self.app,
            creationflags=HIDDEN,
            stdout=sys.__stdout__,
        )

    def prepare_assets(self):
        progress(64, "正在检查浏览器运行环境")
        if self.child("browser") != 0:
            raise RuntimeError("浏览器准备失败，请检查网络，或查看安装日志。")
        progress(79, "正在检查离线文字识别模型")
        if self.child("models") != 0:
            raise RuntimeError("离线文字识别模型准备失败，请检查网络或查看安装日志。")
        stamp = self.work / "self-check"
        manifest = json.loads((self.assets / "manifest.json").read_bytes())
        fingerprint = hashlib.sha256(json.dumps(manifest, sort_keys=True).encode()).hexdigest()
        fingerprint += self.environment.parent.name
        if stamp.is_file() and stamp.read_text("utf-8") == fingerprint:
            return
        progress(89, "正在验证浏览器启动与文字识别")
        with tempfile.TemporaryDirectory(dir=self.work) as tmp:
            report = Path(tmp) / "self-test.json"
            try:
                self.run([self.python, "-m", "cloud_nte.cli", "--self-test", report], timeout=150)
            finally:
                if report.exists():
                    print(report.read_text("utf-8"), file=sys.stderr)
        stamp.write_text(fingerprint, encoding="utf-8")

    def pending(self):
        try:
            state = json.loads((self.app / ".update_state.json").read_bytes())
            return state.get("pending_version") if isinstance(state, dict) else None
        except (OSError, ValueError):
            return None

    def backup(self):
        state = json.loads((self.app / ".update_state.json").read_bytes())
        backup = Path(state["backup_dir"]).resolve()
        if (
            backup.parent != self.app / ".update_backup"
            or not (backup / ".backup_meta.json").is_file()
        ):
            raise ValueError("更新备份位置无效")
        return backup

    def recovery_python(self):
        # Never depend on a possibly corrupt, partially installed new interpreter.
        backup = self.backup()
        previous = replace(self, app=backup) if (backup / "uv.lock").is_file() else self
        if not previous.python.is_file():
            previous.sync()
        return previous.python

    def rollback(self):
        emit("updating", message="上次更新未完成，正在恢复上一版")
        if self.child("rollback") != 0 or self.pending():
            raise RuntimeError("更新回滚未完成，请查看启动日志。")
        emit("problem", message="新版本未通过启动检查，已恢复上一版。")
        emit("prepared")

    def update(self, mode):
        if self.child(mode) != 0:
            if self.pending():
                self.rollback()
                return
            emit("problem", message="轻量更新未能完成，继续使用本地版本。")
        if not self.pending():
            emit("prepared")

    def start(self):
        from migration import active_data, stage

        self.work.mkdir(parents=True, exist_ok=True)
        source = os.environ.pop("CLOUD_NTE_DESKTOP_IMPORT_SOURCE", None)
        home = os.getenv("CLOUD_NTE_DESKTOP_IMPORT_HOME")
        if source is not None and not home:
            raise ValueError("请先取消 CLOUD_NTE_DATA_DIR 覆写，再导入本地数据。")
        interrupted = not self.dev and self.pending()
        if interrupted:
            # The normal update never restarts this immutable launcher. A pending marker
            # on a fresh launch therefore means the preceding run was interrupted.
            self.rollback()
        if not self.dev:
            progress(18, "正在校验应用文件")
            stage_seed(ENGINE / "dist", self.app)
        if not (self.app / "frontend/dist/index.html").is_file():
            raise ValueError("主界面文件缺失，请先完成 WebUI 构建。")
        os.environ["PYTHONPATH"] = str(self.app / "src")
        os.environ["CLOUD_NTE_FRONTEND_DIR"] = str(self.app / "frontend/dist")
        self.sync(repair=os.getenv("CLOUD_NTE_DESKTOP_REPAIR") == "1")
        if not self.dev and not interrupted and os.getenv("CLOUD_NTE_AUTO_UPDATE") != "0":
            self.update("auto")
        while True:
            try:
                self.sync()
                self.prepare_assets()
                if source is not None:
                    emit("importing", message="正在核对旧目录并创建安全副本")
                    stage(Path(source), Path(home), self.work, self.assets)
                    source = None
                    self.select_data(Path(home), pending=True)
                progress(93, "正在启动本地服务")
                result = self.child("serve")
                pending = os.environ.pop("CLOUD_NTE_DESKTOP_PENDING", None)
                if result == IMPORT and home:
                    self.select_data(Path(home), pending=True)
                    continue
                if result and pending and active_data(Path(home)).name != pending:
                    self.select_data(Path(home), pending=False)
                    emit("problem", message="导入副本未通过启动检查，正在恢复之前的数据。")
                    emit("prepared")
                    continue
                if result == UPDATE and not self.dev:
                    emit("updating", message="正在应用轻量更新，随后将自动重启")
                    self.update("update")
                    continue
                if not result:
                    return
                raise RuntimeError("服务启动失败。请检查数据目录是否被其他实例占用。")
            except Exception:
                if self.dev or not self.pending():
                    raise
                traceback.print_exc()
                self.rollback()

    def select_data(self, home, *, pending):
        from migration import active_data

        data = active_data(home, ".pending-data" if pending else ".active-data")
        os.environ["CLOUD_NTE_DATA_DIR"] = str(data)
        if pending:
            os.environ["CLOUD_NTE_DESKTOP_PENDING"] = data.name
        Runtime.from_env()  # Verify containment again, including custom runtime overrides.


def main():
    sys.path.insert(0, str(ENGINE))
    if len(sys.argv) == 1 and (home := os.getenv("CLOUD_NTE_DESKTOP_IMPORT_HOME")):
        from migration import active_data

        os.environ["CLOUD_NTE_DATA_DIR"] = str(active_data(Path(home)))
    runtime = Runtime.from_env()
    if len(sys.argv) == 1:
        runtime.start()
        return 0
    mode = sys.argv[1]
    sys.path.insert(1, str(runtime.app / "src"))
    if mode == "browser":
        from browser_cache import prepare_browser

        prepare_browser(runtime)
        return 0
    if mode == "models":
        from browser_cache import prepare_models

        prepare_models(runtime)
        return 0
    if mode == "serve":
        from backend import serve

        return serve(runtime)
    if mode in {"update", "auto", "rollback"} and not runtime.dev:
        from updates import update

        update(runtime, mode)
        return 0
    raise ValueError("未知桌面启动模式")


if __name__ == "__main__":
    sys.stdout = sys.stderr
    try:
        sys.exit(main())
    except Exception as exc:
        traceback.print_exc()
        if len(sys.argv) == 1:
            message = (
                str(exc)
                if type(exc) in (ValueError, RuntimeError)
                else "初始化失败，请检查日志后重试。"
            )
            emit("failed", message=message)
        sys.exit(1)
