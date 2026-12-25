"""Real WebUI tabs, owner auth, and a disposable console process with no game inputs."""

import asyncio
import re
import socket

import pytest
import uvicorn
from playwright.async_api import async_playwright

from cloud_nte.core.config import Settings
from cloud_nte.core.models import Account
from cloud_nte.web.api import create_app
from tests.test_web_inspection import local_console


@pytest.mark.browser
async def test_console_from_dashboard_separate_tab_and_stop(settings):
    desktop = Settings()
    if not desktop.chrome_path.exists() or not (desktop.frontend_dir / "index.html").is_file():
        pytest.skip("Prepare pinned Chrome and build the WebUI")
    settings.frontend_dir = desktop.frontend_dir
    app = create_app(settings)
    server = uvicorn.Server(uvicorn.Config(app, log_level="error", access_log=False))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        url = "http://127.0.0.1:" + str(sock.getsockname()[1])
        worker = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(12):
                while not server.started:
                    if worker.done():
                        await worker
                        pytest.fail("test server stopped")
                    await asyncio.sleep(0.04)
            app.state.controller.inspection.target = local_console
            async with async_playwright() as playwright:
                browser = await playwright.chromium.launch(executable_path=str(desktop.chrome_path))
                ctx = await browser.new_context(viewport={"width": 1280, "height": 800})
                ctx.set_default_timeout(8000)
                page = await ctx.new_page()
                await page.goto(url + "/console")
                await page.get_by_placeholder("输入口令或令牌").fill(
                    (settings.data_dir / "admin-token").read_text()
                )
                await page.get_by_role("button", name="登录进入").click()
                await page.get_by_role("link", name="前往工作台").wait_for()
                response = await ctx.request.post(
                    url + "/api/v1/accounts", data={"name": "本机测试", "expected_uid": "12001"}
                )
                assert response.ok
                account = (await response.json())["id"]
                await page.reload()
                await page.get_by_role("button", name="登录游戏账号").wait_for()
                with app.state.sessions.begin() as db:
                    db.get(Account, account).auth_status = "ready"
                await page.goto(url)
                async with ctx.expect_page() as popup:
                    await page.get_by_role("link", name="诊断", exact=True).click()
                launcher = await popup.value

                async def start_console():
                    await launcher.get_by_role("button", name="启动诊断").click()
                    # The manager spawns a fresh Python process before the
                    # launcher receives its URL. Allow for emulated amd64 startup
                    # without weakening the normal 8s timeout for UI actions.
                    await launcher.wait_for_url(re.compile(r".*/c/[^/]+/$"), timeout=30000)

                await launcher.get_by_role("button", name="启动诊断").wait_for()
                assert await launcher.get_by_label("游戏账号").input_value() == account
                assert await launcher.get_by_role("radio", name="不限时").is_checked()
                assert app.state.controller.inspection.active is None
                assert not await launcher.locator(".profile-fold").evaluate("el => el.open")
                await launcher.locator(".profile-fold > summary").click()
                await launcher.get_by_role("button", name="模型配置").click()
                await launcher.get_by_label("服务商").select_option(label="自定义")
                await launcher.get_by_label("Base URL").fill("https://gateway.invalid/v1")
                await launcher.get_by_label("API Key").fill("fake-local-test-key")
                await launcher.get_by_label("模型 ID", exact=True).fill("flash")
                await launcher.get_by_label("档案名称").fill("原配置")
                await launcher.get_by_role("button", name="保存并选用").click()
                await launcher.locator(".description", has_text="flash").wait_for()
                picker = launcher.get_by_label("当前模型档案")
                original = await picker.input_value()
                assert original and "fake-local-test-key" not in await launcher.content()
                await launcher.get_by_role("button", name="模型配置").click()
                await launcher.get_by_label("模型 ID", exact=True).fill("group/deepseek")
                await launcher.get_by_role("button", name="另存并选用").click()
                await launcher.locator(".description", has_text="group/deepseek").wait_for()
                saved = await picker.input_value()
                assert saved and saved != original
                await picker.select_option(original)
                await launcher.locator(".description", has_text="flash").wait_for()
                plan_picker = launcher.get_by_label("规划模型档案")
                assert await plan_picker.count() == 0
                toggle = launcher.get_by_role("button", name="显示规划模型设置")
                await launcher.set_viewport_size({"width": 320, "height": 750})
                assert await toggle.locator("svg").is_visible()
                await toggle.click()
                assert await toggle.locator("svg").is_visible()
                await launcher.set_viewport_size({"width": 1280, "height": 800})
                assert await plan_picker.input_value() == ""
                await launcher.get_by_role("button", name="规划配置").click()
                assert await launcher.get_by_label("API Key").input_value() == ""
                assert await launcher.get_by_label("推理强度").input_value() == "high"
                await launcher.get_by_label("档案名称").fill("监督测试")
                await launcher.get_by_role("button", name="保存并选用").click()
                await launcher.locator(".description", has_text="规划会额外发送").wait_for()
                planner = await plan_picker.input_value()
                assert planner and planner not in (original, saved)
                assert await picker.input_value() == original
                assert app.state.controller.inspection.active is None
                for width in (1440, 1024, 768, 720, 375, 320):
                    await launcher.set_viewport_size({"width": width, "height": 750})
                    assert await launcher.evaluate("document.body.scrollWidth <= innerWidth")
                    bounds = await launcher.get_by_role("region", name="云诊断台").bounding_box()
                    assert abs(2 * bounds["x"] + bounds["width"] - width) < 2
                    assert await launcher.locator(".durations label").evaluate_all(
                        "labels => labels.every(el => el.scrollWidth <= el.clientWidth)"
                    )
                await launcher.get_by_role("radio", name="15 分钟").check()
                await launcher.get_by_text("到时自动退出游戏", exact=False).wait_for()
                await start_console()
                drawer = launcher.get_by_role("button", name="抽屉", exact=True)
                assert await drawer.get_attribute("aria-expanded") == "false"
                await drawer.click()
                await launcher.locator(".advanced-fold > summary").click()
                await launcher.get_by_label("工具模式").select_option("classic")
                await launcher.get_by_text("flash · gateway.invalid").wait_for()
                await picker.select_option(saved)
                await launcher.get_by_text("group/deepseek · gateway.invalid").wait_for()
                assert await plan_picker.input_value() == planner
                await plan_picker.select_option("")
                await launcher.get_by_text("已关闭 Planner").wait_for()
                assert await picker.input_value() == saved
                await plan_picker.wait_for(state="detached")
                await launcher.set_viewport_size({"width": 375, "height": 812})
                assert await toggle.locator("svg").is_visible()
                await toggle.click()
                await launcher.set_viewport_size({"width": 1280, "height": 800})
                await plan_picker.select_option(planner)
                await launcher.get_by_text("双模型可能分别计费").wait_for()
                await launcher.get_by_role("link", name="工作台").wait_for()
                await launcher.locator(".timer-pill", has_text="剩余").wait_for()
                await page.get_by_role("button", name="结束诊断").wait_for()
                assert await page.get_by_role("button", name="运行", exact=True).is_disabled()
                check = await ctx.request.get(url + "/api/v1/inspection")
                first = await check.json()
                assert first["phase"] == "ready"
                # Reopen the page, without creating another child or reentering credentials.
                await launcher.goto(url + "/console")
                await launcher.wait_for_url(url + first["console_url"])
                await launcher.get_by_role("link", name="工作台").wait_for()
                page.on("dialog", lambda d: d.accept())
                await page.get_by_role("button", name="结束诊断").click()
                await launcher.wait_for_url(url + "/console")
                await launcher.get_by_role("button", name="启动诊断").wait_for()
                assert app.state.controller.inspection.active is None
                assert await launcher.get_by_role("radio", name="不限时").is_checked()
                await start_console()
                await launcher.locator(".timer-pill", has_text="不限时").wait_for()
                await page.get_by_text("会话不限时", exact=False).wait_for()
                check = await ctx.request.get(url + "/api/v1/inspection")
                assert (await check.json())["expires_at"] is None
                await page.get_by_role("button", name="结束诊断").click()
                await launcher.wait_for_url(url + "/console")
                await browser.close()
        finally:
            server.should_exit = True
            await worker
