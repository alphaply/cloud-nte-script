from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from cloud_nte.runtime.browser import TaskError
from scripts.inspect_game_ui import inspection_budget, parse_args

NOW = datetime(2026, 12, 23, 12, tzinfo=ZoneInfo("Asia/Shanghai"))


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
