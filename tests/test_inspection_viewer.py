import asyncio
import time
from types import SimpleNamespace

import httpx
import pytest

from cloud_nte import __version__
from cloud_nte.core.config import Settings
from cloud_nte.game.inspection.viewer import InspectionViewer
from cloud_nte.runtime.browser import BrowserSession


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
            await page.locator(".pill-fps.live").wait_for()
            assert await browser.page.evaluate("inputs") == []
            assert await browser.page.evaluate("[innerWidth,innerHeight,scrollX,scrollY]") == geometry
            assert viewer.capture_count > 0
            await page.set_viewport_size({"width": 320, "height": 720})
            assert await page.evaluate("""() => {
                const picture = document.querySelector('#picture').getBoundingClientRect()
                const logs = document.querySelector('.log-panel').getBoundingClientRect()
                return picture.height > 150 && picture.bottom <= logs.top &&
                    logs.height > 100 && document.body.scrollWidth <= innerWidth
            }""")
            assert not await page.locator("input,button,textarea,select,a").count()
        finally:
            await context.close()
            await viewer.__aexit__(None, None, None)


@pytest.mark.browser
async def test_manual_window_holds_keys_and_releases_on_blur(tmp_path):
    chrome = Settings().chrome_path
    if not chrome.exists():
        pytest.skip("Run scripts/prepare_runtime.py first")
    async with BrowserSession(chrome, tmp_path / "game") as game:
        await game.page.set_content('<div id="gameVideo"><video width="320" height="180"></video></div>')
        await game.page.evaluate("""() => {
          const canvas=document.createElement('canvas');canvas.width=320;canvas.height=180;
          const draw=()=>canvas.getContext('2d').fillRect(0,0,320,180);
          draw(); setInterval(draw, 100);
          const v=document.querySelector('video');v.srcObject=canvas.captureStream(30);v.muted=true;v.play();
          window.received=[];
          for (const type of ['keydown','keyup','mousedown','mouseup'])
            document.addEventListener(type,e=>received.push([type,e.code||e.button,e.shiftKey,e.clientX,e.clientY]));
        }""")
        async with InspectionViewer(game, tmp_path, control=True) as viewer:
            page = viewer.window.page
            take = page.get_by_role("button", name="接管操控")
            await take.wait_for()
            assert await take.is_disabled()
            viewer.control.ready = True
            await page.get_by_role("button", name="抽屉").click()
            await page.get_by_role("button", name="调试").click()
            await page.locator("summary").filter(has_text="步骤编排").click()
            await page.get_by_role("button", name="重载并执行").click()
            async with asyncio.timeout(5):
                while not viewer.control.steps:
                    await asyncio.sleep(0.05)
            assert [step["name"] for step in viewer.control.steps] == ["reload", "session_status"]
            await page.get_by_role("button", name="收起抽屉").click()
            running = viewer.control.start_step(asyncio.sleep(30), "reload")
            await take.click()
            await page.get_by_role("button", name="交还 (F8)").wait_for()
            assert running.cancelled() and not viewer.control.running
            viewer.control.complete(running)
            await page.wait_for_function("picture.naturalWidth === 320")
            await page.mouse.click(*(await page.locator("#picture").evaluate(
                "img=>{const r=img.getBoundingClientRect();return [r.x+r.width/2,r.y+r.height/2]}")))
            await page.keyboard.down("Shift")
            await page.keyboard.down("w")
            await game.page.wait_for_function("received.some(e=>e[0]==='keydown' && e[1]==='KeyW' && e[2])")
            await page.evaluate("window.dispatchEvent(new Event('blur'))")
            await game.page.wait_for_function("received.some(e=>e[0]==='keyup' && e[1]==='KeyW')")
            await game.page.wait_for_function("received.some(e=>e[0]==='keyup' && e[1]==='ShiftLeft')")
            assert not game.input.held and viewer.control.returned
            assert await game.page.evaluate("received.some(e=>e[0]==='mousedown' && Math.abs(e[3]-168)<=1 && Math.abs(e[4]-98)<=1)")
            other = await viewer.window.context.new_page()
            await other.goto(viewer.url)
            await other.get_by_text("只读观看", exact=True).wait_for()
            assert await other.evaluate("typeof window.inspectionControl") == "undefined"
            assert not await other.get_by_role("button").count()


async def test_control_url_serves_interactive_console_and_schedules_primitive_macros(tmp_path):
    viewer = InspectionViewer(SimpleNamespace(), tmp_path, control=True, open_window=False)
    viewer.loop = asyncio.get_running_loop()
    viewer.start_server()
    viewer.control.ready = True
    try:
        assert viewer.control_url is not None
        assert viewer.control_url != viewer.url
        async with httpx.AsyncClient() as client:
            # Read-only URL still rejects control POSTs and has no control.js.
            assert (await client.post(viewer.url + "api", json={"type": "status"})).status_code == 501
            assert (await client.get(viewer.url + "control.js")).status_code == 404

            # Control URL serves interactive console + JS + HTTP API.
            cpage = await client.get(viewer.control_url)
            assert cpage.status_code == 200 and 'src="control.js"' in cpage.text
            assert f" v{__version__}</title>" in cpage.text
            cjs = await client.get(viewer.control_url + "control.js")
            assert cjs.status_code == 200 and "拾取画面坐标" in cjs.text

            status = (await client.post(viewer.control_url + "api", json={"type": "status"})).json()
            assert status["ok"] is True and status["result"]["ready"] is True

            steps = [
                {"type": "click", "x": 0.5, "y": 0.5, "button": "middle"},
                {"type": "sequence", "steps": [{"type": "hold", "key": "w", "seconds": 0.5}, {"type": "key", "key": "Space"}]},
                {"name": "session_status"},
            ]
            sched = (await client.post(viewer.control_url + "api", json={"type": "schedule", "steps": steps, "index": 0})).json()
            assert sched["ok"] is True and sched["result"] is True
            assert [s["type"] for s in viewer.control.steps] == ["click", "sequence", "action"]
    finally:
        await viewer.__aexit__(None, None, None)


async def test_control_url_without_window_publishes_separate_links(tmp_path, monkeypatch):
    import json

    monkeypatch.setenv("CLOUD_NTE_CONTROL_PORT", "0")
    async with InspectionViewer(SimpleNamespace(), tmp_path, control=True, open_window=False) as viewer:
        metadata = json.loads((tmp_path / "viewer.json").read_text("utf-8"))
        assert viewer.window is None and metadata["control_window"] is False
        async with httpx.AsyncClient() as client:
            status = await client.post(metadata["control_url"] + "api", json={"type": "status"})
            assert status.json()["ok"]
            assert (await client.post(metadata["url"] + "api", json={"type": "take"})).status_code == 501
