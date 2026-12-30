"""Exercise the desktop layout without touching a local installation or a game account."""

import shutil
from pathlib import Path

import pytest

from cloud_nte.core import db
from cloud_nte.core.config import Settings
from cloud_nte.core.models import AppPreference
from cloud_nte.runtime.browser import TaskError
from cloud_nte.updater.models import PREFERENCE_KEY, read_settings_from_sqlite
from desktop.windows_smoke import verify_offline_vision
from scripts import inspect_game_ui


async def test_same_database_for_migrations_updater_and_inspection(tmp_path, monkeypatch):
    home = tmp_path / "用户名 #1 %20" / "AppData" / "Local" / "CloudNTE"
    settings = Settings(data_dir=home / "data")
    settings.prepare()
    package = home / "runtime" / "app" / "src" / "cloud_nte"
    shutil.copytree(Path(db.__file__).parents[1] / "migrations", package / "migrations")
    monkeypatch.setattr(db, "__file__", str(package / "core" / "db.py"))
    engine, sessions = db.make_database(settings.database_url)
    try:
        with sessions.begin() as session:
            session.add(AppPreference(key=PREFERENCE_KEY, value={"auto_update_on_start": False}))
    finally:
        engine.dispose()
    assert not read_settings_from_sqlite(settings.data_dir).auto_update_on_start
    args = inspect_game_ui.parse_args(["--data-dir", str(settings.data_dir)])
    with pytest.raises(RuntimeError, match="Select one enabled"):
        await inspect_game_ui.inspect(args)


def test_packaged_vision_on_unicode_paths(tmp_path, monkeypatch):
    cv2 = pytest.importorskip("cv2")
    monkeypatch.setattr(cv2, "imread", lambda *args: None)
    monkeypatch.setattr(cv2, "imwrite", lambda *args: False)
    verify_offline_vision(tmp_path / "诊断 录像")


def test_warehouse_protection_requires_intact_unicode_templates(tmp_path, monkeypatch):
    from cloud_nte.game.modules.auction import warehouse

    directory = tmp_path / "中文 目录" / "auction"
    directory.mkdir(parents=True)
    for filename, *_ in warehouse.KEEPSAKES.values():
        shutil.copyfile(Path(warehouse.__file__).with_name(filename), directory / filename)
    monkeypatch.setattr(warehouse, "__file__", str(directory / "warehouse.py"))
    monkeypatch.setattr(pytest.importorskip("cv2"), "imread", lambda *args: None)
    load = warehouse._keepsake_templates.__wrapped__
    assert load().keys() == warehouse.KEEPSAKES.keys()
    (directory / "bowl.png").write_bytes(b"broken")
    with pytest.raises(TaskError, match="仓库保护模板缺失或异常"):
        load()
