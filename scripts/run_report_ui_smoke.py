"""Exercise history, long logs and result rendering with a disposable database."""

import asyncio
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx
from playwright.async_api import async_playwright, expect

from cloud_nte.core.config import Settings
from cloud_nte.core.db import make_database
from cloud_nte.core.models import Account, Run, RunEvent
from cloud_nte.web.api import create_app

ROOT = Path(__file__).resolve().parents[1]
RUN_ID = "05ad4ef08bb44743aaaa8d25c59732a6"
SUMMARY_ID = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"


def refuse_worker(*args, **kwargs):
    raise RuntimeError("UI acceptance must never start a game worker")


def create_test_app():
    return create_app(
        Settings(scheduler_enabled=False, auth_enabled=False, headless=True),
        worker_target=refuse_worker,
    )


def prepare_fixture(data):
    settings = Settings(data_dir=data, scheduler_enabled=False, auth_enabled=False)
    settings.prepare()
    engine, sessions = make_database(settings.database_url)
    now = time.time() - 20
    owner = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    last = {"message": "历史日志末尾的失败回执"}
    with sessions.begin() as db:
        db.add(Account(id=owner, name="历史日常日志验收"))
        db.flush()
        db.add(Run(id=RUN_ID, account_id=owner, task_id="daily_routine", status="failed",
                   created_at=now, started_at=now, finished_at=now + 5, result={"code": "worker_exit"}))
        db.add_all(Run(account_id=owner, task_id="account_status", status="failed", created_at=now-i-2,
                      finished_at=now-i-1) for i in range(230))
        db.flush()
        db.add_all(RunEvent(run_id=RUN_ID, message="运行指标", details={"ocr_ms": n}) for n in range(598))
        db.add_all(RunEvent(run_id=RUN_ID, message=f"执行步骤 {n}") for n in range(105))
        db.add(RunEvent(run_id=RUN_ID, level="error", **last))
        db.add(
            Run(
                id=SUMMARY_ID,
                account_id=owner,
                task_id="cloud_time",
                status="failed",
                created_at=now + 1,
                started_at=now + 1,
                finished_at=now + 5,
                result={
                    "code": "worker_exit",
                    "runtime_metrics": {
                        "sample_count": 601,
                        "latest": {"ocr_ms": 599},
                        "summary": {
                            "ocr_ms": {"count": 600, "mean": 299.5, "max": 599},
                            "tree_rss_mb": {"count": 100, "mean": 850, "max": 1000},
                            "screenshot_ms": {"count": 600, "mean": 40, "max": 70},
                            "tree_cpu_percent": {"count": 100, "mean": 35, "max": 80},
                        },
                    },
                },
            )
        )
    engine.dispose()
    return last, 704


