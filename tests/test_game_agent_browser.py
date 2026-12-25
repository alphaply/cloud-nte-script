"""Real Chromium video, OCR and page keyboard with a simulated provider and offline HUD."""

import asyncio
import json
from unittest.mock import AsyncMock

import httpx
import pytest

from cloud_nte.core.config import Settings
from cloud_nte.game.agent.model import AgentError, Provider, Request
from cloud_nte.game.agent.perception import Observer
from cloud_nte.game.agent.providers import Decision
from cloud_nte.game.agent.runtime import run_loop
from cloud_nte.game.common.visual import VisualGame
from cloud_nte.game.inspection.control import ControlArbiter
from cloud_nte.game.inspection.viewer import InspectionViewer
from cloud_nte.orchestration.tasks import TaskContext
from cloud_nte.runtime.browser import BrowserSession
from scripts.probe_game_agent import load_dialogue, load_fixture


async def open_agent_settings(page):
    drawer = page.get_by_role("button", name="抽屉", exact=True)
    assert await drawer.get_attribute("aria-expanded") == "false"
    await drawer.click()
    assert await page.get_by_role("button", name="Agent", exact=True).get_attribute(
        "aria-pressed"
    ) == "true"
    assert not await page.locator(".advanced-fold").evaluate("el => el.open")
    await page.locator(".advanced-fold > summary").click()


