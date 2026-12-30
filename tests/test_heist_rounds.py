from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call

import cv2
import numpy as np
import pytest

from cloud_nte.game.common.visual import load_template
from cloud_nte.game.modules.heist import task
from cloud_nte.game.modules.heist.config import HeistConfig
from cloud_nte.game.modules.heist.routes.base import AbortException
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
        team_hud_matches=AsyncMock(side_effect=[True, True]), wait_until=wait_for,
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


@pytest.mark.parametrize("route,floor", [("B", 2)])
async def test_elevator_settle_verifies_floor_when_hud_disappearance_missed(route, floor):
    async def wait_for(predicate, **_):
        return await predicate()

    playback = SimpleNamespace(
        roles={"route": route}, stop_after=None, verify_start=None,
        team_hud_matches=AsyncMock(side_effect=[False, True]), wait_until=wait_for,
        confirm_floor=AsyncMock(), finish_stage=Mock(), sleep=AsyncMock(),
    )
    await BrowserHeist.wait_team_ui_settle(playback, floor)
    playback.confirm_floor.assert_awaited_once_with(floor)
    playback.finish_stage.assert_called_once_with(f"elevator{floor}", verified=True)


@pytest.mark.parametrize("office_visible", [True, False])
async def test_cankou_elevator_requires_office_label(office_visible):
    playback = BrowserHeist.__new__(BrowserHeist)
    playback.roles, playback.floor = {"route": "C"}, 0
    error = None if office_visible else TaskError("game_page_not_recognized", "接待大厅")
    frame = SimpleNamespace(pixels=np.zeros((540, 960, 3), dtype=np.uint8))
    playback.game = SimpleNamespace(wait_text=AsyncMock(side_effect=error), frame=AsyncMock(return_value=frame))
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


@pytest.mark.parametrize("lobby,door,retried", [(True, .13, True), (False, .13, False), (True, None, False)])
async def test_cankou_reenters_only_a_visible_open_lift_in_the_lobby(monkeypatch, lobby, door, retried):
    from cloud_nte.game.modules.heist.routes import vision

    monkeypatch.setattr(vision, "lobby_lift_center", lambda _: door)
    missed = AbortException("未在楼层栏确认 LG1 办公层")
    playback = SimpleNamespace(
        roles={"route": "C"}, confirm_floor=AsyncMock(side_effect=[missed, None]), finish_stage=Mock(),
        game=SimpleNamespace(frame=AsyncMock(return_value=SimpleNamespace(pixels=None)),
                             texts=AsyncMock(return_value=[SimpleNamespace(text="接待大厅" if lobby else "藏品层", score=.97)])),
        result_log=Mock(), align_lobby_lift=AsyncMock(), send_key_down=AsyncMock(), wait_and_interact=AsyncMock(),
    )
    if retried:
        await BrowserHeist.wait_team_ui_settle(playback, 1)
        playback.align_lobby_lift.assert_awaited_once()
        playback.wait_and_interact.assert_awaited_once_with(direction="w", time_out=3.2, office_lift=True)
        assert playback.confirm_floor.await_count == 2
        playback.finish_stage.assert_called_once_with("elevator1")
    else:
        with pytest.raises(AbortException, match="办公层"):
            await BrowserHeist.wait_team_ui_settle(playback, 1)
        playback.send_key_down.assert_not_awaited()
        playback.finish_stage.assert_not_called()


@pytest.mark.parametrize("hidden,preview", [(True, True), (True, False), (False, False)])
async def test_cankou_exit_probe_order(hidden, preview):
    events = Mock()
    async def wait_for(predicate, *, pre_action=None, **_):
        if pre_action:
            await pre_action()
        return await predicate()
    playback = SimpleNamespace(wait_until=wait_for, handoff=None, stop_after=None, result_log=Mock())
    for name, result in (("first_exit_prompt", True), ("send_key_up", None), ("send_key", None),
                         ("team_hud_matches", hidden), ("extract_panel", preview), ("sleep", None)):
        action = AsyncMock(return_value=result)
        events.attach_mock(action, name)
        setattr(playback, name, action)
    assert await HeistPathC(playback).probe_exit1_after_approach() == (hidden and preview)
    expected = [call.first_exit_prompt(), call.send_key_up("w", after_sleep=.30),
                call.send_key("f", interval=2), call.team_hud_matches(False)]
    if hidden:
        expected.append(call.extract_panel())
    if preview:
        expected.extend([call.sleep(.30), call.send_key("esc", action_name="ensure_in_team", interval=2),
                         call.team_hud_matches(True)])
    assert events.mock_calls == expected


@pytest.mark.parametrize("prompt_visible,allow_blocked", [(False, False), (True, True), (True, False)])
async def test_cankou_lock_checks_final_prompt_and_blocking(prompt_visible, allow_blocked):
    playback = SimpleNamespace(
        roles={"route": "C"}, segment="大厅前往LG1", interaction_number=0,
        find_interac=AsyncMock(return_value=prompt_visible),
        wait_until=AsyncMock(side_effect=[True, True, False, True]), send_key_up=AsyncMock(),
        interaction_gone=AsyncMock(), is_lock_pick_active=AsyncMock(), lock_pick_finished=AsyncMock(),
        result_log=Mock(),
    )
    if prompt_visible and not allow_blocked:
        with pytest.raises(AbortException, match="交互提示"):
            await BrowserHeist.wait_and_interact(playback, direction="w", is_lock=True, allow_blocked=False)
    else:
        result = await BrowserHeist.wait_and_interact(
            playback, direction="w", is_lock=True, allow_blocked=allow_blocked
        )
        assert result == (not prompt_visible)
    playback.send_key_up.assert_awaited_once_with("w", after_sleep=.7)


@pytest.mark.parametrize("prompt,recovered", [(True, False), (False, False), (False, True)])
async def test_first_lift_only_searches_for_the_door_if_the_lock_prompt_is_missing(prompt, recovered):
    playback = SimpleNamespace(
        roles={"route": "C"}, segment="大厅", interaction_number=2, find_interac=AsyncMock(return_value=False),
        lift_force_open=AsyncMock(),
        wait_until=AsyncMock(side_effect=[prompt, True, True, True]), recover_lift_door=AsyncMock(return_value=recovered),
        send_key_up=AsyncMock(), interaction_gone=AsyncMock(), is_lock_pick_active=AsyncMock(),
        lock_pick_finished=AsyncMock(), result_log=Mock(),
    )
    action = BrowserHeist.wait_and_interact(playback, direction="d", is_lock=True, allow_blocked=True, locked_lift=True)
    if prompt or recovered:
        assert await action
    else:
        with pytest.raises(AbortException, match="首梯红色门头"):
            await action
        assert playback.wait_until.await_count == 1
    assert playback.wait_until.await_args_list[0].args == (playback.lift_force_open,)
    assert playback.recover_lift_door.await_count == int(not prompt)
    playback.send_key_up.assert_awaited_once_with("d", after_sleep=.7)


