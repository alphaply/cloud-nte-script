import asyncio
import functools
import http.server
import io
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PIL import Image

from cloud_nte.browser import (
    GAME_URL,
    WINDOW_INSETS,
    BrowserSession,
    CloudSite,
    TaskError,
    headed_viewport,
)
from cloud_nte.config import Settings
from cloud_nte.game.heist_adapter import BrowserRoute

pytestmark = pytest.mark.browser


@pytest.fixture(scope="module")
def origin():
    class QuietHandler(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *_):
            pass

    handler = functools.partial(QuietHandler, directory=str(Path(__file__).parent / "fixtures"))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}/browser.html"
    server.shutdown()
    server.server_close()


@pytest.fixture
def chrome():
    path = Settings().chrome_path
    if not path.exists():
        pytest.skip("Run scripts/prepare_runtime.py first")
    return path


async def test_headless_frames_clicks_text_and_relative_input(chrome, tmp_path, origin):
    async with BrowserSession(chrome, tmp_path / "profile") as browser:
        await browser.page.goto(origin)
        await browser.page.locator("#click").click()
        assert await browser.page.evaluate("clicked")
        await browser.page.locator("#sms").click()
        await browser.input.command({"type": "text", "text": "123456"})
        assert await browser.page.locator("#sms").input_value() == "123456"
        await browser.input.move_relative(20, -7)
        assert await browser.page.evaluate("relative") == [20, -7]
        image = Image.open(io.BytesIO(await browser.frames.capture()))
        assert image.size == (1920, 1080)
        assert Image.open(io.BytesIO(await browser.frames.capture(game_only=True))).size == (
            320,
            180,
        )


def test_headed_viewport_fits_scaled_desktop_work_area():
    assert headed_viewport((0, 0, 1536, 912)) == {"width": 1280, "height": 720}
    assert headed_viewport((-1920, 0, 0, 1040)) == {"width": 1600, "height": 900}
    assert headed_viewport((0, 0, 1024, 768)) == {"width": 960, "height": 540}
    for height in (900, 912, 1020, 1040):
        viewport = headed_viewport((0, 0, 1920, height))
        assert viewport["height"] + WINDOW_INSETS["height"] <= height


async def test_repeated_game_and_webui_capture_leave_layout_and_inputs_unchanged(chrome, tmp_path):
    async with BrowserSession(chrome, tmp_path / "profile") as browser:
        await browser.page.set_content("""<style>body{margin:0}</style>
          <div id="gameVideo"><canvas width="1920" height="1080"></canvas></div>
          <input style="position:absolute;top:20px;left:20px;caret-color:red">
          <script>
            window.changes=[];window.styles=[];
            addEventListener('resize',()=>changes.push('resize'));
            addEventListener('scroll',()=>changes.push('scroll'));
            new MutationObserver(r=>styles.push(...r.map(x=>x.attributeName)))
              .observe(document.querySelector('input'),{attributes:true});
          </script>""")
        await browser.page.locator("input").focus()
        # Measure capture effects after set_content/focus have finished their
        # initial rendering events. Under load an initial resize can be queued.
        await browser.page.evaluate("""() => new Promise(resolve =>
          requestAnimationFrame(() => requestAnimationFrame(() => {
            changes.length=0;styles.length=0;resolve();
          })))""")
        for _ in range(4):
            for game_only in (True, False):
                data = await browser.frames.capture(game_only=game_only)
                assert Image.open(io.BytesIO(data)).size == (1920, 1080)
        result = await browser.page.evaluate("""() => ({changes,styles,
          width:innerWidth,height:innerHeight,scale:visualViewport.scale,
          input:document.activeElement.tagName})""")
        assert result == {
            "changes": [],
            "styles": [],
            "width": 1920,
            "height": 1080,
            "scale": 1,
            "input": "INPUT",
        }


async def test_offscreen_game_capture_never_scrolls_or_resizes_page(chrome, tmp_path):
    async with BrowserSession(chrome, tmp_path / "profile") as browser:
        await browser.page.set_content("""<style>body{margin:0}</style>
          <div style="height:1400px"></div><div id="gameVideo">
          <canvas width="320" height="180"></canvas></div>""")
        with pytest.raises(TaskError) as error:
            await browser.frames.capture(game_only=True)
        assert error.value.code == "video_layout_unstable"
        assert await browser.page.evaluate("[scrollX,scrollY,innerWidth,innerHeight]") == [
            0,
            0,
            1920,
            1080,
        ]


