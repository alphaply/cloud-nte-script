import asyncio
import base64
import functools
import http.server
import io
import threading
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from PIL import Image

from cloud_nte.core.config import Settings
from cloud_nte.runtime.browser import (
    GAME_URL,
    WINDOW_INSETS,
    BrowserSession,
    CloudSite,
    FrameSource,
    TaskError,
    headed_viewport,
)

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


@pytest.mark.parametrize("left,top", [(0, 0), (31, 23), (11, 41), (105, 77)])
async def test_fast_game_png_matches_viewport_capture_with_an_offset(chrome, tmp_path, left, top):
    async with BrowserSession(chrome, tmp_path / "profile", viewport={"width": 640, "height": 360},
                              fast_game_capture=True) as browser:
        await browser.page.set_content("""<style>
            body { margin:0; height:800px; background:red }
            #gameVideo { position:fixed }
            canvas { background:blue }
            </style><div id="gameVideo"><canvas width="400" height="260"></canvas></div>""")
        await browser.page.locator("#gameVideo").evaluate(
            "(el, [x, y]) => { el.style.left = x + 'px'; el.style.top = y + 'px'; }",
            [left, top],
        )
        ordinary = FrameSource(browser.page)
        expected = Image.open(io.BytesIO(await ordinary.capture(game_only=True)))
        fast = await browser.frames._fast_game_png(await browser.frames._game_clip())
        assert fast is not None
        assert Image.open(io.BytesIO(fast)).tobytes() == expected.tobytes()
        assert expected.size == (400, 260)
        assert expected.convert("RGB").getcolors() == [(400 * 260, (0, 0, 255))]

        await browser.page.evaluate("window.scrollTo(0, 160)")
        assert await browser.frames._fast_game_png(await browser.frames._game_clip()) is None
        assert Image.open(io.BytesIO(await browser.frames.capture(game_only=True))).tobytes() == expected.tobytes()


@pytest.mark.parametrize("interrupted", [False, True])
async def test_verified_game_video_exports_a_decodable_webm(chrome, tmp_path, monkeypatch, interrupted):
    from cloud_nte.runtime.recording import GameRecording

    path = tmp_path / "verified.webm"
    async with BrowserSession(chrome, tmp_path / "profile") as browser:
        page = browser.page
        await page.set_content("""<input value="login page text">
            <div class="login-after-panel"><div class="uid-panel"><span>12345</span></div></div>
            <div id="gameVideo"><video autoplay muted></video></div>""")
        await page.evaluate("""async () => {
            const canvas = document.createElement('canvas');
            canvas.width = 160; canvas.height = 90;
            const g = canvas.getContext('2d');
            function paint() { g.fillStyle = '#118833'; g.fillRect(0,0,160,90);
                g.fillStyle = 'white'; g.fillRect(Date.now()/10%160,0,3,3); requestAnimationFrame(paint); }
            paint();
            const v = document.querySelector('video');
            v.srcObject = canvas.captureStream(15); await v.play();
        }""")
        site = CloudSite(browser)
        monkeypatch.setattr(site, "_wait_for_game", AsyncMock())
        browser.recording = GameRecording(path, "99999")
        await site.enter_game(5, lambda _: None)
        assert browser.recording.task is None and not path.exists()
        browser.recording = GameRecording(path, "12345", audit_inputs=True)
        await site.enter_game(5, lambda _: None)
        assert browser.recording.task is not None
        await page.locator("input").focus()
        await page.keyboard.press("Q")
        await page.locator("video").click()
        await page.keyboard.press("Space")
        part = path.with_suffix(".webm.part")
        async with asyncio.timeout(5):
            while not part.exists() or not part.stat().st_size:
                await asyncio.sleep(.1)
        assert not path.exists()
        if interrupted:
            await page.set_content("<p>Game stream interrupted</p>")
            await page.reload()
        else:
            await site.exit_game()
        await browser.recording.stop()
        assert browser.recording.status == ("interrupted" if interrupted else "saved") and not part.exists()
        trace = path.with_suffix(".inputs.jsonl").read_text(encoding="utf-8")
        assert '"type": "clock"' in trace and '"key": "Space"' in trace
        assert '"key": "KeyQ"' not in trace and "login page text" not in trace
        if not interrupted:
            assert await page.evaluate("document.querySelector('video').srcObject.getVideoTracks()[0].readyState") == "live"
        data = path.read_bytes()
        assert data.startswith(b"\x1a\x45\xdf\xa3")
        playback = await page.evaluate("""async data => {
            const bytes = Uint8Array.from(atob(data), c => c.charCodeAt(0));
            const v = document.createElement('video');
            v.src = URL.createObjectURL(new Blob([bytes], {type:'video/webm'}));
            v.muted = true; await v.play();
            const c = document.createElement('canvas'), g = c.getContext('2d');
            g.drawImage(v,0,0); const pixel = [...g.getImageData(30,30,1,1).data];
            URL.revokeObjectURL(v.src); return [v.videoWidth,v.videoHeight,pixel];
        }""", base64.b64encode(data).decode())
        assert playback[:2] == [160, 90] and playback[2][1] > 100 and playback[2][0] < 45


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


