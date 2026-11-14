import asyncio
from pathlib import Path

from cloud_nte.browser import BrowserSession, CloudSite
from cloud_nte.config import Settings


async def main():
    async with BrowserSession(Settings().chrome_path, Path("build/login-ui-probe")) as browser:
        site = CloudSite(browser)
        await site.open()
        print("landing loaded", flush=True)
        await site.page.locator(".login-before-panel .start-btn").click(timeout=30000)
        print("login button clicked", flush=True)
        await site.page.locator("#pop-login").wait_for()
        print("login panel visible", flush=True)
        await site.page.screenshot(path="build/login-ui-probe.png")


if __name__ == "__main__":
    asyncio.run(main())
