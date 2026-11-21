"""Verify both native auth modes with disposable servers, accounts and queue entries."""

import asyncio
import json
import os
import socket
import subprocess
import sys
import uuid
from pathlib import Path

import httpx
from management_auth import sign_in_page
from playwright.async_api import async_playwright

from cloud_nte.core.config import Settings


async def exercise(browser, base, data_dir, required):
    context = await browser.new_context(viewport={"width": 1440, "height": 1000})
    try:
        page = await context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        await page.goto(base)
        status = await (await page.request.get(base + "/api/v1/auth/status")).json()
        assert status == {"authenticated": not required, "auth_required": required}
        if required:
            await page.get_by_role("heading", name="欢迎回来").wait_for()
            await page.screenshot(path=str(data_dir.parent / "login-desktop.png"))
        await sign_in_page(page, data_dir)
        await page.get_by_role("heading", name="运行总览", exact=True).wait_for()
        await page.screenshot(path=str(data_dir.parent / f"overview-{required}-desktop.png"))
        if not required:
            assert not await page.get_by_placeholder("输入管理口令", exact=True).count()
            assert not await page.get_by_role("button", name="退出管理界面 ↗").count()
            assert not await context.cookies()
        await page.get_by_role("button", name="账号管理").click()
        await page.get_by_role("button", name="添加账号", exact=False).click()
        await page.get_by_placeholder("例如：主账号").fill("访问模式验收")
        await page.get_by_role("button", name="保存账号").click()
        await page.get_by_role("heading", name="访问模式验收", exact=True).wait_for()
        account = (await (await page.request.get(base + "/api/v1/accounts")).json())[0]
        response = await page.request.post(
            base + "/api/v1/runs", data={"account_id": account["id"], "task_id": "cloud_time"}
        )
        assert response.ok
        run = await response.json()
        assert run["status"] == "queued"  # Scheduler is disabled; no game browser is launched.
        event = await page.evaluate(
            """id => new Promise((resolve, reject) => {
                const stream = new EventSource('/api/v1/runs/' + id + '/stream');
                const timer = setTimeout(() => {stream.close(); reject(Error('SSE timeout'))}, 5000);
                stream.addEventListener('log', event => {
                    clearTimeout(timer); stream.close(); resolve(JSON.parse(event.data));
                });
                stream.onerror = () => {clearTimeout(timer); stream.close(); reject(Error('SSE failed'))};
            })""",
            run["id"],
        )
        assert event["run_id"] == run["id"]
        assert (await page.request.post(base + f"/api/v1/runs/{run['id']}/cancel")).ok
        await page.reload()
        # Refresh restores the current hash route, including the account list.
        await page.get_by_role("heading", name="访问模式验收", exact=True).wait_for()
        await page.get_by_role("button", name="运行总览").click()
        await page.get_by_role("heading", name="运行总览", exact=True).wait_for()
        await page.set_viewport_size({"width": 390, "height": 844})
        assert await page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        await page.screenshot(path=str(data_dir.parent / f"auth-{required}-mobile.png"))
        await page.set_viewport_size({"width": 1440, "height": 1000})
        if required:
            await page.get_by_role("button", name="退出管理界面 ↗").click()
            await page.get_by_role("heading", name="欢迎回来").wait_for()
            assert (await page.request.get(base + "/api/v1/accounts")).status == 401
        else:
            assert not (data_dir / "admin-token").exists()
            assert not (data_dir / ".session-secret").exists()
        assert not errors, errors
        return {
            "auth_required": required,
            "account_form": True,
            "refresh": True,
            "sse": True,
            "cancel": True,
            "mobile_overflow": False,
            "browser_errors": errors,
        }
    finally:
        await context.close()


async def main():
    root = Path("build") / ("auth-ui-smoke-" + uuid.uuid4().hex[:8])
    root.mkdir(parents=True)
    settings = Settings()
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(
            executable_path=str(settings.chrome_path), headless=True
        )
        try:
            for required in (False, True):
                with socket.socket() as listener:
                    listener.bind(("127.0.0.1", 0))
                    port = listener.getsockname()[1]
                base = f"http://127.0.0.1:{port}"
                data_dir = root / ("with-auth" if required else "no-auth")
                env = {k: v for k, v in os.environ.items() if k.upper() != "CLOUD_NTE_AUTH_ENABLED"}
                env["CLOUD_NTE_SCHEDULER_ENABLED"] = "false"
                env["CLOUD_NTE_FRONTEND_DIR"] = str(settings.frontend_dir)
                command = [
                    sys.executable,
                    "-m",
                    "cloud_nte.cli",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(port),
                    "--data-dir",
                    str(data_dir),
                ]
                if required:
                    command.append("--auth")
                with (root / f"server-{required}.log").open("w", encoding="utf-8") as log:
                    server = subprocess.Popen(
                        command,
                        env=env,
                        stdout=log,
                        stderr=log,
                        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
                    )
                    try:
                        async with httpx.AsyncClient(timeout=1) as client:
                            for _ in range(60):
                                if server.poll() is not None:
                                    raise RuntimeError("Test server exited before startup")
                                try:
                                    if (await client.get(base + "/api/v1/health")).is_success:
                                        break
                                except httpx.HTTPError:
                                    pass
                                await asyncio.sleep(0.25)
                            else:
                                raise RuntimeError("Test server did not become healthy")
                        print(
                            json.dumps(await exercise(browser, base, data_dir, required)),
                            flush=True,
                        )
                    finally:
                        server.terminate()
                        try:
                            server.wait(timeout=10)
                        except subprocess.TimeoutExpired:
                            server.kill()
                            server.wait(timeout=10)
        finally:
            await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
