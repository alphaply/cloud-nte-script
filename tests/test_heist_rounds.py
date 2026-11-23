from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call

import pytest

from cloud_nte.game.modules.heist import task
from cloud_nte.game.modules.heist.config import HeistConfig
from cloud_nte.game.modules.heist.routes.browser import BrowserHeist
from cloud_nte.game.modules.heist.routes.HeistPathC import HeistPathC
from cloud_nte.runtime.browser import TaskError


@pytest.mark.parametrize("route,floor", [("B", 1), ("B", 2)])
@pytest.mark.parametrize("diagnose", [False, True])
async def test_elevator_floor_ocr_only_for_diagnostics(route, floor, diagnose):
    stage = f"elevator{floor}"
    async def wait_for(predicate, **_):
        return await predicate()

    playback = SimpleNamespace(
        roles={"route": route}, stop_after=stage if diagnose else None, verify_start=None,
        team_hud_matches=AsyncMock(side_effect=[False, True]), wait_until=wait_for,
        confirm_floor=AsyncMock(), finish_stage=Mock(), sleep=AsyncMock(),
    )
    await BrowserHeist.wait_team_ui_settle(playback, floor)
    assert [args.args for args in playback.team_hud_matches.await_args_list] == [(False,), (True,)]
    playback.sleep.assert_awaited_once_with(.1)
    if diagnose:
        playback.confirm_floor.assert_awaited_once_with(floor)
    else:
        playback.confirm_floor.assert_not_awaited()
    playback.finish_stage.assert_called_once_with(stage, verified=diagnose)


@pytest.mark.parametrize("office_visible", [True, False])
async def test_cankou_elevator_requires_office_label(office_visible):
    playback = BrowserHeist.__new__(BrowserHeist)
    playback.roles, playback.floor = {"route": "C"}, 0
    error = None if office_visible else TaskError("game_page_not_recognized", "接待大厅")
    playback.game = SimpleNamespace(wait_text=AsyncMock(side_effect=error))
    playback.finish_stage = Mock()
    if office_visible:
        await playback.wait_team_ui_settle(1)
        playback.finish_stage.assert_called_once_with("elevator1")
        assert playback.floor == 1
    else:
        with pytest.raises(TaskError, match="办公层"):
            await playback.wait_team_ui_settle(1)
        playback.finish_stage.assert_not_called()
        assert playback.floor == 0
    assert playback.game.wait_text.await_args.args[0] == "办公层"


@pytest.mark.parametrize("hidden,preview", [(True, True), (True, False), (False, False)])
async def test_cankou_exit_probe_order(hidden, preview):
    events = Mock()
    async def wait_for(predicate, *, pre_action=None, **_):
        if pre_action:
            await pre_action()
        return await predicate()
    playback = SimpleNamespace(wait_until=wait_for, handoff=None, stop_after=None, result_log=Mock())
    for name, result in (("find_interac", True), ("send_key_up", None), ("send_key", None),
                         ("team_hud_matches", hidden), ("extract_panel", preview), ("sleep", None)):
        action = AsyncMock(return_value=result)
        events.attach_mock(action, name)
        setattr(playback, name, action)
    assert await HeistPathC(playback).probe_exit1_after_approach() == (hidden and preview)
    expected = [call.find_interac(), call.send_key_up("w", after_sleep=.30),
                call.send_key("f", interval=2), call.team_hud_matches(False)]
    if hidden:
        expected.append(call.extract_panel())
    if preview:
        expected.extend([call.sleep(.30), call.send_key("esc", action_name="ensure_in_team", interval=2),
                         call.team_hud_matches(True)])
    assert events.mock_calls == expected


@pytest.mark.parametrize("prompt_visible", [True, False])
async def test_cankou_lock_returns_final_prompt_state_when_animation_missed(prompt_visible):
    playback = SimpleNamespace(
        roles={"route": "C"}, interaction_number=0, find_interac=AsyncMock(return_value=prompt_visible),
        wait_until=AsyncMock(side_effect=[True, True, False, True]), send_key_up=AsyncMock(),
        interaction_gone=AsyncMock(), is_lock_pick_active=AsyncMock(), lock_pick_finished=AsyncMock(),
        result_log=Mock(),
    )
    result = await BrowserHeist.wait_and_interact(playback, direction="w", is_lock=True)
    assert result == (not prompt_visible)
    playback.send_key_up.assert_awaited_once_with("w", after_sleep=.7)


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


