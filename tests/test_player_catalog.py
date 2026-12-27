"""The player catalog is optional, verified, local-only at read time, and never executes."""

import hashlib
import json
from datetime import UTC, datetime

import httpx
import pytest
from pydantic import ValidationError

from cloud_nte.core import remote_catalog
from cloud_nte.core.catalog_schema import (
    NoticesCatalog,
    PlayerNotice,
    PresetsCatalog,
    RemoteManifest,
    RoutinePreset,
)
from cloud_nte.planning.plans import PENDING_MODULES, ModuleInstance, PlanInput
from cloud_nte.web.player_catalog import builtin_presets
from tests.test_catalog_schema import HEADER, manifest
from tests.test_remote_catalog import SETTINGS, SOURCES, mock_http, snapshot
from tests.test_sharing import share

PRESET = {
    "id": "weekend",
    "name": "周末日常",
    "audience": "周末集中清理体力",
    "description": "先打周本，再收菜。",
    "weekdays": [6, 7],
    "modules": [
        {"kind": "stamina", "params": {"auto_weekly_first": True, "stamina_budget": 180}},
        {"kind": "coffee", "params": {"coffee_wait_seconds": 30}},
    ],
}
NOTICE = {
    "id": "maintenance",
    "level": "warning",
    "title": "例行维护",
    "message": "维护期间请暂停定时任务。",
    "starts_at": "2025-01-01T00:00:00+08:00",
    "ends_at": "2099-01-01T00:00:00+08:00",
    "guide_path": "guide/week.html",
}


def player_snapshot(**packs):
    docs = snapshot()
    header = json.loads(docs["manifest.json"])
    for key, items in packs.items():
        raw = json.dumps({**HEADER, key: items}, ensure_ascii=False).encode() + b"\n"
        docs[f"{key}.json"] = raw
        header["files"][key] = {
            "path": f"downloads/{key}.json",
            "updated_at": HEADER["updated_at"],
            "bytes": len(raw),
            "sha256": hashlib.sha256(raw).hexdigest(),
            "count": len(items),
        }
    docs["manifest.json"] = json.dumps(header).encode()
    return docs


@pytest.mark.parametrize("keys", [(), ("presets",), ("notices",), ("presets", "notices")])
def test_optional_snapshot_and_no_implicit_writes(keys, client, account, monkeypatch):
    packs = {"presets": [PRESET], "notices": [NOTICE]}
    docs = player_snapshot(**{key: packs[key] for key in keys})
    requested = []

    def respond(request):
        name = request.url.path.split("/")[-1]
        requested.append(name)
        if name == "presets.json" and name not in docs:
            return httpx.Response(404)
        return httpx.Response(200, content=docs[name])

    mock_http(monkeypatch, respond)
    path = f"/api/v1/accounts/{account['id']}/week-plan"
    before = client.get(path).json()
    result = client.post(SETTINGS + "/sync").json()
    assert result["ok"]
    assert sorted(requested) == sorted({*docs, "presets.json"})
    for key in packs:
        response = client.get(f"/api/v1/catalog/{key}")
        assert response.status_code == 200
        body = response.json()
        assert body["status"] == {
            "source": "remote" if key in keys else "builtin",
            "version": HEADER["version"],
            "synced_at": result["synced_at"],
        }
        expected = packs[key] if key in keys else (builtin_presets() if key == "presets" else [])
        assert [row["id"] for row in body[key]] == [
            item.id if isinstance(item, RoutinePreset) else item["id"] for item in expected
        ]
    assert sorted(requested) == sorted({*docs, "presets.json"})
    assert client.get(path).json() == before


def test_first_launch_offline_and_owner_only(client, account):
    result = client.get("/api/v1/catalog/presets").json()
    assert result["status"] == {"source": "builtin", "version": None, "synced_at": None}
    assert len(result["presets"]) == 9
    assert sum(len(row["weekdays"]) for row in result["presets"]) == 25
    for row in result["presets"]:
        preset = RoutinePreset.model_validate(row)
        PlanInput(name=preset.name, modules=row["modules"])
        for module in preset.modules:
            ModuleInstance.model_validate(module.model_dump())
    assert not client.get("/api/v1/catalog/notices").json()["notices"]
    _, prefix = share(client, account["id"])
    for path in ("/catalog/presets", "/catalog/notices"):
        assert client.get(prefix + path).status_code == 403
        assert client.post("/api/v1" + path).status_code == 405
    client.post("/api/v1/auth/logout")
    assert client.get("/api/v1/catalog/presets").status_code == 401


