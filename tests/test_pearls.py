import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from cloud_nte.game.common.visual import TextHit
from cloud_nte.game.modules.daily import pearls
from cloud_nte.runtime.browser import TaskError


def game():
    return SimpleNamespace(
        wait_text=AsyncMock(),
        click_text=AsyncMock(),
        capture_evidence=AsyncMock(),
        dismiss_reward=AsyncMock(),
        tap=AsyncMock(),
        texts=AsyncMock(
            return_value=[
                TextHit(**item)
                for item in json.loads(
                    Path("tests/fixtures/exhibition_income_ocr.json").read_text(encoding="utf-8")
                )
            ]
        ),
        markers=AsyncMock(return_value=[TextHit("pearl", 1, 0.47, 0.54, 0.04, 0.05)]),
    )


async def test_claim_verifies_observed_reward_instead_of_earlier_pending_income(monkeypatch):
    monkeypatch.setattr(pearls, "open_leisure", AsyncMock())
    # Passive income grows while navigating. Confirm the awarded amount, not
    # the earlier pending counter, and tolerate a delayed asset refresh.
    monkeypatch.setattr(pearls, "amount", AsyncMock(side_effect=[1000, 100, 105, 1000, 1105]))
    monkeypatch.setattr(pearls.asyncio, "sleep", AsyncMock())
    panel = game()
    result = await pearls.pearls(panel)
    assert result.verified and result.details["pearls_claimed"] == 105
    assert [c.args[0] for c in panel.click_text.await_args_list] == ["前往领取"]
    panel.tap.assert_awaited_once_with(0.6046875, 0.7185185185185186, settle=0.5)
    panel.dismiss_reward.assert_awaited_once()


async def test_zero_pending_is_verified_without_claiming(monkeypatch):
    monkeypatch.setattr(pearls, "open_leisure", AsyncMock())
    monkeypatch.setattr(pearls, "amount", AsyncMock(side_effect=[1000, 0]))
    panel = game()
    result = await pearls.pearls(panel)
    assert result.status == "skipped" and result.verified
    panel.click_text.assert_not_awaited()


@pytest.mark.parametrize("failure", ["feedback", "icon", "balance"])
async def test_uncertain_claim_never_resubmits(monkeypatch, failure):
    monkeypatch.setattr(pearls, "open_leisure", AsyncMock())
    amounts = [1000, 100, 105]
    if failure == "balance":
        amounts += [TaskError("pearl_amount_unreadable", "unreadable")]
    monkeypatch.setattr(pearls, "amount", AsyncMock(side_effect=amounts))
    panel = game()
    if failure == "feedback":

        async def wait(label, *args, **kwargs):
            if label == "获得物品":
                raise TaskError("game_page_not_recognized", "no reward feedback")

        panel.wait_text = AsyncMock(side_effect=wait)
    elif failure == "icon":
        panel.markers.return_value = []
    with pytest.raises(TaskError) as error:
        await pearls.pearls(panel)
    assert error.value.details["claim_submitted"]
    assert panel.tap.await_count == 1


async def test_unknown_income_panel_never_submits(monkeypatch):
    monkeypatch.setattr(pearls, "open_leisure", AsyncMock())
    monkeypatch.setattr(pearls, "amount", AsyncMock(side_effect=[1000, 100]))
    monkeypatch.setattr(pearls.asyncio, "sleep", AsyncMock())
    panel = game()
    panel.texts.return_value = [TextHit("领取", 1, 0.6, 0.72, 0.03, 0.03)]
    with pytest.raises(TaskError) as error:
        await pearls.pearls(panel)
    assert error.value.code == "pearl_panel_unconfirmed"
    panel.tap.assert_not_awaited()


async def test_amount_retries_and_uses_wide_fallback_for_isolated_zero(monkeypatch):
    monkeypatch.setattr(pearls.asyncio, "sleep", AsyncMock())
    panel = game()
    panel.texts = AsyncMock(
        side_effect=[
            [],
            [],
            [TextHit("展览柜收益", 0.99, 0.13, 0.25, 0.1, 0.03), TextHit("0", 0.72, 0.17, 0.31, 0.015, 0.03)],
        ]
    )
    assert await pearls.amount(panel, pearls.PENDING, fresh=False) == 0


async def test_amount_unreadable_captures_required_evidence(monkeypatch):
    monkeypatch.setattr(pearls.asyncio, "sleep", AsyncMock())
    panel = game()
    panel.texts = AsyncMock(return_value=[TextHit("abc", 0.95, 0.72, 0.05, 0.04, 0.03)])
    with pytest.raises(TaskError) as error:
        await pearls.amount(panel, pearls.ASSETS)
    assert error.value.code == "pearl_amount_unreadable"
    assert error.value.details["observed_texts"] == ["abc"]
    panel.capture_evidence.assert_awaited_once_with("pearl_amount_unreadable", required=True)
