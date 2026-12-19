from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call

import pytest

from cloud_nte.game.common.minimap import map_legacy_minimap_bounds, map_legacy_minimap_point
from cloud_nte.game.common.visual import TextHit
from cloud_nte.game.modules.daily import fountain
from cloud_nte.runtime.browser import TaskError


def landmark(x, y):
    x, y = map_legacy_minimap_point(x, y)
    return hit(x / 1920, y / 1080)


def hit(x=0.1, y=0.2, text="纳库佩达之池（1/1）"):
    return TextHit(text, 0.99, x, y, 0.02, 0.03)


def street_marker(x, y):
    # Recorded street offsets scale independently of the HUD circle.
    return hit((170 + (x - 156) * .80) / 1920, (163.5 + (y - 138) * .80) / 1080)


def test_bookshop_turn_rejects_the_glass_wall_before_the_crossing():
    assert not fountain.in_box(hit(211 / 1920, 234.5 / 1080), fountain.BOOKSHOP_FIRST)


@pytest.mark.parametrize("route,success", [
    ([(173, 210), (154, 161), None, (137, 117), (108, 71)], True),
    ([(173, 210), (170, 185), None], False),
    ([(115, 160)], False),
])
async def test_bookshop_street_only_crosses_occlusion_from_verified_route(monkeypatch, route, success):
    controls = SimpleNamespace(key_down=AsyncMock(), key_up=AsyncMock(), hold=AsyncMock())
    game = SimpleNamespace(browser=SimpleNamespace(input=controls), ctx=SimpleNamespace(log=Mock()),
                           markers=AsyncMock(side_effect=[
                               [street_marker(xy[0], xy[1])] if xy else [] for xy in route]))
    monkeypatch.setattr(fountain.asyncio, "sleep", AsyncMock())
    if success:
        await fountain.run_bookshop_street(game)
    else:
        with pytest.raises(TaskError):
            await fountain.run_bookshop_street(game)
    if len(route) > 1:
        controls.key_down.assert_awaited_once_with("w")
        controls.key_up.assert_awaited_once_with("w")
    else:
        controls.key_down.assert_not_awaited()


