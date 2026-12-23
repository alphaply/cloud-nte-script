from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from cloud_nte.game.common.visual import TextHit
from cloud_nte.game.inspection import pause as inspection_pause
from cloud_nte.game.inspection.pause import PHONE_REGION, InspectionPause
from cloud_nte.runtime.browser import TaskError


def session(menu, hud=True):
    menu = iter(menu)

    async def find(label, *args, **kwargs):
        return next(menu) if label == "环期赏令" else False

    game = SimpleNamespace(
        ctx=SimpleNamespace(log=Mock()),
        browser=SimpleNamespace(input=SimpleNamespace(release=AsyncMock())),
        find=AsyncMock(side_effect=find),
        texts=AsyncMock(return_value=[]),
        map_ready=AsyncMock(return_value=hud),
        press=AsyncMock(),
    )
    return game, InspectionPause(game)


async def test_pause_releases_input_before_escape_and_confirms_two_new_frames():
    game, pause = session([False, True, True])

    async def press(key):
        game.browser.input.release.assert_awaited_once()
        assert key == "Escape" and not pause.paused

    game.press.side_effect = press
    assert await pause.pause() == {"paused_in_menu": True}
    assert pause.paused
    for call in game.find.await_args_list:
        if call.args[0] == "环期赏令":
            assert call.args == ("环期赏令", PHONE_REGION) and call.kwargs["fresh"]


async def test_already_parked_session_does_not_press_escape_and_resume_by_accident():
    game, pause = session([True, True, True])
    await pause.pause()
    assert pause.paused
    game.press.assert_not_awaited()
    game.map_ready.assert_not_awaited()


async def test_menu_strip_reuses_one_fresh_frame_and_keeps_combat_checks():
    game, pause = session([])
    game.frame = AsyncMock(return_value=SimpleNamespace(stale=False))
    game.strip_texts = AsyncMock(return_value=[TextHit("环期赏令", 0.99, 0.9, 0.5, 0.1, 0.1)])
    assert await pause.phone_visible()
    game.frame.assert_awaited_once_with(fresh=True)
    game.texts.assert_awaited_once_with(inspection_pause.HEADER_REGION)
    assert game.find.await_args.args[0] == "剩余敌人数"
    game.frame.return_value.stale = True
    assert not await pause.phone_visible()
    game.frame.return_value.stale = False
    game.strip_texts.return_value = []
    game.find.side_effect = lambda label, *a, **kw: label == "环期赏令" and not kw["fresh"]
    assert await pause.phone_visible()


async def test_interactive_start_can_stay_connected_only_for_an_unconfirmed_menu():
    game, pause = session([])
    pause.standby = AsyncMock(side_effect=TaskError("inspection_pause_unconfirmed", "slow"))
    assert await pause.interactive_start() == {"scene": "unconfirmed", "paused_in_menu": False}
    assert not pause.paused
    game.browser.input.release.assert_awaited_once()
    game.press.assert_not_awaited()
    for code in ("video_stalled", "account_in_use", "inspection_pause_unsafe"):
        pause.standby.side_effect = TaskError(code, "stop")
        with pytest.raises(TaskError) as exc:
            await pause.interactive_start()
        assert exc.value.code == code


@pytest.mark.parametrize("second", [True, False])
async def test_slow_first_menu_match_still_needs_one_fresh_confirmation(monkeypatch, second):
    game, pause = session([False, True, second])
    monkeypatch.setattr(inspection_pause, "monotonic", iter([0, 1, 7]).__next__)
    if second:
        assert await pause.pause() == {"paused_in_menu": True}
    else:
        with pytest.raises(TaskError, match="未连续确认"):
            await pause.pause()
        assert not pause.paused
    game.press.assert_awaited_once_with("Escape")
    assert sum(c.args[0] == "环期赏令" for c in game.find.await_args_list) == 3


async def test_unknown_or_defeat_screen_never_reports_a_successful_pause():
    game, pause = session([False], hud=False)
    with pytest.raises(TaskError, match="无法确认") as error:
        await pause.pause()
    assert error.value.code == "inspection_pause_unconfirmed" and not pause.paused
    game.browser.input.release.assert_awaited_once()
    game.press.assert_not_awaited()


async def test_world_hud_that_returns_during_panel_checks_can_be_parked():
    game, pause = session([False, True, True])
    game.map_ready.side_effect = [False, True, True]
    assert await pause.pause() == {"paused_in_menu": True}
    assert game.map_ready.await_count == 3
    game.press.assert_awaited_once_with("Escape")


