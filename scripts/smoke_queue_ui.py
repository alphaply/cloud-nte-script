"""View the live queue dashboard without touching the game or retaining login frames."""

import asyncio
from pathlib import Path

from playwright.async_api import async_playwright

from cloud_nte.config import Settings


async def main():
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(
            executable_path=str(Settings().chrome_path), headless=True
        )
        page = await browser.new_page(viewport={"width": 1440, "height": 1050})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        await page.goto("http://127.0.0.1:8765")
        await page.get_by_placeholder("输入 admin-token 文件中的口令").fill(
            Path(".data/admin-token").read_text().strip()
        )
        await page.get_by_role("button", name="进入控制台").click()
        await page.get_by_role("button", name="云端排队", exact=False).click()
        await page.get_by_role("heading", name="当前云端队列", exact=True).wait_for()
        await page.get_by_text("主账号 · 华东", exact=True).wait_for()
        await page.screenshot(path=".data/queue-dashboard.png", full_page=True)
        await page.set_viewport_size({"width": 390, "height": 844})
        assert await page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert not errors, errors
        print("Live queue data rendered; desktop/mobile layout passed; no browser errors")
        await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