async def test_smaller_viewport_frames_crop_and_input_stay_aligned(chrome, tmp_path):
    async with BrowserSession(
        chrome, tmp_path / "profile", viewport={"width": 1280, "height": 720}
    ) as browser:
        await browser.page.set_content("""<div id="captcha" style="position:absolute;right:0;bottom:0;width:360px;height:280px;background:blue"></div>
            <script>document.addEventListener('mousedown',e=>window.point=[e.clientX,e.clientY])</script>""")
        data = await browser.frames.capture()
        assert Image.open(io.BytesIO(data)).size == (1280, 720)
        await browser.frames.capture(focus_login=True)
        assert browser.frames.last_region == {"x": 908, "y": 428, "width": 372, "height": 292}
        await browser.input.command({"type": "pointer_down", "x": 0.5, "y": 0.5})
        assert await browser.page.evaluate("point") == [640, 360]


async def test_cancelled_hold_releases_key(chrome, tmp_path, origin):
    async with BrowserSession(chrome, tmp_path / "profile") as browser:
        await browser.page.goto(origin)
        held = asyncio.create_task(browser.input.hold("w", 20))
        await asyncio.sleep(0.2)
        held.cancel()
        await asyncio.gather(held, return_exceptions=True)
        assert not browser.input.held
        events = await browser.page.evaluate("events")
        assert ["down", "w"] in events and ["up", "w"] in events


async def test_heist_browser_holds_movement_and_stops_background_pickup(chrome, tmp_path):
    async with BrowserSession(chrome, tmp_path / "heist-input") as browser:
        await browser.page.set_content("""<style>body{margin:0;overflow:hidden}</style>
          <script>window.events=[];
          for(const type of ['keydown','keyup','wheel'])
            addEventListener(type,e=>events.push([type,e.key||e.deltaY,performance.now()]));
          </script>""")
        game = SimpleNamespace(browser=browser, ctx=SimpleNamespace(log=Mock()))
        route = BrowserRoute(game, {"runner": 3, "avoider": 2, "fighters": [1, 4], "method": "hotori"})
        observations = 0
        async def fresh_synthetic_frame():
            nonlocal observations
            observations += 1
            route.last_seen = time.monotonic()
        route.observe = fresh_synthetic_frame
        async with route:
            await route.send_key_down("w")
            await route.send_key_down("f")
            # Shared CI runners deliver browser events at different speeds.
            # Verify six real wheel events within a bound, not a machine speed.
            started = time.monotonic()
            while time.monotonic()-started < 5:
                await route.sleep(.1)
                wheels = await browser.page.evaluate("events.filter(e=>e[0]==='wheel').length")
                if wheels >= 6:
                    break
            else:
                pytest.fail("Six background pickup events were not delivered")
            await route.send_key_up("f")
            before = await browser.page.evaluate("events.length")
            await route.sleep(.3)
            assert await browser.page.evaluate("events.length") == before
        events = await browser.page.evaluate("events")
        movement = [event for event in events if event[1] == "w"]
        assert [event[0] for event in movement] == ["keydown", "keyup"]
        assert movement[-1][2] - movement[0][2] >= 1500
        assert [event[1] for event in events if event[0] == "wheel"][:6] == [120]*3+[-120]*3
        assert sum(e[0] == "keydown" and e[1] == "f" for e in events) == sum(
            e[0] == "keyup" and e[1] == "f" for e in events)
        assert not browser.input.held and route.monitor.done() and route.picker.done()
        assert observations == 1  # Initial checkpoint only; none during the recorded walk.


async def test_relative_input_targets_cloud_overlay_sibling(chrome, tmp_path):
    async with BrowserSession(chrome, tmp_path / "profile") as browser:
        await browser.page.set_content("""<div id="gameVideo"><video id="WelinkGameVideo"></video></div>
            <div id="gamePlayLayer" style="position:absolute;inset:0"></div>
            <script>document.querySelector('#gamePlayLayer').onmousemove=e=>window.vector=[e.movementX,e.movementY]</script>""")
        info = await browser.input.move_relative(40, -5)
        assert info["target"] == "gamePlayLayer"
        assert await browser.page.evaluate("vector") == [40, -5]


async def test_cloud_game_pointer_lock_disabled_but_unrelated_elements_untouched(chrome, tmp_path):
    async with BrowserSession(chrome, tmp_path / "profile") as browser:
        await browser.page.route(
            GAME_URL,
            lambda route: route.fulfill(
                body='<div id="gameVideo"><video id="WelinkGameVideo"></video></div>',
                content_type="text/html",
            ),
        )
        await browser.page.goto(GAME_URL)
        assert await browser.page.evaluate("""async () => {
            await document.querySelector('video').requestPointerLock();
            return document.pointerLockElement === null;
        }""")
        # Delta input remains independent of native pointer lock.
        await browser.page.evaluate(
            "() => {document.querySelector('video').onmousemove=e=>window.delta=[e.movementX,e.movementY]}"
        )
        await browser.input.move_relative(19, -3)
        assert await browser.page.evaluate("delta") == [19, -3]
        assert await browser.page.evaluate("""async () => {
            try { await document.createElement('div').requestPointerLock(); return false; }
            catch { return true; }
        }""")  # Native browser still rejects a detached, non-game element.


