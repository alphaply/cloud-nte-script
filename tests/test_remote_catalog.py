import hashlib
import json
import threading
from pathlib import Path
from unittest.mock import Mock

import httpx
import pytest
from sqlalchemy import select

from cloud_nte.core import remote_catalog as catalog
from cloud_nte.core.models import AppPreference, RemoteRedeemCode
from tests.test_catalog_schema import CHARACTER, CODE, HEADER, manifest, synergies
from tests.test_sharing import share

SETTINGS = "/api/v1/settings/remote-catalog"
DEFAULTS = [
    {"label": "Netlify 主站", "url": "https://cloudnte.netlify.app/"},
    {"label": "GitHub Pages 备用站", "url": "https://alphaply.github.io/cloud-nte-docs/"},
]
RETIRED = "https://cnb.cool/alpha.ply/cloud-nte-docs/-/git/raw/docs-dist/"
SOURCES = [
    {"url": f"https://{host}.example.org/docs/", "label": host} for host in ("main", "backup")
]


def snapshot(profiles=None, codes=None, *, version=None):
    header = manifest()
    if version:
        header["version"] = version
    payloads = {}
    for key, field, body in (
        ("profiles_v2", "profiles", {**HEADER, "profiles": profiles or [CHARACTER]}),
        ("synergies", "reactions", synergies()),
        ("codes", "codes", {**HEADER, "codes": [CODE] if codes is None else codes}),
    ):
        data = (
            json.dumps({**body, "version": header["version"]}, ensure_ascii=False).encode() + b"\n"
        )
        entry = header["files"][key]
        entry.update(
            count=len(body[field]), bytes=len(data), sha256=hashlib.sha256(data).hexdigest()
        )
        payloads[Path(entry["path"]).name] = data
    payloads["manifest.json"] = json.dumps(header).encode()
    return payloads


def mock_http(monkeypatch, payloads):
    def respond(request):
        if isinstance(payloads, dict):
            return httpx.Response(200, content=payloads[request.url.path.split("/")[-1]])
        return payloads(request)

    monkeypatch.setattr(
        catalog, "_client", lambda settings: httpx.Client(transport=httpx.MockTransport(respond))
    )


def test_default_catalog_sites_and_presets(client, app):
    defaults = client.get(SETTINGS).json()
    assert defaults["auto_sync"] is True
    assert defaults["sources"] == defaults["presets"] == DEFAULTS
    with app.state.sessions() as db:
        assert db.get(AppPreference, catalog.PREFERENCE) is None


def test_old_three_site_settings_migrate_once_without_touching_cache(client, app, settings):
    original = [
        {"label": "Netlify 镜像", "url": DEFAULTS[0]["url"]},
        {"label": "国内直连", "url": RETIRED},
        {"label": "GitHub Pages", "url": DEFAULTS[1]["url"]},
    ]
    proxy = "http://owner:password@localhost:8123/"
    raw = {"sources": original, "auto_sync": False, "proxy_url": proxy, "proxy_enabled": True}
    with app.state.sessions.begin() as db:
        db.add(AppPreference(key=catalog.PREFERENCE, value=raw))
    cache = settings.data_dir / "remote-catalog"
    cache.mkdir()
    marker = cache / "sync_state.json"
    marker.write_bytes(json.dumps({"source": RETIRED, "version": "previous"}).encode())
    before = marker.read_bytes()

    expected = {**raw, "sources": [original[0], original[2]]}
    migrated = client.get(SETTINGS).json()
    assert {key: migrated[key] for key in expected} == expected
    assert migrated["presets"] == DEFAULTS
    assert migrated["status"]["version"] == "previous"
    assert marker.read_bytes() == before
    with app.state.sessions() as db:
        assert db.get(AppPreference, catalog.PREFERENCE).value == expected
        assert catalog.read_settings(db).model_dump() == expected
        assert not db.dirty
    assert client.get(SETTINGS).json() == migrated


def test_retired_only_sources_restore_defaults_even_when_auto_sync_disabled(client, app, monkeypatch):
    raw = {"sources": [RETIRED.rstrip("/"), RETIRED], "auto_sync": False}
    with app.state.sessions.begin() as db:
        db.add(AppPreference(key=catalog.PREFERENCE, value=raw))
    sync = Mock()
    monkeypatch.setattr(catalog, "sync_now", sync)
    app.state.controller.sync_catalog()
    sync.assert_not_called()
    with app.state.sessions() as db:
        assert db.get(AppPreference, catalog.PREFERENCE).value == {**raw, "sources": DEFAULTS}
    assert client.put(SETTINGS, json=raw).json()["sources"] == DEFAULTS
    assert client.put(SETTINGS, json={"sources": []}).status_code == 422