@pytest.mark.parametrize("realigned_prompt", [True, False])
async def test_cankou_locked_first_lift_retries_pick_when_lock_never_started(realigned_prompt):
    playback = SimpleNamespace(
        roles={"route": "C"}, segment="大厅前往LG1", interaction_number=2,
        find_interac=AsyncMock(return_value=False),
        lift_force_open=AsyncMock(side_effect=[False, realigned_prompt]),
        wait_until=AsyncMock(side_effect=[True, True, False, True]),
        send_key_up=AsyncMock(), send_key=AsyncMock(), pick_lift_lock=AsyncMock(),
        interaction_gone=AsyncMock(), is_lock_pick_active=AsyncMock(), lock_pick_finished=AsyncMock(),
        result_log=Mock(),
    )
    action = BrowserHeist.wait_and_interact(
        playback, direction="d", is_lock=True, key_up_sleep=0.45, allow_blocked=True, locked_lift=True
    )
    if realigned_prompt:
        assert await action
        playback.pick_lift_lock.assert_awaited_once()
    else:
        with pytest.raises(AbortException, match="未确认首梯开始撬锁"):
            await action
        playback.pick_lift_lock.assert_not_awaited()
    playback.send_key.assert_awaited_once_with("a", down_time=.18, after_sleep=.15)


@pytest.mark.parametrize("safe_prompts,gone,started,finished,changed", [
    ([True, False], True, True, True, True),
    ([True, False], True, False, True, True),
    ([True, True], True, True, True, False),
    ([True], False, True, True, False),
    ([True], True, True, False, False),
    ([False, False], True, True, True, True),
    ([False], True, False, True, False),
])
async def test_optional_safe_reports_changed_prompt_without_replaying_input(safe_prompts, gone, started, finished, changed):
    playback = SimpleNamespace(
        roles={"route": "C"}, segment="LG2 WP3镭射房", interaction_number=0,
        find_interac=AsyncMock(return_value=True), safe_prompt=AsyncMock(side_effect=safe_prompts),
        wait_until=AsyncMock(side_effect=[True, gone, started, finished]), interaction_gone=AsyncMock(),
        is_lock_pick_active=AsyncMock(), lock_pick_finished=AsyncMock(), result_log=Mock(), send_key=AsyncMock(),
    )
    assert not await BrowserHeist.wait_and_interact(playback, is_lock=True, raise_timeout=False)
    data = playback.result_log.call_args.kwargs
    if changed:
        assert data == {"prompt_changed": True, "lock_started": started, "lock_finished": finished}
    else:
        assert data == {"opened": False}
    playback.send_key.assert_not_awaited()
    assert playback.safe_prompt.await_count == len(safe_prompts)


@pytest.mark.parametrize("raise_timeout", [True, False])
async def test_cankou_wait_and_interact_timeout_aborts_by_default(raise_timeout):
    playback = SimpleNamespace(
        roles={"route": "C"}, segment="大厅前往LG1", interaction_number=0,
        find_interac=AsyncMock(return_value=False),
        wait_until=AsyncMock(return_value=False), send_key_up=AsyncMock(),
        result_log=Mock(),
    )
    if raise_timeout:
        with pytest.raises(AbortException, match="等待提示超时"):
            await BrowserHeist.wait_and_interact(playback, direction="w", time_out=3.2)
    else:
        assert await BrowserHeist.wait_and_interact(
            playback, direction="w", time_out=3.2, raise_timeout=False
        ) is False


@pytest.mark.parametrize("cash,accepted", [([0, 800, 800], True), ([0, 0], False),
                                           ([0, 800, 300], False), ([None], False)])
async def test_lobby_desk_accepts_confirmed_cash_instead_of_a_lock(cash, accepted):
    playback = SimpleNamespace(
        roles={"route": "B"}, segment="早雾、大厅前往LG1", interaction_number=1,
        wait_until=AsyncMock(side_effect=[True, True, False, True]),
        find_interac=AsyncMock(return_value=False), send_key_up=AsyncMock(), interaction_gone=AsyncMock(),
        is_lock_pick_active=AsyncMock(), lock_pick_finished=AsyncMock(), sleep=AsyncMock(),
        result_log=Mock(), lobby_cash=AsyncMock(side_effect=cash),
    )
    action = BrowserHeist.wait_and_interact(playback, direction="w", is_lock=True,
                                            allow_blocked=True, allow_cash_pickup=True)
    if accepted:
        assert await action
        assert playback.result_log.call_args.kwargs["cash_after"] == 800
    else:
        with pytest.raises(AbortException, match="未确认撬锁"):
            await action


@pytest.mark.parametrize("values,expected", [
    ([("0", .66), ("0", .58)], 0),
    ([("800", .99)], 800),
    ([("3", .65), ("8", .66), ("1", .64)], None),
])
async def test_lobby_cash_requires_corroboration_for_weak_digits(values, expected):
    hits = [[SimpleNamespace(text=text, score=score)] for text, score in values]
    playback = SimpleNamespace(game=SimpleNamespace(texts=AsyncMock(side_effect=hits)), sleep=AsyncMock())
    assert await BrowserHeist.lobby_cash(playback) == expected


