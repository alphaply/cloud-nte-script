"""Comprehensive offline tests for Plan B auto-updater, release packager, and WebUI API."""

from __future__ import annotations

import hashlib
import importlib
import json
import sqlite3
import subprocess
import sys
import threading
import time
import zipfile
from pathlib import Path

import httpx
import pytest

from cloud_nte.core.models import AppPreference, Run
from cloud_nte.updater.apply import (
    BACKUP_DIRNAME,
    apply_git_update,
    apply_zip_archive,
    dependency_manifest_hash,
    is_protected_relpath,
    run_pending_self_check,
    verify_core_imports,
)
from cloud_nte.updater.environment import detect_install_mode, inspect_git_workspace
from cloud_nte.updater.mirrors import (
    ChecksumError,
    _docs_candidate_bases,
    apply_mirror_prefix,
    discover_latest_release,
    download_release_archive,
    github_mirror_candidates,
)
from cloud_nte.updater.models import (
    DEFAULT_DOCS_BASES,
    DEFAULT_GITHUB_MIRRORS,
    DOCKER_UPDATE_COMMAND,
    GITHUB_API_LATEST_URL,
    GITHUB_LATEST_JSON_URL,
    PREFERENCE_KEY,
    ReleaseInfo,
    UpdateSettingsInput,
    load_update_state,
    read_settings_from_sqlite,
    save_update_state,
)
from cloud_nte.updater.service import UpdaterService
from cloud_nte.updater.versioning import compare_versions, detect_current_version, is_newer

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
DOCS_BASES = ("https://cloudnte.netlify.app/", "https://alphaply.github.io/cloud-nte-docs/")
MIRRORS_URLS = [base + "downloads/updater/mirrors.json" for base in DOCS_BASES]
LATEST_URLS = [base + "downloads/updater/latest.json" for base in DOCS_BASES]
RETIRED = "https://cnb.cool/alpha.ply/cloud-nte-docs/-/git/raw/docs-dist/"


def _load_packager():
    if str(SCRIPTS_DIR) not in sys.path:
        sys.path.insert(0, str(SCRIPTS_DIR))
    return importlib.import_module("build_release_zip")


def _make_fake_project(
    root: Path,
    version: str = "0.1.5.8",
    *,
    uv_lock_content: str = "lock-v1\n",
    init_body: str | None = None,
    with_frontend_dist: bool = True,
    with_console_static: bool = True,
) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "pyproject.toml").write_text(
        f'[project]\nname = "cloud-nte"\nversion = "{version}"\nrequires-python = ">=3.12,<3.13"\n',
        encoding="utf-8",
    )
    (root / "uv.lock").write_text(uv_lock_content, encoding="utf-8")
    (root / "runtime-manifest.json").write_text('{"chrome_version":"159.0.0.0"}\n', encoding="utf-8")
    (root / "start.sh").write_text("#!/bin/sh\necho start\n", encoding="utf-8")
    (root / "start.bat").write_text("@echo off\n", encoding="utf-8")
    (root / "README.md").write_text("# Cloud NTE\n", encoding="utf-8")

    pkg = root / "src" / "cloud_nte"
    (pkg / "core").mkdir(parents=True, exist_ok=True)
    (pkg / "web").mkdir(parents=True, exist_ok=True)
    (pkg / "__init__.py").write_text(
        init_body if init_body is not None else f'__version__ = "{version}"\n',
        encoding="utf-8",
    )
    (pkg / "cli.py").write_text("def main():\n    return 0\n", encoding="utf-8")
    (pkg / "core" / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "core" / "config.py").write_text("class Settings:\n    pass\n", encoding="utf-8")
    (pkg / "web" / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "web" / "api.py").write_text("def create_app():\n    return object()\n", encoding="utf-8")

    (root / "scripts").mkdir(exist_ok=True)
    (root / "scripts" / "start_source.py").write_text("print('launcher')\n", encoding="utf-8")

    if with_frontend_dist:
        dist = root / "frontend" / "dist"
        dist.mkdir(parents=True, exist_ok=True)
        (dist / "index.html").write_text(f"<html><body>v{version}</body></html>\n", encoding="utf-8")
    if with_console_static:
        cdir = pkg / "game" / "inspection" / "static"
        cdir.mkdir(parents=True, exist_ok=True)
        (cdir / "control.js").write_text(f"console.log('{version}');\n", encoding="utf-8")
    return root


def _seed_user_data(install_root: Path) -> dict[str, bytes]:
    """Populate realistic user data files/DBs that must survive any update/rollback."""
    (install_root / "data").mkdir(exist_ok=True)
    db_file = install_root / "data" / "cloud-nte.db"
    conn = sqlite3.connect(db_file)
    conn.execute("CREATE TABLE accounts (id TEXT PRIMARY KEY, name TEXT)")
    conn.execute("INSERT INTO accounts VALUES ('acc1', '重要主账号')")
    conn.commit()
    conn.close()

    (install_root / ".data").mkdir(exist_ok=True)
    (install_root / ".data" / "state.txt").write_text("dot-data-secret", encoding="utf-8")
    (install_root / ".env").write_text("SECRET_KEY=keep-me\n", encoding="utf-8")
    (install_root / ".env.local").write_text("LOCAL_FLAG=1\n", encoding="utf-8")
    (install_root / ".venv" / "bin").mkdir(parents=True, exist_ok=True)
    (install_root / ".venv" / "bin" / "python").write_text("fake-python", encoding="utf-8")
    (install_root / "logs").mkdir(exist_ok=True)
    (install_root / "logs" / "service.log").write_text("log-line-1\n", encoding="utf-8")
    (install_root / "config").mkdir(exist_ok=True)
    (install_root / "config" / "custom.json").write_text('{"keep":true}\n', encoding="utf-8")
    (install_root / "custom.db").write_bytes(b"SQLite-root-db")

    tracked = [
        "data/cloud-nte.db",
        ".data/state.txt",
        ".env",
        ".env.local",
        ".venv/bin/python",
        "logs/service.log",
        "config/custom.json",
        "custom.db",
    ]
    return {rel: (install_root / rel).read_bytes() for rel in tracked}


def _assert_user_data_intact(install_root: Path, snapshot: dict[str, bytes]) -> None:
    for rel, expected in snapshot.items():
        path = install_root / rel
        assert path.is_file(), f"Protected user file missing: {rel}"
        assert path.read_bytes() == expected, f"Protected user file modified: {rel}"
    conn = sqlite3.connect(install_root / "data" / "cloud-nte.db")
    try:
        rows = conn.execute("SELECT id, name FROM accounts").fetchall()
        assert rows == [("acc1", "重要主账号")]
    finally:
        conn.close()


