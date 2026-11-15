import argparse
import multiprocessing
import threading
import webbrowser

import uvicorn

from cloud_nte.api import create_app
from cloud_nte.config import Settings


def launch_settings(options):
    settings = Settings(**options)
    # Native loopback launches enter directly on Windows, macOS and Linux.
    # Docker declares AUTH_ENABLED explicitly; CLI flags override that setting.
    if "auth_enabled" not in settings.model_fields_set:
        settings.auth_enabled = settings.host not in {"127.0.0.1", "::1", "localhost"}
    return settings


def main():
    multiprocessing.freeze_support()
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
        help="Require a management token (--no-auth disables it); native loopback defaults off",
    )
    parser.add_argument("--open", action="store_true", help="Open the local WebUI")
    args = parser.parse_args()
    options = {
        key: value
        for key, value in vars(args).items()
        if key in ("host", "port", "data_dir", "runtime_dir", "auth_enabled") and value is not None
    }
    if args.headed:
        options["headless"] = False
    settings = launch_settings(options)
    settings.prepare()
    print(f"Cloud NTE: http://{settings.host}:{settings.port}")
    if settings.auth_enabled:
        print(f"管理口令文件: {settings.data_dir / 'admin-token'}")
    else:
        print("免口令访问：直接打开 WebUI")
    if args.open:
        timer = threading.Timer(2, webbrowser.open, args=(f"http://127.0.0.1:{settings.port}",))
        timer.daemon = True
        timer.start()
    uvicorn.run(
        create_app(settings),
        host=settings.host,
        port=settings.port,
        workers=1,
        access_log=False,
        ws_max_size=4096,
        ws_max_queue=16,
    )


if __name__ == "__main__":
    main()