@pytest.mark.parametrize("first_coin,coin_reads", [("×837", 2), ("×839", 3)])
async def test_settlement_tracks_moving_coin_row_and_retries_missing_values_without_resubmitting(monkeypatch, first_coin, coin_reads):
    from cloud_nte.game.common.visual import TextHit

    first = True
    async def texts(region):
        if region == task.RECEIPT_COIN_ROWS:
            points_y, coin_y = (.585, .639) if first else (.531, .585)
            return [
                TextHit("粉爪积分", .99, .34, points_y, .06, .024),
                TextHit("x8,730", .99, .67, points_y, .06, .024),
                TextHit("爪爪币", .84, .33, coin_y, .05, .024),
                TextHit(first_coin if first else "×837", .91, .67, coin_y, .04, .024),
            ]
        if region == task.RECEIPT_TITLE:
            return [TextHit("本局藏品价值", .99, .43, .346, .09, .028),
                    TextHit("fx136,158", .90, .58, .346, .06, .028)]
        if region[0] == .546 and not first:
            return [TextHit("x136.158", .98, .58, .346, .06, .028)]
        return []

    async def next_frame(**_):
        nonlocal first
        first = False

    game = SimpleNamespace(wait_text=AsyncMock(return_value=SimpleNamespace(x=.74, y=.7)),
                           texts=AsyncMock(side_effect=texts), find=AsyncMock(return_value=True),
                           frame=next_frame, capture_evidence=AsyncMock(return_value="receipt.png"),
                           tap=AsyncMock(), wait_map=AsyncMock())
    monkeypatch.setattr(task.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(task, "wait_settlement", AsyncMock())
    monkeypatch.setattr(task, "observe_incentive", AsyncMock())
    monkeypatch.setattr(task, "inside", AsyncMock(return_value=False))
    result = await task.extract(game)
    assert result["heist_coins"] == 837 and result["heist_loot_value"] == 136158
    assert "heist_cash" not in result
    game.tap.assert_awaited_once()
    assert game.texts.await_args_list.count(call(task.RECEIPT_COIN_ROWS)) == coin_reads


async def test_settlement_ignores_points_without_coin_label():
    from cloud_nte.game.common.visual import TextHit

    game = SimpleNamespace(texts=AsyncMock(return_value=[
        TextHit("粉爪积分", .99, .34, .585, .06, .024),
        TextHit("x8,730", .99, .67, .585, .06, .024),
    ]))
    assert await task.settlement_row_amount(game, "爪爪币", task.RECEIPT_COIN_ROWS, .615, .084) is None
    game.texts.assert_awaited_once_with(task.RECEIPT_COIN_ROWS)


@pytest.mark.parametrize("cropped,expected", [("×50.320", 50320), ("×50.329", None)])
async def test_weak_receipt_value_needs_agreement_between_crops(cropped, expected):
    from cloud_nte.game.common.visual import TextHit

    game = SimpleNamespace(texts=AsyncMock(side_effect=[
        [TextHit("本局藏品价值", .99, .43, .346, .09, .028), TextHit("x50,320", .838, .58, .345, .06, .028)],
        [TextHit(cropped, .84, .58, .345, .06, .028)],
    ]))
    assert await task.settlement_row_amount(game, "本局藏品价值", task.RECEIPT_TITLE, .546, .079) == expected


@pytest.mark.parametrize("missing,restore_timeout", [(False, False), (False, True), (True, False)])
async def test_two_rounds_one_party_and_verified_receipts(monkeypatch, missing, restore_timeout):
    events = []
    order = []
    bank_front_flags = []
    game = SimpleNamespace(checkpoint=AsyncMock(), ctx=SimpleNamespace(emit=events.append, log=Mock()))
    config = HeistConfig(max_rounds=2)
    async def ensure_bank(_game):
        order.append("teleport")
        return True
    @asynccontextmanager
    async def party(game, config):
        order.append("team")
        yield {}
        order.append("restore")
        if restore_timeout:
            raise TaskError("party_restore_unconfirmed", "恢复超时")
    async def play(game, roles, *, at_npc, at_bank_front, max_minutes):
        order.append("npc" if at_npc else "initial")
        bank_front_flags.append(at_bank_front)
        if at_npc and missing:
            raise TaskError("heist_npc_unconfirmed", "未确认小吱")
        return {"round_completed": True, "reward_source": "settlement"}
    monkeypatch.setattr(task, "ensure_bank_map", ensure_bank)
    monkeypatch.setattr(task, "configured_party", party)
    monkeypatch.setattr(task, "verify_camera", AsyncMock(return_value={}))
    monkeypatch.setattr(task, "replay_round", play)
    monkeypatch.setattr(task, "record_failure", AsyncMock(return_value={}))
    result = await task.heist(game, SimpleNamespace(heist=config))
    assert order == ["teleport", "team", "initial", "npc", "restore"]
    assert bank_front_flags == [True, False]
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
    async def play(game, roles, *, at_npc, at_bank_front, max_minutes):
        nonlocal count
        count += 1
        assert at_npc == (count > 1)
        assert at_bank_front is False
        if count not in successful:
            raise TaskError("heist_route_interrupted", "未看到撤离面板", details={"stages": [{"stage": "entry"}]})
        return {"round_completed": True}
    retreat = AsyncMock()
    monkeypatch.setattr(task, "ensure_bank_map", AsyncMock(return_value=False))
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


async def test_entry_failure_retries_from_world(monkeypatch):
    @asynccontextmanager
    async def party(game, config):
        yield {}

    game = SimpleNamespace(checkpoint=AsyncMock(), ctx=SimpleNamespace(emit=Mock(), log=Mock(), ocr_profile="low_cpu"))
    trim = Mock()
    monkeypatch.setattr(task, "release_unused_working_memory", trim)
    replay = AsyncMock(side_effect=[AbortException("切换未确认"), {"round_completed": True}])
    monkeypatch.setattr(task, "ensure_bank_map", AsyncMock(return_value=True))
    monkeypatch.setattr(task, "configured_party", party)
    monkeypatch.setattr(task, "verify_camera", AsyncMock())
    monkeypatch.setattr(task, "replay_round", replay)
    monkeypatch.setattr(task, "retreat_if_inside", AsyncMock())
    monkeypatch.setattr(task, "record_failure", AsyncMock(return_value={}))
    await task.heist(game, SimpleNamespace(heist=HeistConfig(max_rounds=2, continue_on_failure=True)))
    assert trim.call_count == 2
    assert [call.kwargs["at_npc"] for call in replay.await_args_list] == [False, False]
    assert [call.kwargs["at_bank_front"] for call in replay.await_args_list] == [True, False]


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


def test_heist_config_cankou_defaults_fighter_away_from_avoider():
    cfg = HeistConfig(route="C")
    assert (cfg.route, cfg.avoid_method, cfg.avoider, cfg.avoider_slot) == ("C", "g", "残虹", 1)
    assert (cfg.fighters, cfg.fighter_slots, cfg.runner_slot) == (["早雾"], [4], 3)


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
        (
            "shift",
            [
                ("down", "w", {"after_sleep": 0.1}),
                ("down", "lshift", {"after_sleep": 1}),
                ("up", "lshift", {"after_sleep": 0.1}),
                ("up", "w", {}),
            ],
        ),
        ("attack", [("mouse_down", None, {}), ("sleep", 0.6, {}), ("mouse_up", None, {})]),
        ("g", [("key", "g", {"down_time": 0.1, "after_sleep": 0.9})]),
    ],
)
async def test_perform_avoidance_action_dispatches_all_methods(method, expected):
    actions = []
    playback = SimpleNamespace(
        roles={"method": method},
        send_key=AsyncMock(side_effect=lambda k, **kw: actions.append(("key", k, kw))),
        send_key_down=AsyncMock(side_effect=lambda k, **kw: actions.append(("down", k, kw))),
        send_key_up=AsyncMock(side_effect=lambda k, **kw: actions.append(("up", k, kw))),
        mouse_down=AsyncMock(side_effect=lambda **kw: actions.append(("mouse_down", None, kw))),
        mouse_up=AsyncMock(side_effect=lambda **kw: actions.append(("mouse_up", None, kw))),
        sleep=AsyncMock(side_effect=lambda s: actions.append(("sleep", s, {}))),
    )
    await BrowserHeist.perform_avoidance_action(playback)
    assert actions == expected


@pytest.mark.parametrize("already_at_bank", [True, False])
async def test_ensure_bank_map_skips_when_at_bank_and_teleports_otherwise(monkeypatch, already_at_bank):
    monkeypatch.setattr(task.vision, "xiaozhi_interaction", lambda _pixels: False)
    monkeypatch.setattr(task.vision, "at_bank_front_steps", lambda _pixels: already_at_bank)
    teleport = AsyncMock()
    monkeypatch.setattr(task, "teleport_to_bank", teleport)
    game = SimpleNamespace(
        ensure_map=AsyncMock(),
        frame=AsyncMock(return_value=SimpleNamespace(pixels=None)),
        find=AsyncMock(return_value=None),
        ctx=SimpleNamespace(log=Mock()),
    )
    result = await task.ensure_bank_map(game)
    assert result is (not already_at_bank)
    assert teleport.await_count == (0 if already_at_bank else 1)


