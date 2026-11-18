from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from cloud_nte.game import heist_session


@pytest.mark.parametrize("remaining,retained", [(600, True), (597, True), (593, False)])
async def test_retaining_requires_timer_to_freeze_not_just_a_menu(monkeypatch, remaining, retained):
    clock = SimpleNamespace(now=0)
    async def sleep(seconds):
        clock.now += seconds
    monkeypatch.setattr(heist_session, "time", SimpleNamespace(monotonic=lambda: clock.now, time=lambda: clock.now))
    monkeypatch.setattr(heist_session.asyncio, "sleep", sleep)
    monkeypatch.setattr(heist_session, "exit_dialog", AsyncMock(return_value=True))
    monkeypatch.setattr(heist_session, "cancel_exit", AsyncMock())
    game = SimpleNamespace(browser=SimpleNamespace(input=AsyncMock()), press=AsyncMock(),
                           ctx=SimpleNamespace(log=Mock()), capture_evidence=AsyncMock(),
                           current=SimpleNamespace(captured_at=0))
    values = iter([(600, 0), (remaining, 7)])
    async def read_timer(_):
        value, captured = next(values)
        game.current.captured_at = captured
        return value
    monkeypatch.setattr(heist_session, "timer_seconds", read_timer)
    assert await heist_session.retain(game, {"runner": 2}, 1) == retained
    assert bool(getattr(game.ctx, "heist_diagnostic_pause", None)) == retained


async def test_unreadable_timer_does_not_leave_a_claimed_pause(monkeypatch):
    monkeypatch.setattr(heist_session, "timer_seconds", AsyncMock(return_value=None))
    game = SimpleNamespace(browser=SimpleNamespace(input=AsyncMock()), press=AsyncMock(),
                           ctx=SimpleNamespace(log=Mock()))
    assert not await heist_session.retain(game, {}, 1)
    game.press.assert_not_awaited()


async def test_cancel_retries_only_while_the_same_exit_dialog_is_still_visible(monkeypatch):
    monkeypatch.setattr(heist_session, "exit_dialog", AsyncMock(side_effect=[True, True, False]))
    game = SimpleNamespace(wait_text=AsyncMock(return_value=SimpleNamespace(x=.4, y=.66)), tap=AsyncMock())
    await heist_session.cancel_exit(game)
    assert game.tap.await_count == 2