def _init_git_repo(repo_dir: Path, *, branch: str = "main") -> None:
    env = {
        "GIT_AUTHOR_NAME": "Tester",
        "GIT_AUTHOR_EMAIL": "tester@example.com",
        "GIT_COMMITTER_NAME": "Tester",
        "GIT_COMMITTER_EMAIL": "tester@example.com",
        "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
    }
    subprocess.run(["git", "init", "-b", branch], cwd=repo_dir, check=True, env=env, capture_output=True)
    subprocess.run(["git", "add", "."], cwd=repo_dir, check=True, env=env, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo_dir, check=True, env=env, capture_output=True)


# ---------------------------------------------------------------------------
# 1. Versioning & Install Mode Detection
# ---------------------------------------------------------------------------


def test_version_comparison_and_detection(tmp_path, monkeypatch):
    monkeypatch.delenv("CLOUD_NTE_APP_VERSION", raising=False)
    assert is_newer("v1.0.0", "0.1.5.9")
    assert not is_newer("v0.1.5.9", "1.0.0")
    assert compare_versions("v0.1.5.9", "0.1.5.8") == 1
    assert compare_versions("0.2.0", "0.1.5.8") == 1
    assert compare_versions("0.1.5.8", "v0.1.5.8") == 0
    assert is_newer("0.1.5.9", "0.1.5.8") is True
    assert is_newer("0.1.5.8", "0.1.5.9") is False

    _make_fake_project(tmp_path, version="0.1.5.8")
    assert detect_current_version(tmp_path) == "0.1.5.8"
    (tmp_path / ".release_meta.json").write_text(json.dumps({"version": "0.1.5.12"}), encoding="utf-8")
    assert detect_current_version(tmp_path) == "0.1.5.12"
    monkeypatch.setenv("CLOUD_NTE_APP_VERSION", "v0.1.6.0")
    assert detect_current_version(tmp_path) == "0.1.6.0"


def test_install_mode_detection_docker_git_zip(tmp_path, monkeypatch):
    monkeypatch.delenv("CLOUD_NTE_RUNTIME", raising=False)
    monkeypatch.delenv("container", raising=False)

    # Zip install (no .git)
    zip_dir = tmp_path / "zip_install"
    _make_fake_project(zip_dir)
    assert detect_install_mode(zip_dir) == "zip"

    # Docker via CLOUD_NTE_RUNTIME
    monkeypatch.setenv("CLOUD_NTE_RUNTIME", "docker")
    assert detect_install_mode(zip_dir) == "docker"

    # Docker via container env
    monkeypatch.delenv("CLOUD_NTE_RUNTIME", raising=False)
    monkeypatch.setenv("container", "docker")
    assert detect_install_mode(zip_dir) == "docker"
    monkeypatch.delenv("container", raising=False)

    # Git install: clean main vs dirty main vs feature branch
    git_dir = tmp_path / "git_install"
    _make_fake_project(git_dir)
    _init_git_repo(git_dir, branch="main")
    assert detect_install_mode(git_dir) == "git"

    clean = inspect_git_workspace(git_dir)
    assert clean.branch == "main"
    assert clean.dirty is False
    assert clean.can_auto_update is True

    # Dirty working tree triggers developer safety lock
    (git_dir / "README.md").write_text("dirty change\n", encoding="utf-8")
    dirty = inspect_git_workspace(git_dir)
    assert dirty.dirty is True
    assert dirty.can_auto_update is False
    assert dirty.skip_reason == "skipped_dev_workspace"

    # Clean again, switch to feature branch -> triggers developer safety lock
    (git_dir / "README.md").write_text("# Cloud NTE\n", encoding="utf-8")
    subprocess.run(["git", "checkout", "-b", "feat/dev-branch"], cwd=git_dir, check=True, capture_output=True)
    feat = inspect_git_workspace(git_dir)
    assert feat.branch == "feat/dev-branch"
    assert feat.can_auto_update is False
    assert feat.skip_reason == "skipped_dev_workspace"


# ---------------------------------------------------------------------------
# 2. Multi-Mirror Failover & Offline Fast Degradation
# ---------------------------------------------------------------------------


def test_docs_candidates_default_order_overrides_and_deduplication():
    assert DEFAULT_DOCS_BASES == DOCS_BASES
    assert _docs_candidate_bases("") == (MIRRORS_URLS, [])
    custom = "https://custom.example/site"
    assert _docs_candidate_bases(custom) == (
        [custom + "/downloads/updater/mirrors.json", *MIRRORS_URLS],
        [custom + "/downloads/updater/latest.json"],
    )
    assert _docs_candidate_bases(custom + "/mirrors.json") == (
        [custom + "/mirrors.json", *MIRRORS_URLS], [],
    )
    assert _docs_candidate_bases(custom + "/latest.json") == (MIRRORS_URLS, [custom + "/latest.json"])
    assert _docs_candidate_bases(DOCS_BASES[0].rstrip("/")) == (MIRRORS_URLS, LATEST_URLS[:1])
    assert _docs_candidate_bases(" HTTPS://CLOUDNTE.NETLIFY.APP:443 ") == (MIRRORS_URLS, LATEST_URLS[:1])
    assert _docs_candidate_bases(DOCS_BASES[1]) == (MIRRORS_URLS[::-1], LATEST_URLS[1:])
    assert _docs_candidate_bases(MIRRORS_URLS[1]) == (MIRRORS_URLS[::-1], [])
    assert _docs_candidate_bases(LATEST_URLS[1]) == (MIRRORS_URLS, LATEST_URLS[1:])


@pytest.mark.parametrize(
    "suffix", ["", "downloads/updater/mirrors.json", "downloads/updater/latest.json"]
)
def test_retired_docs_override_falls_back_at_startup_and_in_webui(
    client, app, settings, monkeypatch, suffix
):
    retired = RETIRED.replace("cnb.cool", "CNB.COOL:443") + suffix
    raw = {"docs_manifest_url": retired.rstrip("/"), "auto_update_on_start": False}
    with app.state.sessions.begin() as db:
        db.add(AppPreference(key=PREFERENCE_KEY, value=raw))
    monkeypatch.setenv("CLOUD_NTE_RUNTIME", "docker")
    monkeypatch.setenv("CLOUD_NTE_UPDATE_DOCS_URL", retired)
    monkeypatch.setenv("CLOUD_NTE_UPDATE_MIRROR", "https://mirror.example")
    assert _docs_candidate_bases(retired) == (MIRRORS_URLS, [])
    startup = read_settings_from_sqlite(settings.data_dir)
    assert startup.docs_manifest_url == "" and not startup.auto_update_on_start
    assert startup.update_mirror_url == "https://mirror.example/"
    with app.state.sessions() as db:
        assert db.get(AppPreference, PREFERENCE_KEY).value == raw  # Startup is read-only.
    path = "/api/v1/system/update"
    status = client.get(path).json()
    assert {key: status[key] for key in startup.model_dump()} == startup.model_dump()
    with app.state.sessions() as db:
        assert db.get(AppPreference, PREFERENCE_KEY).value == {**raw, "docs_manifest_url": ""}
    assert client.post(path + "/settings", json=raw).json()["docs_manifest_url"] == ""