async def test_enter_panel_walks_from_bank_front_without_reteleport(monkeypatch):
    monkeypatch.setattr(task.vision, "xiaozhi_interaction", lambda _pixels: False)
    monkeypatch.setattr(task.vision, "at_bank_front_steps", lambda _pixels: (_ for _ in ()).throw(AssertionError()))
    walk = AsyncMock()
    teleport = AsyncMock()
    monkeypatch.setattr(task, "walk_from_bank_front", walk)
    monkeypatch.setattr(task, "entrance_from_teleport", teleport)
    monkeypatch.setattr(task, "time", SimpleNamespace(monotonic=Mock(side_effect=[0., 3.])))
    game = SimpleNamespace(
        find=AsyncMock(side_effect=[None, None, None, SimpleNamespace(x=.7, y=.4), True]),
        ensure_map=AsyncMock(),
        frame=AsyncMock(return_value=SimpleNamespace(pixels=None)),
        tap=AsyncMock(),
        wait_text=AsyncMock(),
    )
    playback = SimpleNamespace(
        wait_until=AsyncMock(return_value=True),
        find_interac=AsyncMock(return_value=True),
        send_key=AsyncMock(),
    )
    await task.enter_panel(game, playback, at_bank_front=True)
    walk.assert_awaited_once_with(game, playback)
    teleport.assert_not_awaited()


@pytest.mark.parametrize("first_lift_ok", [True, False])
async def test_cankou_lg1_elevator_uses_non_lock_and_retries_once_on_miss(first_lift_ok):
    calls = []

    async def wait_interact(**kwargs):
        calls.append(("interact", kwargs))
        if len(calls) == 4 and not first_lift_ok:
            return False
        return True

    playback = SimpleNamespace(
        handoff=None,
        log_round_info=Mock(),
        result_log=Mock(),
        align_lobby_lift=AsyncMock(),
        align_open_lobby_gate=AsyncMock(),
        clear_lobby_lift_guards=AsyncMock(return_value=False),
        recover_lift_door=AsyncMock(),
        sleep=AsyncMock(),
        switch_to_avoider=AsyncMock(),
        send_key_down=AsyncMock(),
        send_key_up=AsyncMock(),
        send_key=AsyncMock(),
        click=AsyncMock(),
        start_interaction_watch=AsyncMock(),
        stop_interaction_watch=AsyncMock(),
        find_interac=AsyncMock(return_value=False),
        wait_and_interact=AsyncMock(side_effect=wait_interact),
    )
    await HeistPathC(playback).goto_lg1_skip_Cankou()
    playback.align_open_lobby_gate.assert_awaited_once()
    interact_kwargs = [kw for _, kw in calls]
    assert interact_kwargs[2]["allow_blocked"] is True
    assert interact_kwargs[2]["locked_lift"] is True
    assert interact_kwargs[2]["key_up_sleep"] == pytest.approx(0.45)
    assert interact_kwargs[3] == {"direction": "w", "is_lock": False, "time_out": 3.2,
                                 "raise_timeout": False, "office_lift": True}
    if first_lift_ok:
        assert len(interact_kwargs) == 4
        playback.clear_lobby_lift_guards.assert_not_awaited()
        playback.align_lobby_lift.assert_not_awaited()
    else:
        assert len(interact_kwargs) == 5
        assert interact_kwargs[4] == {"direction": "w", "is_lock": False, "time_out": 3.2,
                                     "raise_timeout": True, "office_lift": True}
        playback.clear_lobby_lift_guards.assert_awaited_once()
        playback.align_lobby_lift.assert_awaited_once()


@pytest.mark.parametrize("enemy_blocking", [True, False])
async def test_cankou_clears_guards_blocking_open_first_lift(monkeypatch, enemy_blocking):
    from cloud_nte.game.modules.heist.routes import vision

    async def wait_for(predicate, **_):
        return await predicate()

    monkeypatch.setattr(vision, "video_enemy_bar", AsyncMock(return_value=enemy_blocking))
    playback = SimpleNamespace(
        game=object(),
        wait_until=wait_for,
        result_log=Mock(),
        clear_current_combat=AsyncMock(),
        board_lobby_lift_after_combat=AsyncMock(),
    )
    assert await BrowserHeist.clear_lobby_lift_guards(playback) is enemy_blocking
    if enemy_blocking:
        playback.clear_current_combat.assert_awaited_once_with(enemy_confirmed=True)
        playback.board_lobby_lift_after_combat.assert_awaited_once()
    else:
        playback.clear_current_combat.assert_not_awaited()
        playback.board_lobby_lift_after_combat.assert_not_awaited()


async def test_cankou_skips_door_realign_when_blocking_guards_cleared():
    calls = []

    async def wait_interact(**kwargs):
        calls.append(kwargs)
        return len(calls) != 4

    playback = SimpleNamespace(
        handoff=None,
        log_round_info=Mock(),
        result_log=Mock(),
        align_lobby_lift=AsyncMock(),
        align_open_lobby_gate=AsyncMock(),
        clear_lobby_lift_guards=AsyncMock(return_value=True),
        sleep=AsyncMock(),
        switch_to_avoider=AsyncMock(),
        send_key_down=AsyncMock(),
        send_key_up=AsyncMock(),
        send_key=AsyncMock(),
        click=AsyncMock(),
        start_interaction_watch=AsyncMock(),
        stop_interaction_watch=AsyncMock(),
        find_interac=AsyncMock(return_value=False),
        wait_and_interact=AsyncMock(side_effect=wait_interact),
    )
    await HeistPathC(playback).goto_lg1_skip_Cankou()
    assert len(calls) == 4
    playback.clear_lobby_lift_guards.assert_awaited_once()
    playback.align_lobby_lift.assert_not_awaited()


@pytest.mark.parametrize("positions,keys,failed", [
    ([None], ["s", "a"], False),
    ([.14, .19, .37, .48], ["s", "a", "a"], False),
    ([.81, .76, .52], ["s", "d"], False),
    ([.13, .20, None, None], ["s", "a"], True),
    ([.15] * 5, ["s", "a", "a", "a"], True),
])
async def test_cankou_lift_correction_follows_door_and_is_bounded(monkeypatch, positions, keys, failed):
    from cloud_nte.game.modules.heist.routes import vision

    frame = AsyncMock(return_value=SimpleNamespace(pixels=object()))
    playback = SimpleNamespace(game=SimpleNamespace(frame=frame), send_key=AsyncMock(), sleep=AsyncMock(),
                               result_log=Mock(), lobby_office_prompt=AsyncMock(return_value=False))
    monkeypatch.setattr(vision, "lobby_lift_center", Mock(side_effect=positions))
    if failed:
        with pytest.raises(TaskError, match="首梯"):
            await BrowserHeist.align_lobby_lift(playback)
    else:
        await BrowserHeist.align_lobby_lift(playback)
    assert [key.args[0] for key in playback.send_key.await_args_list] == keys
    assert frame.await_args_list == [call(fresh=True)] * len(positions)


def test_cankou_lift_center_reads_door_axis_at_different_distances():
    from cloud_nte.game.modules.heist.routes import vision

    scene = np.zeros((540, 960, 3), dtype=np.uint8)
    assert vision.lobby_lift_center(scene) is None
    for x, scale in ((130, 1.), (690, .70)):
        scene.fill(0)
        patch = cv2.resize(vision.lobby_lift_fan(), None, fx=scale, fy=scale)
        height, width = patch.shape
        scene[54:54 + height, x:x + width] = cv2.cvtColor(patch, cv2.COLOR_GRAY2BGR)
        assert vision.lobby_lift_center(scene) == pytest.approx((x - 11 * scale) / 960, abs=.004)