async def test_guide_read_returns_to_world_then_parks_without_closing_browser():
    game, pause = session([])
    phone = iter([False, True, True])

    async def find(label, *args, **kwargs):
        if label == "环期赏令":
            return next(phone)
        return label in {"探索指南", "环石获取"}

    game.find.side_effect = find
    game.map_ready.side_effect = [False, True]
    assert await pause.pause() == {"paused_in_menu": True, "returned_from_guide": True}
    assert pause.paused
    assert [call.args for call in game.press.await_args_list] == [("Escape",), ("Escape",)]
    game.browser.input.release.assert_awaited_once()


async def test_failed_navigation_returns_from_verified_map_panel_and_overview():
    game, pause = session([])
    phone = iter([False, True, True])

    async def find(label, *args, **kwargs):
        if label == "环期赏令":
            return next(phone)
        if game.press.await_count == 0:
            return label in {"收取奖励消耗", "传送"}
        if game.press.await_count == 1:
            return label in {"都市闲趣", "异象委托"}
        return False

    game.find.side_effect = find
    game.map_ready.side_effect = lambda: game.press.await_count >= 2
    result = await pause.pause()
    assert result["returned_from_map"] and pause.paused
    assert [call.args for call in game.press.await_args_list] == [("Escape",)] * 3


async def test_courier_exit_waits_for_delayed_hud_without_repeating_escape():
    game, pause = session([])
    game.find.side_effect = lambda label, *args, **kwargs: label in {"今日派送", "派遣管理"}
    game.map_ready.side_effect = [False, False, True]
    assert await pause.return_from_map()
    game.press.assert_awaited_once_with("Escape")


async def test_partial_guide_heading_does_not_send_escape():
    game, pause = session([], hud=False)
    game.find.side_effect = lambda label, *a, **kw: label == "探索指南"
    with pytest.raises(TaskError) as error:
        await pause.pause()
    assert error.value.code == "inspection_pause_unconfirmed"
    game.press.assert_not_awaited()


async def test_guide_that_does_not_close_has_bounded_wait_and_no_escape_spam(monkeypatch):
    game, pause = session([], hud=False)
    game.find.side_effect = lambda label, *a, **kw: label in {"探索指南", "环石获取"}
    monkeypatch.setattr(inspection_pause, "monotonic", iter([0, 1, 7]).__next__)
    with pytest.raises(TaskError) as error:
        await pause.pause()
    assert error.value.code == "inspection_pause_unconfirmed" and not pause.paused
    game.press.assert_awaited_once_with("Escape")


async def test_sent_escape_without_menu_is_bounded_and_unconfirmed(monkeypatch):
    game, pause = session([False, False])
    monkeypatch.setattr(inspection_pause, "monotonic", iter([0, 1, 6]).__next__)
    with pytest.raises(TaskError) as error:
        await pause.pause()
    assert error.value.code == "inspection_pause_unconfirmed" and not pause.paused
    game.press.assert_awaited_once_with("Escape")


async def test_menu_disappearing_while_editing_ends_parking_and_releases_input():
    game, pause = session([False, False])
    pause.paused = True
    with pytest.raises(TaskError) as error:
        await pause.check_idle()
    assert error.value.code == "inspection_pause_lost" and not pause.paused
    game.browser.input.release.assert_awaited_once()
    game.press.assert_not_awaited()


async def test_one_missed_menu_read_gets_only_a_readonly_recheck():
    game, pause = session([False, True])
    pause.paused = True
    await pause.check_idle()
    assert pause.paused
    game.press.assert_not_awaited()
    # No OCR on each command-loop tick after a successful watchdog check.
    await pause.check_idle()
    assert game.find.await_count == 3
    pause.disarm()
    await pause.check_idle()
    assert game.find.await_count == 3


async def test_slow_idle_check_leaves_an_interactive_window(monkeypatch):
    _, pause = session([])
    pause.paused = True
    now = 10
    monkeypatch.setattr(inspection_pause, "monotonic", lambda: now)

    async def slow_read():
        nonlocal now
        now += 6
        return True

    pause.phone_visible = slow_read
    await pause.check_idle()
    assert pause.next_check == 21
    await pause.check_idle()
    assert now == 16


async def test_disconnected_video_propagates_to_session_cleanup():
    game, pause = session([])
    game.find.side_effect = TaskError("no_video", "没有云画面")
    pause.paused = True
    with pytest.raises(TaskError) as error:
        await pause.check_idle()
    assert error.value.code == "no_video"
    game.press.assert_not_awaited()