def test_update_docs_custom_settings_take_precedence_over_environment(
    client, app, settings, monkeypatch
):
    monkeypatch.setenv("CLOUD_NTE_RUNTIME", "docker")
    monkeypatch.setenv("CLOUD_NTE_UPDATE_DOCS_URL", "https://env.example/docs")
    monkeypatch.setenv("CLOUD_NTE_UPDATE_MIRROR", "ftp://invalid")
    path = "/api/v1/system/update"
    for custom in ("", RETIRED.replace("docs-dist/", "docs-dist-custom/")):
        with app.state.sessions.begin() as db:
            db.merge(AppPreference(key=PREFERENCE_KEY, value={"docs_manifest_url": custom}))
        startup = read_settings_from_sqlite(settings.data_dir)
        assert startup.docs_manifest_url == (custom or "https://env.example/docs/")
        assert startup.update_mirror_url == ""
        assert client.get(path).json()["docs_manifest_url"] == startup.docs_manifest_url


def test_docs_primary_timeout_falls_back_to_pages_then_advertised_mirror():
    calls = []

    def handler(request):
        url = str(request.url)
        calls.append(url)
        if url.startswith(DOCS_BASES[0]):
            raise httpx.ConnectTimeout("offline")
        if url == MIRRORS_URLS[1]:
            return httpx.Response(200, json={"mirrors": ["https://dynamic.example/"]})
        if url == "https://dynamic.example/" + GITHUB_LATEST_JSON_URL:
            return httpx.Response(200, json={"version": "1.2.3"})
        pytest.fail(f"Unexpected URL {url}")

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = discover_latest_release(client=client)
    assert calls == MIRRORS_URLS + ["https://dynamic.example/" + GITHUB_LATEST_JSON_URL]
    assert result.ok and result.source_url == calls[-1]
    assert result.dynamic_mirrors == ["https://dynamic.example/"]


@pytest.mark.parametrize("success", ["mirror", "direct", "github-api"])
def test_both_docs_sites_down_try_github_proxies_then_direct(success):
    calls = []
    proxies = [prefix + GITHUB_LATEST_JSON_URL for prefix in DEFAULT_GITHUB_MIRRORS]
    assert proxies and proxies[0].startswith("https://gh-proxy.org/")
    candidates = [*proxies, GITHUB_LATEST_JSON_URL, GITHUB_API_LATEST_URL]
    target = {
        "mirror": proxies[0],
        "direct": GITHUB_LATEST_JSON_URL,
        "github-api": GITHUB_API_LATEST_URL,
    }[success]

    def handler(request):
        url = str(request.url)
        calls.append(url)
        if url != target:
            return httpx.Response(503)
        if url == GITHUB_API_LATEST_URL:
            return httpx.Response(200, json={"tag_name": "v1.2.3"})
        return httpx.Response(200, json={"version": "1.2.3"})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = discover_latest_release(client=client)
    assert calls == MIRRORS_URLS + candidates[: candidates.index(target) + 1]
    assert result.ok and result.source_url == target and result.release.version == "1.2.3"
    assert result.mirror_used == (DEFAULT_GITHUB_MIRRORS[0] if success == "mirror" else success)


def test_old_mirror_lists_skip_tls_failure_but_respect_manual_override():
    failed = "https://ghfast.top/"
    good = "https://gh-proxy.org/"
    cached = [failed, good, good.rstrip("/"), "https://GHFAST.TOP:443/"]
    assert failed not in DEFAULT_GITHUB_MIRRORS
    assert github_mirror_candidates(cached) == [good]
    assert github_mirror_candidates(cached, custom_mirror=failed) == [failed, good]


def test_multi_mirror_failover_and_dynamic_docs_mirrors():
    release_doc = {
        "version": "0.1.6.0",
        "tag": "v0.1.6.0",
        "published_at": "2026-12-25T08:00:00Z",
        "asset_name": "cloud-nte-script-v0.1.6.0-prebuilt.zip",
        "sha256": "a" * 64,
        "size": 1024,
        "download_url": "https://github.com/alphaply/cloud-nte-script/releases/download/v0.1.6.0/cloud-nte-script-v0.1.6.0-prebuilt.zip",
        "notes": "- 新特性",
    }
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        calls.append(url)
        if url.endswith("downloads/updater/mirrors.json"):
            return httpx.Response(
                200, json={"mirrors": ["https://ghfast.top/", "https://dyn-mirror.example/"]}
            )
        if url.endswith("downloads/updater/latest.json"):
            return httpx.Response(404)
        if url.startswith("https://dyn-mirror.example/"):
            raise httpx.ConnectTimeout("mirror 1 timeout")
        if url.startswith("https://mirror-1.example/"):
            return httpx.Response(502)
        if url.startswith("https://mirror-2.example/"):
            return httpx.Response(200, json=release_doc)
        return httpx.Response(500)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = discover_latest_release(
            docs_manifest_url="https://docs.example/",
            builtin_mirrors=("https://mirror-1.example/", "https://mirror-2.example/"),
            client=client,
        )

    assert result.ok is True
    assert result.release is not None
    assert result.release.version == "0.1.6.0"
    assert result.mirror_used == "https://mirror-2.example/"
    assert result.dynamic_mirrors == ["https://dyn-mirror.example/"]
    assert calls == [
        "https://docs.example/downloads/updater/mirrors.json",
        "https://docs.example/downloads/updater/latest.json",
        "https://dyn-mirror.example/" + GITHUB_LATEST_JSON_URL,
        "https://mirror-1.example/" + GITHUB_LATEST_JSON_URL,
        "https://mirror-2.example/" + GITHUB_LATEST_JSON_URL,
    ]