@pytest.mark.parametrize("mandatory", [True, False])
async def test_cankou_ignores_unrelated_f_prompt_at_office_lift(mandatory):
    playback = SimpleNamespace(interaction_number=3, roles={"route": "C"}, segment="首梯", result_log=Mock(),
                               wait_until=AsyncMock(return_value=True), find_interac=AsyncMock(),
                               send_key_up=AsyncMock(), send_key=AsyncMock(), lobby_office_prompt=AsyncMock(return_value=False))
    args = dict(direction="w", raise_timeout=mandatory, office_lift=True)
    if mandatory:
        with pytest.raises(AbortException, match="办公层"):
            await BrowserHeist.wait_and_interact(playback, **args)
    else:
        assert not await BrowserHeist.wait_and_interact(playback, **args)
    playback.send_key_up.assert_awaited_once()
    playback.send_key.assert_not_awaited()


@pytest.mark.parametrize("positions,presses,error", [
    ([.512], 0, None), ([.491, .519], 1, None), ([None], 0, None), ([.451, .513], 1, None),
    ([.451, None, .513], 1, None), ([.479, None, None, None, None, .531], 1, None),
    ([.451] + [None] * 7, 1, "重新确认"),
    ([.451] * 4, 3, "仍未进入门洞"),
])
async def test_inner_lobby_gate_strafe_only_when_right_jamb_blocks_route(monkeypatch, positions, presses, error):
    from cloud_nte.game.modules.heist.routes import vision

    monkeypatch.setattr(vision, "lobby_gate_right_edge", Mock(side_effect=positions))
    frame = AsyncMock(return_value=SimpleNamespace(pixels=object()))
    playback = SimpleNamespace(game=SimpleNamespace(frame=frame), send_key=AsyncMock(), sleep=AsyncMock(), result_log=Mock())
    if error:
        with pytest.raises(AbortException, match=error):
            await BrowserHeist.align_open_lobby_gate(playback)
    else:
        await BrowserHeist.align_open_lobby_gate(playback)
    assert frame.await_args_list == [call(fresh=True)] * len(positions)
    assert playback.send_key.await_count == presses
    for move in playback.send_key.await_args_list:
        assert move.args == ("a",) and .07 <= move.kwargs["down_time"] <= .18


def test_lobby_gate_lintel_locates_right_jamb_without_the_guard():
    from cloud_nte.game.modules.heist.routes import vision

    scene = np.zeros((540, 960, 3), dtype=np.uint8)
    assert vision.lobby_gate_right_edge(scene) is None
    patch, offset = vision.lobby_gate_lintel_patterns()[5]
    scene[48:48 + patch.shape[0], 379:379 + patch.shape[1]] = cv2.cvtColor(patch, cv2.COLOR_GRAY2BGR)
    assert vision.lobby_gate_right_edge(scene) == pytest.approx((379 + offset) / 960, abs=.003)


@pytest.mark.parametrize("centers,walk", [([None, .75, .51], True), ([None] * 11, False)])
async def test_cankou_seeks_door_on_fresh_frames_before_walking(monkeypatch, centers, walk):
    from cloud_nte.game.modules.heist.routes import vision

    monkeypatch.setattr(vision, "locked_lobby_lift_center", Mock(side_effect=centers))
    playback = SimpleNamespace(
        game=SimpleNamespace(frame=AsyncMock(return_value=SimpleNamespace(pixels=None))), result_log=Mock(),
        _video_bounds=AsyncMock(return_value={"width": 1920}), inputs=SimpleNamespace(move_relative=AsyncMock()),
        send_key=AsyncMock(), send_key_down=AsyncMock(), send_key_up=AsyncMock(), sleep=AsyncMock(),
        lift_force_open=AsyncMock(), wait_until=AsyncMock(return_value=True),
    )
    assert bool(await BrowserHeist.recover_lift_door(playback)) is walk
    assert playback.game.frame.await_count == len(centers)
    if walk:
        playback.wait_until.assert_awaited_once_with(playback.lift_force_open, time_out=4.8)
        playback.send_key_up.assert_awaited_once_with("w", after_sleep=.18)
    else:
        playback.send_key_down.assert_not_awaited()
        playback.wait_until.assert_not_awaited()


def test_cankou_recognizes_locked_door_and_destination_separately():
    from cloud_nte.game.modules.heist.routes import vision

    scene = np.zeros((540, 960, 3), dtype=np.uint8)
    patch, _ = vision.lobby_locked_fan_patterns()[7]
    h, w = patch.shape[:2]
    scene[120 - h:120, 300:300 + w] = (70, 91, 95)
    scene[120:120 + h, 300:300 + w] = patch
    assert vision.locked_lobby_lift_center(scene) == pytest.approx((300 + w / 2) / 960, abs=.005)
    assert vision.cleared_lobby_lift_center(scene) is None
    assert not vision.lobby_office_prompt(scene)
    label = cv2.cvtColor(vision.lobby_office_label(), cv2.COLOR_GRAY2BGR)
    scene.fill(0)
    scene[288:288 + label.shape[0], 601:601 + label.shape[1]] = label
    assert vision.lobby_office_prompt(scene)
    assert vision.locked_lobby_lift_center(scene) is None


def test_first_lift_selects_the_brass_door_when_both_red_fans_are_visible():
    from cloud_nte.game.modules.heist.routes import vision

    doors = load_template(Path(__file__).parent / "fixtures/heist_lobby_lift_and_arch.png")
    scene = np.zeros((540, 960, 3), dtype=np.uint8)
    scene[58:310, 123:260] = doors[:, :137]
    assert vision.locked_lobby_lift_center(scene) is None
    scene[31:283, 558:695] = doors[:, 137:]
    assert vision.locked_lobby_lift_center(scene) == pytest.approx(.655, abs=.01)


@pytest.mark.parametrize("asset,mirror", [("lobby_cleared_fan.png", False), ("lobby_cleared_fan_side.png", False),
                                          ("lobby_cleared_fan_side.png", True)])
def test_cleared_lobby_lamp_locates_the_white_lift_across_the_hall(asset, mirror):
    from cloud_nte.game.modules.heist.routes import vision

    scene = np.zeros((540, 960, 3), dtype=np.uint8)
    fan = load_template(vision.ROOT / asset)
    if mirror:
        fan = cv2.flip(fan, 1)
    h, w = fan.shape[:2]
    scene[128:128 + h, 368:368 + w] = fan
    assert vision.cleared_lobby_lift_center(scene) == pytest.approx((368 + w / 2) / 960, abs=.004)
    assert vision.locked_lobby_lift_center(scene) is None


def test_cleared_lobby_lamp_locates_closeup_white_fan_with_brass_surround():
    from cloud_nte.game.modules.heist.routes import vision

    fan = load_template(vision.ROOT / "lobby_cleared_fan.png")
    closeup = cv2.resize(fan, None, fx=3.0, fy=3.0, interpolation=cv2.INTER_AREA)
    scene = np.zeros((540, 960, 3), dtype=np.uint8)
    h, w = closeup.shape[:2]
    scene[80:80 + h, 260:260 + w] = closeup
    assert vision.cleared_lobby_lift_center(scene) == pytest.approx((260 + w / 2) / 960, abs=.01)