@pytest.mark.browser
async def test_local_agent_panel_and_real_key_delivery(tmp_path, monkeypatch):
    settings = Settings()
    if not settings.chrome_path.exists() or not (settings.runtime_dir / "ocr-config.yaml").exists():
        pytest.skip("Prepare pinned Chrome and OCR assets first")
    async with BrowserSession(
        settings.chrome_path, tmp_path / "game", fast_game_capture=True
    ) as browser:
        await browser.context.set_offline(True)
        await load_fixture(browser.page)
        await browser.page.evaluate("""() => {
            window.events = [];
            for (const type of ["keydown","keyup"]) {
                document.addEventListener(type, e => events.push([type, e.code]));
            }
        }""")
        viewer = InspectionViewer(
            browser, tmp_path / "game-inspection", control=True, open_window=False
        )
        viewer.loop = asyncio.get_running_loop()
        viewer.start_server()
        viewer.task = asyncio.create_task(viewer.capture())
        control = viewer.control
        control.ready = True
        control.agent_provider = Provider("https://model.invalid/v1", "offline", "private-key")
        game = VisualGame(
            TaskContext(
                browser, "1", viewer.log, lambda event: None, runtime_dir=settings.runtime_dir
            )
        )
        calls = []

        async def provider(request):
            body = json.loads(request.content)
            calls.append(body["model"])
            assert body["messages"][1]["content"][1]["type"] == "image_url"
            tool = {"name": "walk", "arguments": '{"key":"w","ms":300}'}
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "finish_reason": "tool_calls",
                            "message": {"tool_calls": [{"type": "function", "function": tool}]},
                        }
                    ]
                },
            )

        context = await browser.context.browser.new_context(viewport={"width": 1280, "height": 720})
        try:
            page = await context.new_page()
            await page.goto(viewer.control_url)
            await open_agent_settings(page)
            await page.get_by_text("offline · model.invalid").wait_for(timeout=5000)
            await page.wait_for_function("picture.naturalWidth === 960")
            assert "private-key" not in await page.content()
            await page.get_by_role("button", name="模型配置").click()
            url = page.get_by_label("Base URL")
            await url.fill("http://100.64.1.2:8020/v1")
            trust = page.get_by_role("checkbox", name="我已核实")
            await trust.check()
            await url.fill("http://100.64.1.3:8020/v1")
            assert not await trust.is_checked()
            key = page.get_by_label("API Key")
            await key.fill("test-draft")
            parked = control.start_step(asyncio.sleep(30), "检查停留画面", checking_idle=True)
            try:
                await page.get_by_text("检查停留画面", exact=False).first.wait_for(timeout=3000)
                assert await key.input_value() == "test-draft"
                assert await page.get_by_role("button", name="模型配置", exact=True).is_enabled()
                assert await page.get_by_label("当前模型档案").is_enabled()
            finally:
                parked.cancel()
                await asyncio.gather(parked, return_exceptions=True)
                control.complete(parked)
            # Delayed results from a previous endpoint must not replace a
            # manually entered model. Catalog queries are read-only.
            requests = []
            first, release = asyncio.Event(), asyncio.Event()

            async def catalog(profile):
                requests.append(profile)
                if len(requests) == 1:
                    first.set()
                    await release.wait()
                    return dict(models=[dict(id="stale")], truncated=False)
                if len(requests) == 3:
                    raise AgentError("无法读取模型列表，请手填模型 ID")
                return dict(
                    models=[
                        dict(
                            id="only-text",
                            image=False,
                            tools=None,
                            efforts=[],
                            effort_format="reasoning_effort",
                        ),
                        dict(
                            id="vendor/vision~1",
                            image=True,
                            tools=True,
                            efforts=["none", "high"],
                            effort_format="reasoning",
                        ),
                        dict(
                            id="vendor/vision~2",
                            image=True,
                            tools=True,
                            efforts=["low"],
                            effort_format="reasoning",
                        ),
                    ],
                    truncated=False,
                )

            monkeypatch.setattr("cloud_nte.game.agent.catalog.discover_models", catalog)
            await trust.check()
            await asyncio.wait_for(first.wait(), 3)
            assert requests[0].api_key == "test-draft" and requests[0].allow_tailnet_http
            await url.fill("https://next.invalid/v1")
            assert await key.input_value() == ""
            await key.fill("test-draft-2")
            model_id = page.get_by_role("combobox", name="模型 ID")
            await model_id.fill("manual")
            await asyncio.sleep(0.72)
            release.set()
            await page.get_by_text("已读取 3 个模型", exact=False).wait_for(timeout=3500)
            assert await model_id.input_value() == "manual" and len(requests) == 2
            await model_id.fill("vision~1")
            await page.get_by_role("option", name="vendor/vision~1").wait_for(timeout=2000)
            assert await page.get_by_role("listbox").get_by_role("option").count() == 1
            await model_id.press("ArrowDown")
            await model_id.press("Enter")
            assert await model_id.input_value() == "vendor/vision~1"
            effort = page.get_by_role("combobox", name="推理强度")
            assert await effort.locator("option").all_text_contents() == [
                "默认",
                "关闭 · none",
                "高 · high",
            ]
            await effort.select_option("high")
            await page.get_by_role("button", name="刷新模型列表").click()
            await page.get_by_text("无法读取模型列表", exact=False).wait_for(timeout=3000)
            assert await model_id.input_value() == "vendor/vision~1"
            assert await page.get_by_role("button", name="保存并选用").is_enabled()
            await page.get_by_role("button", name="关闭模型配置").click()
            assert len(requests) == 3 and not viewer.profile_store.path.exists()

            goal = page.get_by_placeholder("输入本轮目标")
            yolo = page.get_by_role("button", name="自动托管", exact=True)
            assert await yolo.get_attribute("aria-pressed") == "true"
            continuous = page.get_by_role("button", name="持续执行", exact=True)
            assert await continuous.get_attribute("aria-pressed") == "true"
            await page.get_by_role("button", name="调试", exact=True).click()
            await page.get_by_text("工具、记忆与源码", exact=True).click()
            search = page.get_by_role("searchbox", name="搜索工具")
            await search.fill("滚动")
            await page.get_by_text("scroll_to_text", exact=True).wait_for()
            await page.get_by_text("scroll", exact=True).wait_for()
            assert not await page.get_by_text("click_point", exact=True).count()
            await search.fill("拖拽")
            await page.get_by_text("drag", exact=True).wait_for()
            await page.get_by_role("button", name="Agent", exact=True).click()
            assert await goal.input_value() == ""
            assert not await page.get_by_role("log").get_by_role("button").count()
            for preset in ("推进剧情", "观察周围", "试转镜头", "打开周本", "翻找周本", "向前探索", "按住 W", "沿路线跑"):
                assert not await page.get_by_role("button", name=preset, exact=True).count()
            await goal.fill("拖动地图让金色任务点居中，停在地图")
            await page.get_by_role("button", name="单步", exact=True).click()
            await continuous.click()
            await continuous.click()
            await yolo.click()
            assert await continuous.get_attribute("aria-pressed") == "true"
            assert not await page.get_by_role("spinbutton", name="步数上限").count()
            vision = page.get_by_role("combobox", name="看图方式")
            assert await vision.input_value() == "native"
            await vision.select_option("compact")
            assert await goal.input_value() == "拖动地图让金色任务点居中，停在地图"
            assert not control.agent_request
            await page.get_by_role("button", name="发送目标").click()
            await page.get_by_role("button", name="停止 Agent").wait_for()
            assert control.agent_request.max_steps is None and control.agent_request.compact_vision
            assert control.agent_request.goal == "拖动地图让金色任务点居中，停在地图"
            await page.get_by_placeholder("中途纠偏").fill("先看地图")
            await page.get_by_role("button", name="中途纠偏", exact=True).click()
            assert await asyncio.wait_for(control.steer_queue.get(), 3) == "先看地图"
            await page.get_by_role("button", name="停止 Agent").click()
            await vision.select_option("native")
            await page.get_by_role("button", name="建议", exact=True).click()
            await goal.fill("观察前方")
            await page.get_by_role("button", name="发送目标").click()
            await page.get_by_role("button", name="停止 Agent").wait_for(timeout=5000)
            assert control.agent_request.mode == "suggest" and not control.agent_request.use_som
            await page.get_by_role("button", name="停止 Agent").click()
            await page.get_by_role("button", name="单步", exact=True).click()
            await page.get_by_role("spinbutton", name="步数上限").fill("1")
            await goal.fill("前进一小步")
            await page.get_by_role("button", name="发送目标").click()
            await page.get_by_role("button", name="停止 Agent").wait_for(timeout=5000)
            assert control.agent_request.mode == "step"
            await page.get_by_role("button", name="调试", exact=True).click()
            await page.get_by_role("button", name="收起抽屉").click()
            model = AsyncMock(kind="openai")
            model.decide.return_value = Decision(
                tool_name="move_direction", tool_args=dict(direction="w", duration_ms=300)
            )
            task = control.start_step(
                control.agent_session.run(game, control.agent_request, provider=model), "游戏 Agent"
            )
            approve = page.get_by_role("button", name="允许此次")
            await approve.wait_for(timeout=10000)
            assert await page.get_by_role("button", name="Agent", exact=True).get_attribute(
                "aria-pressed"
            ) == "true"
            detail = await page.get_by_role("group", name="待确认的操作").inner_text()
            assert "秒后过期" not in detail and "前进 · W · 300 ms" in detail
            assert await browser.page.evaluate("events") == []
            await approve.click()
            assert "步数上限" in await asyncio.wait_for(task, 10)
            control.complete(task)
            control.agent_request = None
            control.running = False
            control.notify()
            assert await browser.page.evaluate("events") == [["keydown", "KeyW"], ["keyup", "KeyW"]]
            assert not browser.input.held
            await browser.page.evaluate("events.length = 0")
            # The legacy CLI still uses the original one-tool loop.
            async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as client:
                task = control.start_step(
                    run_loop(
                        Observer(game),
                        client,
                        control.agent_provider,
                        Request(goal="向前走", execute=True, steps=2),
                        viewer.log,
                    ),
                    "Agent",
                )
                # Replaying a stationary scene must stop the loop after one real keypress.
                with pytest.raises(AgentError, match="未观察到移动效果"):
                    await asyncio.wait_for(task, 20)
                control.complete(task)
            assert calls == ["offline"]
            assert await browser.page.evaluate("events") == [["keydown", "KeyW"], ["keyup", "KeyW"]]
            assert not browser.input.held
            await page.goto(viewer.url)
            await page.get_by_text("只读观看", exact=True).wait_for()
            assert await page.locator("button, textarea").count() == 0
        finally:
            await context.close()
            await viewer.__aexit__(None, None, None)