def test_all_mirrors_unreachable_degrades_silently(tmp_path, monkeypatch):
    monkeypatch.setenv("CLOUD_NTE_RUNTIME", "zip")
    monkeypatch.delenv("CLOUD_NTE_UPDATED_REEXEC", raising=False)
    _make_fake_project(tmp_path, version="0.1.5.8")

    def always_timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("offline")

    with httpx.Client(transport=httpx.MockTransport(always_timeout)) as client:
        service = UpdaterService(tmp_path, tmp_path / "data", http_client=client, check_timeout=1.0)
        outcome = service.run_startup_update()

    assert outcome.action == "check_failed"
    assert outcome.needs_reexec is False
    status = service.get_status()
    assert status.last_check_error is not None
    assert status.has_update is False


@pytest.mark.parametrize("read_only_cache", [False, True])
def test_offline_zip_never_downloads_cached_newer_release(tmp_path, monkeypatch, read_only_cache):
    from unittest.mock import Mock

    monkeypatch.setenv("CLOUD_NTE_RUNTIME", "zip")
    monkeypatch.delenv("CLOUD_NTE_UPDATED_REEXEC", raising=False)
    monkeypatch.delenv("CLOUD_NTE_APP_VERSION", raising=False)
    _make_fake_project(tmp_path)
    download = Mock()
    monkeypatch.setattr("cloud_nte.updater.service.download_release_archive", download)

    def offline(request):
        raise httpx.ConnectTimeout("offline")

    with httpx.Client(transport=httpx.MockTransport(offline)) as client:
        service = UpdaterService(tmp_path, tmp_path / "data", http_client=client)
        release = ReleaseInfo(version="0.1.6.0", tag="v0.1.6.0", sha256="a" * 64,
                              download_url="https://example.com/new.zip")
        save_update_state(service.state_path, {"last_release": release.model_dump()})
        assert service.get_status().has_update
        if read_only_cache:
            monkeypatch.setattr("cloud_nte.updater.service.save_update_state", Mock(side_effect=OSError))
        outcome = service.run_startup_update()
        assert outcome.action == "check_failed" and not outcome.needs_reexec
        status = service.check_for_update()
        assert status.latest_version == release.version and status.last_check_error and not status.has_update
        assert not service.apply_update().ok
        download.assert_not_called()


def test_apply_mirror_prefix_formats():
    gh = "https://github.com/alphaply/cloud-nte-script/releases/latest/download/latest.json"
    assert apply_mirror_prefix("https://mirror.example/", gh) == f"https://mirror.example/{gh}"
    assert apply_mirror_prefix("https://mirror.example", gh) == f"https://mirror.example/{gh}"
    assert apply_mirror_prefix("https://p.example/?url={url}", gh) == f"https://p.example/?url={gh}"


def test_startup_reuses_one_live_manifest_and_direct_root(tmp_path, monkeypatch):
    monkeypatch.setenv("CLOUD_NTE_RUNTIME", "zip")
    monkeypatch.delenv("CLOUD_NTE_UPDATED_REEXEC", raising=False)
    monkeypatch.delenv("CLOUD_NTE_APP_VERSION", raising=False)
    install = _make_fake_project(tmp_path / "old", version="1.0.1")
    new = _make_fake_project(tmp_path / "new", version="1.0.2")
    bundle = _load_packager().build_release_bundle(new, tmp_path / "out", tag="v1.0.2")
    root = "https://assets.example/releases/"
    archive = root + "v1.0.2/" + bundle.asset_name
    calls, reports = [], []

    def handle(request):
        url = str(request.url)
        if request.headers.get("Range"):
            return httpx.Response(206, content=b"PK") if url == archive else httpx.Response(416)
        calls.append(url)
        if url == MIRRORS_URLS[0]:
            return httpx.Response(200, json={
                "mirrors": ["https://proxy.example/"],
                "direct_mirrors": [
                    {"url": root, "enabled": False}, "file:///bad", "https://x@y.invalid/",
                    "https://invalid.example/{url}", root.rstrip("/"), {"url": root},
                ],
            })
        if url == root + "latest.json":
            return httpx.Response(200, json=bundle.latest_manifest)
        if url == archive:
            return httpx.Response(200, content=bundle.zip_path.read_bytes())
        pytest.fail(f"Unexpected request {url}")

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        service = UpdaterService(install, http_client=client, sync_deps_fn=lambda _: True,
                                 self_check_fn=lambda _: (True, "ok"))
        service.transfer_progress = lambda *args: reports.append(args)
        outcome = service.run_startup_update()
    assert outcome.action == "updated" and outcome.needs_reexec
    assert calls == [MIRRORS_URLS[0], root + "latest.json", archive]
    state = load_update_state(service.state_path)
    assert state["direct_mirrors"] == [root] and state["dynamic_mirrors"] == ["https://proxy.example/"]
    assert state["pending_version"] == "1.0.2"
    source, received, size = reports[-1]
    assert source.index == 1 and source.name == "直连源" and source.file == bundle.asset_name
    assert received == size == bundle.zip_path.stat().st_size


def archive_release(data, **kwargs):
    fields = dict(version="2", tag="v2", download_url="https://github.com/org/repo/download/v2/x.zip",
                  sha256=hashlib.sha256(data).hexdigest(), size=len(data))
    return ReleaseInfo(**{**fields, **kwargs})


def test_range_requests_overlap_and_rank_first_bytes_before_full_download(tmp_path):
    archive = b"PK" * 20000
    barrier = threading.Barrier(3, timeout=3)
    full, probes = [], []

    def handler(request):
        host = request.url.host
        if request.headers.get("Range"):
            assert request.headers["Range"] == "bytes=0-16383"
            probes.append(host)
            barrier.wait()
            if host == "github.com":
                return httpx.Response(416)
            if host == "slow.example":
                time.sleep(.045)
                return httpx.Response(200, content=archive)  # ignores Range
            return httpx.Response(206, content=archive[:16384])
        full.append(host)
        return httpx.Response(200, content=archive)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = download_release_archive(
            archive_release(archive), tmp_path / "ok.zip", client=client,
            builtin_mirrors=["https://slow.example/", "https://fast.example/"],
        )
    assert set(probes) == {"slow.example", "fast.example", "github.com"}
    assert full == ["fast.example"] and result.path.read_bytes() == archive


