"""Exercise the built WebUI against a local cloud-nte-docs downloads directory."""

import argparse
import json
import re
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import urlsplit

import httpx
from fastapi.testclient import TestClient
from playwright.sync_api import expect, sync_playwright

from cloud_nte.core import remote_catalog
from cloud_nte.core.config import Settings
from cloud_nte.planning.plans import PlanInput, module_config
from cloud_nte.web.api import create_app
from cloud_nte.web.player_catalog import builtin_presets


def check(downloads, screenshots=None):
    presets = json.loads((downloads / "presets.json").read_bytes())["presets"]
    assert "presets" not in json.loads((downloads / "manifest.json").read_bytes())["files"]
    assert presets == [p.model_dump(exclude_unset=True) for p in builtin_presets()]
    requested = []

    def site(request):
        path = request.url.path.rsplit("/", 1)[-1]
        assert str(request.url) == remote_catalog.DEFAULT_SOURCES[0]["url"] + "downloads/" + path
        requested.append(path)
        return httpx.Response(200, content=(downloads / path).read_bytes())

    def offline_client(_settings):
        return httpx.Client(transport=httpx.MockTransport(site))

    with TemporaryDirectory() as folder, patch.object(remote_catalog, "_client", offline_client):
        settings = Settings(data_dir=folder, scheduler_enabled=False, auth_enabled=False)
        with TestClient(create_app(settings)) as client, sync_playwright() as playwright:
            account = client.post("/api/v1/accounts", json={"name": "离线预设验收"}).json()
            week = f"/api/v1/accounts/{account['id']}/week-plan"
            original = client.get(week).json()
            assert client.get("/api/v1/modules").json()["defaults"]["volleyball"]["mode"] == "weekly"
            original["module_defaults"]["volleyball"]["volleyball"].update(
                mode="challenge", weekly_matches=2, players=["a" * 20, "b" * 20]
            )
            draft = {k: original[k] for k in ("revision", "timezone", "module_defaults", "slots")}
            saved = client.put(week, json=draft)
            assert saved.is_success, saved.text
            defaults = saved.json()["module_defaults"]
            catalog = "/api/v1/settings/remote-catalog"
            browser = playwright.chromium.launch(executable_path=settings.chrome_path)
            page = browser.new_page(viewport={"width": 1340, "height": 900}, service_workers="block")
            page.set_default_timeout(8000)
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))

            def serve(route):
                req = route.request
                url = urlsplit(req.url)
                if url.netloc != "offline.invalid" or (
                    req.method != "GET" and url.path not in {catalog, catalog + "/sync", week}
                ):
                    errors.append((req.method, url.path))
                    route.abort()
                    return
                if url.path == "/api/v1/system/update":
                    route.fulfill(json={"has_update": False})
                    return
                res = client.request(req.method, url.path + ("?" + url.query if url.query else ""),
                                     content=req.post_data, headers={"Content-Type": "application/json"})
                if res.is_error:
                    errors.append((url.path, res.status_code))
                route.fulfill(status=res.status_code, body=res.content, content_type=res.headers["content-type"])

            def button(name):
                return page.get_by_role("button", name=name, exact=True)

            def save():
                with page.expect_response(lambda r: r.request.method == "PUT" and r.url.endswith(week)) as response:
                    button("保存周计划").click()
                assert response.value.ok, response.value.text()
                expect(page.locator(".week-save-bar")).to_have_count(0)
                current = client.get(week).json()
                assert current["module_defaults"] == defaults
                return current["slots"]

            def screenshot(name):
                if screenshots:
                    screenshots.mkdir(parents=True, exist_ok=True)
                    expect(page.locator(".n-message")).to_have_count(0)
                    page.screenshot(path=screenshots / f"{name}.png", animations="disabled")

            page.route("**/*", serve)
            page.goto("http://offline.invalid/#/plans")
            choices = page.get_by_role("group", name="选择预设")
            preview = page.locator(".picker .preview")
            league = "周常联赛 · 打完本周赛程"

            free, full = "零氪 / 免费时长", "98 元畅玩卡 · 全清"

            def check_estimates(source):
                for mobile in (False, True):
                    if mobile:
                        page.set_viewport_size({"width": 390, "height": 844})
                    label = preview.locator(".mobile-audience") if mobile else choices.locator('[aria-pressed="true"] small')
                    for name, pc, nas in [(free, "109.1", "148.1"), (full, "237.1", "298.1")]:
                        choices.get_by_text(name, exact=True).click()
                        expect(label).to_be_visible()
                        expect(label).to_contain_text(f"PC {pc} 分钟 NAS {nas} 分钟")
                        expect(preview.locator("li b")).to_contain_text(["云游戏检查", "自动领兑换码", "领取邮件"])
                        expect(preview).to_contain_text("本轮体力预算 240")
                        expect(preview).to_contain_text(league)
                        screenshot(f"{source}-{pc}" + ("-mobile" if mobile else ""))
                page.set_viewport_size({"width": 1340, "height": 900})

            button("套用推荐预设").click()
            expect(choices.locator("button")).to_have_count(3)
            expect(page.locator(".source")).to_contain_text("内置方案")
            screenshot("builtin")
            check_estimates("builtin")
            preview.get_by_text("周日", exact=True).click()
            expect(preview).to_contain_text("抢钱队自动用锤")
            button("取消").click()
            expect(choices).to_have_count(0)
            button("系统设置").click()
            page.get_by_role("tab", name=re.compile("在线资源")).click()
            with page.expect_response("**/api/v1/settings/remote-catalog/sync") as response:
                button("保存并立即同步").click()
            result = response.value.json()
            assert result["ok"] and result["presets_count"] == len(presets), result
            assert requested.count("presets.json") == 1 and requested[-1] == "presets.json"
            view = client.get("/api/v1/catalog/presets").json()
            assert view["status"]["source"] == "remote"
            button("执行计划").click()
            button("套用推荐预设").click()
            expect(page.locator(".source")).to_contain_text("已同步")
            check_estimates("synced")
            button("取消").click()
            expect(choices).to_have_count(0)

            def daily(day, *, pass_holder):
                kinds = ["cloud_check", "redeem", "mail", "stamina", "coffee", "furniture"]
                if not pass_holder and day == 7:
                    kinds.append("pearls")
                kinds.append("courier")
                if day == 7:
                    kinds.append("city_vitality")
                if pass_holder:
                    if day in (3, 6):
                        kinds.append("pearls")
                    kinds.extend(["gifts", "overworld_v2"])
                elif day == 1:
                    kinds.append("volleyball")
                modules = [{"kind": kind} for kind in kinds + ["activity_rewards"]]
                modules[3]["params"] = {
                    "stamina_budget": 240, "auto_weekly_first": day == 1,
                    "prefer_game_cultivation": day != 1,
                }
                return modules

            expected = {
                free: {day: [daily(day, pass_holder=False)] for day in range(1, 8)},
                full: {day: [daily(day, pass_holder=True)] for day in range(1, 8)},
                "都市活力 1-1 速刷": {6: [[{"kind": "city_vitality"}]]},
            }
            expected[full][1].append([{"kind": "volleyball"}])
            definitions = {m["kind"]: m["name"] for m in client.get("/api/v1/modules").json()["modules"]}
            composer = page.locator(".run-composer")
            bulk = page.locator(".week-remove-modal")
            for name, by_day in expected.items():
                weekly = len(by_day) == 7
                button("套用推荐预设").click()
                expect(choices.locator("button")).to_have_count(3)
                choices.get_by_text(name, exact=True).click()
                for day, groups in sorted(by_day.items()):
                    if weekly:
                        preview.locator(".preview-days button").nth(day - 1).click()
                    names = [definitions[m["kind"]] for group in groups for m in group]
                    expect(preview.locator("li b")).to_have_text(names)
                    if any(m["kind"] == "volleyball" for group in groups for m in group):
                        expect(preview).to_contain_text(league)
                        preview.get_by_text(league).scroll_into_view_if_needed()
                        screenshot("league-free" if name == free else "league-full")
                    if name == full and day in (3, 6):
                        expect(preview.locator("li b")).not_to_contain_text([definitions["auction"]])
                        preview.get_by_text(definitions["pearls"], exact=True).scroll_into_view_if_needed()
                        if day == 3:
                            screenshot("pass-showcase")
                if not weekly:
                    expect(preview).to_contain_text("未开启自动营业")
                button("追加到周计划草稿").click()
                expect(choices).to_have_count(0)
                assert not client.get(week).json()["slots"]
                button("套用推荐预设").click()
                choices.get_by_text(name, exact=True).click()
                expect(button("追加到周计划草稿")).to_be_disabled()
                button("取消").click()
                slots = save()
                assert len(slots) == sum(len(groups) for groups in by_day.values())
                for slot in slots:
                    assert slot["enabled"] and not slot["automatic"] and slot["time"] is None
                    modules = by_day[slot["weekday"]].pop(0)
                    assert [m["kind"] for m in slot["modules"]] == [m["kind"] for m in modules]
                    for src, dst in zip(modules, slot["modules"], strict=True):
                        assert src.get("params", {}).items() <= dst["params"].items()
                        if weekly and src["kind"] == "city_vitality":
                            city = dst["params"]["city"]
                            assert city["stage_name"] == "1-1" and city["afk_build_ready"] and city["use_hammer"]
                            assert city["max_rounds"] == 10 and city["max_minutes"] == 30
                        if src["kind"] == "volleyball":
                            expected_league = {**defaults["volleyball"]["volleyball"],
                                               "mode": "weekly", "weekly_matches": None}
                            assert dst["params"]["volleyball"] == expected_league
                            plan = PlanInput.model_validate({
                                "name": slot["name"], "defaults": slot["defaults"], "modules": [dst],
                            })
                            actual = module_config(plan.defaults, plan.modules[0]).volleyball.model_dump()
                            assert actual == expected_league
                assert not any(by_day.values())
                page.reload()
                if weekly:
                    page.locator(".week-strip button").first.click()
                    expect(page.locator(".week-workspace")).to_contain_text(league)
                    button("套用推荐预设").click()
                    expect(page.get_by_label("追加到当前草稿")).to_be_checked()
                    choices.get_by_text(full if name == free else free, exact=True).click()
                    expect(button("追加到周计划草稿")).to_be_disabled()
                    page.get_by_label("替换当前账号整周草稿").check()
                    expect(preview).to_contain_text("替换为 8" if name == free else "替换为 7")
                    button("替换整周草稿").click()
                    expect(page.locator(".week-save-bar")).to_be_visible()
                    assert client.get(week).json()["slots"] == slots
                    page.reload()
                    expect(page.locator(".week-save-bar")).to_have_count(0)
                button("运行任务").click()
                composer.get_by_role("button", name="套用推荐预设").click()
                choices.get_by_text(name, exact=True).click()
                if weekly:
                    preview.get_by_text("周日", exact=True).click()
                    preview.locator(".target .n-base-selection").click()
                    page.get_by_text("沿用游戏内培养目标", exact=True).click()
                    expect(preview).to_contain_text("培养优先")
                count = preview.locator("li").count()
                button("填入临时清单").click()
                expect(composer.locator(".compose-list li")).to_have_count(count)
                if weekly:
                    expect(composer.locator(".compose-list")).to_contain_text("培养优先")
                composer.get_by_role("button", name="取消", exact=True).click()
                expect(composer).to_have_count(0)
                assert client.get(week).json()["slots"] == slots

                if name == full:
                    page.set_viewport_size({"width": 390, "height": 844})
                    button("批量删除时段").click()
                    rows = bulk.locator(".rows .n-checkbox")
                    bulk.get_by_text(re.compile("全选一周")).click()
                    rows.first.click()  # Keep Monday's daily slot, remove its second slot.
                    button("核对选择").click()
                    expect(rows).to_have_count(7)
                    expect(bulk).not_to_contain_text("第 1 段")
                    button("返回调整").click()
                    rows.nth(2).click()  # Keep Tuesday too.
                    expect(bulk.locator(".impact")).to_contain_text("周一、周三、周四、周五、周六、周日")
                    button("取消").click()
                    expect(page.locator(".week-save-bar")).to_have_count(0)
                    button("批量删除时段").click()
                    rows.nth(1).click()
                    rows.last.click()
                    button("核对选择").click()
                    expect(bulk.locator(".impact")).to_contain_text("周一、周日 · 将删除 2 个时段")
                    screenshot("remove-two")
                    button("确认删除").click()
                    expect(page.locator(".week-strip small").last).to_have_text("休息")
                    button("撤销批量删除").click()
                    expect(page.locator(".week-save-bar")).to_have_count(0)
                    assert client.get(week).json()["slots"] == slots
                    page.set_viewport_size({"width": 1340, "height": 900})

                button("批量删除时段").click()
                bulk.get_by_text(re.compile("全选一周")).click()
                if name == full:
                    expect(bulk.locator(".impact")).to_contain_text("将删除 8 个时段")
                    screenshot("select-week")
                button("核对选择").click()
                expect(bulk.locator(".rows .n-checkbox")).to_have_count(len(slots))
                expect(bulk).to_contain_text("删除后整周为空")
                if name == full:
                    screenshot("remove-week")
                button("确认删除").click()
                expect(bulk).to_have_count(0)
                assert client.get(week).json()["slots"] == slots
                assert save() == []
                page.reload()
                expect(button("批量删除时段")).to_be_disabled()
                expect(page.locator(".week-strip small")).to_have_text(["休息"] * 7)
                print(name, len(slots), "manual slots, preview, reload, one-off draft and removal")
            assert not errors, errors
            assert not client.get("/api/v1/runs/active").json()
            browser.close()
            print(view["status"], requested, len(presets), "fragments, no runs")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("downloads", type=Path)
    parser.add_argument("--screenshots", type=Path)
    args = parser.parse_args()
    check(args.downloads, args.screenshots)
