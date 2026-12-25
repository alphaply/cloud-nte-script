"""Real console WebSockets, Chromium input and local recordings without a game account."""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from playwright.async_api import expect

from cloud_nte.core.config import Settings
from cloud_nte.game.inspection.viewer import CAPTURE, InspectionViewer
from cloud_nte.runtime.browser import BrowserSession

pytestmark = pytest.mark.browser


@pytest.fixture
async def console_page(tmp_path):
    chrome = Settings().chrome_path
    if not chrome.exists():
        pytest.skip("Prepare pinned Chrome")
    async with BrowserSession(chrome, tmp_path / "game") as game:
        await game.context.set_offline(True)
        await game.page.set_content('<div id="gameVideo"><video autoplay muted></video></div>')
        await game.page.evaluate("""async () => {
            const canvas = document.createElement('canvas')
            canvas.width = 320
            canvas.height = 180
            const ctx = canvas.getContext('2d')
            // The decoded frames advance but every pixel stays identical.
            window.drawing = setInterval(() => ctx.fillRect(0, 0, 320, 180), 80)
            window.video = document.querySelector('video')
            video.srcObject = canvas.captureStream(20)
            await video.play()
            window.events = []
            for (const type of ['keydown', 'keyup', 'mousedown', 'mouseup'])
                document.addEventListener(type, e => events.push([type, e.code || e.button]))
        }""")
        folder = tmp_path / "game-inspection"
        folder.mkdir()
        async with InspectionViewer(game, folder, control=True, open_window=False) as viewer:
            viewer.control.ready = True
            viewer.control.capture_frame = AsyncMock(side_effect=lambda: viewer.frame[0])
            context = await game.context.browser.new_context(viewport={"width": 1280, "height": 720})
            context.set_default_timeout(6000)
            try:
                page = await context.new_page()
                errors = []
                page.on("pageerror", lambda exc: errors.append(str(exc)))
                await page.goto(viewer.console_url)
                await expect(page.get_by_role("button", name="接管操控")).to_be_enabled()
                yield page, viewer
                assert not errors
            finally:
                await context.close()


async def assert_toolbar_fits(page):
    for width in (1280, 1024, 768, 681, 390, 320):
        await page.set_viewport_size({"width": width, "height": 720})
        assert await page.evaluate("""() => {
            const header = document.querySelector('header')
            const boxes = [...header.querySelectorAll('.bar-btn, .status-pill, .timer-pill, h1, a')]
                .filter(el => el.offsetWidth).map(el => el.getBoundingClientRect())
            return header.scrollWidth <= innerWidth && document.body.scrollWidth <= innerWidth &&
              [...document.querySelectorAll('.drawer, .panel, .panel details, .panel .row')]
                .every(el => !el.offsetWidth || el.scrollWidth <= el.clientWidth + 1) &&
              boxes.every((a, i) => a.left >= 0 && a.right <= innerWidth && a.bottom <= header.offsetHeight &&
                boxes.slice(i+1).every(b => a.right <= b.left || b.right <= a.left ||
                  a.bottom <= b.top || b.bottom <= a.top))
        }"""), width
    await page.set_viewport_size({"width": 1280, "height": 720})


async def test_static_video_then_real_freeze_releases_input_and_never_replays_cache(console_page):
    page, viewer = console_page
    await page.get_by_role("button", name="接管操控").click()
    await page.get_by_role("button", name="交还 (F8)").wait_for()
    await page.keyboard.down("w")
    await page.locator(".pill-fps", has_text="静止").wait_for()
    start = viewer.capture_count
    await asyncio.sleep(4.9)
    assert viewer.capture_count > start and viewer.video_alive
    assert viewer.control.active and "KeyW" in viewer.browser.input.held
    assert not await page.locator("output.error").count()
    await viewer.browser.page.evaluate("clearInterval(drawing)")
    await page.locator(".waiting").wait_for(timeout=7500)
    await viewer.browser.page.wait_for_function("events.some(e => e.join() === 'keyup,KeyW')")
    assert not viewer.control.active and not viewer.video_alive
    await page.reload()
    await page.locator(".status-pill", has_text="准备中").wait_for()
    assert await page.locator(".waiting").is_visible()
    assert not await page.locator("#picture").evaluate("canvas => !!canvas.complete")


