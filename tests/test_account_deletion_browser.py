"""Exercise the built dashboard against a temporary database with the scheduler disabled."""

import asyncio
import socket

import pytest
import uvicorn
from playwright.async_api import async_playwright, expect
from sqlalchemy import select

from cloud_nte.core.config import Settings
from cloud_nte.core.models import Account, RoutinePlan, Run, RunEvent, Schedule
from cloud_nte.web.api import create_app


@pytest.mark.browser
async def test_delete_from_account_settings(settings):
    desktop = Settings()
    if not desktop.chrome_path.exists() or not (desktop.frontend_dir / "index.html").is_file():
        pytest.skip("Prepare pinned Chrome and build the WebUI")
    settings.frontend_dir = desktop.frontend_dir
    settings.runtime_dir = desktop.runtime_dir
    settings.auth_enabled = False
    app = create_app(settings)
    server = uvicorn.Server(uvicorn.Config(app, log_level="error", access_log=False))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        origin = f"http://127.0.0.1:{sock.getsockname()[1]}"
        worker = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(10):
                while not server.started:
                    if worker.done():
                        await worker
                    await asyncio.sleep(.05)
            async with async_playwright() as playwright:
                browser = await playwright.chromium.launch(executable_path=str(desktop.chrome_path))
                page = await browser.new_page(viewport={"width": 1280, "height": 860})
                page.set_default_timeout(8000)
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                api = origin + "/api/v1"
                await page.goto(origin)
                await page.get_by_role("button", name="添加账号").click()
                await page.get_by_placeholder("例如：主账号").fill("临时甲")
                async with page.expect_response(
                    lambda r: r.url == api + "/accounts" and r.request.method == "POST"
                ) as created:
                    await page.get_by_role("button", name="保存账号", exact=True).click()
                key = (await (await created.value).json())["id"]
                await page.wait_for_url("**/#/plans")
                other = await page.request.post(api + "/accounts", data={"name": "临时乙"})
                assert other.ok
                profile = settings.data_dir / "profiles" / key
                profile.mkdir()
                (profile / "Cookies").write_bytes(b"fake")
                task = await page.request.post(api + "/runs", data={
                    "account_id": key, "task_id": "cloud_time",
                })
                run_id = (await task.json())["id"]
                shot = settings.data_dir / "artifacts" / (run_id + ".png")
                shot.write_bytes(b"fake")
                await page.goto(origin + "/?test#/workspace")
                card = page.locator(".account-card").filter(has_text="临时甲")
                await card.get_by_role("button", name="账号设置").click()
                delete = page.get_by_role("button", name="删除账号", exact=True)
                confirm = page.get_by_role("button", name="确认删除")
                await delete.click()
                await expect(page.locator(".n-dialog")).to_contain_text("不影响游戏内数据")
                await page.get_by_role("button", name="取消", exact=True).click()
                await expect(confirm).to_have_count(0)
                await delete.click()
                await confirm.click()
                await expect(page.get_by_text("请先停止或取消该账号的任务后再删除")).to_be_visible()
                assert profile.exists() and shot.exists()
                assert (await page.request.post(f"{api}/runs/{run_id}/cancel")).ok
                await page.evaluate("""() => {
                    window.badTitles = [];
                    new MutationObserver(() => {
                        for (const el of document.querySelectorAll('.n-dialog, .n-card-header__main')) {
                            if (el.getClientRects().length && /undefined|添加账号/.test(el.textContent))
                                window.badTitles.push(el.textContent);
                        }
                    }).observe(document.body, {childList:true, subtree:true, characterData:true});
                }""")
                await confirm.click()
                await expect(card).to_have_count(0)
                await expect(delete).to_have_count(0)
                await expect(page.locator(".account-card")).to_contain_text("临时乙")
                assert not profile.exists() and not shot.exists()
                await page.set_viewport_size({"width": 390, "height": 844})
                await page.get_by_role("button", name="账号设置").click()
                await delete.click()
                await confirm.click()
                await expect(page.get_by_text("添加第一个游戏账号")).to_be_visible()
                await expect(page.locator(".n-dialog, .n-modal")).to_have_count(0)
                assert await page.evaluate("window.badTitles") == []
                assert not errors
                assert not app.state.controller.workers
                with app.state.sessions() as db:
                    for model in (Account, RoutinePlan, Schedule, Run, RunEvent):
                        assert not db.scalar(select(model))
                await browser.close()
        finally:
            server.should_exit = True
            await worker
