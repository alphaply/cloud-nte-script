import asyncio
from pathlib import Path

from cloud_nte.core.config import Settings
from cloud_nte.runtime.browser import BrowserSession, CloudSite


async def main():
    async with BrowserSession(Settings().chrome_path, Path("build/login-ui-probe")) as browser:
        site = CloudSite(browser)
        await site.open()
        print("landing loaded", flush=True)
        await site.page.locator(".login-before-panel .start-btn").dispatch_event("click")
        print("login button clicked", flush=True)
        await site.page.locator("#pop-login").wait_for()
        print("login panel visible", flush=True)
        print(
            await site.page.locator("#pop-login input").evaluate_all(
                "els=>els.map(e=>({id:e.id,name:e.name,type:e.type,placeholder:e.placeholder}))"
            ),
            flush=True,
        )
        await site.page.screenshot(path="build/login-ui-probe.png")


if __name__ == "__main__":
    asyncio.run(main())