async def test_video_probe_rejects_unusable_sources(console_page):
    _, viewer = console_page
    game = viewer.browser.page
    for field, value in (
        ("paused", "true"), ("ended", "true"), ("error", "{}"), ("readyState", "1"),
        ("seeking", "true"), ("videoWidth", "0"), ("videoHeight", "0"),
    ):
        await game.evaluate(f"Object.defineProperty(video, '{field}', {{value:{value}, configurable:true}})")
        assert await game.evaluate(CAPTURE) is None
        await game.evaluate(f"delete video.{field}")
    await game.evaluate("video.srcObject.getVideoTracks()[0].stop()")
    assert await game.evaluate(CAPTURE) is None
    await game.evaluate("video.remove()")
    assert await game.evaluate(CAPTURE) is None


async def test_demo_buttons_chords_checkpoint_result_and_workflow(console_page):
    page, viewer = console_page
    await assert_toolbar_fits(page)
    await page.get_by_role("button", name="抽屉", exact=True).click()
    await page.get_by_role("button", name="调试").click()
    await page.locator("summary", has_text="示范录制设置").click()
    await page.get_by_label("示范名称").fill("门口_2")
    await page.get_by_role("button", name="录制示范", exact=True).dblclick()
    stop = page.get_by_role("button", name="停止保存")
    await expect(stop).to_be_enabled()
    await expect(page.get_by_label("示范名称")).to_be_disabled()
    await assert_toolbar_fits(page)
    assert viewer.control.active and viewer.control.demo.name == "门口_2"
    await page.get_by_label("检查点备注").fill("出发")
    await page.get_by_role("button", name="标记检查点").click()
    await expect(page.get_by_label("检查点备注")).to_have_value("")
    await page.get_by_role("button", name="收起抽屉").click()
    await page.mouse.move(350, 300)
    await page.mouse.down()
    await page.mouse.move(420, 340, steps=3)
    for button in ("right", "middle"):
        await page.mouse.down(button=button)
        await page.mouse.up(button=button)
    await page.mouse.up()
    await page.get_by_role("button", name="标点", exact=True).click()
    await expect(stop).to_be_enabled()
    await page.context.grant_permissions(["clipboard-read", "clipboard-write"])
    await stop.click()
    result = page.locator(".demo-result-card")
    await expect(result).to_contain_text("示范录制已保存")
    await page.get_by_role("button", name="接管操控").wait_for()
    assert not viewer.control.active and not viewer.control.recording
    bundle = Path(viewer.control.last_demo["bundle_dir"])
    assert str(bundle) in await result.inner_text()
    assert json.loads((bundle / "manifest.json").read_text())["status"] == "saved"
    steps = json.loads((bundle / "macro.json").read_text())["steps"]
    assert steps[0]["label"] == "出发" and steps[-1]["type"] == "checkpoint"
    assert [(s["type"], s["button"]) for s in steps if "button" in s] == [
        ("down", "left"), ("click", "right"), ("click", "middle"), ("up", "left"),
    ]
    events = await viewer.browser.page.evaluate("events")
    first = events.index(["mousedown", 0])
    assert events[first:first + 6] == [
        ["mousedown", 0], ["mousedown", 2], ["mouseup", 2],
        ["mousedown", 1], ["mouseup", 1], ["mouseup", 0],
    ]
    assert await result.evaluate("""el => {
        const toast = document.querySelector('output')
        return !toast || toast.getBoundingClientRect().top >= el.getBoundingClientRect().bottom
    }""")
    await result.get_by_role("button", name="复制路径").click()
    await page.get_by_text("已复制到剪贴板").wait_for()
    assert await page.evaluate("navigator.clipboard.readText()") == str(bundle)
    await result.get_by_role("button", name="填入编排").click()
    await page.get_by_role("button", name="JSON", exact=True).click()
    assert json.loads(await page.get_by_label("诊断指令").input_value())[0]["steps"] == steps


