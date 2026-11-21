from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from cloud_nte.game.common.visual import TextHit
from cloud_nte.game.modules.daily import fountain
from cloud_nte.runtime.browser import TaskError


def hit(x=0.1, y=0.2, text="纳库佩达之池（1/1）"):
    return TextHit(text, 0.99, x, y, 0.02, 0.03)


@pytest.mark.parametrize("already_checked", [False, True])
async def test_story_skip_checks_today_once_before_confirming(monkeypatch, already_checked):
    game = SimpleNamespace(find=AsyncMock(return_value=True), frame=AsyncMock(), markers=AsyncMock(return_value=[]),
                           tap=AsyncMock(), click_text=AsyncMock(), capture_evidence=AsyncMock(),
                           ctx=SimpleNamespace(log=Mock()))
    monkeypatch.setattr(fountain, "skip_today_checked",
                        Mock(side_effect=[already_checked, True]))
    assert await fountain.advance_dialog(game)
    assert game.tap.await_count == (0 if already_checked else 1)
    game.click_text.assert_awaited_once_with("确认", (0.55, 0.57, 0.18, 0.09), settle=1)


@pytest.mark.parametrize(
    "value,expected",
    [
        ("纳库佩达之池（1/1）", 1),
        ("纳库佩达之池 (0/1)", 0),
        ("纳库佩达之池（2/1）", None),
        ("其他交互 (1/1)", None),
        ("1/1", None),
        ("纳库佩达之池 (0/10)", None),
    ],
)
def test_only_named_daily_allowance_is_accepted(value, expected):
    assert fountain.parse_allowance(value) == expected


@pytest.mark.parametrize(
    "aligned,duplicated,expected", [(True, False, 0), (False, False, None), (True, True, None)]
)
async def test_split_counter_requires_unique_aligned_fountain_name(aligned, duplicated, expected):
    name = hit(y=0.55, text="纳库佩达之池")
    game = SimpleNamespace(
        texts=AsyncMock(
            side_effect=[
                [name, name] if duplicated else [name],
                [hit(y=0.55 if aligned else 0.59, text="（0/1）")],
            ]
        )
    )
    result = await fountain.allowance(game)
    assert (result[0] if result else None) == expected
    if result:
        assert result[1] is name


async def test_already_signed_does_not_open_dialog_or_navigate(monkeypatch):
    monkeypatch.setattr(fountain, "allowance", AsyncMock(return_value=(0, hit())))
    navigate = AsyncMock()
    monkeypatch.setattr(fountain, "fountain_open", navigate)
    game = SimpleNamespace()
    result = await fountain.fountain(game)
    assert result.status == "skipped" and result.verified
    navigate.assert_not_awaited()


def game_stub():
    return SimpleNamespace(
        browser=SimpleNamespace(
            input=SimpleNamespace(
                key_down=AsyncMock(),
                key_up=AsyncMock(),
                hold=AsyncMock(),
            )
        ),
        tap=AsyncMock(),
        click_text=AsyncMock(),
        capture_evidence=AsyncMock(),
        map_ready=AsyncMock(return_value=True),
        wait_map=AsyncMock(),
        dismiss_reward=AsyncMock(return_value=False),
        ctx=SimpleNamespace(log=Mock()),
        current=None,
    )


