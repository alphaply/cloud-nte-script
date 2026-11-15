"""Use the service's selected auth mode without printing credentials."""

import subprocess
from pathlib import Path
from urllib.parse import urljoin


def load_token(data_dir: Path, *, docker=False):
    if docker:
        return subprocess.check_output(
            ["docker", "compose", "exec", "-T", "app", "cat", "/data/admin-token"], text=True
        ).strip()
    return (data_dir / "admin-token").read_text().strip()


def authenticate(client, data_dir: Path, *, docker=False):
    status = client.get("/auth/status")
    status.raise_for_status()
    if status.json().get("auth_required", True):
        client.post(
            "/auth/login", json={"token": load_token(data_dir, docker=docker)}
        ).raise_for_status()


async def authenticate_async(client, data_dir: Path, *, docker=False):
    status = await client.get("/auth/status")
    status.raise_for_status()
    if status.json().get("auth_required", True):
        response = await client.post(
            "/auth/login", json={"token": load_token(data_dir, docker=docker)}
        )
        response.raise_for_status()


async def sign_in_page(page, data_dir: Path, *, docker=False):
    status = await page.request.get(urljoin(page.url, "/api/v1/auth/status"))
    if not status.ok:
        raise RuntimeError(f"Cannot read management auth mode: HTTP {status.status}")
    if (await status.json()).get("auth_required", True):
        await page.get_by_placeholder("输入 admin-token 文件中的口令").fill(
            load_token(data_dir, docker=docker)
        )
        await page.get_by_role("button", name="进入控制台").click()
