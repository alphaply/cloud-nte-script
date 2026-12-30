import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from cloud_nte.game.common.visual import GameFrame, TextHit, VisualGame, load_template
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


@pytest.mark.parametrize("before", [4_818_594, 4_818_595])
async def test_auction_income_stays_in_current_lobby_and_checks_wallet(monkeypatch, before):
    monkeypatch.setattr(pearls, "open_leisure", AsyncMock())
    monkeypatch.setattr(pearls, "amount", AsyncMock(side_effect=[before, 198990, 199000, 5017594]))
    panel = game()
    work = pearls.claim_lobby_income(panel, expected_assets=4_818_594)
    if before == 4_818_594:
        result = await work
        assert result.verified and result.details["pearls_claimed"] == 199000
        panel.tap.assert_awaited_once()
    else:
        with pytest.raises(TaskError, match="领取前资产"):
            await work
        panel.click_text.assert_not_awaited()
        panel.tap.assert_not_awaited()
    pearls.open_leisure.assert_not_awaited()


@pytest.mark.parametrize("left,top", [(925, 565), (925, 567), (861, 557)])
async def test_reward_region_includes_centred_and_paired_pearls(monkeypatch, left, top):
    pytest.importorskip("cv2")
    np = pytest.importorskip("numpy")
    marker = load_template(Path(pearls.__file__).parents[2] / "assets/pearl_currency.png")
    pixels = np.zeros((1080, 1920, 3), dtype=np.uint8)
    h, w = marker.shape[:2]
    pixels[top : top + h, left : left + w] = marker
    panel = game()
    visual = object.__new__(VisualGame)
    visual.frame = AsyncMock(return_value=GameFrame(pixels, b"", 1920, 1080, 1))
    panel.markers = visual.markers
    read = AsyncMock(side_effect=[5_167_476, 32_050, 32_063, 5_199_539])
    monkeypatch.setattr(pearls, "amount", read)
    result = await pearls.claim_lobby_income(panel, expected_assets=5_167_476)
    assert result.details["verified_by"] == "reward"
    assert result.details["pearls_claimed"] == 32_063
    x, y, width, height = read.await_args_list[2].args[1]
    assert x < (left + w / 2 + 14) / 1920 < x + width
    assert y < (top + 72) / 1080 < y + height
    panel.dismiss_reward.assert_awaited_once()
    panel.tap.assert_awaited_once()


@pytest.mark.parametrize("failure", ["absent", "duplicate", "unreadable", "wrong_number",
                                     "resource_missing", "resource_unreadable"])
async def test_ambiguous_receipt_dismisses_then_confirms_real_wallet_and_reset(monkeypatch, failure):
    panel = game()
    readings = [5_167_476, 32_050]
    if failure in {"absent", "duplicate"}:
        panel.markers.return_value *= 0 if failure == "absent" else 2
    elif failure.startswith("resource_"):
        panel.markers.side_effect = TaskError(failure, "无法识别奖励图标")
    elif failure == "unreadable":
        readings.append(TaskError("pearl_amount_unreadable", "unreadable"))
    else:
        readings.append(32_083)
    readings.extend([5_167_476, 5_199_539, 0])
    read = AsyncMock(side_effect=readings)
    monkeypatch.setattr(pearls, "amount", read)
    monkeypatch.setattr(pearls.asyncio, "sleep", AsyncMock())
    result = await pearls.claim_lobby_income(panel, expected_assets=5_167_476)
    assert result.verified and result.details["pearls_claimed"] == 32_063
    assert result.details["verified_by"] == "balance_and_reset"
    assert [c.args[1] for c in read.await_args_list[-3:]] == [
        pearls.ASSETS, pearls.ASSETS, pearls.PENDING,
    ]
    assert read.await_args.kwargs == {"fresh": False}
    panel.dismiss_reward.assert_awaited_once()
    panel.tap.assert_awaited_once()


@pytest.mark.parametrize("failure", ["feedback", "balance", "not_reset", "no_credit"])
async def test_uncertain_claim_never_resubmits(monkeypatch, failure):
    monkeypatch.setattr(pearls, "open_leisure", AsyncMock())
    amounts = [1000, 100]
    if failure == "balance":
        amounts += [105, TaskError("pearl_amount_unreadable", "unreadable")]
    elif failure in {"not_reset", "no_credit"}:
        amounts += [1105, 100] if failure == "not_reset" else [1000]
        monkeypatch.setattr(pearls, "time", SimpleNamespace(monotonic=iter([0, 1, 10]).__next__))
        monkeypatch.setattr(pearls.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(pearls, "amount", AsyncMock(side_effect=amounts))
    panel = game()
    if failure == "feedback":

        async def wait(label, *args, **kwargs):
            if label == "获得物品":
                raise TaskError("game_page_not_recognized", "no reward feedback")

        panel.wait_text = AsyncMock(side_effect=wait)
    elif failure in {"not_reset", "no_credit"}:
        panel.markers.return_value = []
    with pytest.raises(TaskError) as error:
        await pearls.pearls(panel)
    assert error.value.details["claim_submitted"]
    assert panel.tap.await_count == 1
    assert panel.dismiss_reward.await_count == int(failure != "feedback")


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
