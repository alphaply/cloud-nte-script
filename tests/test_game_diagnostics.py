from types import SimpleNamespace
from unittest.mock import AsyncMock

from cloud_nte.game import runner
from cloud_nte.orchestration import tasks
from cloud_nte.runtime.browser import TaskError


async def test_lost_video_keeps_last_verified_game_frame_and_failure_stage(monkeypatch, tmp_path):
    site = SimpleNamespace(
        open=AsyncMock(),
        require_identity=AsyncMock(),
        ready_balance=AsyncMock(return_value={"free_minutes": 30}),
        enter_game=AsyncMock(),
        exit_game=AsyncMock(),
    )
    monkeypatch.setattr(runner, "CloudSite", lambda browser: site)

    async def lost_video(ctx):
        ctx._last_game_frame = b"previous verified game frame"
        raise TaskError("no_video", "video disappeared")

    monkeypatch.setattr(tasks, "enter_world", lost_video)
    browser = SimpleNamespace(input=SimpleNamespace(release=AsyncMock()))
    ctx = tasks.TaskContext(
        browser,
        "12345",
        lambda message: None,
        lambda event: None,
        artifact_dir=tmp_path,
        run_id="fixture",
    )
    operation = AsyncMock()
    result = await runner.run_game(ctx, runner.RoutineParams(timeout_seconds=120), operation)
    assert result["code"] == "no_video" and result["details"]["stage"] == "enter_world"
    assert (tmp_path / result["evidence"]["last_game_frame"]).read_bytes() == ctx._last_game_frame
    operation.assert_not_awaited()
    browser.input.release.assert_awaited_once()
    site.exit_game.assert_awaited_once()