@pytest.mark.parametrize("failure", ["none", "slow", "timeout", "corrupt", "range_unsupported"])
def test_custom_mirror_first_and_failed_attempts_start_over(tmp_path, monkeypatch, failure):
    from types import SimpleNamespace

    from cloud_nte.updater import mirrors

    now = 0.
    full, reports, probes = [], [], []
    data = b"PK" * 4096
    monkeypatch.setattr(mirrors, "time", SimpleNamespace(monotonic=lambda: now))

    class Trickle(httpx.SyncByteStream):
        def __iter__(self):
            nonlocal now
            if failure == "timeout":
                now += 5.1
                yield data
            else:
                for _ in range(5):
                    now += 1.
                    yield b"x"
            pytest.fail("the slow response must be abandoned")

    def handler(request):
        host = request.url.host
        if request.headers.get("Range"):
            probes.append(host)
            assert host != "custom.example" and full == ["custom.example"]
            if host == "github.com" or failure == "range_unsupported":
                return httpx.Response(416)
            return httpx.Response(206, content=b"PK")
        full.append(host)
        if host == "custom.example":
            assert not probes
            if failure in {"timeout", "slow"}:
                assert request.extensions["timeout"]["read"] <= 5
                return httpx.Response(200, stream=Trickle())
            if failure in {"corrupt", "range_unsupported"}:
                return httpx.Response(200, content=b"bad")
        return httpx.Response(200, content=data)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = download_release_archive(
            archive_release(data), tmp_path / "test.zip", client=client,
            custom_mirror="https://custom.example/private/",
            builtin_mirrors=["https://backup.example/", "https://custom.example/private/"],
            transfer_progress=lambda *args: reports.append(args),
        )
    assert result.path.read_bytes() == data and not list(tmp_path.glob(".dl-*"))
    assert reports[0][0].name == "自定义镜像" and "private" not in str(reports)
    if failure == "none":
        assert not probes and full == ["custom.example"]
    else:
        assert full == ["custom.example", "backup.example"]
        source, done, size = reports[-1]
        assert (source.index, source.count, done, size) == (2, 3, len(data), len(data))
        assert source.retry_reason == {"slow": "速度过低", "timeout": "连接超时"}.get(failure, "校验失败")
        assert (source, 0, size) in reports


def test_malformed_direct_root_does_not_block_a_range_averse_origin(tmp_path):
    release = archive_release(b"zip", download_url="https://origin.example/test.zip")

    def handle(request):
        if "range" in request.headers:
            return httpx.Response(416)
        return httpx.Response(200, content=b"zip")

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        result = download_release_archive(
            release, tmp_path / "test.zip", client=client,
            direct_mirrors=["https://bad.example:invalid/releases"],
        )
    assert result.path.read_bytes() == b"zip" and result.url_used == release.download_url
    assert not list(tmp_path.glob(".dl-*"))


def test_direct_mirrors_keep_release_paths_separate_from_github_proxies(tmp_path):
    root = "https://assets.example/root"
    release = archive_release(b"zip", download_url="", asset_name="cloud file.zip")
    assert release.direct_archive_url(root) == root + "/v2/cloud%20file.zip"
    assert not archive_release(b"zip", asset_name="../outside").direct_archive_url(root)
    calls = []

    def handle(request):
        calls.append(str(request.url))
        return httpx.Response(200, content=b"zip")

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        download_release_archive(release, tmp_path / "test.zip", direct_mirrors=[root], client=client)
        other = archive_release(b"zip", download_url="https://other.example/x.zip", size=0)
        download_release_archive(other, tmp_path / "test.zip", custom_mirror="https://proxy.example/",
                                 client=client)
    assert calls == [root + "/v2/cloud%20file.zip", "https://other.example/x.zip"]


# ---------------------------------------------------------------------------
# 3. Release ZIP Packager Verification
# ---------------------------------------------------------------------------


