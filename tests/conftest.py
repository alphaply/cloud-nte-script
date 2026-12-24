import pytest
from fastapi.testclient import TestClient

from cloud_nte.core.config import Settings
from cloud_nte.web.api import create_app


@pytest.fixture
def mock_opening_heal(monkeypatch):
    """Planning simulations provide their own balance and replace all game navigation."""
    from unittest.mock import AsyncMock

    from cloud_nte.game.modules.stamina import farming

    attempt = AsyncMock(return_value=True)
    monkeypatch.setattr(farming, "try_opening_heal", attempt)
    return attempt


@pytest.fixture
def settings(tmp_path):
    return Settings(
        data_dir=tmp_path / "data",
        runtime_dir=tmp_path / "runtime",
        frontend_dir=tmp_path / "web",
        scheduler_enabled=False,
        auth_enabled=True,
    )


@pytest.fixture
def app(settings):
    return create_app(settings)


@pytest.fixture
def client(app, settings):
    with TestClient(app) as client:
        token = (settings.data_dir / "admin-token").read_text()
        assert client.post("/api/v1/auth/login", json={"token": token}).status_code == 200
        yield client


@pytest.fixture
def account(client):
    return client.post(
        "/api/v1/accounts", json={"name": "测试账号", "expected_uid": "10001"}
    ).json()
