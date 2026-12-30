import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import numpy as np
import pytest

from cloud_nte.core.models import Account, Run, RunEvent
from cloud_nte.game.common.visual import load_template
from cloud_nte.game.modules.daily import witch as module
from cloud_nte.planning.routine import RoutineConfig
from cloud_nte.runtime.browser import TaskError
from cloud_nte.web.account_activity import game_day, witch_claims


@pytest.fixture
def game(monkeypatch):
    game = SimpleNamespace(
        ctx=SimpleNamespace(account_state={}, emit=Mock()),
        tap=AsyncMock(),
        press=AsyncMock(),
        wait_map=AsyncMock(),
        find=AsyncMock(return_value=SimpleNamespace(x=0.9, y=0.93)),
        wait_text=AsyncMock(return_value=SimpleNamespace(x=0.9, y=0.93)),
        texts=AsyncMock(return_value=[SimpleNamespace(text="攻击力提升15%", score=0.99)]),
        frame=AsyncMock(return_value=SimpleNamespace(pixels=None)),
        capture_evidence=AsyncMock(),
        current=None,
    )
    monkeypatch.setattr(module, "open_witch", AsyncMock())
    monkeypatch.setattr(module, "selected_card", lambda pixels: 1)
    return game


@pytest.mark.parametrize("second_y", [.93, .96])
async def test_divination_button_accepts_only_same_row_glyphs(monkeypatch, second_y):
    game = SimpleNamespace(find=AsyncMock(return_value=None), texts=AsyncMock(return_value=[
        SimpleNamespace(text="占", score=.88, x=.89, y=.93),
        SimpleNamespace(text="卜", score=.99, x=.91, y=second_y),
    ]))
    monkeypatch.setattr(module.asyncio, "sleep", AsyncMock())
    if second_y == .93:
        assert await module.divination_button(game) == (.9, .93)
    else:
        with pytest.raises(TaskError, match="已停止提交"):
            await module.divination_button(game)


async def test_confirmed_receipt_prevents_another_submission(game, monkeypatch):
    monkeypatch.setattr(module, "read_counts", AsyncMock(side_effect=[[2, 3, 2], [2, 2, 2]]))
    result = await module.witch(game, RoutineConfig())
    assert result.verified and result.details["after"] == [2, 2, 2]
    second = await module.witch(game, RoutineConfig())
    assert second.status == "skipped" and second.verified
    assert game.tap.await_count == 2  # select card, then one submit
    assert module.open_witch.await_count == 1


async def test_ambiguous_debit_keeps_pending_journal(game, monkeypatch):
    monkeypatch.setattr(module, "read_counts", AsyncMock(side_effect=[[2, 3, 2], [2, 1, 2]]))
    with pytest.raises(TaskError, match="结果未完整核对"):
        await module.witch(game, RoutineConfig())
    with pytest.raises(TaskError, match="存在未确认提交"):
        await module.witch(game, RoutineConfig())
    assert game.tap.await_count == 2
    assert not game.ctx.emit.call_args.args[0]["details"]["verified"]


async def test_zero_allowance_does_not_submit(game, monkeypatch):
    monkeypatch.setattr(module, "read_counts", AsyncMock(return_value=[2, 0, 2]))
    assert (await module.witch(game, RoutineConfig())).status == "skipped"
    game.tap.assert_not_awaited()
    game.ctx.emit.assert_not_called()


@pytest.mark.parametrize(
    "after,valid", [([2, 2, 2], True), ([2, 3, 2], False), ([1, 2, 2], False), ([2, 1, 2], False)]
)
def test_exactly_one_target_count_changes(after, valid):
    assert module.verify_decrement([2, 3, 2], after, 1) is valid


def test_real_selected_outline_and_ambiguous_selection():
    # Fixture preserves normalized geometry but contains only the three outline crops.
    pixels = load_template(Path(__file__).parent / "fixtures/witch/outline.png")
    assert module.selected_card(pixels) == 1
    pixels[648:767, 372:386] = pixels[648:767, 814:828]
    assert module.selected_card(pixels) is None
    assert module.selected_card(np.zeros_like(pixels)) is None


def test_daily_journal_survives_restart_and_filters_identity(app, client, account):
    config, now = RoutineConfig(), time.time()
    date = game_day(now, config).isoformat()
    with app.state.sessions() as db:
        saved = db.get(Account, account["id"])
        run = Run(account_id=saved.id, task_id="routine_plan", status="failed")
        db.add(run)
        db.flush()
        for i, (uid, verified, state) in enumerate(
            [
                (saved.expected_uid, False, "pending"),
                (saved.expected_uid, True, "confirmed"),
                ("another-account", False, "pending"),
            ]
        ):
            db.add(
                RunEvent(
                    run_id=run.id,
                    created_at=now - 3 + i,
                    message="占卜回执",
                    details={
                        "step": "witch_divination",
                        "account_uid": uid,
                        "verified": verified,
                        "details": {"choice": "战斗祝福", "game_date": date, "claim_state": state},
                    },
                )
            )
        db.commit()
        assert witch_claims(db, saved, config, now=now)[f"{date}:战斗祝福"]["verified"]
        assert not witch_claims(db, saved, config, now=now + 86400)