def test_build_release_zip_includes_runtime_and_excludes_sensitive_files(tmp_path):
    packager = _load_packager()
    repo = _make_fake_project(tmp_path / "repo", version="0.1.5.9")

    # Add files that MUST be excluded from the release zip
    (repo / ".git").mkdir()
    (repo / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
    (repo / ".venv" / "bin").mkdir(parents=True)
    (repo / ".venv" / "bin" / "python").write_text("venv")
    (repo / "node_modules" / "pkg").mkdir(parents=True)
    (repo / "node_modules" / "pkg" / "index.js").write_text("nm")
    (repo / "frontend" / "node_modules" / "vite").mkdir(parents=True)
    (repo / "frontend" / "node_modules" / "vite" / "index.js").write_text("fe-nm")
    (repo / "frontend" / "src").mkdir(parents=True)
    (repo / "frontend" / "src" / "App.vue").write_text("<template/>")
    (repo / "data").mkdir()
    (repo / "data" / "cloud-nte.db").write_bytes(b"user-db")
    (repo / ".data").mkdir()
    (repo / ".data" / "admin-token").write_text("secret")
    (repo / ".env").write_text("TOKEN=secret\n")
    (repo / ".env.local").write_text("TOKEN=local\n")
    (repo / "tests").mkdir()
    (repo / "tests" / "test_secret.py").write_text("assert True\n")
    (repo / "src" / "cloud_nte" / "__pycache__").mkdir(parents=True)
    (repo / "src" / "cloud_nte" / "__pycache__" / "cli.cpython-312.pyc").write_bytes(b"pyc")

    out_dir = tmp_path / "release_out"
    result = packager.build_release_bundle(
        root=repo,
        output_dir=out_dir,
        tag="v0.1.5.9",
        commit="deadbeef" * 5,
        notes="- 离线测试打包",
    )

    assert result.zip_path.is_file()
    assert result.checksums_path.is_file()
    assert result.latest_json_path.is_file()
    assert packager.verify_bundle_zip(result.zip_path) == []

    # Check SHA256SUMS.txt and latest.json consistency
    actual_sha = hashlib.sha256(result.zip_path.read_bytes()).hexdigest()
    assert result.sha256 == actual_sha
    assert f"{actual_sha}  {result.asset_name}" in result.checksums_path.read_text(encoding="utf-8")
    latest = json.loads(result.latest_json_path.read_text(encoding="utf-8"))
    assert latest["version"] == "0.1.5.9"
    assert latest["tag"] == "v0.1.5.9"
    assert latest["sha256"] == actual_sha
    assert latest["size"] == result.zip_path.stat().st_size
    assert latest["notes"] == "- 离线测试打包"

    with zipfile.ZipFile(result.zip_path) as zf:
        names = set(zf.namelist())
        assert "pyproject.toml" in names
        assert "uv.lock" in names
        assert "src/cloud_nte/__init__.py" in names
        assert "frontend/dist/index.html" in names
        assert "src/cloud_nte/game/inspection/static/control.js" in names
        assert ".release_meta.json" in names
        meta = json.loads(zf.read(".release_meta.json").decode("utf-8"))
        assert meta["version"] == "0.1.5.9"
        assert meta["prebuilt_frontend"] is True
        assert meta["frontend_dist_sha256"]

        # Strict exclusion checks
        for forbidden_prefix in (".git/", ".venv/", "node_modules/", "frontend/node_modules/", "frontend/src/", "data/", ".data/", "tests/"):
            assert not any(n.startswith(forbidden_prefix) for n in names), f"Leaked {forbidden_prefix}"
        assert ".env" not in names
        assert ".env.local" not in names
        assert not any(n.endswith(".pyc") for n in names)


# ---------------------------------------------------------------------------
# 4. End-to-End ZIP Overlay, Data Protection, Dependency Hash & SHA256 Tampering
# ---------------------------------------------------------------------------


def test_zip_overlay_preserves_user_data_and_respects_dependency_hash(tmp_path):
    packager = _load_packager()
    install_dir = _make_fake_project(tmp_path / "install", version="0.1.5.8", uv_lock_content="lock-v1\n")
    user_snapshot = _seed_user_data(install_dir)

    # Release v0.1.5.9 with IDENTICAL pyproject+uv.lock bytes? Keep lock identical, test dep hash separately
    # First build v0.1.5.9 with SAME pyproject.toml + uv.lock (only src/frontend updated) -> dep sync MUST NOT run!
    src_same_deps = _make_fake_project(tmp_path / "src_same", version="0.1.5.8", uv_lock_content="lock-v1\n")
    (src_same_deps / "src" / "cloud_nte" / "__init__.py").write_text('__version__ = "0.1.5.9"\n', encoding="utf-8")
    (src_same_deps / "frontend" / "dist" / "index.html").write_text("<html>v0.1.5.9</html>\n", encoding="utf-8")
    bundle_same = packager.build_release_bundle(src_same_deps, tmp_path / "out1", tag="v0.1.5.9")

    sync_calls: list[Path] = []
    state_path = install_dir / ".update_state.json"

    assert dependency_manifest_hash(install_dir) == dependency_manifest_hash(src_same_deps)
    overlay1 = apply_zip_archive(
        install_dir,
        bundle_same.zip_path,
        state_path=state_path,
        target_version="0.1.5.9",
        sync_deps_fn=lambda p: (sync_calls.append(p), True)[1],
    )
    assert overlay1.deps_changed is False
    assert overlay1.deps_synced is False
    assert sync_calls == []
    assert detect_current_version(install_dir) == "0.1.5.9"
    assert "v0.1.5.9" in (install_dir / "frontend" / "dist" / "index.html").read_text(encoding="utf-8")
    _assert_user_data_intact(install_dir, user_snapshot)

    # Now confirm startup self-check clears pending_version
    confirmed = run_pending_self_check(install_dir, state_path, self_check_fn=lambda _: (True, "ok"))
    assert confirmed.ok is True
    assert load_update_state(state_path)["pending_version"] is None

    # Release v0.1.6.0 with CHANGED uv.lock -> dep sync MUST trigger and old backup pruned to 1!
    src_new_deps = _make_fake_project(tmp_path / "src_new", version="0.1.6.0", uv_lock_content="lock-v2-changed\n")
    bundle_new = packager.build_release_bundle(src_new_deps, tmp_path / "out2", tag="v0.1.6.0")
    overlay2 = apply_zip_archive(
        install_dir,
        bundle_new.zip_path,
        state_path=state_path,
        target_version="0.1.6.0",
        sync_deps_fn=lambda p: (sync_calls.append(p), True)[1],
    )
    assert overlay2.deps_changed is True
    assert overlay2.deps_synced is True
    assert len(sync_calls) == 1
    assert detect_current_version(install_dir) == "0.1.6.0"
    _assert_user_data_intact(install_dir, user_snapshot)

    # Only 1 backup retained in .update_backup/
    backups = [p for p in (install_dir / BACKUP_DIRNAME).iterdir() if p.is_dir()]
    assert len(backups) == 1


def test_sha256_tampering_aborts_before_overlay(tmp_path):
    packager = _load_packager()
    install_dir = _make_fake_project(tmp_path / "install", version="0.1.5.8")
    src_next = _make_fake_project(tmp_path / "src_next", version="0.1.5.9")
    bundle = packager.build_release_bundle(src_next, tmp_path / "out", tag="v0.1.5.9")

    tampered_bytes = bundle.zip_path.read_bytes() + b"TAMPERED"
    release = ReleaseInfo.model_validate(bundle.latest_manifest)
    dl_dir = tmp_path / "dl"

    def tampered_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=tampered_bytes)

    with httpx.Client(transport=httpx.MockTransport(tampered_handler)) as client:
        with pytest.raises(ChecksumError):
            download_release_archive(
                release,
                dl_dir / release.asset_name,
                builtin_mirrors=("https://m1.example/",),
                client=client,
            )

    # No partial zip or temp files left behind, installation untouched
    assert not (dl_dir / release.asset_name).exists()
    assert list(dl_dir.glob(".dl-*")) == []
    assert detect_current_version(install_dir) == "0.1.5.8"


def test_protected_paths_and_malicious_zip_blocked(tmp_path):
    assert is_protected_relpath("data/cloud-nte.db") is True
    assert is_protected_relpath(".data/cloud-nte.db") is True
    assert is_protected_relpath(".env") is True
    assert is_protected_relpath(".env.production") is True
    assert is_protected_relpath(".venv/bin/python") is True
    assert is_protected_relpath("logs/run.log") is True
    assert is_protected_relpath("config/local.yaml") is True
    assert is_protected_relpath(".update_backup/old") is True
    assert is_protected_relpath(".update_state.json") is True
    assert is_protected_relpath("../escape.py") is True
    assert is_protected_relpath("src/cloud_nte/cli.py") is False

    bad_zip = tmp_path / "traversal.zip"
    with zipfile.ZipFile(bad_zip, "w") as zf:
        zf.writestr("../pwned.txt", "bad")
    install_dir = _make_fake_project(tmp_path / "install", version="0.1.5.8")
    with pytest.raises(ValueError, match="路径穿越"):
        apply_zip_archive(install_dir, bad_zip, state_path=install_dir / ".update_state.json")


# ---------------------------------------------------------------------------
# 5. Startup Self-Check Failure -> Auto Rollback & Loop Prevention
# ---------------------------------------------------------------------------


