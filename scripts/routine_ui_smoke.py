"""Verify routine forms on desktop/touch against a separate local test controller."""

import asyncio
import json
import uuid
from pathlib import Path

from playwright.async_api import async_playwright

from cloud_nte.config import Settings


async def main():
    output = Path("build/routine-ui-smoke")
    output.mkdir(parents=True, exist_ok=True)
    token = Path("build/routine-ui-data/admin-token").read_text().strip()
    async with async_playwright() as p:
        browser = await p.chromium.launch(
            executable_path=str(Settings().chrome_path), headless=True
        )
        page = await browser.new_page(
            viewport={"width": 1440, "height": 1000}, base_url="http://127.0.0.1:8768"
        )
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        await page.goto("http://127.0.0.1:8768")
        await page.get_by_placeholder("输入 admin-token 文件中的口令").fill(token)
        await page.get_by_role("button", name="进入控制台").click()
        await page.get_by_role("heading", name="运行总览", exact=True).wait_for()
        account_name = "日常界面验收 " + uuid.uuid4().hex[:6]
        response = await page.request.post("/api/v1/accounts", data={"name": account_name})
        assert response.ok
        account = await response.json()
        await page.reload()
        await page.get_by_role("button", name="日常与体力", exact=False).click()
        await page.get_by_role("heading", name="日常步骤与顺序").wait_for()
        await page.locator(".routine-bar .n-base-selection").click()
        await page.get_by_text(account_name, exact=True).last.click()
        await page.get_by_role("heading", name="日常步骤与顺序").wait_for()
        await page.get_by_role("button", name="一周材料轮换", exact=False).click()
        await page.get_by_text("方案已应用，定时计划不会自动启用").wait_for()
        stored = await (await page.request.get(f"/api/v1/accounts/{account['id']}/routine")).json()
        assert stored["prefer_game_cultivation"] and len(stored["weekday_targets"]) == 7
        assert await (await page.request.get("/api/v1/schedules")).json() == []
        await page.screenshot(path=str(output / "routine-desktop.png"), full_page=True)
        # Changing a field marks the config dirty and disables run/preset until saved.
        await page.get_by_text("战斗动作与超时", exact=True).click()
        await page.get_by_placeholder("填写游戏内关卡名称").fill("界面测试关卡")
        assert await page.get_by_role("button", name="运行日常", exact=True).is_disabled()
        await page.get_by_role("button", name="保存配置", exact=True).last.click()
        await page.get_by_text("账号日常配置已保存").wait_for()
        await page.set_viewport_size({"width": 390, "height": 844})
        await page.screenshot(path=str(output / "routine-mobile.png"), full_page=True)
        assert await page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        # Synthetic API responses exercise the failure report without creating a
        # game run or altering real account data. A confirmed claim must remain
        # visible even when the subsequent exit failed and no plan exists.
        fixture_id = "ui-reward-fixture"
        fixture = {
            "id": fixture_id,
            "account_id": account["id"],
            "task_id": "weekly_boss",
            "status": "failed",
            "source": "manual",
            "created_at": 1794676843,
            "result": {
                "code": "domain_exit_unconfirmed",
                "details": {
                    "claims": [
                        {"target_name": "界面测试周本", "cost": 60, "before": 100, "after": 40}
                    ],
                    "stamina_spent": 60,
                },
            },
        }
        await page.route("**/api/v1/runs", lambda route: route.fulfill(json=[fixture]))
        await page.route(
            f"**/api/v1/runs/{fixture_id}/events", lambda route: route.fulfill(json=[])
        )
        await page.route(
            f"**/api/v1/runs/{fixture_id}/stream", lambda route: route.fulfill(status=204)
        )
        await page.reload()
        await page.get_by_role("button", name="详情", exact=True).click()
        await page.get_by_text("已确认消耗 60 体力", exact=True).wait_for()
        await page.get_by_role("cell", name="100 → 40", exact=True).wait_for()
        await page.wait_for_timeout(
            400
        )  # Let the modal's entrance transition finish for visual QA.
        await page.screenshot(path=str(output / "partial-reward-mobile.png"))
        assert await page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        await page.set_viewport_size({"width": 1440, "height": 1000})
        await page.screenshot(path=str(output / "partial-reward-desktop.png"))
        assert not errors, errors
        await page.request.delete(f"/api/v1/accounts/{account['id']}")
        await browser.close()
        print(
            json.dumps(
                {
                    "routine_saved": True,
                    "weekday_preset": True,
                    "schedule_not_enabled": True,
                    "mobile_overflow": False,
                    "partial_reward_visible": True,
                    "errors": errors,
                }
            )
        )


if __name__ == "__main__":
    asyncio.run(main())
