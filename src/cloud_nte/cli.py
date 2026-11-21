import argparse
import multiprocessing
import threading
import webbrowser

import uvicorn

from cloud_nte.core.config import Settings
from cloud_nte.web.api import create_app


def launch_settings(options):
    return Settings(**options)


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
        help="Override saved access settings (--no-auth disables the optional management password)",
    )
    parser.add_argument("--open", action="store_true", help="Open the local WebUI")
    parser.add_argument("--self-test", metavar="REPORT", help="Check bundled browser/OCR offline")
    args = parser.parse_args()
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