def test_typed_and_unvalidated_sources_use_the_same_retirement_rule(client):
    sources = [catalog.CatalogSource(url=RETIRED), catalog.CatalogSource(**SOURCES[0])]
    assert catalog.RemoteCatalogSettings(sources=sources).sources == sources[1:]
    for malformed in (RETIRED.replace("://", ":/"), RETIRED.replace("/git/", "\\git/")):
        assert client.put(SETTINGS, json={"sources": [malformed]}).status_code == 422


def test_catalog_migration_preserves_custom_urls_order_and_labels(client, app, account, monkeypatch):
    custom = [
        {"label": "本地", "url": "https://MY.example.org/docs"},
        RETIRED + "other/",
        RETIRED.replace("docs-dist/", "docs-dist-copy/"),
        RETIRED.replace("https:", "http:"),
        {"label": "我的备用", "url": DEFAULTS[0]["url"]},
    ]
    legacy = " " + RETIRED.replace("cnb.cool", "CNB.COOL:443").rstrip("/") + " "
    raw = {"sources": [custom[0], legacy, *custom[1:], {"url": RETIRED, "label": "旧地址"}]}
    with app.state.sessions.begin() as db:
        db.add(AppPreference(key=catalog.PREFERENCE, value=raw))
    sync = Mock(return_value={"ok": True})
    monkeypatch.setattr("cloud_nte.web.redeem.sync_now", sync)
    assert client.post(f"/api/v1/accounts/{account['id']}/redeem-codes/sync").json()["ok"]
    assert sync.call_args.args[2].sources == catalog.RemoteCatalogSettings(sources=custom).sources
    with app.state.sessions() as db:
        assert db.get(AppPreference, catalog.PREFERENCE).value == {"sources": custom}


def test_concurrent_probe_and_priority_fallback(client, settings, monkeypatch):
    docs = snapshot()
    barrier = threading.Barrier(2, timeout=3)
    seen = []

    def respond(request):
        assert request.url.path.startswith("/docs/downloads/")
        assert (
            not request.url.query
            and "cookie" not in request.headers
            and "authorization" not in request.headers
        )
        if len(seen) < 2:
            seen.append(request.url.host)
            barrier.wait()
        if request.url.host.startswith("main"):
            return httpx.Response(503)
        return httpx.Response(200, content=docs[request.url.path.split("/")[-1]])

    mock_http(monkeypatch, respond)
    config = {
        "sources": SOURCES,
        "auto_sync": True,
        "proxy_url": "http://localhost:8123",
        "proxy_enabled": True,
    }
    assert client.put(SETTINGS, json=config).status_code == 200
    saved = client.get(SETTINGS).json()
    assert saved["auto_sync"] and saved["proxy_enabled"] and saved["sources"] == SOURCES
    failed, passed = client.post(SETTINGS + "/probe").json()
    assert not failed["ok"] and failed["error"] == "HTTP 503"
    assert passed["ok"] and passed["version"] == HEADER["version"] and passed["latency_ms"] >= 0
    assert passed["profiles_count"] == passed["codes_count"] == 1
    result = client.post(SETTINGS + "/sync").json()
    assert result["ok"] and result["label"] == "backup" and result["changes"]["added"] == 1
    cache = settings.data_dir / "remote-catalog"
    assert {p.name for p in cache.iterdir()} == set(docs) | {"sync_state.json"}
    assert all((cache / key).read_bytes() == raw for key, raw in docs.items())
    assert (
        catalog.load_cached_profiles_v2(settings.data_dir).profiles[0].character
        == CHARACTER["character"]
    )
    assert catalog.load_cached_synergies(settings.data_dir).version == result["version"]
    assert client.get(SETTINGS).json()["status"]["version"] == result["version"]