@pytest.mark.browser
async def test_dialogue_clicks_stop_at_a_new_choice(tmp_path):
    settings = Settings()
    if not settings.chrome_path.exists() or not (settings.runtime_dir / "ocr-config.yaml").exists():
        pytest.skip("Prepare pinned Chrome and OCR assets first")
    async with BrowserSession(
        settings.chrome_path, tmp_path / "dialogue", fast_game_capture=True
    ) as browser:
        await browser.context.set_offline(True)
        await load_dialogue(browser.page)
        game = VisualGame(
            TaskContext(browser, "1", print, lambda event: None, runtime_dir=settings.runtime_dir)
        )
        calls = []

        async def choose(request):
            calls.append(json.loads(request.content))
            tool = {"name": "advance", "arguments": '{"lines":4}'}
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "finish_reason": "tool_calls",
                            "message": {"tool_calls": [{"type": "function", "function": tool}]},
                        }
                    ]
                },
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(choose)) as client:
            with pytest.raises(AgentError, match="选项"):
                await run_loop(
                    Observer(game),
                    client,
                    Provider("http://localhost", "offline", ""),
                    Request(goal="推进剧情", execute=True),
                    print,
                )
        assert len(calls) == 1
        assert await browser.page.evaluate("clicks") == [[640, 605], [640, 605]]


