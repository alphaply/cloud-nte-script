import pytest
from pydantic import ValidationError

from cloud_nte.core.schemas import ControlInput
from cloud_nte.orchestration.tasks import available_budget, map_hud_ready
from cloud_nte.runtime.browser import TaskError


@pytest.mark.parametrize(
    "balance", [{"free_minutes": None}, {"free_minutes": 0}, {"free_minutes": 2}]
)
def test_unknown_or_insufficient_balance_stops_before_game_entry(balance):
    with pytest.raises(TaskError):
        available_budget(balance, 300, False)


def test_free_time_reserve_and_membership():
    assert available_budget({"free_minutes": 5}, 600, False) == 180
    assert available_budget({"free_minutes": 0, "membership_days": 1}, 600, False) == 600


def test_hud_detection_accepts_compressed_health_separator_but_rejects_title():
    top = {"texts": ["F1", "F2", "F3", "F4", "B", "ESC"]}
    assert map_hud_ready(top, {"texts": ["80", "21734121734", "T"]})
    assert map_hud_ready(top, {"texts": ["80", "21734/21734"]})
    assert not map_hud_ready(top, {"texts": ["80"]})
    assert not map_hud_ready({"texts": ["进入游戏"]}, {"texts": ["123456789"]})
    sunny_street = {"texts": ["v", "F1", "F2", "F3", "F4", "B", "C"]}
    assert map_hud_ready(sunny_street, {"texts": ["80", "21734/21734", "T"]})
    assert map_hud_ready({"texts": ["F1", "F2", "F3", "F4", "B"]}, {"texts": ["21734/21734"]})
    assert map_hud_ready({"texts": ["Esc.", "F1 F2", "F3"]}, {"texts": ["21734/21734"]})
    assert not map_hud_ready({"texts": ["F1", "F2", "F3", "B"]}, {"texts": ["21734/21734"]})


def test_control_messages_are_bounded():
    for data in (
        {"type": "text", "text": "a" * 129},
        {"type": "click", "x": 2},
        {"type": "click", "x": float("nan")},
        {"type": "eval", "text": "alert(1)"},
    ):
        with pytest.raises(ValidationError):
            ControlInput.model_validate(data)
