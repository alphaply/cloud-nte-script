"""No-account runtime validation executed inside the production Docker image."""

import asyncio
import json
import tempfile
from pathlib import Path

from cloud_nte.core.config import Settings
from cloud_nte.runtime.browser import BrowserSession
from cloud_nte.runtime.vision import Vision


async def main():
    settings = Settings()
    with tempfile.TemporaryDirectory() as temporary:
        profile = Path(temporary) / "profile"
        async with BrowserSession(settings.chrome_path, profile) as browser:
            await browser.page.set_content("""<html><body><h1>CLOUD NTE 123456</h1>
                <input id="text"><button onclick="window.clicked=true">Click</button>
                <div id="gameVideo"><canvas width="200" height="100"></canvas></div>
                <script>window.moves=[];document.querySelector('#gameVideo').onmousemove=e=>moves.push([e.movementX,e.movementY]);</script>
                </body></html>""")
            await browser.page.locator("button").click()
            assert await browser.page.evaluate("window.clicked")
            await browser.input.hold("w", 0.1)
            await browser.input.move_relative(12, -4)
            assert await browser.page.evaluate("moves") == [[12, -4]]
            image = await browser.frames.capture()
            ocr = Vision(settings.runtime_dir).text(Vision.decode(image), (0, 0, 700, 150))
            media = await browser.page.evaluate("""() => ({
                webrtc:typeof RTCPeerConnection==='function',
                h264:!!document.createElement('video').canPlayType('video/mp4; codecs="avc1.42E01E"')})""")
            print(
                json.dumps(
                    {
                        "browser": "headless",
                        "gpu_mount": False,
                        "xvfb": False,
                        "screenshot_bytes": len(image),
                        "input_events": True,
                        "ocr": ocr,
                        "media": media,
                    }
                )
            )


if __name__ == "__main__":
    asyncio.run(main())
