"""Real WebUI acceptance with synthetic accounts, no cloud login or game worker."""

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

from cloud_nte.config import Settings

ROOT = Path(__file__).resolve().parents[1]


async def check(base, output):
    async with async_playwright() as p:
        browser = await p.chromium.launch(executable_path=str(Settings().chrome_path), headless=True)
        owner = await browser.new_page(viewport={"width": 1440, "height": 1000})
        errors = []
        owner.on("pageerror", lambda error: errors.append(str(error)))
        await owner.goto(base)
        await owner.get_by_role("heading", name="运行总览", exact=True).wait_for()
        accounts, shares = [], []
        for name in ("账号甲", "账号乙"):
            response = await owner.request.post(base+"/api/v1/accounts", data={"name": name})
            assert response.ok
            account = await response.json()
            accounts.append(account)
            response = await owner.request.post(base+f"/api/v1/accounts/{account['id']}/share")
            assert response.ok
            shares.append(await response.json())
        await owner.reload()
        await owner.get_by_role("button", name="云游戏管理", exact=False).click()
        await owner.get_by_role("heading", name="云游戏管理", exact=True).first.wait_for()
        await owner.get_by_role("button", name="保存配置", exact=True).wait_for()
        await owner.screenshot(path=str(output/"cloud-desktop.png"), full_page=True)
        await owner.get_by_role("button", name="系统与设置", exact=False).click()
        await owner.get_by_role("heading", name="访问与分享", exact=True).wait_for()
        await owner.get_by_role("switch", name="总管理口令").click()
        await owner.get_by_placeholder("8–256 个字符；不修改时留空").fill("synthetic-ui-password")
        await owner.get_by_role("button", name="保存访问设置").click()
        await owner.get_by_text("访问设置已生效", exact=True).wait_for()
        assert (await (await owner.request.get(base+"/api/v1/settings/access")).json())["enabled"]
        await owner.screenshot(path=str(output/"system-desktop.png"), full_page=True)

        visitors = await browser.new_context(viewport={"width": 390, "height": 844})
        pages = []
        for i in range(2):
            page = await visitors.new_page()
            page.on("pageerror", lambda error: errors.append(str(error)))
            await page.goto(shares[i]["url"])
            await page.get_by_role("heading", name="运行总览", exact=True).wait_for()
            assert "key=" not in page.url
            assert not await page.get_by_role("button", name="系统与设置", exact=False).count()
            prefix = base+f"/api/v1/s/{shares[i]['id']}"
            owned = await (await page.request.get(prefix+"/accounts")).json()
            assert [a["id"] for a in owned] == [accounts[i]["id"]]
            other = accounts[1-i]["id"]
            assert (await page.request.get(prefix+f"/accounts/{other}/routine")).status == 404
            assert (await page.request.get(prefix+"/settings/access")).status == 403
            await page.get_by_role("button", name="云游戏管理", exact=False).click()
            await page.get_by_role("button", name="保存配置", exact=True).wait_for()
            field = page.locator("label").filter(has_text="领取未来几天内到期的礼包")
            await field.locator("input").fill(str(5+i))
            await page.get_by_role("button", name="保存配置", exact=True).click()
            await page.get_by_text("云游戏管理配置已保存", exact=True).wait_for()
            config = await (await page.request.get(prefix+f"/accounts/{accounts[i]['id']}/cloud-management")).json()
            assert config["expiry_days"] == 5+i
            assert await page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            await page.screenshot(path=str(output/f"shared-{i}-mobile.png"), full_page=True)
            pages.append(page)
        # Two cookies with the same name and distinct paths must coexist.
        for i, page in enumerate(pages):
            await page.reload()
            await page.get_by_role("heading", name="云游戏管理", exact=True).first.wait_for()
            assert not await page.get_by_text(accounts[1-i]["name"], exact=True).count()
        await owner.request.delete(base+f"/api/v1/accounts/{accounts[0]['id']}/share")
        await pages[0].reload()
        await pages[0].get_by_role("heading", name="账号链接无法访问").wait_for()
        await pages[1].reload()
        await pages[1].get_by_role("heading", name="云游戏管理", exact=True).first.wait_for()
        anonymous = await visitors.new_page()
        await anonymous.goto(base)
        await expect(anonymous.get_by_role("heading", name="欢迎回来")).to_be_visible()
        assert not errors, errors
        await browser.close()
    print(json.dumps({"checks": "passed", "shared_accounts": 2, "cloud_game_started": False,
                      "screenshots": str(output)}))


def main():
    output = ROOT/"build/multi-account-ui-smoke"
    output.mkdir(parents=True, exist_ok=True)
    data = Path(tempfile.mkdtemp(prefix="multi-account-data-", dir=ROOT/"build"))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    env = {**os.environ, "CLOUD_NTE_DATA_DIR": str(data), "CLOUD_NTE_SCHEDULER_ENABLED": "false"}
    env.pop("CLOUD_NTE_AUTH_ENABLED", None)
    with (output/"server.log").open("w", encoding="utf-8") as log:
        server = subprocess.Popen([sys.executable, "-m", "uvicorn", "cloud_nte.api:create_app",
            "--factory", "--host", "127.0.0.1", "--port", str(port)], cwd=ROOT, env=env,
            stdout=log, stderr=subprocess.STDOUT,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0)
        try:
            base = f"http://127.0.0.1:{port}"
            for _ in range(100):
                if server.poll() is not None:
                    raise RuntimeError("UI test server exited")
                try:
                    if httpx.get(base+"/api/v1/health", timeout=.3).is_success:
                        break
                except httpx.HTTPError:
                    pass
                time.sleep(.1)
            else:
                raise TimeoutError("UI test server did not start")
            asyncio.run(check(base, output))
        finally:
            server.terminate()
            server.wait(timeout=15)


if __name__ == "__main__":
    main()
