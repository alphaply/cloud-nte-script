"""Read-only official landing-page probe. Does not authenticate or enter the game."""

import argparse
import asyncio
import json
from pathlib import Path

from cloud_nte.core.config import Settings
from cloud_nte.runtime.browser import BrowserSession, CloudSite


async def main(headed=False):
    settings = Settings()
    output = Path("build/public-probe")
    output.mkdir(parents=True, exist_ok=True)
    async with BrowserSession(
        settings.chrome_path, output / "profile", headless=not headed
    ) as browser:
        site = CloudSite(browser)
        await site.open()
        await browser.page.wait_for_function("typeof window.WelinkCloudGame !== 'undefined'")
        result = await browser.page.evaluate("""() => ({
            title:document.title,
            rtc:WelinkCloudGame.supportWebRTC(),
            loginButton:!!document.querySelector('.login-before-panel .start-btn'),
            videoContainer:!!document.querySelector('#gameVideo'),
            headlessPlatform:navigator.platform
        })""")
        result["mode"] = "headed" if headed else "headless"
        result["viewport"] = browser.page.viewport_size
        if headed:
            session = await browser.context.new_cdp_session(browser.page)
            window = await session.send("Browser.getWindowForTarget")
            result["window_bounds"] = window["bounds"]
            result["desktop_work_area"] = browser.work_area
            bounds = window["bounds"]
            left, top, right, bottom = browser.work_area
            assert left <= bounds["left"] and top <= bounds["top"]
            assert bounds["left"] + bounds["width"] <= right
            assert bounds["top"] + bounds["height"] <= bottom
            await session.detach()
        result["authenticated_game_test"] = "not performed"
        await browser.page.screenshot(path=str(output / f"landing-{result['mode']}.png"))
        (output / f"result-{result['mode']}.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--headed", action="store_true")
    asyncio.run(main(parser.parse_args().headed))