async def test_three_profile_restarts_and_account_isolation(chrome, tmp_path, origin):
    for attempt in range(3):
        async with BrowserSession(chrome, tmp_path / "account-a") as browser:
            await browser.page.goto(origin)
            if attempt == 0:
                await browser.page.evaluate(
                    "localStorage.setItem('device','fixture-A');document.cookie='fixture=ok; max-age=3600; path=/'"
                )
            assert await browser.page.evaluate("localStorage.getItem('device')") == "fixture-A"
            assert "fixture=ok" in await browser.page.evaluate("document.cookie")
    async with BrowserSession(chrome, tmp_path / "account-b") as browser:
        await browser.page.goto(origin)
        assert await browser.page.evaluate("localStorage.getItem('device')") is None
        assert not await browser.page.evaluate("document.cookie")


async def test_landing_page_accepts_visible_logged_out_panel(chrome, tmp_path):
    async with BrowserSession(chrome, tmp_path / "profile") as browser:
        await browser.page.route(
            GAME_URL,
            lambda route: route.fulfill(
                body="""
            <div class="login-after-panel" style="display:none"></div>
            <div class="login-before-panel">Sign in</div>""",
                content_type="text/html",
            ),
        )
        await CloudSite(browser).open()
        assert await CloudSite(browser).identity() is None


async def test_game_hiding_home_does_not_invalidate_identity(chrome, tmp_path):
    async with BrowserSession(chrome, tmp_path / "profile") as browser:
        await browser.page.set_content("""<div style="display:none">
            <div class="login-after-panel"><div class="uid-panel"><span>12345</span></div></div>
            <div class="login-before-panel" style="display:none"></div></div>""")
        assert await CloudSite(browser).require_identity("12345") == "12345"


async def test_entry_selects_recommended_node_before_video(chrome, tmp_path):
    async with BrowserSession(chrome, tmp_path / "profile") as browser:
        await browser.page.set_content("""<div class="login-after-panel"><div class="uid-panel"><span>12345</span></div></div>
            <div class="login-before-panel" style="display:none"></div>
            <button class="start-game-btn" onclick="document.querySelector('.nodelist-popup').style.display='block'">Start</button>
            <div class="nodelist-popup" style="display:none"><div class="scroll-panel">
              <div class="item-panel" onclick="window.selected='recommended'">Recommended</div>
              <div class="item-panel" onclick="window.selected='other'">Other</div></div>
              <div class="btn-panel"><button class="confirm" onclick="window.ready=true;this.closest('.nodelist-popup').style.display='none'">Confirm</button></div>
            </div><div id="gameVideo"><video></video></div><script>
            const video=document.querySelector('video');
            Object.defineProperty(video,'videoWidth',{get:()=>window.ready?1920:0});
            Object.defineProperty(video,'currentTime',{get:()=>window.ready?1:0});
            </script>""")
        messages = []
        await CloudSite(browser).enter_game(10, messages.append)
        assert await browser.page.evaluate("selected") == "recommended"
        assert messages


async def test_daily_cloud_time_notice_is_closed_before_start(chrome, tmp_path):
    async with BrowserSession(chrome, tmp_path / "profile") as browser:
        await browser.page.set_content("""
            <div class="login-after-panel"><div class="uid-panel"><span>12345</span></div></div>
            <button class="start-game-btn" onclick="window.ready=true">Start</button>
            <div class="first-login-panel" style="position:fixed;inset:0;background:#eee" onclick="this.style.display='none'">
              <span class="duration">30</span><p class="tips-panel">点击空白区域关闭</p>
            </div><div id="gameVideo"><video></video></div><script>
            const video=document.querySelector('video');
            Object.defineProperty(video,'videoWidth',{get:()=>window.ready?1920:0});
            Object.defineProperty(video,'currentTime',{get:()=>window.ready?1:0});
            </script>""")
        messages = []
        await CloudSite(browser).enter_game(5, messages.append)
        assert await browser.page.evaluate("window.ready")
        assert any("免费时长" in message for message in messages)


async def test_unknown_entry_overlay_is_not_clicked(chrome, tmp_path):
    async with BrowserSession(chrome, tmp_path / "profile") as browser:
        await browser.page.set_content("""
            <button class="start-game-btn" onclick="window.started=true">Start</button>
            <div style="position:fixed;inset:0;background:#eee" onclick="window.unrelated=true">Unrelated offer</div>
        """)
        with pytest.raises(TaskError) as error:
            await CloudSite(browser).enter_game(0.3, lambda message: None)
        assert error.value.code == "provider_entry_blocked"
        assert not await browser.page.evaluate("window.unrelated || window.started")