@pytest.mark.browser
@pytest.mark.parametrize("skill", [False, True])
async def test_yolo_dialogue_skip_delivered_across_camera_cut(tmp_path, skill):
    """Run the real video, marker, OCR, mouse and YOLO loop without a cloud account."""
    settings = Settings()
    if not settings.chrome_path.exists() or not (settings.runtime_dir / "ocr-config.yaml").exists():
        pytest.skip("Prepare pinned Chrome and OCR assets first")
    async with BrowserSession(
        settings.chrome_path, tmp_path / "skip", fast_game_capture=True
    ) as browser:
        await browser.context.set_offline(True)
        page = browser.page
        await load_dialogue(page)
        game = VisualGame(
            TaskContext(browser, "1", print, lambda event: None, runtime_dir=settings.runtime_dir)
        )
        ctl = ControlArbiter(browser)
        ctl.ready = True
        ctl.agent_provider = Provider("http://localhost", "offline", "")
        await ctl.dispatch(dict(type="agent_chat", tool_mode="classic", visual_window=1, text="自动推进剧情，有跳过就跳过", mode="auto_play"))
        model = AsyncMock(kind="openai")

        async def choose(**kwargs):
            if model.decide.await_count == 1:
                await page.evaluate("cutShot()")
                await asyncio.sleep(0.25)
                if skill:
                    return Decision("可跳过", "advance_dialogue", {})
                return Decision("点跳过", "click_point", dict(x=0.965, y=0.063))
            return Decision("查看新画面")

        model.decide.side_effect = choose
        result = await ctl.agent_session.run(game, ctl.agent_request, provider=model)
        assert result == "模型已回复", ctl.agent_session.messages
        clicks = await page.evaluate("clicks")
        assert model.decide.await_count == 2
        assert not any(
            m["kind"] in {"approval_request", "interrupted", "notice"}
            for m in ctl.agent_session.messages
        )
        if skill:
            assert len(clicks) == 2, ctl.agent_session.messages
            assert 1215 <= clicks[0][0] <= 1250 and 25 <= clicks[0][1] <= 65
            assert 760 <= clicks[1][0] <= 820 and 410 <= clicks[1][1] <= 470
        else:
            assert clicks == [[1234, 45]]


