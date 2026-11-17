from fastapi.testclient import TestClient

from cloud_nte.api import create_app
from cloud_nte.config import Settings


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

    from cloud_nte import system_settings as system

    monkeypatch.setattr(system.psutil, "cpu_count", lambda: 32)
    monkeypatch.setattr(system.os, "sched_getaffinity", lambda _: set(range(32)), raising=False)
    monkeypatch.setattr(system.psutil, "virtual_memory", lambda: SimpleNamespace(total=64*1024**3, available=40*1024**3))
    values = {"/sys/fs/cgroup/cpu.max": "800000 100000", "/sys/fs/cgroup/memory.max": str(10*1024**3),
              "/sys/fs/cgroup/memory.current": str(1024**3)}
    monkeypatch.setattr(system, "_read", lambda path: values.get(path, ""))
    result = system.resources()
    assert result["cpu_count"] <= 8
    assert result["memory_total_gib"] == 10
    assert result["recommended"] == 2
    # CPU affinity is an independent, stricter limit on shared CI/container hosts.
    monkeypatch.setattr(system.os, "sched_getaffinity", lambda _: {0, 1})
    assert system.resources()["recommended"] == 1