def test_broken_release_auto_rolls_back_and_skips_failed_version(tmp_path, monkeypatch):
    monkeypatch.setenv("CLOUD_NTE_RUNTIME", "zip")
    monkeypatch.delenv("CLOUD_NTE_UPDATED_REEXEC", raising=False)
    packager = _load_packager()

    install_dir = _make_fake_project(tmp_path / "install", version="0.1.5.8")
    user_snapshot = _seed_user_data(install_dir)

    # Build a broken v0.1.5.9 release containing a syntax error in __init__.py!
    broken_src = _make_fake_project(
        tmp_path / "broken_v0159",
        version="0.1.5.9",
        init_body="def broken(:\n    pass\n",
    )
    bundle = packager.build_release_bundle(broken_src, tmp_path / "out", tag="v0.1.5.9")
    zip_bytes = bundle.zip_path.read_bytes()
    latest_doc = bundle.latest_manifest

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("latest.json"):
            return httpx.Response(200, json=latest_doc)
        if url.endswith(bundle.asset_name):
            return httpx.Response(200, content=zip_bytes)
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        service = UpdaterService(
            install_dir,
            install_dir / "data",
            http_client=client,
            sync_deps_fn=lambda _: True,
            self_check_fn=verify_core_imports,
        )
        downloads = []
        service.download_progress = lambda *args: downloads.append(args)
        # First startup tries to update to v0.1.5.9 -> real subprocess import probe fails -> rolls back!
        outcome1 = service.run_startup_update()
        assert downloads[0] == (1, 0, len(zip_bytes))
        assert downloads[-1] == (1, len(zip_bytes), len(zip_bytes))
        assert outcome1.action == "rolled_back"
        assert outcome1.needs_reexec is False
        assert detect_current_version(install_dir) == "0.1.5.8"
        assert '0.1.5.8' in (install_dir / "src" / "cloud_nte" / "__init__.py").read_text(encoding="utf-8")
        _assert_user_data_intact(install_dir, user_snapshot)

        status = service.get_status()
        assert "0.1.5.9" in status.skipped_failed_versions
        assert status.last_rollback is not None
        assert status.last_rollback.from_version == "0.1.5.9"
        assert status.last_rollback.to_version == "0.1.5.8"

        # Second startup MUST skip v0.1.5.9 automatically without infinite loop!
        outcome2 = service.run_startup_update()
        assert outcome2.action == "skipped_failed_version"
        assert outcome2.needs_reexec is False


def test_crash_after_restart_triggers_second_launch_rollback(tmp_path, monkeypatch):
    monkeypatch.setenv("CLOUD_NTE_RUNTIME", "zip")
    monkeypatch.delenv("CLOUD_NTE_UPDATED_REEXEC", raising=False)
    packager = _load_packager()

    install_dir = _make_fake_project(tmp_path / "install", version="0.1.5.8")
    user_snapshot = _seed_user_data(install_dir)
    next_src = _make_fake_project(tmp_path / "next_v0159", version="0.1.5.9")
    bundle = packager.build_release_bundle(next_src, tmp_path / "out", tag="v0.1.5.9")

    state_path = install_dir / ".update_state.json"
    apply_zip_archive(
        install_dir,
        bundle.zip_path,
        state_path=state_path,
        target_version="0.1.5.9",
        sync_deps_fn=lambda _: True,
    )
    assert detect_current_version(install_dir) == "0.1.5.9"

    # Simulate the restarted process crashing mid-boot after incrementing pending_attempts to 1
    state = load_update_state(state_path)
    state["pending_attempts"] = 1
    save_update_state(state_path, state)

    service = UpdaterService(install_dir, install_dir / "data")
    outcome = service.run_startup_update(no_update=True)
    assert outcome.action == "rolled_back"
    assert outcome.needs_reexec is True
    assert detect_current_version(install_dir) == "0.1.5.8"
    _assert_user_data_intact(install_dir, user_snapshot)
    assert "0.1.5.9" in load_update_state(state_path)["skipped_failed_versions"]


# ---------------------------------------------------------------------------
# 6. Git Fast-Forward Track & Docker Check-Only Track
# ---------------------------------------------------------------------------