@pytest.mark.parametrize("successful", [{2, 4}, set()])
async def test_five_attempts_include_route_failures(monkeypatch, successful):
    count = 0
    game = SimpleNamespace(checkpoint=AsyncMock(), ctx=SimpleNamespace(emit=Mock(), log=Mock()))
    @asynccontextmanager
    async def party(game, config):
        yield {}
    async def play(game, roles, *, at_npc, max_minutes):
        nonlocal count
        count += 1
        assert at_npc == (count > 1)
        if count not in successful:
            raise TaskError("heist_route_interrupted", "未看到撤离面板")
        return {"round_completed": True}
    retreat = AsyncMock()
    monkeypatch.setattr(task, "configured_party", party)
    monkeypatch.setattr(task, "verify_camera", AsyncMock())
    monkeypatch.setattr(task, "replay_round", play)
    monkeypatch.setattr(task, "retreat_if_inside", retreat)
    monkeypatch.setattr(task, "record_failure", AsyncMock(return_value={}))
    result = await task.heist(game, SimpleNamespace(heist=HeistConfig(max_rounds=5, continue_on_failure=True)))
    assert result.details["attempted_rounds"] == count == 5
    assert {r["round"] for r in result.details["rounds"]} == successful
    assert {r["round"] for r in result.details["failures"]} == set(range(1, 6)) - successful
    assert retreat.await_count == len(set(range(1, 5)) - successful)
    assert result.status == ("partial" if successful else "failed")


async def test_missing_npc_sends_no_interaction_or_travel(monkeypatch):
    monkeypatch.setattr(task.vision, "xiaozhi_interaction", lambda pixels: False)
    clock = Mock(side_effect=[0., 3.])
    monkeypatch.setattr(task, "time", SimpleNamespace(monotonic=clock))
    game = SimpleNamespace(find=AsyncMock(return_value=None), ensure_map=AsyncMock(),
                           frame=AsyncMock(return_value=SimpleNamespace(pixels=None)),
                           wait_text=AsyncMock(side_effect=TaskError("game_page_not_recognized", "missing")))
    playback = SimpleNamespace(send_key=AsyncMock())
    with pytest.raises(TaskError, match="未确认小吱") as err:
        await task.enter_panel(game, playback, at_npc=True)
    assert err.value.code == "heist_npc_unconfirmed"
    playback.send_key.assert_not_awaited()


def test_heist_config_caps_teams_at_six_and_preserves_custom_roles():
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        HeistConfig(team_slot=7)

    cfg = HeistConfig(
        team_slot=6,
        route="C",
        avoider_slot=2,
        runner_slot=1,
        fighter_slots=[3, 4],
        avoid_method="attack",
        check_camera=False,
        restore_party=False,
    )
    assert (cfg.team_slot, cfg.route, cfg.avoid_method) == (6, "C", "attack")
    assert (cfg.avoider_slot, cfg.runner_slot, cfg.fighter_slots) == (2, 1, [3, 4])
    assert (cfg.check_camera, cfg.restore_party) == (False, False)


def test_resolve_roles_accepts_custom_slots_and_rejects_short_party():
    cfg = HeistConfig(avoider_slot=None, runner_slot=2, fighter_slots=[3, 1], avoid_method="attack")
    roles = task.resolve_roles(cfg, ["角色A", "角色B", "角色C"])
    assert roles == {"route": "B", "runner": 2, "avoider": None, "fighters": [3, 1], "method": "attack"}

    with pytest.raises(TaskError, match="第 4 号位"):
        task.resolve_roles(HeistConfig(runner_slot=4), ["角色A", "角色B", "角色C"])


@pytest.mark.parametrize(
    ("method", "expected"),
    [
        ("shift", [("down", "w"), ("down", "lshift"), ("up", "lshift"), ("up", "w")]),
        ("attack", [("mouse_down",), ("sleep", 0.6), ("mouse_up",)]),
        ("g", [("key", "g")]),
    ],
)
async def test_perform_avoidance_action_dispatches_all_methods(method, expected):
    actions = []
    playback = SimpleNamespace(
        roles={"method": method},
        send_key=AsyncMock(side_effect=lambda k, **kw: actions.append(("key", k))),
        send_key_down=AsyncMock(side_effect=lambda k, **kw: actions.append(("down", k))),
        send_key_up=AsyncMock(side_effect=lambda k, **kw: actions.append(("up", k))),
        mouse_down=AsyncMock(side_effect=lambda **kw: actions.append(("mouse_down",))),
        mouse_up=AsyncMock(side_effect=lambda **kw: actions.append(("mouse_up",))),
        sleep=AsyncMock(side_effect=lambda s: actions.append(("sleep", s))),
    )
    await BrowserHeist.perform_avoidance_action(playback)
    assert actions == expected
