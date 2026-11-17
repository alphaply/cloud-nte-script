from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from cloud_nte.browser import TaskError
from cloud_nte.game.heist_settings import CAMERA, camera_values
from cloud_nte.game.visual import TextHit
from cloud_nte.routine import HeistConfig


def text(value, x, y, score=.99):
    return TextHit(value, score, x, y, .1, .03)


def test_camera_read_requires_each_setting_and_its_own_unambiguous_value():
    hits = [text("移动镜头修正", .15, .6), text("禁用", .79, .6),
            text("按下锁定镜头回正", .17, .78), text("启用", .79, .78),
            text("启用", .79, .44)]
    assert camera_values(hits) == CAMERA
    assert camera_values(hits + [text("启用", .79, .61)]) == {"按下锁定镜头回正": "启用"}
    assert camera_values([text("移动镜头修正", .15, .6), text("禁用", .79, .6, .6)]) == {}


async def test_wrong_camera_returns_to_world_without_switching_team_or_entering(monkeypatch):
    from cloud_nte.game import heist

    party = Mock(side_effect=AssertionError("must not switch teams"))
    monkeypatch.setattr(heist, "temporary_party", party)
    game = SimpleNamespace(browser=SimpleNamespace(input=AsyncMock()), phone=AsyncMock(),
        ctx=SimpleNamespace(emit=Mock(), log=Mock()),
        tap=AsyncMock(), wait_text=AsyncMock(), capture_evidence=AsyncMock(),
        texts=AsyncMock(return_value=[text("移动镜头修正", .15, .6), text("启用", .79, .6),
            text("按下锁定镜头回正", .17, .78), text("启用", .79, .78)]),
        find=AsyncMock(return_value=True), press=AsyncMock(), wait_map=AsyncMock())
    with pytest.raises(TaskError) as error:
        await heist.heist(game, SimpleNamespace(heist=HeistConfig()))
    assert error.value.code == "heist_camera_mismatch"
    party.assert_not_called()
    assert [call.args for call in game.press.await_args_list] == [("Escape",), ("Escape",)]
    game.wait_map.assert_awaited_once()


async def test_party_shortcut_does_not_hide_a_provider_error():
    from cloud_nte.game.party import open_party

    game = SimpleNamespace(find=AsyncMock(return_value=False), map_ready=AsyncMock(return_value=True),
        press=AsyncMock(), wait_text=AsyncMock(side_effect=TaskError("network_offline", "offline")),
        phone=AsyncMock())
    with pytest.raises(TaskError) as error:
        await open_party(game)
    assert error.value.code == "network_offline"
    game.phone.assert_not_awaited()