def test_git_clean_main_fast_forward_update(tmp_path):
    env = {
        "GIT_AUTHOR_NAME": "Tester",
        "GIT_AUTHOR_EMAIL": "tester@example.com",
        "GIT_COMMITTER_NAME": "Tester",
        "GIT_COMMITTER_EMAIL": "tester@example.com",
        "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
    }
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--bare", "-b", "main", str(remote)], check=True, env=env, capture_output=True)

    upstream = _make_fake_project(tmp_path / "upstream", version="0.1.5.8")
    _init_git_repo(upstream, branch="main")
    subprocess.run(["git", "remote", "add", "origin", str(remote)], cwd=upstream, check=True, env=env, capture_output=True)
    subprocess.run(["git", "push", "-u", "origin", "main"], cwd=upstream, check=True, env=env, capture_output=True)

    local = tmp_path / "local"
    subprocess.run(["git", "clone", "-b", "main", str(remote), str(local)], check=True, env=env, capture_output=True)

    # Push a new commit to remote changing version and uv.lock
    (upstream / "pyproject.toml").write_text(
        '[project]\nname = "cloud-nte"\nversion = "0.1.5.9"\n', encoding="utf-8"
    )
    (upstream / "uv.lock").write_text("lock-v2\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=upstream, check=True, env=env, capture_output=True)
    subprocess.run(["git", "commit", "-m", "release 0.1.5.9"], cwd=upstream, check=True, env=env, capture_output=True)
    subprocess.run(["git", "push", "origin", "main"], cwd=upstream, check=True, env=env, capture_output=True)

    synced: list[Path] = []
    updated, msg, deps_synced = apply_git_update(local, sync_deps_fn=lambda p: (synced.append(p), True)[1])
    assert updated is True
    assert "fast-forward" in msg
    assert deps_synced is True
    assert len(synced) == 1
    assert detect_current_version(local) == "0.1.5.9"


def test_docker_mode_only_checks_and_never_modifies_files(tmp_path, monkeypatch):
    monkeypatch.setenv("CLOUD_NTE_RUNTIME", "docker")
    monkeypatch.delenv("CLOUD_NTE_UPDATED_REEXEC", raising=False)
    monkeypatch.delenv("CLOUD_NTE_APP_VERSION", raising=False)
    install_dir = _make_fake_project(tmp_path / "container_app", version="0.1.5.8")
    init_before = (install_dir / "src" / "cloud_nte" / "__init__.py").read_bytes()

    latest_doc = {
        "version": "0.1.6.0",
        "tag": "v0.1.6.0",
        "published_at": "2026-12-25T09:00:00Z",
        "asset_name": "cloud-nte-script-v0.1.6.0-prebuilt.zip",
        "sha256": "b" * 64,
        "size": 2048,
        "download_url": "https://github.com/alphaply/cloud-nte-script/releases/download/v0.1.6.0/cloud-nte-script-v0.1.6.0-prebuilt.zip",
        "notes": "- Docker release",
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url).endswith("latest.json"):
            return httpx.Response(200, json=latest_doc)
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        service = UpdaterService(install_dir, tmp_path / "data", http_client=client)
        outcome = service.run_startup_update()
        assert outcome.action == "docker_notice"
        assert outcome.needs_reexec is False
        assert DOCKER_UPDATE_COMMAND in outcome.message

        applied = service.apply_update()
        assert applied.ok is True
        assert applied.action == "docker_manual"
        assert applied.docker_update_command == DOCKER_UPDATE_COMMAND

    assert (install_dir / "src" / "cloud_nte" / "__init__.py").read_bytes() == init_before


# ---------------------------------------------------------------------------
# 7. FastAPI Update Routes & Active Task Guard
# ---------------------------------------------------------------------------


def test_update_api_settings_check_and_busy_guard(client, app, account, tmp_path, monkeypatch):
    monkeypatch.setenv("CLOUD_NTE_RUNTIME", "zip")
    monkeypatch.delenv("CLOUD_NTE_APP_VERSION", raising=False)
    packager = _load_packager()

    install_dir = _make_fake_project(tmp_path / "app_root", version="0.1.5.8")
    next_src = _make_fake_project(tmp_path / "next_src", version="0.1.5.9")
    bundle = packager.build_release_bundle(next_src, tmp_path / "out", tag="v0.1.5.9", notes="- API 测试更新")
    zip_bytes = bundle.zip_path.read_bytes()

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("latest.json"):
            return httpx.Response(200, json=bundle.latest_manifest)
        if url.endswith(bundle.asset_name):
            return httpx.Response(200, content=zip_bytes)
        return httpx.Response(404)

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        app.state.updater_service = UpdaterService(
            install_dir,
            app.state.settings.data_dir,
            http_client=http_client,
            sync_deps_fn=lambda _: True,
            self_check_fn=lambda _: (True, "ok"),
        )
        restarts: list[float] = []
        app.state.request_restart = lambda delay=1.0: restarts.append(delay)

        # GET status
        res = client.get("/api/v1/system/update")
        assert res.status_code == 200
        body = res.json()
        assert body["current_version"] == "0.1.5.8"
        assert body["mode"] == "zip"
        assert body["auto_update_on_start"] is True

        # POST settings validation + persistence
        bad = client.post(
            "/api/v1/system/update/settings",
            json={"auto_update_on_start": True, "update_mirror_url": "ftp://invalid"},
        )
        assert bad.status_code == 422

        saved = client.post(
            "/api/v1/system/update/settings",
            json={
                "auto_update_on_start": False,
                "update_mirror_url": "https://mirror.example",
                "docs_manifest_url": "https://cloudnte.netlify.app/",
            },
        )
        assert saved.status_code == 200
        assert saved.json()["auto_update_on_start"] is False
        assert saved.json()["update_mirror_url"] == "https://mirror.example/"
        assert saved.json()["docs_manifest_url"] == "https://cloudnte.netlify.app/"

        # POST check
        checked = client.post("/api/v1/system/update/check")
        assert checked.status_code == 200
        assert checked.json()["has_update"] is True
        assert checked.json()["latest_version"] == "0.1.5.9"
        assert checked.json()["release_notes"] == "- API 测试更新"

        # Active queued run MUST block /apply with HTTP 409!
        with app.state.sessions.begin() as db:
            run = Run(account_id=account["id"], task_id="daily_routine", status="running")
            db.add(run)
            db.flush()
            run_id = run.id

        blocked = client.post("/api/v1/system/update/apply")
        assert blocked.status_code == 409
        assert "空闲" in blocked.json()["detail"]
        assert restarts == []

        # Mark run finished -> /apply succeeds and schedules graceful restart
        with app.state.sessions.begin() as db:
            row = db.get(Run, run_id)
            assert row is not None
            row.status = "succeeded"

        applied = client.post("/api/v1/system/update/apply")
        assert applied.status_code == 200
        data = applied.json()
        assert data["ok"] is True
        assert data["action"] == "updated"
        assert data["target_version"] == "0.1.5.9"
        assert data["restart_required"] is True
        assert len(restarts) == 1
        assert detect_current_version(install_dir) == "0.1.5.9"
    finally:
        http_client.close()


def test_start_source_skips_nodejs_for_prebuilt_zip(tmp_path, monkeypatch):
    if str(SCRIPTS_DIR) not in sys.path:
        sys.path.insert(0, str(SCRIPTS_DIR))
    launcher = importlib.import_module("start_source")
    monkeypatch.setattr(launcher, "ROOT", tmp_path)
    monkeypatch.setattr(launcher, "WEB", tmp_path / "frontend")
    monkeypatch.setattr(launcher, "CACHE", tmp_path / ".bootstrap")
    (tmp_path / "frontend" / "dist").mkdir(parents=True)
    (tmp_path / "frontend" / "dist" / "index.html").write_text("<html>prebuilt</html>", encoding="utf-8")
    (tmp_path / ".release_meta.json").write_text(
        json.dumps({"prebuilt_frontend": True, "version": "0.1.5.9"}), encoding="utf-8"
    )
    monkeypatch.setattr(launcher, "node_toolchain", lambda _: pytest.fail("should not invoke Node.js"))
    launcher.build_frontend("mac-arm64")


def test_update_settings_input_validation():
    cfg = UpdateSettingsInput(auto_update_on_start=True, update_mirror_url="https://mirror.example")
    assert cfg.update_mirror_url == "https://mirror.example/"
    with pytest.raises(ValueError):
        UpdateSettingsInput(update_mirror_url="https://user:pass@evil.example/")


def test_update_api_docker_mode_and_share_link_isolation(client, app, account, tmp_path, monkeypatch):
    monkeypatch.setenv("CLOUD_NTE_RUNTIME", "docker")
    monkeypatch.delenv("CLOUD_NTE_APP_VERSION", raising=False)
    install_dir = _make_fake_project(tmp_path / "docker_app", version="0.1.5.8")
    app.state.updater_service = UpdaterService(install_dir, app.state.settings.data_dir)

    res = client.post("/api/v1/system/update/apply")
    assert res.status_code == 200
    body = res.json()
    assert body["ok"] is True
    assert body["action"] == "docker_manual"
    assert body["docker_update_command"] == DOCKER_UPDATE_COMMAND

    # Account share-link scope must NOT be able to access /system/update endpoints
    share = client.post(f"/api/v1/accounts/{account['id']}/share").json()
    share_id = share["id"]
    denied = client.get(f"/api/v1/s/{share_id}/system/update")
    assert denied.status_code in {401, 403, 404}
