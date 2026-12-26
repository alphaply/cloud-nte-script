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


@pytest.mark.parametrize("enabled", [True, False])
@pytest.mark.parametrize("failure", [True, False])
async def test_acceptance_dodge_receipt_applies_only_to_the_requested_run(monkeypatch, enabled, failure):
    import importlib

    from cloud_nte.game.inspection import actions
    from cloud_nte.game.modules.stamina import diagnostics

    previous = {"screenshots": False, "logs": True}
    game = SimpleNamespace(ctx=SimpleNamespace(run_id="inspection", artifact_dir=None, diagnostics=previous))

    async def run(current, _command):
        assert current.ctx.diagnostics.get("dodge_receipt", False) is enabled
        assert current.ctx.diagnostics["screenshots"] is False
        if failure:
            raise RuntimeError("probe interrupted")
        return {"combat": {}}

    monkeypatch.setattr(importlib, "reload", lambda module: module)
    monkeypatch.setattr(diagnostics, "run", run)
    monkeypatch.setattr(diagnostics, "clear_reward_preview", lambda game: None)
    monkeypatch.setattr(actions, "latest_frame_preview", AsyncMock())
    command = {"name": "acceptance_probe", "dodge_receipt": enabled}
    if failure:
        with pytest.raises(RuntimeError, match="probe interrupted"):
            await actions.acceptance_probe(game, command)
    else:
        assert await actions.acceptance_probe(game, command) == {"combat": {}}
    assert game.ctx.run_id == "inspection"
    assert game.ctx.diagnostics is previous and "dodge_receipt" not in previous


async def test_auction_without_video_keeps_run_id_and_receipt_without_recorder(
    tmp_path, monkeypatch
):
    import json
    import sys

    from cloud_nte.game.inspection import actions

    monkeypatch.setitem(sys.modules, "record_game_video", None)
    game = SimpleNamespace(
        ctx=SimpleNamespace(
            run_id="inspection", artifact_dir=tmp_path / "artifacts", log=lambda _: None
        )
    )

    async def bid(game, command):
        folder = actions.acceptance_directory(game, command["record_batch"]) / game.ctx.run_id
        folder.mkdir(parents=True)
        return {"run": game.ctx.run_id}

    monkeypatch.setattr(actions, "auction_live", bid)
    monkeypatch.setitem(actions.HANDLERS, "auction_live", bid)
    result = await dispatch(
        game, dict(name="auction_live", record_batch="test", record_video=False)
    )
    assert result["run"].startswith("auction_live_") and game.ctx.run_id == "inspection"
    receipt = tmp_path / "acceptance-test" / result["run"] / "receipt.json"
    assert json.loads(receipt.read_text()) == result