async def test_draft_and_timer_reset_on_emergency_double_escape_and_blur(console_page):
    page, viewer = console_page
    paths = set()
    for action in ("F8", "Escape", "blur"):
        # Stand in for the command loop's handback acknowledgement.
        viewer.control.returned = False
        viewer.control.notify()
        await page.get_by_role("button", name="录制示范", exact=True).click()
        await page.get_by_role("button", name="停止保存").wait_for()
        await page.locator(".status-pill", has_text="录制中 00:0").wait_for()
        if action == "F8":
            await page.locator(".status-pill", has_text="录制中 00:01").wait_for()
        await page.keyboard.down("w")
        if action == "blur":
            await page.evaluate("window.dispatchEvent(new Event('blur'))")
        else:
            await page.keyboard.press(action)
            if action == "Escape":
                await page.keyboard.press(action)
        await page.keyboard.up("w")
        card = page.locator(".demo-result-card.draft")
        await expect(card).to_contain_text("已自动保留草稿")
        assert not viewer.control.active and not viewer.browser.input.held
        assert not await page.get_by_role("button", name="停止保存").count()
        assert "录制中" not in await page.locator(".status-pill").inner_text()
        path = viewer.control.last_demo["bundle_dir"]
        assert path in await card.inner_text() and path not in paths
        assert json.loads((Path(path) / "manifest.json").read_text())["status"] == "draft"
        paths.add(path)
        await card.get_by_role("button", name="关闭提示").click()
        viewer.log("草稿检查")
        await expect(card).to_have_count(0)
    assert not await viewer.browser.page.evaluate("events.some(e => e[1] === 'Escape')")


async def test_roi_ocr_form_focus_editor_pointer_lock_and_camp_recording(console_page):
    page, viewer = console_page
    hit = SimpleNamespace(text="门口", score=0.99, x=0.3, y=0.3, width=0.04, height=0.02)
    viewer.game = SimpleNamespace(texts=AsyncMock(return_value=[hit]), current=None)
    await page.mouse.move(200, 200)
    await page.mouse.down()
    await page.mouse.move(540, 350, steps=5)
    await page.mouse.up()
    await page.get_by_role("button", name="打开调试 / OCR").click()
    await page.get_by_role("button", name="区域 OCR").click()
    await page.locator(".hit", has_text="门口").wait_for()
    assert viewer.game.texts.await_args.kwargs == {"fresh": True}
    assert not await viewer.browser.page.evaluate("events.length")
    await page.get_by_role("button", name="接管操控").click()
    await page.get_by_role("button", name="交还 (F8)").wait_for()
    await page.keyboard.down("w")
    name = page.get_by_label("模板名")
    await name.focus()
    await page.keyboard.up("w")
    await name.press("a")
    await name.press("Escape")
    await asyncio.sleep(0.45)
    assert await viewer.browser.page.evaluate("events.filter(e=>e[0].startsWith('key'))") == [
        ["keydown", "KeyW"], ["keyup", "KeyW"],
    ]
    await page.get_by_role("button", name="收起抽屉").click()
    await page.get_by_role("button", name="锁定视角").click()
    await page.wait_for_function("document.pointerLockElement === picture")
    viewer.control.refresh_editor = AsyncMock()
    viewer.control.cloud_editor = "filled"
    viewer.control.notify()
    await page.locator(".editor-cover").wait_for()
    await page.wait_for_function("!document.pointerLockElement")
    await page.keyboard.press("x")
    await page.mouse.click(300, 300)
    assert not viewer.browser.input.held
    assert not await viewer.browser.page.evaluate("events.some(e=>e[1]==='KeyX'||e[0]==='mousedown')")
    viewer.control.cloud_editor = ""
    viewer.control.recorder = Mock(begin=AsyncMock(), save=AsyncMock(return_value="营地保存成功"))
    viewer.control.notify()
    await page.get_by_role("button", name="抽屉", exact=True).click()
    await page.locator(".special-fold > summary").click()
    await page.get_by_role("button", name="开始录制营地路线").click()
    save = page.get_by_role("button", name="停车并保存为当前路线")
    await expect(save).to_be_enabled()
    await expect(page.get_by_role("button", name="录制示范", exact=True)).to_be_disabled()
    await page.keyboard.press("a")
    await page.keyboard.press("b")
    await save.click()
    await page.get_by_text("营地保存成功").wait_for()
    recorder = viewer.control.recorder
    recorder.begin.assert_awaited_once()
    recorder.save.assert_awaited_once()
    assert [call.args[0]["key"] for call in recorder.append.call_args_list] == ["KeyA", "KeyA"]