async def test_account_balance_reads_both_provider_layouts_without_clicking(chrome, tmp_path):
    async with BrowserSession(chrome, tmp_path / "profile") as browser:
        site = CloudSite(browser)
        for hours, minutes, paid, vip, expected_status, days, expiry in [
            (8, 25, 0, "畅玩卡（未开通）", "inactive", None, None),
            (2, 32, 0, '畅玩卡 <span class="days">（6 天后到期）</span>', "active", 6, None),
            (0, 0, 75, '<span class="days" title="2026-12-08 14:25">0 天后到期</span>', "active", 0, "2026-12-08 14:25"),
            (0, 1, 0, "畅玩卡已过期", "expired", None, None),
        ]:
            await browser.page.set_content(f"""
                <div class="login-after-panel"><div class="uid-panel"><span>12345</span></div>
                <div class="vip-panel">{vip}</div>
                <div class="duration-panel free">免费时长 <b data-name="hour">{hours}</b>小时
                  <b data-name="minute">{minutes}</b>分钟</div>
                <div>付费时长 {paid // 60} 小时 {paid % 60} 分钟</div>
                <button>续费</button><button>购买</button><button>进入游戏</button></div>
                <script>window.clicks=0;document.addEventListener('click',()=>window.clicks++)</script>""")
            reading = await site.account_balance("12345")
            assert reading["free_minutes"] == hours * 60 + minutes
            assert reading["paid_minutes"] == paid
            assert (reading["membership_status"], reading["membership_days"],
                    reading["membership_expires_at"]) == (expected_status, days, expiry)
            assert reading["observed_at"] == reading["checked_at"] and reading["uid"] == "12345"
            assert await browser.page.evaluate("window.clicks") == 0
        with pytest.raises(TaskError, match="UID"):
            await site.account_balance("67890")
        await browser.page.locator(".vip-panel").evaluate("""el => {
            el.textContent = '畅玩卡';
            el.insertAdjacentHTML('afterend', '<span>（到期时间 2026-12-08）</span>');
        }""")
        dated = await site.account_balance("12345")
        assert dated["membership_expires_at"] == "2026-12-08" and dated["membership_days"] is None
        await browser.page.get_by_text("付费时长", exact=False).last.evaluate("el => el.remove()")
        assert (await site.balance(expected_uid="12345"))["paid_minutes"] is None
        with pytest.raises(TaskError) as incomplete:
            await site.account_balance("12345")
        assert incomplete.value.code == "balance_unknown"
        await browser.page.locator(".login-after-panel").evaluate("el => el.hidden = true")
        with pytest.raises(TaskError):
            await site.balance(expected_uid="12345")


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