def test_unlisted_presets_use_committed_source_and_local_cache(client, settings, monkeypatch):
    docs = snapshot()
    raw = player_snapshot(presets=[PRESET])["presets.json"]
    requests = []
    committed = []

    def respond(request):
        url = str(request.url)
        requests.append(url)
        if url.startswith(SOURCES[0]["url"]):
            return httpx.Response(503)
        name = request.url.path.split("/")[-1]
        if name == "presets.json":
            committed.append(remote_catalog.load_sync_status(settings.data_dir)["version"])
            return httpx.Response(200, content=raw)
        return httpx.Response(200, content=docs[name])

    mock_http(monkeypatch, respond)
    client.put(SETTINGS, json={"sources": SOURCES})
    result = client.post(SETTINGS + "/sync").json()
    assert result["ok"] and result["presets_count"] == 1
    assert committed == [HEADER["version"]]
    assert requests[-1] == SOURCES[1]["url"] + "downloads/presets.json"
    assert client.get(SETTINGS).json()["status"]["presets_count"] == 1
    cache = settings.data_dir / "remote-catalog"
    assert (cache / "manifest.json").read_bytes() == docs["manifest.json"]
    assert (cache / "presets.json").read_bytes() == raw
    body = client.get("/api/v1/catalog/presets").json()
    assert body["status"] == {
        "source": "remote", "version": HEADER["version"], "synced_at": result["synced_at"],
    }
    assert body["presets"] == [PRESET]
    (cache / "presets.json").write_bytes(raw.replace(b"weekend", b"changed"))
    assert client.get("/api/v1/catalog/presets").json()["status"]["source"] == "builtin"
    assert sum(url.endswith("/presets.json") for url in requests) == 1


@pytest.mark.parametrize("fault", ["404", "timeout", "json", "schema", "forbidden", "plan",
                                   "version", "oversize", "redirect"])
def test_optional_failure_never_rolls_back_main_sync(
    fault, client, settings, monkeypatch, caplog,
):
    first = player_snapshot(presets=[PRESET])
    if fault in {"timeout", "json", "version"}:
        first["manifest.json"] = snapshot()["manifest.json"]
    mock_http(monkeypatch, first)
    assert client.post(SETTINGS + "/sync").json()["ok"]
    before = client.get("/api/v1/catalog/presets").json()
    assert before["status"]["source"] == "remote"
    docs = snapshot(version="second", codes=[])
    newer = {**PRESET, "name": "不应生效"}
    if fault == "schema":
        newer["automatic"] = True
    if fault == "forbidden":
        newer["modules"] = [{"kind": "auction", "params": {"max_rounds": 1}}]
    if fault == "plan":
        monkeypatch.setitem(PENDING_MODULES, "mail", "尚未开放")
        newer["modules"] = [{"kind": "mail"}]
    raw = json.dumps({
        **HEADER, "version": "old" if fault == "version" else "second", "presets": [newer],
    }).encode()
    attempted = []

    def respond(request):
        name = request.url.path.split("/")[-1]
        if name != "presets.json":
            return httpx.Response(200, content=docs[name])
        attempted.append(request.url.host)
        if fault == "404":
            return httpx.Response(404)
        if fault == "timeout":
            raise httpx.ReadTimeout("secret proxy")
        if fault == "redirect":
            return httpx.Response(302, headers={"location": "https://other.example.org/presets.json"})
        if fault == "json":
            return httpx.Response(200, content=b"{")
        if fault == "oversize":
            return httpx.Response(200, content=raw.ljust(PresetsCatalog.max_bytes + 1))
        return httpx.Response(200, content=raw)

    mock_http(monkeypatch, respond)
    result = client.post(SETTINGS + "/sync").json()
    assert result["ok"] and result["version"] == "second" and result["changes"]["removed"] == 1
    assert result["presets_count"] == 1 and len(attempted) == 1
    assert remote_catalog.load_cached_profiles_v2(settings.data_dir).version == "second"
    assert client.get("/api/v1/catalog/presets").json() == before
    assert (settings.data_dir / "remote-catalog/presets.json").read_bytes() == first["presets.json"]
    assert caplog.text.count("补取推荐预设失败") == 1 and "secret proxy" not in caplog.text


