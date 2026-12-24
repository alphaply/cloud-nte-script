from fastapi.testclient import TestClient

from cloud_nte.core.config import Settings
from cloud_nte.web.api import create_app


def test_password_change_persists_and_invalidates_old_sessions(tmp_path):
    config = dict(data_dir=tmp_path, scheduler_enabled=False)
    with TestClient(create_app(Settings(**config))) as owner:
        assert owner.get("/api/v1/accounts").status_code == 200
        assert owner.put("/api/v1/settings/access", json={"enabled": True, "password": "first-password"}).status_code == 200
        old_cookie = dict(owner.cookies)
        assert owner.put("/api/v1/settings/access", json={"enabled": True, "password": "second-password"}).status_code == 200
        other = TestClient(owner.app, cookies=old_cookie)
        assert other.get("/api/v1/accounts").status_code == 401
        assert owner.get("/api/v1/accounts").status_code == 200
    with TestClient(create_app(Settings(**config))) as owner:
        assert owner.get("/api/v1/accounts").status_code == 401
        assert owner.post("/api/v1/auth/login", json={"token": "first-password"}).status_code == 401
        assert owner.post("/api/v1/auth/login", json={"token": "second-password"}).status_code == 200
        assert owner.put("/api/v1/settings/access", json={"enabled": False}).status_code == 200
    assert "second-password" not in (tmp_path / ".access.json").read_text()
    with TestClient(create_app(Settings(**config))) as owner:
        assert owner.get("/api/v1/accounts").status_code == 200


def test_capacity_respects_cgroup_limits(monkeypatch):
    from types import SimpleNamespace

    from cloud_nte.web import system_settings as system

    monkeypatch.setattr(system.psutil, "cpu_count", lambda: 32)
    monkeypatch.setattr("os.sched_getaffinity", lambda _: set(range(32)), raising=False)
    monkeypatch.setattr(system.psutil, "virtual_memory", lambda: SimpleNamespace(total=64*1024**3, available=40*1024**3))
    values = {"/sys/fs/cgroup/cpu.max": "800000 100000", "/sys/fs/cgroup/memory.max": str(10*1024**3),
              "/sys/fs/cgroup/memory.current": str(1024**3)}
    monkeypatch.setattr(system, "_read", lambda path: values.get(path, ""))
    result = system.resources()
    assert result["cpu_count"] <= 8
    assert result["memory_total_gib"] == 10
    assert result["recommended"] == 2
    # CPU affinity is an independent, stricter limit on shared CI/container hosts.
    monkeypatch.setattr("os.sched_getaffinity", lambda _: {0, 1})
    assert system.resources()["recommended"] == 1


def test_cgroup_resident_usage_is_distinct_from_tree_rss():
    from cloud_nte.core.resources import cgroup_memory

    assert cgroup_memory(lambda _: "") == (None, None)
    values = {"/sys/fs/cgroup/memory.current": "12345", "/sys/fs/cgroup/memory.max": "max"}
    assert cgroup_memory(values.get) == (12345, None)
    legacy = {"/sys/fs/cgroup/memory/memory.usage_in_bytes": "200",
              "/sys/fs/cgroup/memory/memory.limit_in_bytes": str(2**63 - 4096)}
    assert cgroup_memory(lambda name: legacy.get(name, "")) == (200, None)


def test_vision_llm_settings_roundtrip_and_clear_key(client):
    initial = client.get("/api/v1/settings/vision-llm")
    assert initial.status_code == 200
    assert initial.json()["enabled"] is False
    assert initial.json()["api_key_configured"] is False

    updated = client.put(
        "/api/v1/settings/vision-llm",
        json={
            "enabled": True,
            "base_url": "https://api.example.com/v1",
            "model": "gpt-4o-mini",
            "api_key": "secret-key-123",
            "timeout_seconds": 6.5,
        },
    )
    assert updated.status_code == 200
    body = updated.json()
    assert body["enabled"] is True
    assert body["base_url"] == "https://api.example.com/v1"
    assert body["model"] == "gpt-4o-mini"
    assert body["timeout_seconds"] == 6.5
    assert body["api_key_configured"] is True

    cleared = client.put(
        "/api/v1/settings/vision-llm",
        json={
            "enabled": False,
            "base_url": "https://api.example.com/v1",
            "model": "gpt-4o-mini",
            "clear_api_key": True,
            "timeout_seconds": 8.0,
        },
    )
    assert cleared.status_code == 200
    assert cleared.json()["enabled"] is False
    assert cleared.json()["api_key_configured"] is False