async def test_real_boss_overlay_is_not_a_safe_pause_even_with_phone_text():
    game, pause = session([True])
    game.texts.return_value = [TextHit("Lv.78音霸魔王", 0.96, 0.5, 0.04, 0.1, 0.03)]
    with pytest.raises(TaskError) as error:
        await pause.pause()
    assert error.value.code == "inspection_pause_unsafe"
    game.press.assert_not_awaited()


async def test_safe_menu_with_no_boss_nameplate_does_not_trigger_rejection():
    game, pause = session([True, True, True])
    await pause.pause()
    assert pause.paused


async def test_verified_drop_waits_in_place_without_pressing_escape():
    game, pause = session([])
    pause.reward_visible = AsyncMock(side_effect=[True, True, True])
    result = await pause.standby()
    assert result["scene"] == "boss_drop" and not result["paused_in_menu"]
    assert pause.paused and pause.world_reward
    game.press.assert_not_awaited()
    pause.next_check = 0
    await pause.check_idle()
    assert pause.world_reward
    game.press.assert_not_awaited()


async def test_world_drop_disappearing_rechecks_the_scene_without_replaying_combat():
    _, pause = session([])
    pause.paused = pause.world_reward = True
    pause.reward_visible = AsyncMock(return_value=False)
    pause.standby = AsyncMock()
    await pause.check_idle()
    pause.standby.assert_awaited_once_with()


async def test_unsafe_menu_retreats_once_and_preserves_the_browser(monkeypatch):
    from cloud_nte.game.common import recovery

    game, pause = session([])
    game.capture_evidence = AsyncMock()
    game.ctx = SimpleNamespace(log=Mock())
    pause.reward_visible = AsyncMock(return_value=False)
    pause.pause = AsyncMock(
        side_effect=[
            TaskError("inspection_pause_unsafe", "active battle"),
            {"paused_in_menu": True},
        ]
    )
    retreat = AsyncMock()
    monkeypatch.setattr(recovery, "teleport_nearby_tower", retreat)
    result = await pause.standby()
    assert result["waiting_for_command"] and result["retreated_to_tower"]
    retreat.assert_awaited_once_with(game)
    assert pause.pause.await_count == 2


async def test_unsafe_menu_in_idle_watchdog_attempts_safe_standby():
    game, pause = session([True])
    game.texts.return_value = [TextHit("Lv.78音霸魔王", 0.96, 0.5, 0.04, 0.1, 0.03)]
    pause.paused = True
    pause.standby = AsyncMock()
    await pause.check_idle()
    pause.standby.assert_awaited_once_with(keep_reward=False)


async def test_identity_or_video_error_is_not_retried_as_a_safe_retreat(monkeypatch):
    from cloud_nte.game.common import recovery

    _, pause = session([])
    pause.reward_visible = AsyncMock(return_value=False)
    pause.pause = AsyncMock(side_effect=TaskError("no_video", "lost video"))
    retreat = AsyncMock()
    monkeypatch.setattr(recovery, "teleport_nearby_tower", retreat)
    with pytest.raises(TaskError) as error:
        await pause.standby()
    assert error.value.code == "no_video"
    retreat.assert_not_awaited()


@pytest.mark.parametrize("code", ["recovery_tower_missing", "video_stalled"])
async def test_only_missing_tower_uses_verified_domain_retreat_without_claiming_revival(
    monkeypatch, code
):
    from cloud_nte.game.common import navigation, recovery

    game, pause = session([])
    game.capture_evidence = AsyncMock()
    game.ctx = SimpleNamespace(log=Mock())
    pause.reward_visible = AsyncMock(return_value=False)
    pause.pause = AsyncMock(
        side_effect=[
            TaskError("inspection_pause_unsafe", "active battle"),
            {"paused_in_menu": True},
        ]
    )
    monkeypatch.setattr(
        recovery, "teleport_nearby_tower", AsyncMock(side_effect=TaskError(code, "retreat failed"))
    )
    navigate = AsyncMock(return_value={"arena_name": "胡迪尼的魔术舞台"})
    monkeypatch.setattr(navigation, "goto_domain", navigate)
    if code == "recovery_tower_missing":
        result = await pause.standby()
        assert result["retreated_to_domain"] == "胡迪尼的魔术舞台"
        assert not result["revival_verified"] and result["waiting_for_command"]
        assert navigate.await_args.args[1].target_name == "合订本"
    else:
        with pytest.raises(TaskError) as error:
            await pause.standby()
        assert error.value.code == code
        navigate.assert_not_awaited()