def test_lock_active_rejects_solid_white_modal_background():
    from cloud_nte.game.modules.heist.routes import vision

    white_modal = np.full((96, 75, 3), 255, dtype=np.uint8)
    assert not vision.lock_active(white_modal)


async def test_post_combat_recovery_falls_back_to_move_relative_when_sweep_stalls(monkeypatch):
    from cloud_nte.game.modules.heist.routes import browser, vision

    locate = Mock(side_effect=[None, None, .50])
    monkeypatch.setattr(vision, "cleared_lobby_lift_center", locate)
    monkeypatch.setattr(vision, "locked_lobby_lift_center", lambda _: None)
    monkeypatch.setattr(vision, "lobby_lift_center", lambda _: None)
    sweep = Mock(attempts=2, complete=False, stalled=2, degrees=0.)
    sweep.reward_step = AsyncMock()
    monkeypatch.setattr(browser, "CameraSweep", Mock(return_value=sweep))
    frame = SimpleNamespace(pixels=np.zeros((540, 960, 3), np.uint8))
    playback = SimpleNamespace(
        game=SimpleNamespace(frame=AsyncMock(return_value=frame)), result_log=Mock(),
        click=AsyncMock(), check=Mock(), failure=None, sleep=AsyncMock(),
        _video_bounds=AsyncMock(return_value={"width": 1920}),
        inputs=SimpleNamespace(move_relative=AsyncMock()), lobby_door_action=AsyncMock(),
        send_key_down=AsyncMock(), send_key_up=AsyncMock(), wait_until=AsyncMock(return_value="office"),
    )
    assert await BrowserHeist.recover_lift_door(playback, after_combat=True) == "office"
    sweep.reward_step.assert_not_awaited()
    playback.inputs.move_relative.assert_awaited_once_with(-461, 0)


@pytest.mark.parametrize("confirmed", [False, True])
async def test_cleared_lobby_recovery_faces_the_white_door_before_approaching(monkeypatch, confirmed):
    from cloud_nte.game.modules.heist.routes import vision

    monkeypatch.setattr(vision, "cleared_lobby_lift_center", Mock(side_effect=[.425, .49]))
    playback = SimpleNamespace(
        game=SimpleNamespace(frame=AsyncMock(return_value=SimpleNamespace(pixels=None))), result_log=Mock(),
        _video_bounds=AsyncMock(return_value={"width": 1920}), inputs=SimpleNamespace(move_relative=AsyncMock()),
        send_key=AsyncMock(), send_key_down=AsyncMock(), send_key_up=AsyncMock(), sleep=AsyncMock(),
        lobby_door_action=AsyncMock(), wait_until=AsyncMock(return_value=confirmed),
    )
    assert await BrowserHeist.recover_lift_door(playback, after_combat=True) is confirmed
    playback.inputs.move_relative.assert_awaited_once_with(-65, 0)
    playback.send_key.assert_not_awaited()
    playback.send_key_down.assert_awaited_once_with("w")
    playback.wait_until.assert_awaited_once_with(playback.lobby_door_action, time_out=4.8)
    playback.send_key_up.assert_awaited_once_with("w", after_sleep=.18)


@pytest.mark.parametrize("after_turn", [.51, None])
async def test_post_combat_recovery_resets_low_camera_and_searches_before_walking(monkeypatch, after_turn):
    from cloud_nte.game.modules.heist.routes import browser, vision

    locate = Mock(side_effect=[None, None, after_turn])
    monkeypatch.setattr(vision, "cleared_lobby_lift_center", locate)
    monkeypatch.setattr(vision, "locked_lobby_lift_center", lambda _: None)
    sweep = Mock(attempts=0, complete=False)
    sweep.observe.side_effect = lambda _: setattr(sweep, "complete", sweep.reward_step.await_count > 0)
    sweep.reward_step = AsyncMock()
    monkeypatch.setattr(browser, "CameraSweep", Mock(return_value=sweep))
    frame = SimpleNamespace(pixels=np.zeros((540, 960, 3), np.uint8))
    playback = SimpleNamespace(game=SimpleNamespace(frame=AsyncMock(return_value=frame)), result_log=Mock(),
                               click=AsyncMock(), check=Mock(), failure=None,
                               _video_bounds=AsyncMock(return_value={"width": 1920}),
                               inputs=SimpleNamespace(move_relative=AsyncMock()), lobby_door_action=AsyncMock(),
                               send_key_down=AsyncMock(), send_key_up=AsyncMock(), wait_until=AsyncMock(return_value=True))
    assert await BrowserHeist.recover_lift_door(playback, after_combat=True) is (after_turn is not None)
    playback.click.assert_awaited_once_with(.5, .5, key="middle", down_time=.08, after_sleep=.32)
    sweep.reward_step.assert_awaited_once()
    assert playback.wait_until.await_count == playback.send_key_down.await_count == int(after_turn is not None)


@pytest.mark.parametrize("has_f,has_label", [(False, True), (True, False), (True, True)])
async def test_cleared_lobby_door_requires_open_door_text(has_f, has_label):
    game = SimpleNamespace(find=AsyncMock(return_value=has_label))
    playback = SimpleNamespace(find_interac=AsyncMock(return_value=has_f), game=game)
    assert await BrowserHeist.lobby_open_door_prompt(playback) is (has_f and has_label)
    assert game.find.await_count == int(has_f)


@pytest.mark.parametrize("offset,keys", [
    ((0, -1), []), ((0, -3), ["s"]), ((1, 4), ["w"]), (None, []), ((9, -3), []), ((0, 11), []),
])
async def test_small_room_adjusts_once_before_the_recorded_exit(offset, keys):
    playback = SimpleNamespace(small_room_position=AsyncMock(return_value=offset),
                               send_key=AsyncMock(), result_log=Mock())
    await BrowserHeist.align_small_room_exit(playback)
    playback.small_room_position.assert_awaited_once()
    assert [entry.args[0] for entry in playback.send_key.await_args_list] == keys


def test_small_room_minimap_distinguishes_the_inner_door_from_the_stair_landing():
    from cloud_nte.game.common.minimap import heist_minimap_box
    from cloud_nte.game.modules.heist.routes import vision

    canvas = np.zeros((540, 960, 3), dtype=np.uint8)
    for stairs, x, y, expected_y in ((False, 48, 25, -3), (True, 47, 24, 0)):
        canvas.fill(0)
        patch = vision.small_room_map_patch(stairs)
        h, w = patch.shape
        canvas[y:y + h, x:x + w] = cv2.cvtColor(patch, cv2.COLOR_GRAY2BGR)
        # Replay the recorded wall geometry in the enlarged 540p preview.
        src_bounds = (37, 16, 115, 69) if stairs else (30, 14, 110, 74)
        left, top, bw, bh, _, _ = heist_minimap_box(src_bounds)
        x1, y1, x2, y2 = src_bounds
        canvas[top:top + bh, left:left + bw] = cv2.resize(canvas[y1:y2, x1:x2], (bw, bh))
        assert vision.small_room_map_offset(canvas, stairs=stairs) == (0, expected_y)
        assert vision.small_room_map_offset(canvas, stairs=not stairs) is None


