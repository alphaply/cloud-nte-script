from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from cloud_nte.game.inspection.actions import dispatch, preflight_reload


def test_reload_preflight_detects_incomplete_edit_without_executing_source(tmp_path):
    module = tmp_path / "action.py"
    module.write_text("raise RuntimeError('must not execute')\n", encoding="utf-8")
    first = preflight_reload(tmp_path)
    module.write_text("def unfinished(\n", encoding="utf-8")
    with pytest.raises(SyntaxError):
        preflight_reload(tmp_path)
    module.write_text("raise RuntimeError('repaired')\n", encoding="utf-8")
    repaired = preflight_reload(tmp_path)
    assert repaired["source_revision"] != first["source_revision"]
    assert repaired["source_files"] == 1


async def test_status_reads_video_without_input_or_image_recognition():
    page = SimpleNamespace(evaluate=AsyncMock(return_value={"frames": 42}))
    game = SimpleNamespace(browser=SimpleNamespace(page=page))
    result = await dispatch(game, {"name": "session_status"})
    assert result["video"]["frames"] == 42 and result["owner_pid"] > 0


async def test_extension_dispatch_rejects_arbitrary_names_before_touching_browser():
    with pytest.raises(ValueError, match="Unknown inspection action"):
        await dispatch(None, {"name": "os.system"})
