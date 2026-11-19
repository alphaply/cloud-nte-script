import asyncio
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from cloud_nte.browser import TaskError
from cloud_nte.game.heist_diagnostics import record_failure
from cloud_nte.routine import HeistConfig


def game_at_failure(tmp_path, events):
    return SimpleNamespace(
        ctx=SimpleNamespace(artifact_dir=tmp_path, run_id="run", emit=Mock(), log=Mock()),
        browser=SimpleNamespace(input=SimpleNamespace(
            release=AsyncMock(side_effect=lambda: events.append("release")))),
        capture_evidence=AsyncMock(side_effect=lambda label: events.append("snapshot") or "scene.png"),
        texts=AsyncMock(side_effect=AssertionError("Never OCR while standing in danger")))


async def test_failure_snapshot_keeps_expected_actual_and_inputs_before_retreat(tmp_path):
    events = []
    game = game_at_failure(tmp_path, events)
    error = TaskError("heist_door_missing", "交互缺失", details={"route": {
        "segment": "浔、大厅前往LG1", "checkpoint": {"index": 3, "prompt_seen": False}}})
    report = await record_failure(game, error, label="failed", phase="route")
    events.append("retreat")
    saved = json.loads((tmp_path / report["state_file"]).read_text(encoding="utf-8"))
    assert saved == report
    assert saved["context"]["route"]["checkpoint"]["prompt_seen"] is False
    assert saved["inputs_released"] and saved["screenshot"] == "scene.png"
    assert events == ["release", "snapshot", "retreat"]
    assert error.details["failure_snapshot"]["state_file"] == report["state_file"]
    game.texts.assert_not_awaited()


@pytest.mark.parametrize("failure", [TimeoutError(), RuntimeError("capture lost")])
async def test_snapshot_failure_preserves_primary_error_and_state(tmp_path, failure):
    game = game_at_failure(tmp_path, [])
    game.capture_evidence.side_effect = failure
    error = TaskError("heist_door_missing", "交互缺失")
    report = await record_failure(game, error, label="failed", phase="route")
    assert report["image_status"] == "unavailable"
    assert report["code"] == error.code == "heist_door_missing"
    assert (tmp_path / report["state_file"]).exists()


async def test_repeated_diagnostics_do_not_overwrite_previous_failures(tmp_path, monkeypatch):
    import time

    # Windows hosts can return the same nanosecond timestamp for adjacent calls.
    monkeypatch.setattr(time, "time_ns", lambda: 123)
    game = game_at_failure(tmp_path, [])
    first = await record_failure(game, TaskError("door", "first"), label="failed", phase="route")
    second = await record_failure(game, TaskError("floor", "second"), label="failed", phase="route")
    assert first["state_file"] != second["state_file"]
    assert len(list(tmp_path.glob("*.json"))) == 2
    assert game.capture_evidence.await_args_list[0] != game.capture_evidence.await_args_list[1]


async def test_slow_snapshot_is_cancelled_within_bound(tmp_path, monkeypatch):
    from cloud_nte.game import heist_diagnostics

    game = game_at_failure(tmp_path, [])
    ended = asyncio.Event()
    async def stalled(_):
        try:
            await asyncio.Event().wait()
        finally:
            ended.set()
    game.capture_evidence.side_effect = stalled
    timeout = asyncio.timeout
    bounds = []
    def short_timeout(seconds):
        bounds.append(seconds)
        return timeout(.01)
    monkeypatch.setattr(heist_diagnostics.asyncio, "timeout", short_timeout)
    report = await record_failure(game, TaskError("missing", "missing"), label="failed", phase="route")
    assert ended.is_set() and bounds == [2]
    assert report["image_status"] == "unavailable"


@pytest.mark.parametrize("code,attempts", [("heist_door_missing", 1), ("heist_laser_locked", 3)])
async def test_production_route_failure_records_then_retreats_before_any_retry(tmp_path, monkeypatch, code, attempts):
    from cloud_nte.game import heist
    from cloud_nte.game.heist_routes.HeistPathB import HeistPathB

    events = []
    game = game_at_failure(tmp_path, events)
    @asynccontextmanager
    async def party(*_):
        try:
            yield {"route": "B"}
        finally:
            events.append("party_restored")
    @asynccontextmanager
    async def adapter(*_, on_checkpoint=None, on_scene=None):
        yield SimpleNamespace(floor=0, game=game)
    monkeypatch.setattr(heist, "temporary_party", party)
    monkeypatch.setattr(heist, "RecordedRoute", adapter)
    monkeypatch.setattr(heist, "verify_camera", AsyncMock())
    monkeypatch.setattr(heist, "prepare_health", AsyncMock())
    monkeypatch.setattr(heist, "world_health", AsyncMock(return_value={}))
    enter = AsyncMock(side_effect=lambda *_, **__: events.append("enter"))
    monkeypatch.setattr(heist, "enter_round", enter)
    monkeypatch.setattr(HeistPathB, "run_path", AsyncMock(
        side_effect=TaskError(code, "关键步骤未确认")))
    monkeypatch.setattr(heist, "retreat_if_inside", AsyncMock(side_effect=lambda *_: events.append("retreat")))
    game.ctx.account_state = {}
    result = await heist.heist(game, SimpleNamespace(heist=HeistConfig(max_rounds=3, max_retries=2)))
    assert result.status == "failed"
    assert result.details["attempted_rounds"] == attempts
    assert events == ["enter", "release", "snapshot", "retreat"] * attempts + ["party_restored"]
    assert result.details["failures"][0]["diagnostic"]["context"] == {}
    assert enter.await_count == attempts
