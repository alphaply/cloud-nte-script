import pytest
from pydantic import ValidationError

from cloud_nte.browser import TaskError
from cloud_nte.schemas import ControlInput
from cloud_nte.tasks import available_budget


@pytest.mark.parametrize(
    "balance", [{"free_minutes": None}, {"free_minutes": 0}, {"free_minutes": 2}]
)
def test_unknown_or_insufficient_balance_stops_before_game_entry(balance):
    with pytest.raises(TaskError):
        available_budget(balance, 300, False)


def test_free_time_reserve_and_membership():
    assert available_budget({"free_minutes": 5}, 600, False) == 180
    assert available_budget({"free_minutes": 0, "membership_days": 1}, 600, False) == 600


def test_control_messages_are_bounded():
    for data in (
        {"type": "text", "text": "a" * 129},
        {"type": "click", "x": 2},
        {"type": "click", "x": float("nan")},
        {"type": "eval", "text": "alert(1)"},
    ):
        with pytest.raises(ValidationError):
            ControlInput.model_validate(data)
