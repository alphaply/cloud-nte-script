from datetime import datetime
from unittest.mock import AsyncMock, Mock
from zoneinfo import ZoneInfo

import pytest

from cloud_nte.runtime.browser import TaskError
from scripts import inspect_game_ui
from scripts.inspect_game_ui import inspection_budget, parse_args

NOW = datetime(2026, 12, 23, 12, tzinfo=ZoneInfo("Asia/Shanghai"))


async def test_only_explicit_conflict_relogs_in_after_ten_minutes(monkeypatch):
    with pytest.raises(SystemExit):
        parse_args(["--retry-account-in-use"])
    args = parse_args(["--account-id", "one", "--retry-account-in-use", "--seconds", "2000"])
    pause = AsyncMock()
    clock = Mock(monotonic=Mock(side_effect=[0, 50, 650]))
    conflict = TaskError("account_in_use", "异地登录", "waiting_login")
    run = AsyncMock(side_effect=[conflict, None])
    monkeypatch.setattr(inspect_game_ui, "inspect", run)
    monkeypatch.setattr(inspect_game_ui, "time", clock)
    monkeypatch.setattr(inspect_game_ui.asyncio, "sleep", pause)
    await inspect_game_ui.inspect_with_relogin(args)
    pause.assert_awaited_once_with(600)
    assert run.await_count == 2 and run.await_args.args[0].seconds == 1350
    assert run.await_args.args[0].account_id == "one"
    assert args.seconds == 2000


@pytest.mark.parametrize(
    "enabled,code,seconds",
    [
        (False, "account_in_use", 900),
        (True, "account_in_use", 600),
        (True, "no_video", 900),
        (True, "account_mismatch", 900),
    ],
)
async def test_other_failures_and_short_deadlines_never_relogin(
    monkeypatch, enabled, code, seconds
):
    args = parse_args(["--account-id", "one", "--seconds", str(seconds)])
    args.retry_account_in_use = enabled
    pause = AsyncMock()
    run = AsyncMock(side_effect=TaskError(code, "stop", "waiting_login"))
    monkeypatch.setattr(inspect_game_ui, "inspect", run)
    monkeypatch.setattr(inspect_game_ui.asyncio, "sleep", pause)
    with pytest.raises(TaskError):
        await inspect_game_ui.inspect_with_relogin(args)
    run.assert_awaited_once()
    pause.assert_not_awaited()


def test_inspection_timer_is_optional_without_buying_extra_time():
    assert parse_args([]).seconds is None
    assert parse_args(["--seconds", "90"]).seconds == 90
    with pytest.raises(SystemExit):
        parse_args(["--seconds", "0"])
    member = dict(membership_days=16, free_minutes=0, paid_minutes=400)
    timer, cutoff = inspection_budget(member, None, now=NOW)
    assert timer is None and cutoff == 15 * 86400 + 12 * 3600 - 120
    assert inspection_budget(member, 900, now=NOW) == (900, 900)
    free = dict(free_minutes=15, paid_minutes=300)
    assert inspection_budget(free, None) == (780, 780)
    assert inspection_budget(free, 3600) == (780, 780)
    assert inspection_budget(free, 300) == (300, 300)
    for minutes in [None, 0, 1, 2]:
        with pytest.raises(TaskError, match="不足|未知"):
            inspection_budget(dict(free_minutes=minutes, paid_minutes=300), None)


@pytest.mark.parametrize(
    "stamp", ["2026年12月23日 12:10", "2026-12-23T12:10:00", "2026/12/23 12:10", "2026.12.23 12:10"]
)
def test_membership_expiry_and_shutdown_margin_override_requested_timer(stamp):
    balance = dict(membership_days=1, membership_expires_at=stamp, free_minutes=0)
    assert inspection_budget(balance, None, now=NOW) == (None, 480)
    assert inspection_budget(balance, 900, now=NOW) == (480, 480)
    with pytest.raises(TaskError):
        inspection_budget(dict(balance, membership_expires_at="2026-12-23 12:01"), None, now=NOW)