@pytest.mark.parametrize("after,confirmed", [(0, True), (1, False)])
async def test_sign_requires_counter_change_without_retry(monkeypatch, after, confirmed):
    monkeypatch.setattr(
        fountain, "allowance", AsyncMock(side_effect=[(1, hit()), (after, hit()), (after, hit())])
    )
    monkeypatch.setattr(fountain, "time", SimpleNamespace(monotonic=iter([0, 0, 100]).__next__))
    monkeypatch.setattr(fountain, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    monkeypatch.setattr(fountain, "advance_dialog", AsyncMock())
    game = game_stub()
    if confirmed:
        result = await fountain.fountain(game)
        assert result.verified and result.details == {"before": 1, "after": 0}
    else:
        with pytest.raises(TaskError, match="停止重复签到") as error:
            await fountain.fountain(game)
        assert error.value.details["wish_submitted"]
    game.click_text.assert_awaited_once()
    assert game.click_text.call_args.args[0] == "虔诚许愿"
    game.browser.input.key_up.assert_awaited_once_with("Alt")


async def test_sign_observes_last_dialogue_result_after_deadline(monkeypatch):
    monkeypatch.setattr(
        fountain, "allowance", AsyncMock(side_effect=[(1, hit()), None, (0, hit())])
    )
    monkeypatch.setattr(fountain, "time", SimpleNamespace(monotonic=iter([0, 0, 100]).__next__))
    monkeypatch.setattr(fountain, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    dialog = AsyncMock()
    monkeypatch.setattr(fountain, "advance_dialog", dialog)
    game = game_stub()
    result = await fountain.fountain(game)
    assert result.verified and result.details == {"before": 1, "after": 0}
    dialog.assert_awaited_once()
    game.click_text.assert_awaited_once()


async def test_alt_is_released_when_entry_click_is_cancelled(monkeypatch):
    import asyncio

    monkeypatch.setattr(fountain, "allowance", AsyncMock(return_value=(1, hit())))
    game = game_stub()
    game.tap.side_effect = asyncio.CancelledError
    with pytest.raises(asyncio.CancelledError):
        await fountain.fountain(game)
    game.browser.input.key_up.assert_awaited_once_with("Alt")
    game.click_text.assert_not_awaited()


@pytest.mark.parametrize(
    "visible,code", [(True, "route_stalled"), (False, "route_landmark_missing")]
)
async def test_missing_or_stationary_landmark_stops_bounded_movement(monkeypatch, visible, code):
    monkeypatch.setattr(fountain, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    game = game_stub()
    game.markers = AsyncMock(return_value=[hit()] if visible else [])
    with pytest.raises(TaskError) as error:
        await fountain.walk_to(game, "minimap_bookshop", (100, 100, 110, 110), "w", missing_limit=2, continuous=False)
    assert error.value.code == code
    assert 0 < game.browser.input.hold.await_count <= 6
    assert all(call.args == ("w", 0.5) for call in game.browser.input.hold.call_args_list)


async def test_arrival_never_sends_an_extra_movement(monkeypatch):
    game = game_stub()
    game.markers = AsyncMock(return_value=[hit(x=105 / 1920, y=105 / 1080)])
    await fountain.walk_to(game, "minimap_bookshop", (100, 100, 110, 110), "w")
    game.browser.input.hold.assert_not_awaited()


async def test_refresh_popup_is_handled_before_any_further_movement():
    game = game_stub()
    game.markers = AsyncMock(side_effect=[[hit()], [hit(x=105 / 1920, y=105 / 1080)]])
    game.map_ready.return_value = False
    game.dismiss_reward.return_value = True
    await fountain.walk_to(game, "minimap_bookshop", (100, 100, 110, 110), "w")
    game.dismiss_reward.assert_awaited_once()
    game.browser.input.hold.assert_not_awaited()


@pytest.mark.parametrize("recovers", [True, False])
async def test_unclear_hud_waits_stationary_for_fresh_confirmation(recovers):
    game = game_stub()
    game.markers = AsyncMock(side_effect=[[hit()], [hit(x=105 / 1920, y=105 / 1080)]])
    game.map_ready.return_value = False
    if recovers:
        await fountain.walk_to(game, "minimap_bookshop", (100, 100, 110, 110), "w")
    else:
        game.wait_map.side_effect = TaskError("map_not_ready", "not world")
        with pytest.raises(TaskError) as error:
            await fountain.walk_to(game, "minimap_bookshop", (100, 100, 110, 110), "w")
        assert error.value.code == "unexpected_game_page"
    game.wait_map.assert_awaited_once_with(timeout=3)
    game.browser.input.hold.assert_not_awaited()


def test_approach_direction_uses_measured_camera_axes():
    vectors = {"w": (-1, 0), "s": (1, 0), "a": (0, -1), "d": (0, 1)}
    assert fountain.direction_for((140, 150), vectors) == "s"
    assert fountain.direction_for((150, 170), vectors) == "a"


async def test_covered_nearby_icon_does_not_allow_unbounded_movement(monkeypatch):
    monkeypatch.setattr(fountain, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    monkeypatch.setattr(fountain, "allowance", AsyncMock(return_value=None))
    lost = TaskError("route_landmark_missing", "lost")
    monkeypatch.setattr(
        fountain,
        "fountain_position",
        AsyncMock(
            side_effect=[
                (160, 164),
                (157, 159),
                (157, 159),
                (152, 162),
                (152, 158),
                *[lost] * 7,
            ]
        ),
    )
    game = game_stub()
    with pytest.raises(TaskError, match="lost"):
        await fountain.approach_fountain(game)
    assert game.browser.input.hold.await_count == 9


async def test_blocked_calibration_stops_before_approach(monkeypatch):
    monkeypatch.setattr(fountain, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    monkeypatch.setattr(fountain, "allowance", AsyncMock(return_value=None))
    monkeypatch.setattr(fountain, "fountain_position", AsyncMock(return_value=(90, 190)))
    game = game_stub()
    with pytest.raises(TaskError, match="校准未检测到位移") as error:
        await fountain.approach_fountain(game)
    assert [call.args for call in game.browser.input.hold.call_args_list] == [("a", 1), ("d", 1)]
    assert error.value.details["axis"] == "a"
    assert len(error.value.details["calibration_attempts"]) == 2


async def test_delayed_calibration_frame_waits_without_another_movement(monkeypatch):
    monkeypatch.setattr(fountain, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    monkeypatch.setattr(
        fountain,
        "fountain_position",
        AsyncMock(side_effect=[(135, 204.5), (135, 204.5), (140, 204.5)]),
    )
    game = game_stub()
    assert await fountain.measure_axis(game, "a", "d") == (5, 0)
    game.browser.input.hold.assert_awaited_once_with("a", 1)


async def test_opposite_calibration_measures_axis_when_first_direction_is_blocked(monkeypatch):
    monkeypatch.setattr(fountain, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    monkeypatch.setattr(
        fountain,
        "fountain_position",
        AsyncMock(side_effect=[(135, 204.5)] * 5 + [(130, 204.5)]),
    )
    game = game_stub()
    assert await fountain.measure_axis(game, "a", "d") == (5, 0)
    assert [call.args for call in game.browser.input.hold.call_args_list] == [("a", 1), ("d", 1)]


async def test_calibration_page_exit_never_sends_the_opposite_probe(monkeypatch):
    monkeypatch.setattr(fountain, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    monkeypatch.setattr(fountain, "fountain_position", AsyncMock(return_value=(135, 204.5)))
    game = game_stub()
    game.map_ready.side_effect = [True, False]
    with pytest.raises(TaskError) as error:
        await fountain.measure_axis(game, "a", "d")
    assert error.value.code == "unexpected_game_page"
    game.browser.input.hold.assert_awaited_once_with("a", 1)


async def test_fountain_calibration_waits_until_icon_is_inside_minimap(monkeypatch):
    monkeypatch.setattr(fountain, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    game = game_stub()
    game.markers = AsyncMock(
        side_effect=[
            [hit(x=100 / 1920, y=205 / 1080)],
            [hit(x=130 / 1920, y=195 / 1080)],
        ]
    )
    await fountain.walk_to(game, "minimap_fountain", (100, 155, 175, 205), "w")
    game.browser.input.key_down.assert_awaited_once_with("w")
    game.browser.input.key_up.assert_awaited_once_with("w")


async def test_visible_rim_switches_to_measured_approach_before_pushing_into_curbs():
    game = game_stub()
    game.markers = AsyncMock(return_value=[hit(x=100 / 1920, y=223.5 / 1080)])
    await fountain.walk_to(game, "minimap_fountain", (80, 155, 175, 232), "w", arrival_radius=108)
    game.browser.input.hold.assert_not_awaited()


@pytest.mark.parametrize("recovers", [True, False])
async def test_blocked_approach_allows_only_one_measured_side_step(monkeypatch, recovers):
    game = game_stub()
    monkeypatch.setattr(fountain, "measure_axis", AsyncMock(side_effect=[(4, 0), (0, 4)]))
    monkeypatch.setattr(fountain, "fountain_position", AsyncMock(return_value=(130, 200)))

    async def allowance(_):
        return (0, hit()) if recovers and game.browser.input.hold.await_count >= 4 else None

    monkeypatch.setattr(fountain, "allowance", allowance)
    if recovers:
        assert await fountain.approach_fountain(game) == {"remaining": 0}
    else:
        with pytest.raises(TaskError) as error:
            await fountain.approach_fountain(game)
        assert error.value.code == "route_stalled"
    movements = [call.args for call in game.browser.input.hold.call_args_list]
    assert movements.count(("a", 1)) == 1
    assert len(movements) <= 7


def test_detour_uses_the_other_measured_axis_towards_the_landmark():
    vectors = {"a": (1, 0), "d": (-1, 0), "s": (0, 1), "w": (0, -1)}
    assert fountain.direction_for((130, 200), vectors, exclude_axis="w") == "a"
    assert fountain.direction_for((180, 200), vectors, exclude_axis="s") == "d"


@pytest.mark.parametrize(
    "observations,accepted",
    [
        ([[], [hit()]], True),
        ([[], [], [hit()]], True),
        ([[], [], []], False),
        ([[hit(), hit()]], False),
    ],
)
async def test_landmark_reread_is_bounded_and_sends_no_movement(
    monkeypatch, observations, accepted
):
    monkeypatch.setattr(fountain, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    game = game_stub()
    game.markers = AsyncMock(side_effect=observations)
    if accepted:
        assert await fountain.fountain_position(game) == pytest.approx((192, 216))
    else:
        with pytest.raises(TaskError) as error:
            await fountain.fountain_position(game)
        assert error.value.code == "route_landmark_missing"
    assert game.markers.await_count == len(observations)
    game.browser.input.hold.assert_not_awaited()
