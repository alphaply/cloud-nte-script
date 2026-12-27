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
from cloud_nte.web.api import create_app
from cloud_nte.web.player_catalog import builtin_presets


def check(downloads):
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

            page.route("**/*", serve)
            page.goto("http://offline.invalid/#/workspace")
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
            for item in presets:
                button("套用推荐预设").click()
                choices = page.get_by_role("group", name="选择预设")
                expect(choices.locator("button")).to_have_count(len(presets))
                choices.get_by_text(item["name"], exact=True).click()
                expect(page.locator(".picker .preview li")).to_have_count(len(item["modules"]))
                if item["id"] == "city-vitality-fast":
                    expect(page.locator(".picker .preview")).to_contain_text("未开启自动营业")
                button("追加到周计划草稿").click()
                expect(choices).to_have_count(0)
            assert client.get(week).json()["slots"] == []
            with page.expect_response(lambda r: r.request.method == "PUT" and r.url.endswith(week)):
                button("保存周计划").click()
            slots = client.get(week).json()["slots"]
            expected = {(p["name"], d): p["modules"] for p in presets for d in p["weekdays"]}
            assert len(slots) == len(expected) == 25
            for slot in slots:
                assert slot["enabled"] and not slot["automatic"] and slot["time"] is None
                modules = expected.pop((slot["name"], slot["weekday"]))
                assert [m["kind"] for m in slot["modules"]] == [m["kind"] for m in modules]
                for src, dst in zip(modules, slot["modules"], strict=True):
                    assert src.get("params", {}).items() <= dst["params"].items()
            assert not expected
            composer = page.locator(".run-composer")
            for item in presets:
                button("运行任务").click()
                composer.get_by_role("button", name="套用推荐预设").click()
                choices.get_by_text(item["name"], exact=True).click()
                if item["id"] == "pass-daily":
                    page.locator(".picker .target .n-base-selection").click()
                    page.get_by_text("沿用游戏内培养目标", exact=True).click()
                    expect(page.locator(".picker .preview")).to_contain_text("培养优先")
                button("填入临时清单").click()
                expect(composer.locator(".compose-list li")).to_have_count(len(item["modules"]))
                if item["id"] == "pass-daily":
                    expect(composer.locator(".compose-list")).to_contain_text("培养优先")
                composer.get_by_role("button", name="取消", exact=True).click()
                expect(composer).to_have_count(0)
            assert client.get(week).json()["slots"] == slots
            assert not errors, errors
            assert not client.get("/api/v1/runs/active").json()
            browser.close()
            print(view["status"], requested, len(presets), "presets and temporary drafts,",
                  len(slots), "manual slots, no runs")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("downloads", type=Path)
    check(parser.parse_args().downloads)
