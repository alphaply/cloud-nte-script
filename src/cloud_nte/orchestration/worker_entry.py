"""Keep the spawn entry point importable before the game or vision libraries load."""

import queue
import re


def error_label(exc):
    """Never include arbitrary exception text, paths, login data or browser URLs."""
    name = type(exc).__name__
    if isinstance(exc, ImportError) and re.fullmatch(r"[\w.]{1,96}", exc.name or ""):
        return f"{name} · {exc.name}"
    if isinstance(exc, OSError):
        if getattr(exc, "winerror", None) is not None:
            return f"{name} · WinError {exc.winerror}"
        if exc.errno is not None:
            return f"{name} · errno {exc.errno}"
    return name


def run_worker(target, events, commands, cancel, preview_channels):
    # Only small IPC handles go through multiprocessing's synchronous spawn pipe.
    # The controller queues the private spec before opening the process guard gate.
    try:
        events.put({"type": "worker_entered"}, timeout=1)
        try:
            spec = commands.get(timeout=10)
        except queue.Empty:
            events.put({"type": "result", "result": {
                "status": "failed", "code": "worker_ipc",
                "message": "子进程已启动，但未收到任务配置，请检查进程通信",
            }}, timeout=1)
            return
        events.put({"type": "worker_configured"}, timeout=1)
        spec["preview_channels"] = preview_channels
        if target is None:
            from cloud_nte.orchestration.worker import worker_main

            target = worker_main
        if not cancel.is_set():
            target(spec, events, commands, cancel)
    except Exception as exc:
        importing = isinstance(exc, ImportError)
        message = "执行模块导入失败" if importing else "执行进程初始化异常"
        events.put({"type": "result", "result": {
            "status": "failed",
            "code": "worker_import" if importing else "worker_init",
            "message": f"{message}（{error_label(exc)}），请检查运行环境",
        }}, timeout=1)