async def test_bookshop_occlusion_expires_and_releases_forward(monkeypatch):
    now = 0.0

    async def sleep(seconds):
        nonlocal now
        now += seconds

    game = game_stub()
    observations = iter([[street_marker(173, 210)], [street_marker(157, 166)]])
    game.markers = AsyncMock(side_effect=lambda *args, **kwargs: next(observations, []))
    monkeypatch.setattr(fountain, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(fountain.asyncio, "sleep", sleep)
    with pytest.raises(TaskError) as caught:
        await fountain.run_bookshop_street(game)
    assert caught.value.code == "route_landmark_missing"
    assert 12 < now < 13
    game.browser.input.key_up.assert_awaited_once_with("w")


async def test_crossing_keeps_moving_past_the_lamp_post(monkeypatch):
    game = game_stub()
    game.markers = AsyncMock(side_effect=[
        [street_marker(184, 220.5)], [street_marker(177, 205.5)],
        [street_marker(170, 212)],
    ])
    monkeypatch.setattr(fountain.asyncio, "sleep", AsyncMock())
    await fountain.route_checkpoint(game, "minimap_bookshop", fountain.STREET_START, "a",
                                    limit=15, label="路口横移")
    assert game.markers.await_count == 3
    game.browser.input.key_down.assert_awaited_once_with("a")
    game.browser.input.key_up.assert_awaited_once_with("a")


@pytest.mark.parametrize("last,arrives", [((115, 168), True), ((104, 146.5), False)])
async def test_pool_lane_uses_cloud_margin_and_stops_after_passing(monkeypatch, last, arrives):
    game = game_stub()
    game.markers = AsyncMock(side_effect=[
        [street_marker(125, 199.5)], [street_marker(last[0], last[1])],
    ])
    monkeypatch.setattr(fountain.asyncio, "sleep", AsyncMock())
    move = fountain.route_checkpoint(game, "minimap_fountain", fountain.PARK_LEFT, "a",
                                     sprint=True, limit=10, label="池边横移")
    if arrives:
        await move
    else:
        with pytest.raises(TaskError, match="池边横移"):
            await move
    game.browser.input.hold.assert_awaited_once_with("Shift", .08)
    game.browser.input.key_up.assert_awaited_once_with("a")


@pytest.mark.parametrize("bench,clears", [(True, True), (True, False), (False, False)])
async def test_park_obstruction_only_detours_once_on_sit_prompt(monkeypatch, bench, clears):
    game = game_stub()
    game.find = AsyncMock(return_value=hit() if bench else None)
    obstructed = street_marker(111, 209)
    target = street_marker(125, 187.5)
    game.markers = AsyncMock(side_effect=[[obstructed]] * 2 + [[target if clears else obstructed]] * 3)
    now = 0.0

    async def sleep(seconds):
        nonlocal now
        now += 2.1

    monkeypatch.setattr(fountain, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(fountain.asyncio, "sleep", sleep)
    move = fountain.route_checkpoint(game, "minimap_fountain", fountain.PARK_FRONT,
                                     "w", limit=35, label="公园入口")
    if clears:
        await move
    else:
        with pytest.raises(TaskError, match="移动受阻"):
            await move
    assert [c.args for c in game.browser.input.hold.await_args_list] == ([("a", 1)] if bench else [])
    game.click_text.assert_not_awaited()
    assert game.browser.input.key_up.await_args.args == ("w",)


async def test_pool_approach_requires_named_allowance_and_releases_forward(monkeypatch):
    game = game_stub()
    monkeypatch.setattr(fountain, "allowance", AsyncMock(side_effect=[None, (0, hit())]))
    monkeypatch.setattr(fountain.asyncio, "sleep", AsyncMock())
    assert await fountain.reach_pool(game) == {"remaining": 0}
    game.browser.input.key_down.assert_awaited_once_with("w")
    game.browser.input.key_up.assert_awaited_once_with("w")


@pytest.mark.parametrize("labels,phone_count", [([], 1), ([.4, .5], 1), ([.55], 2), ([.55], 1)])
async def test_district_phone_requires_one_label_and_one_map_icon(labels, phone_count):
    phone = hit()
    game = SimpleNamespace(press=AsyncMock(), wait_text=AsyncMock(), tap=AsyncMock(),
                           texts=AsyncMock(return_value=[hit(x, .4, "绘空町") for x in labels]),
                           markers=AsyncMock(return_value=[phone] * phone_count))
    result = await fountain.district_phone(game)
    if len(labels) == 1:
        marker, region = game.markers.await_args.args
        assert marker == "map_phone" and region == pytest.approx((.479, .453, .048, .078))
        assert result is (phone if phone_count == 1 else None)
    else:
        assert result is None
        game.markers.assert_not_awaited()
    game.tap.assert_awaited_once_with(.05, .59, settle=1)


@pytest.mark.parametrize("already_checked", [False, True])
async def test_story_skip_checks_today_once_before_confirming(monkeypatch, already_checked):
    game = SimpleNamespace(find=AsyncMock(return_value=hit(.64, .62, "确认")), frame=AsyncMock(), markers=AsyncMock(return_value=[]),
                           tap=AsyncMock(), capture_evidence=AsyncMock(),
                           ctx=SimpleNamespace(log=Mock()))
    monkeypatch.setattr(fountain, "skip_today_checked",
                        Mock(side_effect=[already_checked, True]))
    assert await fountain.advance_dialog(game)
    expected = [] if already_checked else [call(.451, .52, settle=.15)]
    assert game.tap.await_args_list == [*expected, call(.64, .62, settle=1)]


async def test_no_confirm_click_after_short_story_advances(monkeypatch):
    game = SimpleNamespace(find=AsyncMock(side_effect=[True, None]), frame=AsyncMock(), tap=AsyncMock())
    monkeypatch.setattr(fountain, "skip_today_checked", Mock(side_effect=[False, None]))
    await fountain.confirm_story_skip(game, (.52, .55, .22, .14), settle=.4)
    game.tap.assert_awaited_once_with(.451, .52, settle=.15)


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
    assert fountain.direction_for(map_legacy_minimap_point(140, 150), vectors) == "s"
    assert fountain.direction_for(map_legacy_minimap_point(150, 170), vectors) == "a"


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
            [landmark(100, 205)],
            [landmark(130, 195)],
        ]
    )
    await fountain.walk_to(game, "minimap_fountain", map_legacy_minimap_bounds(100, 155, 175, 205), "w")
    game.browser.input.key_down.assert_awaited_once_with("w")
    game.browser.input.key_up.assert_awaited_once_with("w")


