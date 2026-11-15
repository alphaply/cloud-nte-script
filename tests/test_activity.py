from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from cloud_nte.browser import TaskError
from cloud_nte.game import daily
from cloud_nte.game.visual import TextHit


def hit(text, x=0.217, y=0.223, score=0.99):
    return TextHit(text, score, x, y, 0.03, 0.05)


@pytest.mark.parametrize("value", [0, 30, 70, 100])
async def test_current_activity_is_separate_from_reward_thresholds(value):
    game = SimpleNamespace(
        texts=AsyncMock(
            return_value=[
                hit(str(value)),
                hit("活跃度", y=0.261),
                hit("20", x=0.356, y=0.265),
                hit("100", x=0.857, y=0.265),
            ]
        )
    )
    assert await daily.read_activity(game) == value


@pytest.mark.parametrize(
    "values",
    [
        [hit("20", x=0.356), hit("活跃度", y=0.261)],
        [hit("0")],
        [hit("0"), hit("100"), hit("活跃度", y=0.261)],
        [hit("101"), hit("活跃度", y=0.261)],
        [hit("0"), hit("活跃度", y=0.19)],
        [hit("0", score=0.6), hit("活跃度", y=0.261)],
    ],
)
async def test_missing_ambiguous_or_unlabelled_activity_stops(monkeypatch, values):
    monkeypatch.setattr(daily, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    game = SimpleNamespace(texts=AsyncMock(return_value=values))
    with pytest.raises(TaskError) as error:
        await daily.read_activity(game)
    assert error.value.code == "activity_unreadable"


async def test_claim_waits_for_counter_animation_without_second_click(monkeypatch):
    monkeypatch.setattr(daily, "read_activity", AsyncMock(side_effect=[0, 0, 30]))
    monkeypatch.setattr(daily, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    game = SimpleNamespace(tap=AsyncMock())
    assert await daily.claim_activity(game, hit("领取"), 0) == 30
    game.tap.assert_awaited_once()


async def test_unchanged_counter_never_repeats_claim(monkeypatch):
    monkeypatch.setattr(daily, "read_activity", AsyncMock(return_value=0))
    monkeypatch.setattr(daily, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    monkeypatch.setattr(daily, "time", SimpleNamespace(monotonic=iter([0, 0, 7]).__next__))
    game = SimpleNamespace(tap=AsyncMock())
    with pytest.raises(TaskError) as error:
        await daily.claim_activity(game, hit("领取"), 0)
    assert error.value.code == "activity_claim_unconfirmed"
    game.tap.assert_awaited_once()