@pytest.mark.parametrize("offset", [None, (-2, 0)])
async def test_next_exit_requires_the_stair_landing(offset):
    playback = SimpleNamespace(small_room_position=AsyncMock(return_value=offset), result_log=Mock())
    if offset is None:
        with pytest.raises(AbortException, match="红毯楼梯"):
            await BrowserHeist.confirm_small_room_stairs(playback)
    else:
        await BrowserHeist.confirm_small_room_stairs(playback)
    playback.small_room_position.assert_awaited_once_with(stairs=True)


@pytest.mark.parametrize("observations,keys,fails", [
    ([(93, 63)], [], False),
    ([(93, 48), (93, 61)], ["s"], False),
    ([(100, 67), (94, 67), (93, 63)], ["a", "w"], False),
    ([(85, 63), None, (92, 63)], ["d"], False),
    ([None, None], [], True),
    ([(93, 52)] * 4, ["s"] * 3, True),
])
async def test_display_stand_starts_from_confirmed_exit_marker(monkeypatch, observations, keys, fails):
    from cloud_nte.game.modules.heist.routes import vision

    monkeypatch.setattr(vision, "nearby_exit1_marker", Mock(side_effect=observations))
    playback = SimpleNamespace(game=SimpleNamespace(frame=AsyncMock(return_value=SimpleNamespace(pixels=None))),
                               sleep=AsyncMock(), send_key=AsyncMock(), result_log=Mock())
    if fails:
        with pytest.raises(AbortException, match="展示台"):
            await BrowserHeist.align_exit1_for_loot(playback)
    else:
        await BrowserHeist.align_exit1_for_loot(playback)
    assert [item.args[0] for item in playback.send_key.await_args_list] == keys
    assert playback.game.frame.await_count == len(observations)


@pytest.mark.parametrize("before,after,increased", [(17320, 23616, True), (17320, 17320, False), (None, 23616, False)])
async def test_display_stand_reports_observed_gain(before, after, increased):
    playback = SimpleNamespace(lobby_cash=AsyncMock(return_value=after), result_log=Mock())
    await BrowserHeist.log_table_loot(playback, before)
    event = playback.result_log.call_args
    assert event.kwargs == {"before": before, "after": after}
    assert ("→" in event.args[1]) == increased


def test_exit_marker_uses_nearby_minimap_area_across_viewport_sizes():
    from cloud_nte.game.common.minimap import heist_minimap_box
    from cloud_nte.game.modules.heist.routes import vision

    scene = np.zeros((540, 960, 3), dtype=np.uint8)
    patch = vision.exit1_map_marker()
    height, width = patch.shape[:2]
    left, top, bw, bh, ow, oh = heist_minimap_box()
    legacy = np.zeros((oh, ow, 3), dtype=np.uint8)
    # Place marker centered at legacy (93, 63) inside HEIST_EXIT_BOUNDS=(48, 32, 124, 98).
    mx, my = 93 - 48 - width // 2, 63 - 32 - height // 2
    legacy[my:my + height, mx:mx + width] = patch
    scene[top:top + bh, left:left + bw] = cv2.resize(legacy, (bw, bh))
    assert vision.nearby_exit1_marker(scene) == (93, 63)
    assert vision.nearby_exit1_marker(cv2.resize(scene, (1920, 1080))) == (93, 63)
    scene.fill(0)
    scene[160:160 + height, 180:180 + width] = patch
    assert vision.nearby_exit1_marker(scene) is None


def test_exit_marker_after_closing_real_preview_at_the_sofa():
    from cloud_nte.game.common.minimap import heist_minimap_box
    from cloud_nte.game.modules.heist.routes import vision

    scene = np.zeros((540, 960, 3), dtype=np.uint8)
    crop = load_template(Path(__file__).parent / "fixtures" / "heist_exit1_minimap.png")
    left, top, bw, bh, _, _ = heist_minimap_box()
    scene[top:top + bh, left:left + bw] = cv2.resize(crop, (bw, bh))
    assert vision.nearby_exit1_marker(scene) == (93, 59)


async def test_exit_preview_must_close_before_the_loot_route():
    playback = SimpleNamespace(
        handoff=None, stop_after=None, result_log=Mock(), wait_until=AsyncMock(side_effect=[True, True, True, False]),
        find_interac=AsyncMock(), first_exit_prompt=AsyncMock(), send_key_up=AsyncMock(), send_key=AsyncMock(),
        team_hud_matches=AsyncMock(), extract_panel=AsyncMock(), sleep=AsyncMock(),
    )
    with pytest.raises(AbortException, match="HUD"):
        await HeistPathC(playback).probe_exit1_after_approach()


async def test_cankou_lg1_to_lg2_waits_for_elevator_settle():
    route = HeistPathC(SimpleNamespace(handoff=None))
    route.switch_to_runner = AsyncMock()
    route.lg1_wp1_safer = AsyncMock()
    route.lg1_wp2 = AsyncMock()
    route.lg1_wp3 = AsyncMock()
    route.lg1_wp4_buster = AsyncMock()
    route.lg1_wp5_Cankou = AsyncMock()
    route.wait_team_ui_settle = AsyncMock()
    await route.lg1_to_lg2()
    route.lg1_wp4_buster.assert_awaited_once_with(check_laser_exit=True)
    route.wait_team_ui_settle.assert_awaited_once_with(2)


@pytest.mark.parametrize("initial,next_action,presses,walk", [
    ("office", None, 1, False), ("open", None, 1, True), ("lock", "office", 1, False),
    ("lock", "open", 1, True), (None, "lock", 0, False),
])
async def test_cankou_boards_from_actual_post_combat_door(initial, next_action, presses, walk):
    async def wait_for(predicate, **kwargs):
        return await predicate()

    playback = SimpleNamespace(lobby_door_action=AsyncMock(side_effect=[initial, next_action]),
                               recover_lift_door=AsyncMock(return_value=None), result_log=Mock(),
                               pick_lift_lock=AsyncMock(), send_key=AsyncMock(), send_key_down=AsyncMock(),
                               wait_and_interact=AsyncMock(), wait_until=wait_for)
    if initial:
        await BrowserHeist.board_lobby_lift_after_combat(playback)
    else:
        with pytest.raises(AbortException, match="首梯清场后"):
            await BrowserHeist.board_lobby_lift_after_combat(playback)
    assert playback.pick_lift_lock.await_count == int(initial == "lock")
    assert playback.send_key.await_count == presses
    assert playback.wait_and_interact.await_count == int(walk)
    assert playback.recover_lift_door.await_count == int(not initial)


@pytest.mark.parametrize("in_room,posts,keys,error", [
    (False, [], 0, False), (True, [None, .89, .76], 3, False),
    (True, [None] * 5, 5, True), (True, [.58], 1, True),
])
async def test_cankou_corrects_the_laser_exit_only_at_the_observed_wall(monkeypatch, in_room, posts, keys, error):
    from cloud_nte.game.modules.heist.routes import vision

    monkeypatch.setattr(vision, "office_laser_wall", lambda _: in_room)
    monkeypatch.setattr(vision, "office_stair_post", Mock(side_effect=posts))
    playback = SimpleNamespace(game=SimpleNamespace(frame=AsyncMock(return_value=SimpleNamespace(pixels=None))),
                               result_log=Mock(), send_key=AsyncMock())
    if error:
        with pytest.raises(AbortException, match="楼梯左侧"):
            await BrowserHeist.align_office_laser_exit(playback)
    else:
        await BrowserHeist.align_office_laser_exit(playback)
    assert playback.send_key.await_args_list == [call("d", down_time=.42, after_sleep=.12)] * keys