def test_listed_presets_must_pass_manifest_even_with_previous_fallback(client, monkeypatch):
    docs = player_snapshot(presets=[PRESET])
    mock_http(monkeypatch, {**docs, "manifest.json": snapshot()["manifest.json"]})
    assert client.post(SETTINGS + "/sync").json()["ok"]
    before = client.get("/api/v1/catalog/presets").json()
    docs["presets.json"] = docs["presets.json"].replace(b"weekend", b"changed")
    mock_http(monkeypatch, docs)
    result = client.post(SETTINGS + "/sync").json()
    assert not result["ok"] and "SHA-256" in result["error"]
    assert client.get("/api/v1/catalog/presets").json() == before


@pytest.mark.parametrize(
    "change",
    [
        {"name": " "},
        {"id": "../bad"},
        {"name": "<script>alert(1)</script>"},
        {"audience": "x" * 121},
        {"description": "\x00bad"},
        {"weekdays": []},
        {"weekdays": [1, 1]},
        {"weekdays": ["1"]},
        {"weekdays": [8]},
        {"weekdays": [True]},
        {"automatic": True},
        {"modules": []},
        {"modules": [{"kind": "unknown"}]},
        {"modules": [{"kind": "coffee", "enabled": True}]},
        {"modules": [{"kind": "mail"}, {"kind": "mail"}]},
        {"modules": [{"kind": "mail"}, {"kind": "cloud_check"}]},
        {"modules": [{"kind": "stamina", "params": {"auto_weekly_first": 1}}]},
        {"modules": [{"kind": "stamina", "params": {"stamina_budget": -1}}]},
        {"modules": [{"kind": "stamina", "params": {"stamina_reserve": "100"}}]},
        {"modules": [{"kind": "coffee", "params": {"coffee_wait_seconds": 181}}]},
        {"modules": [{"kind": "mail", "params": {"coffee_wait_seconds": 30}}]},
        {"modules": [{"kind": "mail", "params": {"command": "echo bad"}}]},
        {"modules": [{"kind": "auction", "params": {"auction": {"mode": "profit"}}}]},
        {"modules": [{"kind": "gifts", "params": {"gifts": []}}]},
        {"modules": [{"kind": "stamina", "params": {"combat": {"actions": []}}}]},
    ],
)
def test_reject_unsafe_preset(change):
    with pytest.raises(ValidationError):
        RoutinePreset.model_validate({**PRESET, **change})


@pytest.mark.parametrize(
    "change",
    [
        {"level": "critical"},
        {"title": "<b>unsafe</b>"},
        {"message": " "},
        {"starts_at": "2026-12-12T10:00:00"},
        {"starts_at": "2026-02-30T00:00:00Z"},
        {"ends_at": NOTICE["starts_at"]},
        {"ends_at": "2024-01-01T00:00:00Z"},
        {"min_app_version": "v1.2.3"},
        {"max_app_version": "latest"},
        {"min_app_version": "1.2.10", "max_app_version": "1.2.9.90"},
        {"guide_path": "https://example.org"},
        {"guide_path": "javascript:alert(1)"},
        {"guide_path": "../guide"},
        {"guide_path": "//example.org"},
        {"guide_path": "guide/file.html?cookie="},
        {"guide_path": "%2e%2e/foo"},
        {"script": "eval"},
    ],
)
def test_reject_unsafe_notice(change):
    with pytest.raises(ValidationError):
        PlayerNotice.model_validate({**NOTICE, **change})