@pytest.mark.parametrize(
    "fault", ["sha", "schema", "version", "updated_at", "count", "old_app", "offline", "disk", "db"]
)
def test_reject_inconsistent_batch_and_keep_snapshot(fault, client, settings, monkeypatch, app):
    original = snapshot()
    mock_http(monkeypatch, original)
    assert client.post(SETTINGS + "/sync").json()["ok"]
    cache = settings.data_dir / "remote-catalog"
    before = {p.name: p.read_bytes() for p in cache.iterdir()}
    docs = snapshot(codes=[], version="new-batch")
    header = json.loads(docs["manifest.json"])
    entry = header["files"]["codes"]
    if fault == "sha":
        docs["codes.json"] = docs["codes.json"][:-1] + b" "
    if fault == "schema":
        docs = snapshot(profiles=[{**CHARACTER, "command": "invalid"}])
        header = json.loads(docs["manifest.json"])
    if fault == "version":
        header["version"] = "mixed"
    if fault == "updated_at":
        entry["updated_at"] = "2020-10-10T00:00:00Z"
    if fault == "count":
        entry["count"] = 2
    if fault == "old_app":
        header["min_app_version"] = "99.3.4.0"
    docs["manifest.json"] = json.dumps(header).encode()
    mock_http(
        monkeypatch, Mock(side_effect=httpx.ConnectError("offline")) if fault == "offline" else docs
    )
    with app.state.sessions() as db:
        if fault == "disk":
            rename = Path.rename

            def fail_stage(path, target):
                if path.name == "new":
                    raise OSError("disk full")
                return rename(path, target)

            monkeypatch.setattr(Path, "rename", fail_stage)
        if fault == "db":
            monkeypatch.setattr(db, "commit", Mock(side_effect=OSError("failed commit")))
        result = catalog.sync_now(db, settings.data_dir, {})
        assert not result["ok"] and result["error"]
        assert db.scalar(select(RemoteRedeemCode)).code == CODE["code"]
    assert before == {p.name: p.read_bytes() for p in cache.iterdir()}
    assert catalog.load_sync_status(settings.data_dir)["version"] == HEADER["version"]


def test_probe_limits_stream_and_rejects_cross_origin_redirect(monkeypatch):
    seen = []

    def respond(request):
        seen.append(str(request.url))
        if request.url.host.startswith("main"):
            return httpx.Response(
                302, headers={"location": "https://other.example.org/manifest.json"}
            )

        def stream():
            yield b" " * (32 * 1024)
            yield b"!"
            pytest.fail("stream should have been closed before reading this chunk")

        return httpx.Response(200, content=stream())

    mock_http(monkeypatch, respond)
    redirect, size = catalog.probe_sources({"sources": SOURCES})
    assert "跨站" in redirect["error"] and "上限" in size["error"] and len(seen) == 2


@pytest.mark.parametrize(
    "bad", ["file:///tmp", "https://user:pass@ftp.org", "http://site/?query=x", "ftp://example.org"]
)
def test_settings_only_allow_http_sources(client, bad):
    assert client.put(SETTINGS, json={"sources": [bad]}).status_code == 422
    assert client.put(SETTINGS, json={"proxy_enabled": True}).status_code == 422


async def test_inspection_combat_loads_synced_catalog(client, settings, monkeypatch):
    from types import SimpleNamespace

    from cloud_nte.game.combat import continuous_combat
    from scripts.inspect_game_ui import inspection_context

    mock_http(monkeypatch, snapshot())
    assert client.post(SETTINGS + "/sync").json()["ok"]
    ctx = inspection_context(settings, None, None, Mock(), Mock())
    assert ctx.remote_catalog == settings.data_dir / "remote-catalog"
    planner = Mock(side_effect=RuntimeError("stop before input"))
    monkeypatch.setattr(continuous_combat, "RotationPlanner", planner)
    with pytest.raises(RuntimeError, match="stop before input"):
        await continuous_combat.fight(
            SimpleNamespace(ctx=ctx), None, evidence_prefix="offline", observer=Mock(),
        )
    assert planner.call_args.kwargs["v2_profiles"].profiles[0].character == CHARACTER["character"]
    assert planner.call_args.kwargs["synergies"].version == HEADER["version"]


def test_catalog_scheduled_at_startup_then_daily(client, app, monkeypatch):
    from datetime import datetime, timedelta

    controller = app.state.controller
    monkeypatch.setattr(controller.scheduler, "start", Mock())
    monkeypatch.setattr(controller, "recover", Mock())
    controller.start()
    job = controller.scheduler.get_job("remote_catalog")
    assert job.func == controller.sync_catalog and job.max_instances == 1
    assert abs(datetime.now(job.trigger.timezone) - job.next_run_time) < timedelta(seconds=5)
    first = job.trigger.get_next_fire_time(job.next_run_time, job.next_run_time)
    assert (first.hour, first.minute) == (5, 15)
    assert job.trigger.get_next_fire_time(first, first) == first + timedelta(days=1)