@pytest.mark.parametrize("method,found,stable", [
    ("unlock_collection_lift", True, True), ("approach_collection_button", "travel", "travel"),
    ("unlock_collection_lift", False, False), ("approach_collection_button", "lock", None),
])
async def test_second_lift_releases_forward_and_acts_once_on_the_correct_label(method, found, stable):
    steps = Mock()
    playback = SimpleNamespace(interaction_number=0, result_log=Mock(), lift_force_open=AsyncMock(),
                               collection_lift_state=AsyncMock())
    for name, func in (("wait_until", AsyncMock(side_effect=[found, stable])), ("send_key_up", AsyncMock()),
                       ("send_key", AsyncMock()), ("pick_lift_lock", AsyncMock())):
        steps.attach_mock(func, name)
        setattr(playback, name, func)
    if method == "approach_collection_button":
        assert await BrowserHeist.approach_collection_button(playback) == stable
    elif stable:
        await getattr(BrowserHeist, method)(playback)
    else:
        with pytest.raises(AbortException):
            await getattr(BrowserHeist, method)(playback)
    playback.send_key_up.assert_awaited_once_with("w", after_sleep=.12)
    sequence = [c[0] for c in steps.mock_calls]
    assert sequence[:2] == ["wait_until", "send_key_up"]
    assert playback.pick_lift_lock.await_count == int(method == "unlock_collection_lift" and stable is True)
    playback.send_key.assert_not_awaited()


@pytest.mark.parametrize("first,guard,after_fight,retry,travel", [
    ("travel", False, None, None, True), ("lock", True, "lock", "travel", True),
    ("lock", True, "travel", None, True), ("lock", False, None, "lock", False),
    (None, False, None, None, False),
])
async def test_cankou_rechecks_an_interrupted_lock_before_confirming_it(monkeypatch, first, guard, after_fight, retry, travel):
    from cloud_nte.game.modules.heist.routes import vision

    async def wait_for(predicate, **kwargs):
        return True if "settle_time" in kwargs else await predicate()

    enemy = AsyncMock(return_value=guard)
    monkeypatch.setattr(vision, "video_enemy_bar", enemy)
    playback = SimpleNamespace(interaction_number=1, result_log=Mock(), game=object(),
                               approach_collection_button=AsyncMock(side_effect=[first, retry]),
                               collection_lift_state=AsyncMock(return_value=after_fight), lift_force_open=AsyncMock(return_value=True),
                               clear_current_combat=AsyncMock(), switch_to_avoider=AsyncMock(), recover_lift_door=AsyncMock(),
                               pick_lift_lock=AsyncMock(), send_key_down=AsyncMock(), send_key=AsyncMock(),
                               wait_until=wait_for)
    if travel:
        await BrowserHeist.board_collection_lift(playback)
        playback.send_key.assert_awaited_once_with("f")
        assert any("已确认开锁" in c.args[1] for c in playback.result_log.call_args_list)
    else:
        with pytest.raises(AbortException):
            await BrowserHeist.board_collection_lift(playback)
        playback.send_key.assert_not_awaited()
        assert not any("已确认开锁" in c.args[1] for c in playback.result_log.call_args_list)
    assert playback.clear_current_combat.await_count == int(guard)
    if guard:
        playback.clear_current_combat.assert_awaited_once_with(enemy_confirmed=True)
    assert playback.pick_lift_lock.await_count == int(retry is not None)
    assert enemy.await_count == int(first == "lock")


@pytest.mark.parametrize("inverse,hud", [(True, True), (False, True), (False, False)])
async def test_cankou_lg2_confirms_return_label_or_floor_and_hud(inverse, hud):
    async def wait_for(predicate, **_):
        return await predicate()

    playback = SimpleNamespace(roles={"route": "C"}, floor=1, finish_stage=Mock(), wait_until=wait_for,
                               confirm_floor=AsyncMock(), lobby_office_prompt=AsyncMock(return_value=inverse),
                               team_hud_matches=AsyncMock(return_value=hud))
    if hud:
        await BrowserHeist.wait_team_ui_settle(playback, 2)
        playback.finish_stage.assert_called_once_with("elevator2")
        assert playback.floor == 2
    else:
        with pytest.raises(AbortException, match="HUD"):
            await BrowserHeist.wait_team_ui_settle(playback, 2)
        assert playback.floor == 1
    assert playback.confirm_floor.await_count == int(not inverse)


async def test_cankou_exit1_approach_caps_walk_and_rechecks_briefly(monkeypatch):
    timeouts = []
    walk_limits = []

    class FakeTimeout:
        def __init__(self, delay):
            walk_limits.append(delay)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

    monkeypatch.setattr("cloud_nte.game.modules.heist.routes.HeistPathC.asyncio.timeout", FakeTimeout)

    async def fake_wait_until(_pred, **kwargs):
        timeouts.append(kwargs.get("time_out"))
        return False

    playback = SimpleNamespace(
        wait_until=fake_wait_until, first_exit_prompt=AsyncMock(return_value=False),
        handoff=None, stop_after=None, send_key_up=AsyncMock(),
    )
    route = HeistPathC(playback)
    with pytest.raises(AbortException, match="未找到出口交互"):
        await route.probe_exit1_after_approach()
    playback.send_key_up.assert_awaited_once_with("w", after_sleep=.30)
    assert walk_limits == [3.50]
    assert timeouts == [None, 1.5]


def test_bank_party_confirms_active_shortcut_with_two_pink_portraits():
    image = load_template(Path(__file__).parent / "fixtures" / "heist_bank_party.png")
    rows = np.vsplit(image, 4)
    portraits = [row[:, :111] for row in rows]
    shortcuts = [row[45:75, 120:150] for row in rows]
    assert task.vision.active_party_slot(portraits, shortcuts) == 3
    shortcuts[0] = np.zeros_like(shortcuts[0])
    assert task.vision.active_party_slot(portraits, shortcuts) is None


@pytest.mark.parametrize("offsets,walk", [([None, 42, 0], True), ([None] * 25, False)])
async def test_bank_walk_requires_visible_aligned_door(monkeypatch, offsets, walk):
    from cloud_nte.game.modules.daily import fountain

    monkeypatch.setattr(fountain, "recenter", AsyncMock())
    monkeypatch.setattr(task.vision, "bank_entrance_offset", Mock(side_effect=offsets))
    mouse = AsyncMock()
    game = SimpleNamespace(ctx=SimpleNamespace(log=Mock()), browser=SimpleNamespace(input=mouse),
                           frame=AsyncMock(return_value=SimpleNamespace(pixels=None)))
    playback = AsyncMock()
    if walk:
        await task.walk_from_bank_front(game, playback)
        assert mouse.move_relative.await_args_list == [call(120, 0), call(42, 0)]
        assert playback.send_key.await_args_list == [call("w", down_time=10.2), call("d", down_time=1.2)]
    else:
        with pytest.raises(TaskError, match="未能对准"):
            await task.walk_from_bank_front(game, playback)
        playback.send_key.assert_not_awaited()
