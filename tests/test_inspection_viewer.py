import asyncio
import time
from types import SimpleNamespace

import httpx
import pytest

from cloud_nte.browser import BrowserSession
from cloud_nte.config import Settings
from cloud_nte.game.inspection_viewer import InspectionViewer


async def test_viewer_serves_only_its_preview_and_rejects_control_requests(tmp_path):
    viewer = InspectionViewer(SimpleNamespace(), tmp_path)
    viewer.start_server()
    viewer.frame = (b"test-jpeg", time.monotonic())
    viewer.log("东侧桥头：转镜寻找敌条")
    try:
        async with httpx.AsyncClient() as client:
            page = await client.get(viewer.url)
            assert page.status_code == 200 and "只读观看" in page.text
            assert "执行日志" in page.text
            events = (await client.get(viewer.url + "events.json")).json()
            assert events[0]["message"] == "东侧桥头：转镜寻找敌条" and events[0]["id"] == 1
            frame = await client.get(viewer.url + "frame.jpg")
            assert frame.content == b"test-jpeg"
            assert float(frame.headers["X-Frame-Age"]) >= 0
            assert (await client.post(viewer.url, json={"type": "key", "key": "w"})).status_code == 501
            assert (await client.get(viewer.url + "input?key=w")).status_code == 404
            assert (await client.get(viewer.url + "../commands.jsonl")).status_code == 404
            assert (await client.get(viewer.url.split(viewer.prefix)[0])).status_code == 404
    finally:
        await viewer.__aexit__(None, None, None)


@pytest.mark.browser
async def test_live_viewer_input_cannot_reach_game_or_change_game_geometry(tmp_path):
    chrome = Settings().chrome_path
    if not chrome.exists():
        pytest.skip("Run scripts/prepare_runtime.py first")
    async with BrowserSession(chrome, tmp_path / "game") as browser:
        await browser.page.set_content('<div id="gameVideo"><video autoplay muted></video></div>')
        await browser.page.evaluate("""async () => {
          const canvas=document.createElement('canvas');canvas.width=320;canvas.height=180;
          const ctx=canvas.getContext('2d');let frame=0;
          setInterval(()=>{ctx.fillStyle=++frame%2?'#3888ff':'#ff8855';ctx.fillRect(0,0,320,180)},50);
          const video=document.querySelector('video');video.srcObject=canvas.captureStream(20);
          await video.play();window.inputs=[];
          for(const type of ['keydown','keyup','mousedown','mouseup','wheel'])
            document.addEventListener(type,()=>inputs.push(type));
        }""")
        geometry = await browser.page.evaluate("[innerWidth,innerHeight,scrollX,scrollY]")
        viewer = InspectionViewer(browser, tmp_path)
        viewer.start_server()
        viewer.task = asyncio.create_task(viewer.capture())
        context = await browser.context.browser.new_context()
        try:
            page = await context.new_page()
            await page.goto(viewer.url)
            viewer.log("第五队开始巡点")
            await page.get_by_text("第五队开始巡点", exact=False).last.wait_for()
            await page.wait_for_function("picture.complete && picture.naturalWidth===320")
            await page.mouse.click(250, 200)
            await page.keyboard.press("Escape")
            await page.keyboard.press("w")
            await page.mouse.wheel(0, 500)
            await page.wait_for_function("document.getElementById('status').textContent.includes('实时')")
            assert await browser.page.evaluate("inputs") == []
            assert await browser.page.evaluate("[innerWidth,innerHeight,scrollX,scrollY]") == geometry
            assert viewer.capture_count > 0
            assert not await page.locator("input,button,textarea").count()
        finally:
            await context.close()
            await viewer.__aexit__(None, None, None)