async def check(base, output, last_event, event_count):
    async with async_playwright() as p:
        browser = await p.chromium.launch(
            executable_path=str(Settings().chrome_path), headless=True
        )
        page = await browser.new_page(viewport={"width": 1440, "height": 1000})
        errors, requests = [], []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("request", lambda request: requests.append(request.url))
        try:
            await page.goto(base + "/#/overview")
            await page.get_by_role("heading", name="运行总览", exact=True).wait_for()
            tasks = await (await page.request.get(base + "/api/v1/tasks")).json()
            names = {task["id"]: task["name"] for task in tasks}

            async def open_run(task):
                row = page.locator(".history tbody tr").filter(
                    has=page.get_by_text(names[task], exact=True)
                )
                await row.get_by_role("button", name="详情", exact=True).click()
                await page.get_by_role("tab", name="执行结果").wait_for()

            await open_run("daily_routine")
            await expect(page.get_by_role("tab", name="执行结果")).to_have_attribute("aria-selected", "true")
            await page.get_by_role("tab", name="执行日志").click()
            final = page.locator(".stage-list .stage-line").filter(has_text=last_event["message"])
            await expect(final).to_have_count(1)
            await final.scroll_into_view_if_needed()
            await expect(final).to_be_visible()
            assert (
                await page.locator(".stage-list:visible").get_by_text("运行指标", exact=True).count() == 0
            )
            await page.get_by_role("tab", name="诊断日志").click()
            await expect(page.locator(".stage-list:visible .stage-line")).to_have_count(100)
            await page.get_by_role("button", name="更早", exact=True).click()
            await expect(page.get_by_text("第 2 页 · 100 条")).to_be_visible()
            await page.get_by_role("button", name="回到最新").click()
            await expect(page.get_by_text("第 1 页 · 100 条")).to_be_visible()
            await page.get_by_role("tab", name="执行日志").click()
            await page.get_by_placeholder("搜索日志关键词").fill("末尾的失败")
            await page.get_by_role("button", name="搜索", exact=True).click()
            await expect(page.locator(".stage-list:visible .stage-line")).to_have_count(1)
            assert not any("/events?after=" in url for url in requests)
            await expect(page.locator(".detail-heading")).to_contain_text("失败")
            status_box = await page.locator(".detail-heading .detail-actions > .n-tag").bounding_box()
            assert status_box and status_box["width"] < 100, "status badge stretched by flex rule"
            await page.screenshot(path=str(output / "history-desktop.png"))
            assert not any("/metrics" in url for url in requests if "/runs/" in url)
            await page.get_by_role("tab", name="性能", exact=True).click()
            metrics = page.locator("details.raw-result").filter(
                has=page.get_by_text("运行资源与识别耗时", exact=True)
            )
            assert await metrics.get_attribute("open") is None
            await metrics.locator("summary").click()
            await expect(metrics).to_contain_text("历史记录：显示最近保留的样本")
            await metrics.screenshot(path=str(output / "legacy-metrics.png"))
            assert not any("/stream?" in url for url in requests)

            await page.get_by_role("tab", name="执行日志").click()
            await page.set_viewport_size({"width": 390, "height": 844})
            await final.scroll_into_view_if_needed()
            await page.screenshot(path=str(output / "history-mobile.png"))
            assert await page.evaluate("document.documentElement.scrollWidth <= innerWidth"), (
                "page overflow"
            )
            await page.get_by_role("tab", name="诊断日志").click()
            await expect(page.locator(".stage-list:visible .stage-line")).to_have_count(100)
            await page.screenshot(path=str(output / "diagnostics-mobile.png"))
            assert await page.evaluate("document.documentElement.scrollWidth <= innerWidth"), await page.evaluate("""() => ({
                viewport:innerWidth, width:document.documentElement.scrollWidth,
                outside:[...document.querySelectorAll('body *')].filter(e=>e.getBoundingClientRect().right>innerWidth+1)
                    .slice(0,12).map(e=>[e.tagName,e.className,e.getBoundingClientRect().right])
            })""")
            await page.get_by_role("button", name="查看任务列表").click()
            await expect(page.locator(".history tbody tr")).to_have_count(25)
            await page.get_by_role("button", name="下一页").click()
            await expect(page.get_by_text("第 2 页 · 25 条")).to_be_visible()
            await page.get_by_role("button", name="上一页").click()

            await open_run("cloud_time")
            await page.get_by_role("tab", name="性能", exact=True).click()
            summary = page.locator("details.raw-result").filter(
                has=page.get_by_text("运行资源与识别耗时", exact=True)
            )
            assert await summary.get_attribute("open") is None
            await summary.locator("summary").click()
            for text in ("299.5 ms", "1000 MB", "40 ms", "35%"):
                await expect(summary).to_contain_text(text)
            await summary.screenshot(path=str(output / "aggregated-metrics-mobile.png"))
            assert await page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            diagnostics = await (await page.request.get(base + "/api/v1/diagnostics")).json()
            runs = await (await page.request.get(base + "/api/v1/runs")).json()
            assert diagnostics["active_run_id"] is None and all(
                run["status"] == "failed" for run in runs
            )
            assert not errors, errors
            result = {
                "passed": True,
                "historical_events": event_count,
                "historical_metric_samples": 598,
                "displayed_diagnostic_samples": 100,
                "history_page_size": 25,
                "last_failure_visible": True,
                "metrics_collapsed_by_default": True,
                "aggregated_metrics_visible": True,
                "mobile_overflow": False,
                "browser_errors": errors,
                "cloud_game_started": False,
            }
            (output / "result.json").write_text(
                json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            print(json.dumps(result))
        finally:
            await browser.close()


def main():
    output = ROOT / "build" / "run-report-ui-smoke"
    output.mkdir(parents=True, exist_ok=True)
    data = Path(tempfile.mkdtemp(prefix="run-report-data-", dir=ROOT / "build"))
    last, event_count = prepare_fixture(data)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    env = {
        **os.environ,
        "CLOUD_NTE_DATA_DIR": str(data),
        "CLOUD_NTE_SCHEDULER_ENABLED": "false",
        "CLOUD_NTE_AUTH_ENABLED": "false",
        "CLOUD_NTE_HEADLESS": "true",
    }
    with (output / "server.log").open("w", encoding="utf-8") as log:
        server = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "scripts.run_report_ui_smoke:create_test_app",
                "--factory",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
            ],
            cwd=ROOT,
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
        try:
            base = f"http://127.0.0.1:{port}"
            for _ in range(100):
                if server.poll() is not None:
                    raise RuntimeError("Test server exited; see server.log")
                try:
                    if httpx.get(base + "/api/v1/health", timeout=0.3).is_success:
                        break
                except httpx.HTTPError:
                    pass
                time.sleep(0.1)
            else:
                raise TimeoutError("Test server did not start")
            asyncio.run(check(base, output, last, event_count))
        finally:
            server.terminate()
            server.wait(timeout=15)
            (output / "server-stopped.json").write_text(
                json.dumps(
                    {
                        "pid": server.pid,
                        "port": port,
                        "exit_code": server.returncode,
                        "data_dir": str(data),
                    }
                ),
                encoding="utf-8",
            )


if __name__ == "__main__":
    main()
