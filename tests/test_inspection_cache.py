"""The diagnostic cache must never adopt an existing user's captures."""

import json
import os
import time

import pytest

from cloud_nte.orchestration.inspection_cache import MANIFEST, InspectionCache, signature


def put(p, age=0, data=b"data"):
    p.write_bytes(data)
    then = time.time() - age * 86400
    os.utime(p, (then, then))
    return p


def test_only_registered_transient_files_expire(tmp_path):
    cache = InspectionCache(tmp_path, 3)
    legacy = put(tmp_path / "inspection_legacy.png", 30)
    protected = [
        put(tmp_path / name, 5)
        for name in ("demo.png", "commands.jsonl", "preset.json", "offer.mp4", "viewer.json")
    ]
    for file in protected:
        cache.remember(file.name)
    screenshot = put(tmp_path / "inspection_paused.png", 2)
    cache.remember(screenshot.name)
    progress = put(cache.log_path("progress"), 1)
    stream = put(cache.log_path("stream"), 4)
    cache.close()
    assert not stream.exists()
    assert all(p.exists() for p in (legacy, *protected, screenshot, progress))
    reopened = InspectionCache(tmp_path, 3)
    assert reopened.summary()["tracked_bytes"] == 8
    assert reopened.summary()["root_bytes"] > 8
    reopened.trim(now=time.time() + 1.5 * 86400)
    assert not screenshot.exists() and progress.exists()
    assert legacy.exists() and all(p.exists() for p in protected)


def test_limit_oldest_first_preserves_replacements_reports_pins_and_archives(tmp_path):
    cache = InspectionCache(tmp_path, 3)
    paths = [put(tmp_path / f"inspection_{i}.png", age=2 - i * 0.2) for i in range(6)]
    for file in paths:
        cache.remember(file.name)
    (tmp_path / "inspection_0.png.keep").touch()
    (tmp_path / "result.md").write_text("![记录](inspection_1.png)", encoding="utf-8")
    paths[2].write_bytes(b"edited after registration")
    archive = tmp_path / "acceptance-stage"
    archive.mkdir()
    fixed = put(archive / "inspection_1.png", 7)
    cache.trim(limit=8)
    assert not paths[3].exists()
    assert all(p.exists() for p in [*paths[:3], *paths[4:], fixed])
    (tmp_path / ".keep").touch()
    InspectionCache(tmp_path, 3).trim(limit=0)
    assert all(p.exists() for p in [*paths[:3], *paths[4:], fixed])


def test_corrupt_index_traversal_and_links_are_not_candidates(tmp_path):
    folder = tmp_path / "console"
    folder.mkdir()
    index = folder / MANIFEST
    index.write_bytes(b"bad json")
    outside = put(tmp_path / "inspection_1.png", 9)
    local = put(folder / "notes.json", 9)
    assert not InspectionCache(folder, 3).entries
    try:
        (folder / "inspection_2.png").symlink_to(outside)
    except OSError:
        pytest.skip("symlinks unavailable")
    index.write_text(
        json.dumps(
            {
                "../inspection_1.png": signature(outside),
                "inspection_2.png": signature(outside),
                "notes.json": signature(local),
                "inspection_3.png": ["invalid", 1],
            }
        )
    )
    InspectionCache(folder, 3).trim(limit=0)
    assert outside.exists() and local.exists() and (folder / "inspection_2.png").is_symlink()


def test_controller_runs_console_cleanup_with_diagnostic_retention(client, settings):
    root = settings.data_dir / "game-inspection"
    root.mkdir(exist_ok=True)
    cache = InspectionCache(root, 10)
    file = put(root / "inspection_older.png", 5)
    cache.remember(file.name)
    cache.close()
    assert file.exists()
    client.app.state.controller._cleanup_expired()
    assert not file.exists()


def test_long_inspection_rotates_logs_and_uses_existing_protections(tmp_path, monkeypatch):
    monkeypatch.setattr("cloud_nte.orchestration.inspection_cache.LOG_CHUNK", 40)
    cache = InspectionCache(tmp_path, 3)
    old = put(tmp_path / "inspection_old.png", 5)
    cache.remember(old.name)
    write = cache.log_writer("stream")
    records = [dict(n=n, label="画面") for n in range(4)]
    for row in records:
        write(row)
    paths = sorted(tmp_path.glob("stream-*.jsonl"))
    assert not old.exists() and len(paths) == 4
    assert [json.loads(p.read_text()) for p in paths] == records
    assert cache.logs == [paths[-1].name]
    assert paths[-1].name not in cache.entries
    paths[1].with_suffix(".jsonl.keep").touch()
    cache.trim(limit=0)
    assert [p.exists() for p in paths] == [False, True, False, True]
    cache.close()
    assert paths[-1].name in InspectionCache(tmp_path, 3).entries
