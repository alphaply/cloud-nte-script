"""End-to-end mouse/touch forwarding against a local synthetic drag widget."""

import argparse
import asyncio
import subprocess
import sys
import time
from pathlib import Path

import httpx
from playwright.async_api import async_playwright

from cloud_nte.core.config import Settings
from cloud_nte.orchestration.worker import worker_main
from cloud_nte.runtime.browser import CloudSite

ROOT = Path(__file__).resolve().parents[1]
BASE = "http://127.0.0.1:8768"
DATA = ROOT / "build/input-smoke"


def fixture_worker(*args):
    async def fixture_open(site):
        await site.page.expose_function(
            "reportTrace",
            lambda details: args[1].put({"type": "metric", "details": {"fixture": details}}),
        )
        await site.page.set_content((ROOT / "tests/fixtures/remote_login.html").read_text())

    CloudSite.open = fixture_open
    worker_main(*args)


async def check():
    async with httpx.AsyncClient(base_url=BASE + "/api/v1") as client:
        for _ in range(100):
            try:
                if (await client.get("/health")).is_success:
                    break
            except httpx.HTTPError:
                pass
            await asyncio.sleep(0.2)
        token = (DATA / "admin-token").read_text().strip()
        (await client.post("/auth/login", json={"token": token})).raise_for_status()
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(
                executable_path=str(Settings().chrome_path), headless=True
            )
            for width, height, mobile in [(1440, 1000, False), (390, 844, True), (1920, 600, False)]:
                account = (
                    await client.post(
                        "/accounts",
                        json={
                            "name": f"Drag fixture {width}x{height}",
                            "login_phone": "13800000000",
                            "expected_uid": "12345",
                        },
                    )
                ).json()
                run = (
                    await client.post(
                        "/runs", json={"account_id": account["id"], "task_id": "login"}
                    )
                ).json()
                page = await browser.new_page(
                    viewport={"width": width, "height": height},
                    is_mobile=mobile,
                    has_touch=mobile,
                )
                login = await page.request.post(BASE + "/api/v1/auth/login", data={"token": token})
                assert login.ok
                await page.goto(BASE + "/#/runs/" + run["id"])
                image = page.get_by_label("云游戏实时画面，点击后可输入", exact=True)
                await image.wait_for(timeout=15000)
                await page.wait_for_timeout(800)
                await image.evaluate("el => el.scrollIntoView({block:'center',behavior:'instant'})")
                box = await image.bounding_box()
                # The independently known fixture crop is (388,288,384,304).
                # Click the visible image, including CSS object-fit letterboxing.
                scale = min(box["width"] / 384, box["height"] / 304)
                x = box["x"] + (box["width"] - 384 * scale) / 2 + (440 - 388) * scale
                y = box["y"] + (box["height"] - 304 * scale) / 2 + (520 - 288) * scale
                delta = 160 * scale
                if mobile:
                    cdp = await page.context.new_cdp_session(page)
                    await cdp.send(
                        "Input.dispatchTouchEvent",
                        {"type": "touchStart", "touchPoints": [{"x": x, "y": y}]},
                    )
                    for step in range(1, 9):
                        await cdp.send(
                            "Input.dispatchTouchEvent",
                            {
                                "type": "touchMove",
                                "touchPoints": [{"x": x + delta * step / 8, "y": y}],
                            },
                        )
                        await asyncio.sleep(0.07)
                    await cdp.send(
                        "Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []}
                    )
                else:
                    await page.mouse.move(x, y)
                    await page.mouse.down()
                    for step in range(1, 9):
                        await page.mouse.move(x + delta * step / 8, y)
                        await asyncio.sleep(0.07)
                    await page.mouse.up()
                deadline = time.monotonic() + 15
                while time.monotonic() < deadline:
                    state = (await client.get("/runs/" + run["id"])).json()["status"]
                    if state not in ("queued", "running"):
                        break
                    await asyncio.sleep(0.2)
                if state != "succeeded":
                    await page.screenshot(path=str(DATA / "failure.png"), full_page=True)
                    print(
                        {
                            "image_box": box,
                            "metrics": (await client.get("/diagnostics")).json()["metrics"],
                        },
                        flush=True,
                    )
                assert state == "succeeded", (mobile, state)
                assert await page.evaluate("document.documentElement.scrollWidth<=innerWidth")
                print(
                    ("Mobile touch" if mobile else "Desktop mouse")
                    + " drag + crop coordinates + phone autofill passed",
                    flush=True,
                )
                await page.close()
            await browser.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--serve", action="store_true")
    args = parser.parse_args()
    if args.serve:
        import uvicorn

        from cloud_nte.web.api import create_app

        uvicorn.run(
            create_app(Settings(data_dir=DATA, auth_enabled=True), worker_target=fixture_worker),
            host="127.0.0.1",
            port=8768,
            access_log=False,
        )
        return
    DATA.mkdir(parents=True, exist_ok=True)
    with (DATA / "server.log").open("w") as log:
        process = subprocess.Popen(
            [sys.executable, __file__, "--serve"],
            stdout=log,
            stderr=log,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
        try:
            asyncio.run(check())
        finally:
            process.terminate()
            process.wait(timeout=15)


if __name__ == "__main__":
    main()