def test_automatic_failover_and_offline_cache(client, app, settings, monkeypatch, caplog):
    docs = snapshot()
    requests = []

    def respond(request):
        requests.append(str(request.url))
        if request.url.host == "cloudnte.netlify.app":
            raise httpx.ReadTimeout("timeout")
        return httpx.Response(200, content=docs[request.url.path.split("/")[-1]])

    mock_http(monkeypatch, respond)
    job = app.state.controller.sync_catalog
    job()
    manifests = [site["url"] + "downloads/manifest.json" for site in DEFAULTS]
    assert requests[:2] == manifests
    assert all(url.startswith(DEFAULTS[1]["url"]) for url in requests[1:])
    assert catalog.load_sync_status(settings.data_dir)["source"] == DEFAULTS[1]["url"]
    cache = settings.data_dir / "remote-catalog"
    before = {p.name: p.read_bytes() for p in cache.iterdir()}
    offline = Mock(side_effect=httpx.ConnectError("offline"))
    mock_http(monkeypatch, offline)
    job()
    assert [str(call.args[0].url) for call in offline.call_args_list] == manifests
    assert before == {p.name: p.read_bytes() for p in cache.iterdir()}
    with app.state.sessions() as db:
        assert db.scalar(select(RemoteRedeemCode)).code == CODE["code"]
    monkeypatch.setattr(catalog, "sync_now", Mock(side_effect=httpx.ProxyError("private proxy")))
    job()
    assert caplog.text.count("在线资源自动同步失败") == 2
    assert "private proxy" not in caplog.text
    assert catalog.load_cached_profiles_v2(settings.data_dir).version == HEADER["version"]


def test_proxy_credentials_are_redacted_in_probe_sync_and_scheduler(client, app, monkeypatch, caplog):
    proxy = "http://owner:secret-pass@localhost:8123/"
    assert client.put(SETTINGS, json={"proxy_url": proxy, "proxy_enabled": True}).is_success
    mock_http(monkeypatch, Mock(side_effect=httpx.ProxyError(f"failed to connect to {proxy}")))
    probe = client.post(SETTINGS + "/probe")
    sync = client.post(SETTINGS + "/sync")
    app.state.controller.sync_catalog()
    assert len(probe.json()) == 2 and all(not item["ok"] for item in probe.json())
    assert not sync.json()["ok"] and "ProxyError" in sync.json()["error"]
    assert "在线资源自动同步失败" in caplog.text
    assert "secret-pass" not in probe.text + sync.text + caplog.text


def test_daily_sync_defaults_on_and_share_cannot_mutate(client, account, app, monkeypatch):
    job = app.state.controller.sync_catalog
    sync = Mock(return_value={"ok": True})
    monkeypatch.setattr(catalog, "sync_now", sync)
    job()
    sync.assert_called_once()
    assert client.put(SETTINGS, json={"sources": SOURCES, "auto_sync": False}).status_code == 200
    job()
    sync.assert_called_once()
    _, prefix = share(client, account["id"])
    root = prefix + "/settings/remote-catalog"
    assert client.get(root).status_code == 403
    assert client.put(root, json={}).status_code == 403
    assert client.post(root + "/probe").status_code == 403
    assert client.post(root + "/sync").status_code == 403
    assert client.post(prefix + f"/accounts/{account['id']}/redeem-codes/sync").status_code == 403
    assert client.get(SETTINGS).json()["sources"] == SOURCES
    sync.assert_called_once()


def test_optional_probe_verifies_codes_before_counting_expiry(client, monkeypatch):
    docs = snapshot(
        codes=[
            CODE,
            {**CODE, "code": "old", "status": "expired"},
            {**CODE, "code": "past", "expires_at": "2001-02-03T10:00:00Z"},
        ]
    )
    mock_http(monkeypatch, docs)
    url = SETTINGS + "/probe?check_codes=true"
    response = client.post(url, json={"sources": SOURCES[:1]}).json()[0]
    assert response["ok"] and response["valid_codes_count"] == 1 and response["codes_count"] == 3
    docs["codes.json"] = b"{}"
    assert not client.post(url, json={"sources": SOURCES[:1]}).json()[0]["ok"]