@pytest.mark.browser
async def test_model_catalog_add_pick_reopen_and_probe_without_game(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from playwright.async_api import async_playwright

    from cloud_nte.game.agent.providers import AgentProfileStore

    chrome = Settings().chrome_path
    if not chrome.exists():
        pytest.skip("Prepare pinned Chrome")
    key = "fake-test-key-000"
    reads, probes = [], []

    async def discover(profile):
        assert profile.api_key == key
        reads.append(profile.base_url)
        return dict(
            models=[
                dict(
                    id="not-visual",
                    image=False,
                    tools=False,
                    efforts=[],
                    effort_format="reasoning_effort",
                ),
                dict(
                    id="company/deepseek-flash",
                    image=True,
                    tools=True,
                    efforts=["none", "low", "high", "max"],
                    effort_format="reasoning",
                ),
            ],
            truncated=False,
        )

    async def probe(profile):
        probes.append(profile)
        return {"message": "合成图测试成功"}

    monkeypatch.setattr("cloud_nte.game.agent.catalog.discover_models", discover)
    monkeypatch.setattr("cloud_nte.game.agent.providers.probe_provider", probe)
    folder = tmp_path / "game-inspection"
    folder.mkdir()
    viewer = InspectionViewer(
        SimpleNamespace(input=Mock()), folder, control=True, open_window=False
    )
    viewer.start_server()
    viewer.control.ready = True
    viewer.task = asyncio.create_task(asyncio.sleep(60))
    try:
        async with async_playwright() as p:
            browser = await p.chromium.launch(executable_path=str(chrome))
            page = await browser.new_page(viewport={"width": 390, "height": 844})
            page.set_default_timeout(6000)
            await page.goto(viewer.control_url)
            await open_agent_settings(page)
            await page.set_viewport_size({"width": 320, "height": 720})
            assert await page.locator(".agent-chat").evaluate("""el =>
                [el,...el.querySelectorAll('.row, .stack, details, .autonomy')].every(
                    n => !n.offsetWidth || n.scrollWidth <= n.clientWidth + 1)""")
            await page.set_viewport_size({"width": 390, "height": 844})
            settings = page.get_by_role("button", name="模型配置", exact=True)
            await settings.click()
            await page.get_by_label("服务商").select_option(label="自定义")
            url = "https://service.invalid/v1"
            await page.get_by_label("Base URL").fill(url)
            await page.get_by_label("API Key").fill(key)
            await page.get_by_text("已读取 2 个模型", exact=False).wait_for()
            model = page.get_by_role("combobox", name="模型 ID")
            assert await model.input_value() == ""
            await model.click()
            await page.get_by_role("option", name="company/deepseek-flash").click()
            assert not probes
            await page.get_by_label("推理强度").select_option("none")
            await page.get_by_label("档案名称").fill("视觉网关")
            await page.get_by_role("button", name="测试连通").click()
            await page.get_by_text("合成图测试成功").wait_for()
            assert (
                len(probes) == 1
                and probes[0].effort == "none"
                and probes[0].effort_format == "reasoning"
            )
            assert not viewer.profile_store.path.exists()
            await page.get_by_role("button", name="保存并选用").click()
            await page.get_by_text("模型档案已更新").wait_for()
            store = AgentProfileStore(tmp_path)
            chosen = store.get(store.selected)
            assert chosen.name == "视觉网关" and chosen.api_key == key and chosen.effort == "none"
            assert chosen.effort_format == "reasoning" and key not in store.path.read_text()
            assert key not in await page.content()
            await page.reload()
            await open_agent_settings(page)
            await settings.click()
            await page.get_by_text("已读取 2 个模型", exact=False).wait_for()
            assert await page.get_by_label("API Key").input_value() == ""
            assert await model.input_value() == chosen.model
            assert await page.get_by_label("推理强度").input_value() == "none"
            assert reads == [url, url] and len(probes) == 1
            assert await page.evaluate(
                "document.querySelector('dialog').scrollWidth <= document.querySelector('dialog').clientWidth"
            )
            await page.get_by_label("接口协议").select_option("anthropic")
            assert await page.get_by_role("button", name="保存并选用").is_disabled()
            await page.keyboard.press("Escape")
            await page.get_by_role("dialog").wait_for(state="hidden")
            await browser.close()
    finally:
        await viewer.__aexit__(None, None, None)


@pytest.mark.browser
async def test_yolo_holds_w_through_a_bend_and_steers_on_video_tiles(tmp_path):
    """Exercise real key events and a moving canvas stream. No network or game account."""
    settings = Settings()
    if not settings.chrome_path.exists() or not (settings.runtime_dir / "ocr-config.yaml").exists():
        pytest.skip("Prepare pinned Chrome and OCR assets first")
    async with BrowserSession(
        settings.chrome_path, tmp_path / "navigation", fast_game_capture=True
    ) as browser:
        await browser.context.set_offline(True)
        page = browser.page
        await page.set_content("""
            <style>body{margin:0}</style>
            <div class="login-after-panel" hidden><div class="uid-panel"><span>1</span></div></div>
            <div id="gameVideo"><video id="gamePlayLayer" autoplay muted></video></div>
        """)
        await page.evaluate("""async () => {
            const canvas = document.createElement('canvas')
            canvas.width = 1920
            canvas.height = 1080
            const c = canvas.getContext('2d'), video = document.querySelector('video')
            window.keys = []
            window.turns = [[], [], []]
            let holds = 0, start = 0
            for (const type of ['keydown', 'keyup']) {
                document.addEventListener(type, e => {
                    if (type === 'keydown' && e.code === 'KeyW') {
                        holds++
                        start = performance.now()
                    }
                    window.keys.push([type, e.code, Math.round(performance.now())])
                })
            }
            video.addEventListener('mousemove', e => {
                if (e.movementX) window.turns[holds].push(e.movementX)
            })
            function draw() {
                c.fillStyle = '#2b2b2b'
                c.fillRect(0, 0, 1920, 1080)
                if (holds < 2 || performance.now() - start < 1300) {
                    c.beginPath()
                    c.moveTo(184, 138)
                    c.lineTo(213, 75)
                    c.lineWidth = 9
                    c.strokeStyle = '#fad920'
                    c.stroke()
                }
                c.fillStyle = '#ffdf8c'
                c.beginPath()
                c.moveTo(170, 141)
                c.lineTo(160, 163)
                c.lineTo(180, 163)
                c.fill()
                c.beginPath()
                c.arc(170, 171, 4, 0, Math.PI * 2)
                c.fill()
            }
            draw()
            setInterval(draw, 40)
            video.srcObject = canvas.captureStream(25)
            await video.play()
        }""")
        game = VisualGame(
            TaskContext(browser, "1", print, lambda event: None, runtime_dir=settings.runtime_dir)
        )
        ctl = ControlArbiter(browser)
        ctl.ready = True
        ctl.agent_provider = Provider("http://localhost", "offline", "")
        await ctl.dispatch(dict(type="agent_chat", tool_mode="classic", visual_window=1, text="走过路口后沿黄线跑", mode="auto_play"))
        model = AsyncMock(kind="openai")
        model.decide.side_effect = [
            Decision("斜走进走廊再直行", "move_direction", dict(
                direction="wa", duration_ms=600, turn_deg=-15,
                follow=[dict(direction="w", duration_ms=2500)],
            )),
            Decision("沿路走", "follow_route", dict(sprint=False, duration_ms=4000)),
            Decision("路段已结束"),
        ]
        assert await ctl.agent_session.run(game, ctl.agent_request, provider=model) == "模型已回复"
        keys, turns, active = await page.evaluate(
            "[keys, turns, Boolean(window.__cloudNteAgentRoute)]"
        )
        assert not active and not browser.input.held
        assert [(kind, code) for kind, code, _ in keys] == [
            ("keydown", "KeyW"), ("keydown", "KeyA"), ("keyup", "KeyA"), ("keyup", "KeyW"),
            ("keydown", "KeyW"), ("keyup", "KeyW"),
        ]
        assert keys[2][2] - keys[1][2] >= 550
        assert keys[3][2] - keys[0][2] >= 3000
        assert keys[5][2] - keys[4][2] >= 1100
        assert len(turns[1]) > 1 and sum(turns[1]) == round(-15 * 12.75)
        assert len(turns[2]) > 1 and min(turns[2]) > 0
        receipts = [m["tool_result"] for m in ctl.agent_session.messages if m["kind"] == "tool_result"]
        result = receipts[1]
        assert result["data"]["tile_reads"] >= 2 and "黄线结束" in result["summary"]
        assert model.decide.await_count == 3
        assert not ctl.agent_session.ledger.attempted_failures
        assert "黄线" in json.loads(model.decide.await_args_list[1].kwargs["prompt"].splitlines()[-1])["minimap"]
        print("键盘事件", keys, "转向事件", [len(seq) for seq in turns], result["data"])
