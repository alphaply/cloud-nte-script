"""Read-only official landing-page probe. Does not authenticate or enter the game."""

import argparse
import asyncio
import json
from pathlib import Path

from cloud_nte.browser import BrowserSession, CloudSite
from cloud_nte.config import Settings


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
