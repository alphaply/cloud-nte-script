import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from cloud_nte.game import runner
from cloud_nte.game.common import screen_recovery
from cloud_nte.game.common.visual import TextHit, VisualGame
from cloud_nte.planning.routine import RoutineConfig
from cloud_nte.runtime.browser import TaskError


def income_hits():
    return [
        TextHit(**item)
        for item in json.loads(
            Path("tests/fixtures/exhibition_income_ocr.json").read_text(encoding="utf-8")
        )
    ]


def test_actual_colon_labels_resolve_paired_buttons_not_income_numbers():
    controls = screen_recovery.income_controls(income_hits())
    assert controls["claim"].text == "领取"
    assert controls["cancel"].x < 0.5 < controls["claim"].x


@pytest.mark.parametrize("missing", ["展览柜收益", "取消", "领取", "可领取收益："])
def test_partial_or_unrelated_dialog_is_not_actionable(missing):
    assert screen_recovery.income_controls([h for h in income_hits() if h.text != missing]) is None


async def test_recovery_cancels_income_even_with_world_hud_visible(monkeypatch):
    game = object.__new__(VisualGame)
    game.ctx = SimpleNamespace(emit=Mock())
    game.current = None
    game.texts = AsyncMock(side_effect=[income_hits(), []])
    game.tap = AsyncMock()
    game.map_ready = AsyncMock(return_value=True)
    game.press = AsyncMock()
    game.dismiss_reward = AsyncMock()
    await game.ensure_map()
    game.tap.assert_awaited_once_with(0.3958333333333333, 0.7185185185185186, settle=0.8)
    game.press.assert_not_awaited()
    assert game.map_ready.await_count == 1


async def test_failed_screen_recovery_does_not_run_or_blame_later_modules(monkeypatch):
    monkeypatch.setattr(
        runner, "pearls", AsyncMock(side_effect=TaskError("panel_unknown", "收益页未确认"))
    )
    next_step = AsyncMock()
    monkeypatch.setattr(runner, "fountain", next_step)
    game = SimpleNamespace(
        ctx=SimpleNamespace(emit=Mock()),
        capture_evidence=AsyncMock(),
        browser=SimpleNamespace(input=SimpleNamespace(release=AsyncMock())),
        ensure_map=AsyncMock(side_effect=TaskError("map_not_ready", "无法恢复")),
    )
    result = await runner.execute_steps(game, RoutineConfig(), ["pearls", "fountain", "gifts"])
    assert [step["status"] for step in result["steps"]] == ["failed", "skipped", "skipped"]
    assert result["steps"][1]["details"]["blocked_by"] == "pearls"
    next_step.assert_not_awaited()
    game.browser.input.release.assert_awaited_once()
