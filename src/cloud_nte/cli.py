import argparse
import multiprocessing
import os
import runpy
import subprocess
import sys
import threading
import webbrowser
from pathlib import Path

import uvicorn

from cloud_nte.core.config import Settings, bundle_root
from cloud_nte.web.api import create_app


def launch_settings(options):
    return Settings(**options)


def argument_parser():
    parser = argparse.ArgumentParser(description="Cloud NTE control server")
    parser.add_argument("--host")
    parser.add_argument("--port", type=int)
    parser.add_argument("--data-dir")
    parser.add_argument("--runtime-dir")
    parser.add_argument("--headed", action="store_true")
    parser.add_argument(
        "--auth",
        dest="auth_enabled",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Override saved access settings (--no-auth disables the optional management password)",
    )
    parser.add_argument("--open", action=argparse.BooleanOptionalAction, default=False,
                        help="Open the local WebUI once the server is ready")
    parser.add_argument("--no-update", action="store_true",
                        help="Skip automatic update check on startup")
    parser.add_argument("--self-test", metavar="REPORT", help="Check bundled browser/OCR offline")
    return parser


def _reexec_self(argv: list[str] | None = None) -> None:
    """Re-launch the CLI process cleanly so newly updated code is imported fresh."""
    env = {**os.environ, "CLOUD_NTE_UPDATED_REEXEC": "1"}
    cmd = [sys.executable, "-m", "cloud_nte.cli", *(argv if argv is not None else sys.argv[1:])]
    if os.name == "nt":
        raise SystemExit(subprocess.call(cmd, env=env))
    os.execve(sys.executable, cmd, env)


def serve(args):
    multiprocessing.freeze_support()
    if args.self_test:
        from cloud_nte.core.runtime_check import self_test

        self_test(args.self_test)
        return
    options = {
        key: value
        for key, value in vars(args).items()
        if key in ("host", "port", "data_dir", "runtime_dir", "auth_enabled") and value is not None
    }
    if args.headed:
        options["headless"] = False
    settings = launch_settings(options)
    settings.prepare()

    if not getattr(sys, "frozen", False):
        from cloud_nte.updater.service import UpdaterService

        outcome = UpdaterService(bundle_root(), settings.data_dir).run_startup_update(
            no_update=bool(getattr(args, "no_update", False)),
        )
        if outcome.message and outcome.action not in {"up_to_date", "disabled", "reexec_guard"}:
            print(f"[自动更新] {outcome.message}", flush=True)
        if outcome.needs_reexec:
            print("[自动更新] 正在重新拉起新版本服务…", flush=True)
            _reexec_self()

    host = {"0.0.0.0": "127.0.0.1", "::": "::1"}.get(settings.host, settings.host)
    url = f"http://{'[' + host + ']' if ':' in host else host}:{settings.port}"
    print(f"Cloud NTE: {url}\n数据目录: {settings.data_dir}", flush=True)
    app = create_app(settings)
    restart_requested = threading.Event()
    server = uvicorn.Server(uvicorn.Config(
        app,
        host=settings.host,
        port=settings.port,
        workers=1,
        access_log=False,
        ws_max_size=1024 * 1024,  # Developer console presets. Run controls still enforce 2 KiB.
        ws_max_queue=16,
    ))

    def request_restart(delay_seconds: float = 1.0) -> None:
        if restart_requested.is_set():
            return
        restart_requested.set()

        def _trigger() -> None:
            threading.Event().wait(max(0.1, delay_seconds))
            server.should_exit = True

        threading.Thread(target=_trigger, daemon=True).start()

    app.state.request_restart = request_restart
    stopped = threading.Event()

    def show_ready():
        while not stopped.wait(0.1):
            if server.started:
                auth = app.state.auth
                if auth.enabled and auth.token_hash is not None and not auth.config.get("password_hash"):
                    print(f"管理口令文件: {settings.data_dir / 'admin-token'}", flush=True)
                if args.open:
                    webbrowser.open(url)
                return

    threading.Thread(target=show_ready, daemon=True).start()
    try:
        server.run()
    finally:
        stopped.set()
    if restart_requested.is_set():
        print("[自动更新] 正在平滑重启以加载新版本…", flush=True)
        _reexec_self()
    if not server.started:
        raise SystemExit(3)


def console(argv):
    scripts = Path(__file__).resolve().parents[2] / 'scripts'
    entry = scripts / 'inspect_game_ui.py'
    if not entry.is_file():
        raise SystemExit('诊断台需要源码目录，请在项目源码中运行 uv run --extra vision cloud-nte console')
    # Match direct script execution, including record_game_video imports in route modules.
    sys.path.insert(0, str(scripts))
    try:
        runpy.run_path(str(entry))['main'](argv)
    finally:
        sys.path.remove(str(scripts))


def main():
    if sys.argv[1:2] == ['console']:
        return console(sys.argv[2:])
    serve(argument_parser().parse_args())


if __name__ == "__main__":
    main()