def test_notice_time_and_numeric_version_boundaries():
    notice = PlayerNotice(**NOTICE, min_app_version="0.1.5", max_app_version="0.1.5.11")
    start = datetime(2024, 12, 31, 16, tzinfo=UTC)
    assert notice.active(start, "0.1.5.0")
    assert notice.active(start, "0.1.5.11")
    assert not notice.active(start, "0.1.4.99")
    assert not notice.active(start, "0.1.5.12")
    assert not notice.active(start.replace(hour=15), "0.1.5.9")
    assert not notice.active(datetime.fromisoformat(notice.ends_at), "0.1.5.9")


@pytest.mark.parametrize(
    ("key", "model", "row", "maximum", "kib"),
    [("presets", PresetsCatalog, PRESET, 24, 64), ("notices", NoticesCatalog, NOTICE, 32, 32)],
)
def test_player_pack_bounds_and_fixed_paths(key, model, row, maximum, kib):
    header = manifest()
    source = json.loads(player_snapshot(**{key: [row]})["manifest.json"])
    entry = source["files"][key]
    for patch in [
        {"count": maximum + 1},
        {"bytes": kib * 1024 + 1},
        {"path": "downloads/strategies.json"},
        {"path": "downloads/../presets.json"},
    ]:
        header["files"][key] = {**entry, **patch}
        with pytest.raises(ValidationError):
            RemoteManifest.model_validate(header)
    for rows in [[row, row], [{**row, "id": f"row-{i}"} for i in range(maximum + 1)]]:
        with pytest.raises(ValidationError):
            model.model_validate({**HEADER, key: rows})
    raw = json.dumps({**HEADER, key: [row]}).encode().ljust(1024 * kib)
    assert model.model_validate_json(raw)
    with pytest.raises(ValueError):
        model.model_validate_json(raw + b"\n")
    if key == "presets":
        with pytest.raises(ValidationError):
            model.model_validate({**HEADER, key: []})
    else:
        assert not model.model_validate({**HEADER, key: []}).notices


@pytest.mark.parametrize(
    "fault", ["checksum", "count", "schema", "old_batch", "missing", "offline"]
)
def test_verified_pack_retained_across_failed_sync(fault, client, settings, monkeypatch):
    first = player_snapshot(
        presets=[PRESET],
        notices=[
            NOTICE,
            {**NOTICE, "id": "inactive", "max_app_version": "0.0.1"},
            {**NOTICE, "id": "expired", "ends_at": "2025-01-02T00:00:00Z"},
        ],
    )
    mock_http(monkeypatch, first)
    assert client.post(SETTINGS + "/sync").json()["ok"]
    docs = player_snapshot(presets=[{**PRESET, "id": "changed"}], notices=[NOTICE])
    if fault == "checksum":
        docs["notices.json"] = docs["notices.json"][:-1] + b" "
    if fault == "count":
        data = json.loads(docs["manifest.json"])
        data["files"]["notices"]["count"] = 0
        docs["manifest.json"] = json.dumps(data).encode()
    if fault == "schema":
        docs = player_snapshot(notices=[{**NOTICE, "action": "run"}])
    if fault == "old_batch":
        data = json.loads(docs["manifest.json"])
        data["files"]["notices"]["updated_at"] = "2020-01-01T00:00:00Z"
        docs["manifest.json"] = json.dumps(data).encode()
    if fault == "missing":
        del docs["notices.json"]
    if fault == "offline":
        docs.clear()
    mock_http(monkeypatch, docs)
    assert not client.post(SETTINGS + "/sync").json()["ok"]
    assert client.get("/api/v1/catalog/presets").json()["presets"][0]["id"] == PRESET["id"]
    notices = client.get("/api/v1/catalog/notices").json()["notices"]
    assert [n["id"] for n in notices] == ["maintenance"]
    cache = settings.data_dir / "remote-catalog"
    (cache / "presets.json").write_bytes(b"broken")
    assert client.get("/api/v1/catalog/presets").json()["status"]["source"] == "builtin"
    (cache / "notices.json").write_bytes(b"broken")
    assert not client.get("/api/v1/catalog/notices").json()["notices"]