async def test_heist_shift_overlap_and_interrupted_cleanup(chrome, tmp_path):
    from types import SimpleNamespace

    from cloud_nte.game.modules.heist.config import HeistConfig
    from cloud_nte.game.modules.heist.routes.browser import BrowserHeist
    from cloud_nte.game.modules.heist.task import resolve_roles

    async with BrowserSession(chrome, tmp_path / "profile") as browser:
        await browser.page.set_content("""<div id="gameVideo"><video autoplay muted></video></div><script>
            window.keys = [];
            for (const event of ['keydown', 'keyup']) {
                addEventListener(event, e => keys.push([e.type, e.code, e.timeStamp]));
            }
        </script>""")
        await browser.page.evaluate("""async () => {
            const canvas = document.createElement('canvas');
            canvas.getContext('2d').fillRect(0, 0, canvas.width, canvas.height);
            const video = document.querySelector('video');
            video.srcObject = canvas.captureStream(15);
            await video.play();
        }""")
        game = SimpleNamespace(browser=browser, checkpoint=lambda: asyncio.sleep(0))
        roles = resolve_roles(HeistConfig(), ["翳", "任意", "薄荷", "早雾"])
        with pytest.raises(TaskError, match="interrupt"):
            async with BrowserHeist(game, roles) as playback:
                await playback.perform_avoidance_action()
                await playback.send_key_down("w")
                await playback.send_key_down("lshift")
                await playback.send_key("d", down_time=.30)
                raise TaskError("test_interrupt", "interrupt")
        events = await browser.page.evaluate("keys")
        assert [e[:2] for e in events[:4]] == [
            ["keydown", "KeyW"], ["keydown", "ShiftLeft"],
            ["keyup", "ShiftLeft"], ["keyup", "KeyW"],
        ]
        assert events[2][2] - events[1][2] >= 990
        assert [e[:2] for e in events[4:8]] == [
            ["keydown", "KeyW"], ["keydown", "ShiftLeft"], ["keydown", "KeyD"], ["keyup", "KeyD"],
        ]
        assert events[7][2] - events[6][2] >= 290
        assert sorted(e[:2] for e in events[8:]) == [["keyup", "KeyW"], ["keyup", "ShiftLeft"]]
        assert not browser.input.held


@pytest.mark.parametrize("recover", [False, True])
async def test_unresponsive_home_entry_is_bounded(chrome, tmp_path, monkeypatch, recover):
    monkeypatch.setattr("cloud_nte.runtime.browser.ENTRY_RESPONSE_SECONDS", 0.05)
    async with BrowserSession(chrome, tmp_path / "profile") as browser:
        await browser.page.set_content("""
          <div class="login-after-panel"><div class="uid-panel"><span>12345</span></div></div>
          <script>window.clicks=0</script>
          <button class="start-game-btn" onclick="if(++clicks===2 && window.recover){
            document.querySelector('.nodelist-popup').hidden=false}">进入游戏</button>
          <div hidden class="nodelist-popup"><div class="scroll-panel"><div class="item-panel">A</div></div>
          <div class="btn-panel"><button class="confirm" onclick="window.ready=true">确认</button></div></div>
          <div id="gameVideo"></div>""")
        await browser.page.evaluate("recover => window.recover = recover", recover)
        site = CloudSite(browser)

        async def video():
            return dict(
                width=1920 if await browser.page.evaluate("window.ready") else 0,
                current_time=1 if await browser.page.evaluate("window.ready") else 0,
                frames=0,
            )

        monkeypatch.setattr(site, "video_status", video)
        messages = []
        if recover:
            await site.enter_game(8, messages.append)
        else:
            with pytest.raises(TaskError, match="连续点击 3 次无响应") as error:
                await site.enter_game(8, messages.append)
            assert error.value.code == "provider_entry_blocked"
        assert await browser.page.evaluate("clicks") == (2 if recover else 3)
        assert sum("官网首页未响应" in m for m in messages) == (1 if recover else 2)


@pytest.mark.parametrize(
    "layer",
    [
        "queue-popup",
        "game-loading-layer",
        "loading-layer",
        "game-container",
        "enter-game-popup",
        "consume-duration-popup",
        "nodelist-popup",
        "video",
    ],
)
async def test_entry_never_restarts_after_transient_progress(chrome, tmp_path, monkeypatch, layer):
    monkeypatch.setattr("cloud_nte.runtime.browser.ENTRY_RESPONSE_SECONDS", 0.05)
    async with BrowserSession(chrome, tmp_path / "profile") as browser:
        await browser.page.set_content("""
          <div class="login-after-panel"><div class="uid-panel"><span>12345</span></div></div>
          <script>window.clicks=0</script>
          <button class="start-game-btn" onclick="clicks++;
              setTimeout(()=>{const el=document.createElement(window.layer==='video'?'video':'div');
              el.className=window.layer;document.querySelector('#gameVideo').append(el);
              setTimeout(()=>el.remove(),100)},150)">进入游戏</button><div id="gameVideo"></div>""")
        await browser.page.evaluate("layer => window.layer=layer", layer)
        with pytest.raises(TaskError) as error:
            await CloudSite(browser).enter_game(1.7, lambda _: None)
        assert error.value.code == "queue_timeout"
        assert await browser.page.evaluate("clicks") == 1
