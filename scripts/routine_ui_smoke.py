"""Verify routine forms on desktop/touch against a separate local test controller."""

import argparse
import asyncio
import base64
import json
import uuid
from io import BytesIO
from pathlib import Path

from management_auth import sign_in_page
from PIL import Image
from playwright.async_api import async_playwright, expect

from cloud_nte.config import Settings


async def main(data_dir):
    output = Path("build/routine-ui-smoke")
    output.mkdir(parents=True, exist_ok=True)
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
        await sign_in_page(page, data_dir)
        await page.get_by_role("heading", name="运行总览", exact=True).wait_for()
        account_name = "日常界面验收 " + uuid.uuid4().hex[:6]
        response = await page.request.post("/api/v1/accounts", data={"name": account_name})
        assert response.ok
        account = await response.json()
        await page.reload()
        await page.get_by_role("button", name="日常设置", exact=False).click()
        await page.get_by_role("heading", name="日常任务").wait_for()
        await page.locator(".routine-bar .n-base-selection").click()
        await page.get_by_text(account_name, exact=True).last.click()
        await page.get_by_role("heading", name="日常任务").wait_for()
        await page.get_by_text("快速应用方案", exact=True).click()
        await page.get_by_role("button", name="一周材料轮换", exact=False).click()
        await page.get_by_text("方案已应用，定时计划不会自动启用").wait_for()
        stored = await (await page.request.get(f"/api/v1/accounts/{account['id']}/routine")).json()
        assert stored["prefer_game_cultivation"] and len(stored["weekday_targets"]) == 7
        assert stored["unavailable_target_policy"] == "configured_fallback"
        assert await (await page.request.get("/api/v1/schedules")).json() == []
        await page.screenshot(path=str(output / "routine-desktop.png"), full_page=True)
        # Dirty edits can be saved and run together; no cloud task is launched here.
        await page.get_by_text("自动排轴、闪避与复活", exact=True).click()
        assert not await page.locator(".profiles").is_visible()
        await page.get_by_text("高级调整（通常无需修改）", exact=True).click()
        await page.locator("label").filter(has_text="节奏闪避间隔（秒）").locator("input").fill("4")
        await (
            page.locator("label")
            .filter(has_text="低血量换人比例（0–1）")
            .locator("input")
            .fill("0.4")
        )
        await page.locator("summary").filter(has_text="店长特供 · 都市活力").click()
        await page.get_by_placeholder("1-1", exact=True).fill("1-1 新品练习 I")
        await page.get_by_text("按星期安排与更多设置", exact=True).click()
        await (
            page.locator("label")
            .filter(has_text="目标未解锁或不可用时")
            .locator(".n-base-selection")
            .click()
        )
        await page.get_by_text("仅跳过，在当前计划内继续", exact=True).last.click()
        await page.locator("summary").filter(has_text="异象巡礼周本").click()
        await page.locator("label").filter(has_text="挑战方式").locator(".n-base-selection").click()
        await page.get_by_text("匹配挑战", exact=True).last.click()
        await (
            page.locator("label").filter(has_text="匹配最长等待（秒）").locator("input").fill("45")
        )
        assert await page.get_by_role("button", name="保存并运行日常", exact=True).is_enabled()
        await page.get_by_role("button", name="保存配置", exact=True).last.click()
        await page.get_by_text("账号日常配置已保存").wait_for()
        await page.set_viewport_size({"width": 390, "height": 844})
        combat = await (await page.request.get(f"/api/v1/accounts/{account['id']}/routine")).json()
        assert combat["combat"]["mode"] == "automatic"
        assert combat["combat"]["dodge_interval_seconds"] == 4
        assert combat["combat"]["switch_health_ratio"] == 0.4
        assert combat["combat"]["revive_by_teleport"] is True
        assert combat["unavailable_target_policy"] == "skip"
        assert combat["weekly"]["mode"] == "matchmaking"
        assert combat["weekly"]["matchmaking_timeout_seconds"] == 45
        await (
            page.locator("section")
            .filter(has=page.get_by_role("heading", name="周本安排", exact=True))
            .screenshot(path=str(output / "weekly-mobile.png"))
        )
        await (
            page.locator("section")
            .filter(has=page.locator("summary").filter(has_text="自动排轴、闪避与复活"))
            .screenshot(path=str(output / "combat-mobile.png"))
        )
        await page.screenshot(path=str(output / "routine-mobile.png"), full_page=True)
        assert await page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        await page.get_by_text("队伍适配与角色档案", exact=True).click()
        pack = {
            "version": "ui-future-role",
            "profiles": [
                {
                    "character": "未来角色",
                    "role": "main_dps",
                    "skill_order": ["q", "e"],
                    "burst_seconds": 10,
                }
            ],
        }
        await page.locator('.profiles input[type="file"]').set_input_files(
            {
                "name": "future-role.json",
                "mimeType": "application/json",
                "buffer": json.dumps(pack, ensure_ascii=False).encode("utf-8"),
            }
        )
        await page.get_by_text("档案已载入，请检查并保存账号配置", exact=True).wait_for()
        await (
            page.locator(".profile-card label")
            .filter(has_text="普通驻场（秒）")
            .locator("input")
            .fill("2.5")
        )
        async with page.expect_response(
            lambda r: (
                r.request.method == "PUT" and r.url.endswith(f"/accounts/{account['id']}/routine")
            )
        ):
            await page.get_by_role("button", name="保存配置", exact=True).last.click()
        stored = await (await page.request.get(f"/api/v1/accounts/{account['id']}/routine")).json()
        profile = stored["combat"]["character_profiles"]["profiles"][0]
        assert profile["character"] == "未来角色" and profile["skill_order"] == ["q", "e"]
        assert profile["field_seconds"] == 2.5 and profile["burst_seconds"] == 10
        async with page.expect_download() as download:
            await page.get_by_role("button", name="导出 JSON", exact=True).click()
        downloaded = await download.value
        assert (
            json.loads(Path(await downloaded.path()).read_text(encoding="utf-8"))["profiles"][0]
            == profile
        )
        await page.locator(".profile-toolbar .n-base-selection").click()
        await page.get_by_text("黑羽", exact=True).last.click()
        await page.get_by_role("button", name="添加账号策略", exact=True).click()
        assert await page.locator(".profile-card").count() == 2
        async with page.expect_response(
            lambda r: (
                r.request.method == "PUT" and r.url.endswith(f"/accounts/{account['id']}/routine")
            )
        ):
            await page.get_by_role("button", name="保存配置", exact=True).last.click()
        stored = await (await page.request.get(f"/api/v1/accounts/{account['id']}/routine")).json()
        assert [p["character"] for p in stored["combat"]["character_profiles"]["profiles"]] == [
            "未来角色",
            "黑羽",
        ]
        await page.locator(".n-message").first.wait_for(state="hidden")
        await page.locator(".profiles").screenshot(path=str(output / "combat-profiles-mobile.png"))
        assert await page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        # Capture is mocked; selection is persisted through the real routine API.
        # The gift task must never be launched for this synthetic account.
        image_buffer = BytesIO()
        Image.new("RGB", (96, 96), color=(80, 140, 100)).save(image_buffer, format="PNG")
        icon = base64.b64encode(image_buffer.getvalue()).decode()
        gift_run = {
            "id": "gift-ui-fixture",
            "account_id": account["id"],
            "task_id": "gift_inventory",
            "status": "succeeded",
            "result": {
                "character": "界面测试角色",
                "affection_level": 9,
                "gifts": [
                    {
                        "slot": index,
                        "quantity": 8,
                        "special": index == 0,
                        "template_png": icon,
                        "daily_remaining": 5,
                        "character_remaining": 3,
                    }
                    for index in range(10)
                ],
            },
        }
        await page.route(
            "**/api/v1/runs",
            lambda route: route.fulfill(
                json={**gift_run, "status": "queued", "result": None}
                if route.request.method == "POST"
                else []
            ),
        )
        await page.route(
            "**/api/v1/runs/gift-ui-fixture", lambda route: route.fulfill(json=gift_run)
        )
        await page.locator("summary").filter(has_text="羁遇赠礼").click()
        await page.get_by_text("等待与异常处理", exact=True).click()
        await page.get_by_role("button", name="添加赠礼", exact=False).click()
        await page.get_by_placeholder("游戏内角色名称", exact=True).fill("界面测试角色")
        await page.locator(".gift-row .n-input-number input").first.fill("2")
        await page.locator(".gift-row .n-input-number input").last.fill("5")
        await (
            page.locator("label").filter(has_text="收菜单次等待（秒）").locator("input").fill("45")
        )
        await page.get_by_role("button", name="保存配置", exact=True).last.click()
        await expect(page.get_by_role("button", name="保存配置", exact=True).first).to_be_disabled()
        stored = await (await page.request.get(f"/api/v1/accounts/{account['id']}/routine")).json()
        assert stored["coffee_wait_seconds"] == 45
        assert stored["gifts"][0]["selection"] == "liked_normal"
        assert stored["gifts"][0]["count"] == 2
        assert stored["gifts"][0]["inventory_reserve"] == 5
        assert stored["gifts"][0]["prefer_batch"] is True
        await page.get_by_role("checkbox", name="多份时优先批量赠送").uncheck()
        await page.get_by_role("button", name="保存配置", exact=True).last.click()
        await expect(page.get_by_role("button", name="保存配置", exact=True).first).to_be_disabled()
        stored = await (await page.request.get(f"/api/v1/accounts/{account['id']}/routine")).json()
        assert stored["gifts"][0]["prefer_batch"] is False
        await page.locator(".gift-row").screenshot(path=str(output / "automatic-gift-mobile.png"))
        assert await page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        await page.locator(".gift-row .n-base-selection").click()
        await page.get_by_text("使用指定礼物", exact=True).last.click()
        await page.get_by_role("button", name="读取并选择礼物", exact=True).click()
        await page.get_by_role("button", name="开始读取", exact=True).click()
        await page.locator(".gift-options button").last.wait_for()
        assert await page.locator(".gift-options button").first.is_disabled()
        await page.screenshot(path=str(output / "gift-picker-mobile.png"))
        assert await page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        await page.locator(".gift-options button").last.click()
        async with page.expect_response(
            lambda response: (
                response.request.method == "PUT"
                and response.url.endswith(f"/accounts/{account['id']}/routine")
            )
        ) as saved_response:
            await page.get_by_role("button", name="保存配置", exact=True).last.click()
        assert (await saved_response.value).ok
        stored = await (await page.request.get(f"/api/v1/accounts/{account['id']}/routine")).json()
        assert stored["gifts"][0]["template_png"] == icon
        assert stored["gifts"][0]["character"] == "界面测试角色"
        await page.unroute("**/api/v1/runs")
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
                    "unavailable_targets": [
                        {"target_name": "未解锁测试周本", "reason": "传送点尚未解锁"}
                    ],
                    "fallbacks": [
                        {"from": "cultivation", "to": "weekly", "reason": "剩余目标均已确认不可用"}
                    ],
                    "combat": {
                        "mode": "automatic",
                        "attack_clicks": 95,
                        "skill_inputs": 8,
                        "cooldown_transitions": 7,
                        "switches_confirmed": 4,
                        "dodges": 6,
                        "performance": {
                            "hud_hz": 9.5,
                            "capture_ms": {"p95": 32},
                            "hud_to_input_ms": {"p95": 120},
                            "ocr_calls": 10,
                            "process_tree_cpu_percent": 85,
                        },
                    },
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
        await page.get_by_text("本次战斗 · 战斗反馈", exact=True).wait_for()
        await page.get_by_text("9.5 次/秒", exact=True).wait_for()
        await page.get_by_text("未解锁测试周本", exact=True).wait_for()
        await page.get_by_text("培养计划 → 周本配置：剩余目标均已确认不可用", exact=True).wait_for()
        await page.get_by_role("cell", name="100 → 40", exact=True).wait_for()
        await page.wait_for_timeout(
            400
        )  # Let the modal's entrance transition finish for visual QA.
        await page.screenshot(path=str(output / "partial-reward-mobile.png"))
        assert await page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        await page.set_viewport_size({"width": 1440, "height": 1000})
        await page.screenshot(path=str(output / "partial-reward-desktop.png"))
        assert not errors, errors
        await browser.close()
        print(
            json.dumps(
                {
                    "routine_saved": True,
                    "weekday_preset": True,
                    "schedule_not_enabled": True,
                    "mobile_overflow": False,
                    "partial_reward_visible": True,
                    "gift_picker_saved": True,
                    "automatic_gift_settings_saved": True,
                    "coffee_wait_saved": True,
                    "matching_settings_saved": True,
                    "fallback_settings_saved": True,
                    "unavailable_report_visible": True,
                    "special_gift_disabled": True,
                    "errors": errors,
                }
            )
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-dir", type=Path, default=Path("build/routine-ui-data"))
    asyncio.run(main(parser.parse_args().data_dir))