async def test_visible_rim_switches_to_measured_approach_before_pushing_into_curbs():
    game = game_stub()
    game.markers = AsyncMock(return_value=[landmark(100, 223.5)])
    await fountain.walk_to(game, "minimap_fountain", fountain.FOUNTAIN_APPROACH, "w", arrival_radius=108)
    game.browser.input.hold.assert_not_awaited()


@pytest.mark.parametrize("recovers", [True, False])
async def test_blocked_approach_allows_only_one_measured_side_step(monkeypatch, recovers):
    game = game_stub()
    monkeypatch.setattr(fountain, "measure_axis", AsyncMock(side_effect=[(4, 0), (0, 4)]))
    monkeypatch.setattr(fountain, "fountain_position", AsyncMock(return_value=map_legacy_minimap_point(130, 200)))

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


async def test_sprint_observes_bookshop_before_player_arrow_covers_it(monkeypatch):
    now = 0.

    async def sleep(seconds):
        nonlocal now
        now += seconds

    def markers(*args, **kwargs):
        if now == 0:
            return [hit(184 / 1920, 219.5 / 1080)]
        if now < 5:
            return [hit(170 / 1920, 191 / 1080)]
        if now < 9:
            return []
        return [street_marker(108, 71)]

    game = game_stub()
    game.markers = AsyncMock(side_effect=markers)
    monkeypatch.setattr(fountain, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(fountain.asyncio, "sleep", sleep)
    await fountain.run_bookshop_street(game)
    assert 9 <= now < 10
    game.browser.input.key_up.assert_awaited_once_with("w")


async def test_park_lawn_entry_accepts_observed_right_edge_only_at_target_depth(monkeypatch):
    game = game_stub()
    game.markers = AsyncMock(side_effect=[[hit(152 / 1920, 219 / 1080)], [hit(154 / 1920, 215.5 / 1080)]])
    monkeypatch.setattr(fountain.asyncio, "sleep", AsyncMock())
    await fountain.route_checkpoint(game, "minimap_fountain", fountain.PARK_FRONT,
                                    "w", sprint=True, limit=35, label="公园入口")
    assert game.markers.await_count == 2
    game.browser.input.key_up.assert_awaited_once_with("w")


@pytest.mark.parametrize("title,amount,ok", [("纳库佩达的眷顾", "400", True), ("纳库佩达的眷顾", "40", False),
                                               ("获得物品", "400", False)])
async def test_fountain_outside_prompt_requires_named_blessing_and_matching_credit(monkeypatch, title, amount, ok):
    game = game_stub()
    game.current = object()
    game.texts = AsyncMock(side_effect=[[hit(text=title), hit(text="甲硬币×400")], [hit(text="甲硬币x" + amount)]])
    monkeypatch.setattr(fountain, "allowance", AsyncMock(return_value=None))
    result = await fountain.signed_result(game)
    assert bool(result) == ok
    if ok:
        assert result.verified and result.details["coins"] == 400 and "after" not in result.details
        game.capture_evidence.assert_awaited_once_with("fountain_signed", fresh=False, required=True)
    game.tap.assert_not_awaited()
