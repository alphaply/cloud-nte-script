from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from cloud_nte.browser import TaskError
from cloud_nte.game import inspection_pause
from cloud_nte.game.inspection_pause import PHONE_REGION, InspectionPause


def session(menu, hud=True):
    game = SimpleNamespace(
        browser=SimpleNamespace(input=SimpleNamespace(release=AsyncMock())),
        find=AsyncMock(side_effect=menu),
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
    assert pause.paused and game.find.await_count == 3
    for call in game.find.await_args_list:
        assert call.args == ("环期赏令", PHONE_REGION) and call.kwargs["fresh"]


async def test_already_parked_session_does_not_press_escape_and_resume_by_accident():
    game, pause = session([True, True, True])
    await pause.pause()
    assert pause.paused
    game.press.assert_not_awaited()
    game.map_ready.assert_not_awaited()


async def test_unknown_or_defeat_screen_never_reports_a_successful_pause():
    game, pause = session([False], hud=False)
    with pytest.raises(TaskError, match="无法确认") as error:
        await pause.pause()
    assert error.value.code == "inspection_pause_unconfirmed" and not pause.paused
    game.browser.input.release.assert_awaited_once()
    game.press.assert_not_awaited()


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
    assert game.find.await_count == 2
    pause.disarm()
    await pause.check_idle()
    assert game.find.await_count == 2


async def test_disconnected_video_propagates_to_session_cleanup():
    game, pause = session([])
    game.find.side_effect = TaskError("no_video", "没有云画面")
    pause.paused = True
    with pytest.raises(TaskError) as error:
        await pause.check_idle()
    assert error.value.code == "no_video"
    game.press.assert_not_awaited()
