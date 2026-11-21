"""Headless UI acceptance with a disposable DB and no worker/scheduler.

Run after building frontend: uv run python scripts/settings_ui_smoke.py
Only this script's test account is changed; no cloud game is opened.
"""

import asyncio
import json
import os
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

import httpx
from playwright.async_api import async_playwright, expect

from cloud_nte.core.config import Settings

ROOT = Path(__file__).resolve().parents[1]


async def check(base, output):
    async with async_playwright() as p:
        browser = await p.chromium.launch(
            executable_path=str(Settings().chrome_path), headless=True
        )
        page = await browser.new_page(viewport={"width": 1440, "height": 1000})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        await page.goto(base)
        await page.get_by_role("heading", name="运行总览", exact=True).wait_for()
        response = await page.request.post(base + "/api/v1/accounts", data={"name": "设置验收"})
        account = await response.json()
        routine_url = base + f"/api/v1/accounts/{account['id']}/routine"
        config = await (await page.request.get(routine_url)).json()
        config["default_targets"] = [
            {"category": "arc", "target_name": "", "stage": 4, "runs": 2}
        ]
        assert (await page.request.put(routine_url, data=config)).ok
        await page.reload()
        await page.locator(".overview-stats").wait_for()
        assert "0次完成" == (await page.locator(".metric-value").first.inner_text()).replace("\n", "")
        await page.screenshot(path=str(output / "overview-desktop.png"), full_page=True)

        async def select(container, name):
            await container.locator(".n-base-selection").click()
            if name.endswith((" 时", " 分")):
                await container.locator("input").fill(name.split()[0])
            # The coverage panel may repeat a target name in a closed details
            # section. Only select from the currently open dropdown.
            await page.locator(".n-base-select-menu:visible").get_by_text(
                name, exact=True
            ).click()
            await expect(page.locator(".n-base-select-menu:visible")).to_have_count(0)

        async def close_modal():
            await page.locator(".n-modal .n-base-close").last.click()
            await page.locator(".n-modal").wait_for(state="hidden")

        async def cancel_runs():
            runs = await (await page.request.get(base + "/api/v1/runs")).json()
            for run in runs:
                if run["status"] == "queued":
                    assert (
                        await page.request.post(base + f"/api/v1/runs/{run['id']}/cancel")
                    ).ok
            return runs

        # A single enabled account needs no parameter dialog to start daily work.
        async with page.expect_response(
            lambda r: r.request.method == "POST" and r.url.endswith("/runs")
        ) as response:
            await page.get_by_role("button", name="运行日常", exact=True).click()
        run = await (await response.value).json()
        assert run["task_id"] == "daily_routine" and run["status"] == "queued"
        assert run["params"]["allow_paid_time"] is False
        await page.get_by_text("运行详情", exact=True).wait_for()
        await close_modal()
        await cancel_runs()
        await page.get_by_role("button", name="其他任务", exact=True).click()
        await page.locator(".n-modal").get_by_text("高级运行选项", exact=True).wait_for()
        assert not await page.get_by_text("任务超时（秒）", exact=True).is_visible()
        await select(page.locator(".n-modal .n-form-item").nth(1), "体力与培养计划")
        await page.locator(".n-modal .n-form-item").nth(1).locator(".n-base-selection").click()
        assert not await page.get_by_text("云游戏链路探针", exact=True).is_visible()
        await page.keyboard.press("Escape")
        await close_modal()

        # Legacy indices remain untouched until a name is explicitly selected.
        await page.get_by_role("button", name="日常设置", exact=False).click()
        await page.get_by_role("heading", name="日常任务", exact=True).wait_for()
        assert await page.get_by_text("兼容旧列表位置 4", exact=False).is_visible()
        assert not await page.get_by_text("挑战方式", exact=True).is_visible()
        await page.get_by_role("button", name="添加目标", exact=False).click()
        row = page.locator(".target-row").nth(1)
        await select(row.locator("label").nth(0), "异象追猎")
        await row.locator("label").nth(1).locator(".n-base-selection").click()
        for name in ["音霸魔王", "无首铁驭", "塞润尼缇", "黑之书", "海囚", "围巢鸟", "斑蝶"]:
            await page.locator(".n-base-select-menu").get_by_text(name, exact=True).wait_for()
        await page.get_by_text("斑蝶", exact=True).click()
        await page.get_by_text("副本验证情况", exact=False).click()
        assert await page.get_by_text("仅单人通关", exact=True).is_visible()
        await page.screenshot(path=str(output / "daily-desktop.png"), full_page=True)

        # A rejected config save must not launch an older plan.
        before = await cancel_runs()

        async def reject_save(route):
            if route.request.method == "PUT":
                await route.fulfill(status=409, json={"detail": "验收：保存被拒绝"})
            else:
                await route.continue_()

        await page.route(routine_url, reject_save)
        await page.get_by_role("button", name="保存并运行日常", exact=True).click()
        await page.get_by_text("验收：保存被拒绝", exact=True).wait_for()
        assert len(await cancel_runs()) == len(before)
        await page.unroute(routine_url, reject_save)
        async with page.expect_response(
            lambda r: r.request.method == "POST" and r.url.endswith("/runs")
        ):
            await page.get_by_role("button", name="保存并运行日常", exact=True).click()
        stored = await (await page.request.get(routine_url)).json()
        assert stored["default_targets"][0] == config["default_targets"][0]
        assert stored["default_targets"][1]["target_name"] == "斑蝶"
        await page.get_by_text("运行详情", exact=True).wait_for()
        await close_modal()
        await cancel_runs()

        # Daily plans use visual hour/minute choices; reading tools are manual only.
        await page.get_by_role("button", name="设置自动运行", exact=True).click()
        await page.locator(".schedule-editor .n-form-item").nth(1).locator(".n-base-selection").click()
        await page.locator(".n-base-select-menu").get_by_text("每日云时长签到", exact=True).wait_for()
        for name in ("日常任务", "店长特供 · 都市活力"):
            await page.locator(".n-base-select-menu").get_by_text(name, exact=True).wait_for()
        for name in ("异象巡礼周本", "体力与培养计划"):
            assert not await page.locator(".n-base-select-menu").get_by_text(name, exact=True).is_visible()
        assert not await page.locator(".n-base-select-menu").get_by_text("读取账户状态", exact=True).is_visible()
        await page.keyboard.press("Escape")
        await select(page.locator(".time-selects .n-select").nth(0), "7 时")
        await select(page.locator(".time-selects .n-select").nth(1), "30 分")
        assert not await page.get_by_text("Cron", exact=False).is_visible()
        await page.screenshot(path=str(output / "schedule-desktop.png"))
        await page.get_by_role("button", name="保存计划", exact=True).click()
        await page.locator(".n-modal").wait_for(state="hidden")
        schedules = await (await page.request.get(base + "/api/v1/schedules")).json()
        assert len(schedules) == 1
        scheduled = schedules[0]
        assert scheduled["cron"] == "30 7 * * *" and not scheduled["enabled"]
        assert scheduled["account_id"] == account["id"]
        await page.locator("nav").get_by_role("button", name="自动运行", exact=False).click()
        await page.get_by_role("cell", name="每天 07:30", exact=False).wait_for()
        await page.get_by_role("button", name="编辑", exact=True).click()
        await select(page.locator(".time-selects .n-select").nth(0), "8 时")
        await select(page.locator(".time-selects .n-select").nth(1), "20 分")
        await page.get_by_text("启用自动运行", exact=True).click()
        await page.get_by_role("button", name="保存计划", exact=True).click()
        await page.locator(".n-modal").wait_for(state="hidden")
        schedules = await (await page.request.get(base + "/api/v1/schedules")).json()
        assert len(schedules) == 1 and schedules[0]["id"] == scheduled["id"]
        assert schedules[0]["cron"] == "20 8 * * *" and schedules[0]["enabled"]

        # Advanced existing cron, timezone, and run options survive opening/saving.
        body = {key: scheduled[key] for key in ["account_id", "task_id", "params"]}
        body.update(cron="*/20 8-20 * * *", timezone="Asia/Tokyo", enabled=False)
        body["params"]["queue_timeout_seconds"] = 876
        assert (
            await page.request.put(base + f"/api/v1/schedules/{scheduled['id']}", data=body)
        ).ok
        await page.reload()
        await page.locator("nav").get_by_role("button", name="自动运行", exact=False).click()
        await page.get_by_role("button", name="编辑", exact=True).click()
        await page.set_viewport_size({"width": 390, "height": 844})
        await page.screenshot(path=str(output / "schedule-mobile.png"))
        assert await page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        await page.get_by_role("button", name="保存计划", exact=True).click()
        await page.locator(".n-modal").wait_for(state="hidden")
        schedules = await (await page.request.get(base + "/api/v1/schedules")).json()
        assert all(schedules[0][key] == value for key, value in body.items())

        # Multiple enabled accounts require only an account choice, never implicit bulk work.
        second = await (
            await page.request.post(base + "/api/v1/accounts", data={"name": "另一个验收账号"})
        ).json()
        await page.reload()
        await page.get_by_role("button", name="运行日常", exact=True).click()
        await page.get_by_text("选择账号运行日常", exact=True).wait_for()
        assert await page.locator(".n-modal .n-form-item").count() == 1
        await select(page.locator(".n-modal .n-form-item"), "另一个验收账号")
        async with page.expect_response(
            lambda r: r.request.method == "POST" and r.url.endswith("/runs")
        ) as response:
            await page.get_by_role("button", name="立即运行", exact=True).click()
        assert (await (await response.value).json())["account_id"] == second["id"]
        await page.get_by_text("运行详情", exact=True).wait_for()
        await close_modal()
        await cancel_runs()
        await page.get_by_role("button", name="日常设置", exact=False).click()
        await page.get_by_role("heading", name="日常任务", exact=True).wait_for()
        await expect(page.get_by_role("button", name="运行日常", exact=True)).to_be_enabled()
        # Modes and gifts remain usable on mobile without manual read tools.
        assert await page.get_by_role("button", name="进游戏读取培养计划", exact=True).count() == 0
        assert await page.get_by_role("button", name="运行周本", exact=True).count() == 0
        assert await page.get_by_text("领奖次数", exact=True).count() == 0
        await page.get_by_role("button", name="按星期安排", exact=True).click()
        monday = page.locator(".weekday-list details").first
        await monday.locator("summary").click()
        await monday.get_by_role("checkbox").click()
        await expect(monday.get_by_role("checkbox")).to_be_checked()
        assert "休息日" in await monday.locator("summary").inner_text()
        await monday.get_by_role("button", name="添加目标", exact=False).click()
        await select(monday.locator(".target-row label").nth(0), "异象巡礼")
        await select(monday.locator(".target-row label").nth(1), "贵腐巢母")
        await monday.locator(".n-input-number input").fill("2")
        await page.locator("summary").filter(has_text="羁遇赠礼").click()
        await page.get_by_role("button", name="添加角色", exact=False).click()
        await page.get_by_placeholder("游戏内角色名称", exact=True).fill("早雾")
        await page.locator(".gift-row .n-input-number input").fill("2")
        await page.get_by_role("button", name="保存配置", exact=True).last.click()
        await expect(page.get_by_role("button", name="保存配置", exact=True).first).to_be_disabled()
        stored = await (await page.request.get(routine_url)).json()
        assert stored["use_weekday_plan"]
        assert stored["weekday_targets"]["1"][0]["category"] == "weekly"
        assert stored["weekday_targets"]["1"][0]["runs"] == 2
        assert stored["gifts"][0]["character"] == "早雾"
        assert stored["gifts"][0]["selection"] == "liked_normal"
        assert stored["gifts"][0]["count"] == 2
        await page.locator(".n-message").last.wait_for(state="hidden")
        await page.screenshot(path=str(output / "daily-mobile.png"), full_page=True)
        assert await page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        await page.get_by_role("button", name="系统诊断", exact=False).click()
        await page.get_by_text("开发与诊断工具", exact=True).click()
        assert await page.get_by_role("button", name="云游戏链路探针", exact=True).is_visible()
        assert not errors, errors
        await browser.close()
        print(json.dumps({"ui_checks": "passed", "mobile_overflow": False,
                          "cloud_game_started": False, "screenshots": str(output)}))


def main():
    output = ROOT / "build" / "settings-ui-smoke"
    output.mkdir(parents=True, exist_ok=True)
    data = Path(tempfile.mkdtemp(prefix="settings-ui-data-", dir=ROOT / "build"))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    env = {**os.environ, "CLOUD_NTE_DATA_DIR": str(data), "CLOUD_NTE_SCHEDULER_ENABLED": "false",
           "CLOUD_NTE_AUTH_ENABLED": "false", "CLOUD_NTE_HEADLESS": "true"}
    with (output / "server.log").open("w", encoding="utf-8") as log:
        server = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "cloud_nte.web.api:create_app", "--factory",
             "--host", "127.0.0.1", "--port", str(port)],
            cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
        try:
            import time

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
            asyncio.run(check(base, output))
        finally:
            server.terminate()
            server.wait(timeout=15)


if __name__ == "__main__":
    main()
