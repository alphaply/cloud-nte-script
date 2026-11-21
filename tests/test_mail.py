import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from cloud_nte.game.common.visual import TextHit
from cloud_nte.game.modules.daily import daily
from cloud_nte.runtime.browser import TaskError


@pytest.fixture
def game(monkeypatch):
    monkeypatch.setattr(daily.asyncio, "sleep", AsyncMock())
    button = TextHit("领取全部", 0.99, 0.128, 0.93, 0.1, 0.05)
    frames = [
        SimpleNamespace(width=1920, height=1080, pixels=index, data=f"frame-{index}".encode())
        for index in range(7)
    ]
    game = SimpleNamespace(
        phone=AsyncMock(),
        tap=AsyncMock(),
        wait_text=AsyncMock(),
        find=AsyncMock(side_effect=[None, button]),
        frame=AsyncMock(side_effect=frames),
        vision=SimpleNamespace(text=Mock(return_value={"texts": [], "scores": []})),
        dismiss_reward=AsyncMock(),
        ctx=SimpleNamespace(artifact_dir=None),
        evidence={},
    )
    return game


async def test_transient_global_empty_banner_is_preserved_while_ocr_would_be_slow(game, tmp_path):
    game.ctx = SimpleNamespace(artifact_dir=tmp_path, run_id="mail-test")

    def text(frame, roi):
        # Even if recognition takes longer than the banner, its earlier frame
        # remains available. Never read only the latest post-banner screen.
        assert game.frame.await_count == 6
        assert roi == (384, 54, 1152, 702)
        return {
            "texts": ["暂无可以领取附件的邮件"] if frame == 1 else ["邮件附件", "无名的短讯"],
            "scores": [0.9983] if frame == 1 else [0.99, 0.99],
        }

    game.vision.text.side_effect = text
    result = await daily.mail(game)
    assert result.status == "skipped" and result.verified
    assert game.tap.await_count == 2  # Open mail, then exactly one claim-all click.
    game.dismiss_reward.assert_not_awaited()
    assert (tmp_path / "mail-test_mail_feedback.png").read_bytes() == b"frame-1"


@pytest.mark.parametrize("label", ["获得物品", "获得奖励"])
async def test_confirmed_mail_reward_overlay_is_dismissed_once(game, label):
    game.vision.text.return_value = {"texts": [label], "scores": [0.99]}
    result = await daily.mail(game)
    assert result.status == "succeeded" and result.verified
    game.dismiss_reward.assert_awaited_once()
    assert game.tap.await_count == 2


async def test_delayed_persistent_reward_is_checked_after_initial_samples(game):
    game.vision.text.side_effect = [
        *({"texts": [], "scores": []} for _ in range(6)),
        {"texts": ["获得物品"], "scores": [0.99]},
    ]
    result = await daily.mail(game)
    assert result.status == "succeeded"
    assert game.frame.await_count == 7 and game.tap.await_count == 2


@pytest.mark.parametrize(
    "texts,scores",
    [
        (["邮件附件", "已领取"], [0.99, 0.99]),
        (["暂无可以领取附件的邮件"], [0.5]),
        (["如果暂无可以领取附件的邮件，请稍后再来"], [0.99]),
        (["暂无", "邮件数量：125/500"], [0.99, 0.99]),
        (["暂无可领取附件"], [0.99]),
    ],
)
async def test_one_claimed_letter_or_uncertain_ocr_never_proves_mailbox_empty(game, texts, scores):
    game.vision.text.return_value = {"texts": texts, "scores": scores}
    with pytest.raises(TaskError) as error:
        await daily.mail(game)
    assert error.value.code == "mail_claim_unconfirmed"
    assert error.value.details["sampled_frames"] == 7
    assert game.tap.await_count == 2
    game.dismiss_reward.assert_not_awaited()


async def test_empty_mailbox_never_clicks_claim_all(game):
    game.find.side_effect = [TextHit("暂无邮件", 0.99, 0.5, 0.5, 0.1, 0.1)]
    result = await daily.mail(game)
    assert result.status == "skipped" and result.verified
    assert game.tap.await_count == 1
    game.frame.assert_not_awaited()


@pytest.mark.parametrize("error", [asyncio.CancelledError(), TaskError("no_video", "lost")])
async def test_cancel_or_video_failure_during_capture_stops_without_retry(game, error):
    game.frame.side_effect = error
    with pytest.raises(type(error)):
        await daily.mail(game)
    assert game.tap.await_count == 2
    game.vision.text.assert_not_called()
