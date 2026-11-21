"""Exercise the built WebUI against a disposable local data directory."""

import asyncio
import json
from pathlib import Path

from management_auth import sign_in_page
from playwright.async_api import async_playwright

from cloud_nte.core.config import Settings


async def main():
    output = Path("build/ui-smoke")
    output.mkdir(parents=True, exist_ok=True)
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(
            executable_path=str(Settings().chrome_path), headless=True
        )
        page = await browser.new_page(
            viewport={"width": 1440, "height": 1050}, device_scale_factor=1
        )
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        await page.goto("http://127.0.0.1:8766")
        await sign_in_page(page, Path("build/ui-smoke-data"))
        await page.get_by_role("heading", name="运行总览", exact=True).wait_for()
        await page.screenshot(path=str(output / "overview-desktop.png"), full_page=True)
        await page.get_by_role("button", name="账号管理").click()
        await page.get_by_role("button", name="添加账号", exact=False).click()
        await page.get_by_placeholder("例如：主账号").fill("界面验收账号")
        await page.get_by_role("button", name="保存账号").click()
        await page.get_by_role("button", name="应用常用配置", exact=True).click()
        await page.get_by_role("button", name="完成", exact=True).click()
        await page.get_by_role("button", name="周一", exact=True).click()
        await page.get_by_role("button", name="添加时段", exact=False).click()
        await page.get_by_role("textbox", name="时段名称").fill("手动检查")
        await page.get_by_role("button", name="应用时段").click()
        await page.get_by_role("button", name="保存周计划", exact=True).click()
        await page.get_by_text("周计划已保存", exact=True).wait_for()
        await page.get_by_role("button", name="运行总览").click()
        await page.screenshot(path=str(output / "overview-populated.png"), full_page=True)
        await page.set_viewport_size({"width": 390, "height": 844})
        await page.screenshot(path=str(output / "overview-mobile.png"), full_page=True)
        assert await page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), (
            "Horizontal overflow"
        )
        assert not errors, errors
        print(
            json.dumps(
                {
                    "authenticated": True,
                    "account_created": True,
                    "manual_week_slot_created": True,
                    "mobile_overflow": False,
                    "browser_errors": errors,
                }
            )
        )
        await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