async def test_official_queue_parsing_timeout_and_exit(chrome, tmp_path):
    async with BrowserSession(chrome, tmp_path / "profile") as browser:
        await browser.page.set_content("""<div class="login-after-panel"><div class="uid-panel"><span>12345</span></div></div>
            <button class="start-game-btn">Start</button><div class="queue-popup">
            <span data-name="node"><span class="name">Fixture node</span></span>
            <span data-name="rank">127</span><span data-name="queuesize">246</span>
            <span data-name="estimate">5</span>
            <button data-btn="quit" onclick="window.switched=true">Switch</button>
            <button data-btn="quit" onclick="this.parentElement.style.display='none';window.quit=true">Quit</button>
            </div>""")
        site, events = CloudSite(browser), []
        with pytest.raises(TaskError, match="排队或画面加载超时"):
            await site.enter_game(1.1, lambda _: None, events.append)
        assert events[0]["details"]["position"] == 127
        assert events[-1]["details"]["phase"] == "timeout"
        await site.exit_game()
        assert await browser.page.evaluate("window.quit && !window.switched")


async def test_focused_login_frame_and_drag_release(chrome, tmp_path):
    async with BrowserSession(chrome, tmp_path / "profile") as browser:
        await browser.page.set_content("""<div id="pop-login"><div class="pop-login-cont"
            style="position:absolute;left:800px;top:200px;width:500px;height:600px">Login</div></div>
            <div class="sliderImgBox-sec" style="position:absolute;left:400px;top:300px;width:360px;height:280px">
            <div id="slider" style="position:absolute;left:20px;top:200px;width:40px;height:40px;background:blue"></div></div>
            <script>window.trace=[];document.addEventListener('mousedown',e=>trace.push(['down',e.clientX,e.clientY]));
            document.addEventListener('mousemove',e=>{if(e.buttons)trace.push(['drag',e.clientX,e.clientY])});
            document.addEventListener('mouseup',e=>trace.push(['up',e.clientX,e.clientY]));</script>""")
        data = await browser.frames.capture(focus_login=True)
        assert Image.open(io.BytesIO(data)).size == (384, 304)
        assert browser.frames.last_region["x"] == 388
        await browser.input.command({"type": "pointer_down", "x": 440 / 1920, "y": 520 / 1080})
        await browser.input.command({"type": "pointer_move", "x": 600 / 1920, "y": 520 / 1080})
        await browser.input.command({"type": "pointer_up", "x": 600 / 1920, "y": 520 / 1080})
        trace = await browser.page.evaluate("trace")
        assert trace[0] == ["down", 440, 520] and trace[-1] == ["up", 600, 520]
        assert any(event == ["drag", 600, 520] for event in trace)
        await browser.input.command({"type": "pointer_down", "x": 440 / 1920, "y": 520 / 1080})
        await browser.input.release()
        assert (await browser.page.evaluate("trace"))[-1][0] == "up"


async def test_verification_and_offline_states_stop_execution(chrome, tmp_path):
    async with BrowserSession(chrome, tmp_path / "profile") as browser:
        await browser.page.set_content("""<div class="login-after-panel"><div class="uid-panel"><span>12345</span></div></div>
            <button class="start-game-btn">Start</button><div id="pop-login">Manual verification</div>""")
        site = CloudSite(browser)
        with pytest.raises(TaskError) as raised:
            await site.require_identity("12345")
        assert (
            raised.value.status == "waiting_login" and raised.value.code == "verification_required"
        )
        await browser.page.locator("#pop-login").evaluate("e=>e.style.display='none'")
        await browser.context.set_offline(True)
        with pytest.raises(TaskError) as raised:
            await site.enter_game(10, lambda _: None)
        assert raised.value.code == "network_offline"


async def test_provider_c92_dialog_ends_queue_even_when_browser_is_online(chrome, tmp_path):
    async with BrowserSession(chrome, tmp_path / "profile") as browser:
        await browser.page.set_content("""<div class="login-after-panel"><div class="uid-panel"><span>12345</span></div></div>
            <button class="start-game-btn">Start</button>
            <div class="remind-popup"><div class="scroll-panel">网络错误，请稍后重试（C92）</div></div>""")
        assert await browser.page.evaluate("navigator.onLine")
        with pytest.raises(TaskError) as raised:
            await CloudSite(browser).enter_game(100, lambda _: None)
        assert raised.value.code == "provider_network_error"
        assert "C92" in raised.value.message
