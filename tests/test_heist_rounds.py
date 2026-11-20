from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from cloud_nte.browser import TaskError
from cloud_nte.game.modules.heist import task
from cloud_nte.game.modules.heist.config import HeistConfig


@pytest.mark.parametrize("missing,restore_timeout", [(False, False), (False, True), (True, False)])
async def test_two_rounds_one_party_and_verified_receipts(monkeypatch, missing, restore_timeout):
    events = []
    order = []
    game = SimpleNamespace(checkpoint=AsyncMock(), ctx=SimpleNamespace(emit=events.append, log=Mock()))
    config = HeistConfig(max_rounds=2)
    @asynccontextmanager
    async def party(game, config):
        order.append("team")
        yield {}
        order.append("restore")
        if restore_timeout:
            raise TaskError("party_restore_unconfirmed", "恢复超时")
    async def play(game, roles, *, at_npc, max_minutes):
        order.append("npc" if at_npc else "initial")
        if at_npc and missing:
            raise TaskError("heist_npc_unconfirmed", "未确认小吱")
        return {"round_completed": True, "reward_source": "settlement"}
    monkeypatch.setattr(task, "configured_party", party)
    monkeypatch.setattr(task, "verify_camera", AsyncMock(return_value={}))
    monkeypatch.setattr(task, "replay_round", play)
    monkeypatch.setattr(task, "record_failure", AsyncMock(return_value={}))
    result = await task.heist(game, SimpleNamespace(heist=config))
    assert order == ["team", "initial", "npc", "restore"]
    assert result.status == ("partial" if missing else "succeeded")
    assert bool(result.details.get("restore_warning")) == restore_timeout
    assert len([e for e in events if e["type"] == "heist_round"]) == (1 if missing else 2)
    assert result.details["attempted_rounds"] == 2


async def test_missing_npc_sends_no_interaction_or_travel():
    game = SimpleNamespace(find=AsyncMock(return_value=None), ensure_map=AsyncMock(),
                           wait_text=AsyncMock(side_effect=TaskError("game_page_not_recognized", "missing")))
    playback = SimpleNamespace(send_key=AsyncMock())
    with pytest.raises(TaskError, match="未确认小吱") as err:
        await task.enter_panel(game, playback, at_npc=True)
    assert err.value.code == "heist_npc_unconfirmed"
    playback.send_key.assert_not_awaited()
