"""Real Chromium video, OCR and page keyboard with a simulated provider and offline HUD."""

import asyncio
import json

import httpx
import pytest

from cloud_nte.core.config import Settings
from cloud_nte.game.agent.model import AgentError, Provider, Request
from cloud_nte.game.agent.perception import Observer
from cloud_nte.game.agent.runtime import run_loop
from cloud_nte.game.common.visual import VisualGame
from cloud_nte.game.inspection.viewer import InspectionViewer
from cloud_nte.orchestration.tasks import TaskContext
from cloud_nte.runtime.browser import BrowserSession
from scripts.probe_game_agent import load_dialogue, load_fixture


@pytest.mark.browser
async def test_local_agent_panel_and_real_key_delivery(tmp_path):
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
        viewer = InspectionViewer(browser, tmp_path, control=True, open_window=False)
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
            await page.get_by_text("offline · model.invalid").wait_for(timeout=5000)
            await page.wait_for_function("picture.naturalWidth === 960")
            assert "private-key" not in await page.content()
            await page.get_by_role("button", name="只建议一步").click()
            await page.get_by_role("button", name="停止 Agent").wait_for(timeout=5000)
            assert not control.agent_request.execute
            await page.get_by_role("button", name="停止 Agent").click()
            await page.get_by_role("button", name="执行本轮").click()
            await page.get_by_role("button", name="停止 Agent").wait_for(timeout=5000)
            assert control.agent_request.execute
            async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as client:
                task = control.start_step(
                    run_loop(
                        Observer(game),
                        client,
                        control.agent_provider,
                        control.agent_request,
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
