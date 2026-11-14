"""Open an authenticated local WebUI for human-only Docker CAPTCHA/SMS login."""

import argparse
import asyncio
import subprocess
import time

import httpx
from playwright.async_api import async_playwright

from cloud_nte.config import Settings


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--configure-phone", action="store_true")
    args = parser.parse_args()
    base = "http://127.0.0.1:18766"
    async with httpx.AsyncClient() as health:
        for _ in range(60):
            try:
                if (await health.get(base + "/api/v1/health")).is_success:
                    break
            except httpx.HTTPError:
                pass
            await asyncio.sleep(0.5)
        else:
            raise RuntimeError("Docker service did not become healthy")
    token = subprocess.check_output(
        ["docker", "compose", "exec", "-T", "app", "cat", "/data/admin-token"], text=True
    ).strip()
    async with httpx.AsyncClient(base_url=base + "/api/v1") as client:
        (await client.post("/auth/login", json={"token": token})).raise_for_status()
        accounts = (await client.get("/accounts")).json()
        account = (
            accounts[0]
            if accounts
            else (await client.post("/accounts", json={"name": "主账号（Docker）"})).json()
        )
        run = None
        if not args.configure_phone:
            response = await client.post(
                "/runs",
                json={
                    "account_id": account["id"],
                    "task_id": "login",
                    "params": {"timeout_seconds": 1800},
                },
            )
            response.raise_for_status()
            run = response.json()
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(
                executable_path=str(Settings().chrome_path), headless=False
            )
            page = await browser.new_page(viewport={"width": 1440, "height": 1000})
            await page.goto(base)
            await page.get_by_placeholder("输入 admin-token 文件中的口令").fill(token)
            await page.get_by_role("button", name="进入控制台").click()
            if args.configure_phone:
                await page.get_by_role("button", name="账号管理").click()
                await page.get_by_role("button", name="编辑", exact=True).first.click()
                print(
                    "READY: Account phone settings open; enter phone and choose Save and login",
                    flush=True,
                )
            else:
                await page.get_by_role("button", name="任务与日志").click()
                await page.get_by_role("button", name="详情", exact=True).first.click()
                await page.get_by_alt_text("当前云异环浏览器画面").wait_for(timeout=30000)
                print(
                    "READY: Focused Docker login frame open; CAPTCHA/SMS remain manual", flush=True
                )
            deadline = time.monotonic() + 1800
            while time.monotonic() < deadline:
                if run is None:
                    runs = (await client.get("/runs")).json()
                    run = next(
                        (
                            r
                            for r in runs
                            if r["account_id"] == account["id"]
                            and r["task_id"] == "login"
                            and r["status"] in ("queued", "running")
                        ),
                        None,
                    )
                    await asyncio.sleep(1)
                    continue
                run = (await client.get("/runs/" + run["id"])).json()
                if run["status"] not in ("queued", "running"):
                    print("Docker login status: " + run["status"], flush=True)
                    break
                await asyncio.sleep(2)
            await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
