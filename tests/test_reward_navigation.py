from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call

import cv2
import numpy as np
import pytest

from cloud_nte.game.common.navigation import approach_interaction
from cloud_nte.game.common.visual import TextHit, load_template
from cloud_nte.game.modules.stamina import reward_navigation as nav
from cloud_nte.runtime.browser import TaskError

PROMPT = TextHit("领取纪念品", .99, .7, .55, .1, .03)


def test_dimmed_f_key_is_a_navigation_hint_but_not_ready_to_retry():
    from cloud_nte.game.modules.stamina.treasure import _keycap_template, interaction_key_visible

    template = _keycap_template(960)
    pixels = np.zeros((540, 960, 3), np.uint8)
    cap = pixels[290:290 + template.shape[0], 570:570 + template.shape[1]]
    frame = SimpleNamespace(pixels=pixels)
    cap[:] = template[:, :, None]
    assert interaction_key_visible(frame, ready_row=.55)
    cap[:] //= 2
    assert interaction_key_visible(frame)
    assert not interaction_key_visible(frame, ready_row=.55)


@pytest.mark.parametrize("reverse", [False, True])
def test_morphix_center_direction_checks_floor_between_character_and_center(reverse):
    from cloud_nte.game.modules.stamina.weekly_reward import _morphix_center_direction

    floor = np.full((270, 480, 3), (0, 0, 176), np.uint8)
    floor[150:188, 325:425] = (0, 188, 240)
    view = floor[:, ::-1] if reverse else floor
    assert _morphix_center_direction(SimpleNamespace(pixels=view)) == ("a" if reverse else "d")

    floor[185:229, 315:360] = (176, 48, 0)
    assert _morphix_center_direction(SimpleNamespace(pixels=view)) is None

    floor[185:229, 315:360] = (0, 0, 176)
    floor[210:232, 205:275] = (0, 188, 240)
    assert _morphix_center_direction(SimpleNamespace(pixels=view)) is None


def test_morphix_outer_boards_move_away_from_visible_sky():
    from cloud_nte.game.modules.stamina.weekly_reward import _morphix_center_direction

    frame = SimpleNamespace(pixels=np.full((270, 480, 3), (28, 34, 53), np.uint8))
    frame.pixels[170:222, 70:205] = (200, 134, 64)
    assert _morphix_center_direction(frame) == "d"

    frame.pixels[185:229, 315:360] = (200, 134, 64)
    assert _morphix_center_direction(frame) is None


def test_morphix_walks_toward_broad_center_only_with_both_flanks_on_floor():
    from cloud_nte.game.modules.stamina.weekly_reward import _morphix_center_direction

    floor = np.full((270, 480, 3), (51, 32, 44), np.uint8)
    floor[110:150, 150:329] = (0, 188, 240)
    frame = SimpleNamespace(pixels=floor)
    assert _morphix_center_direction(frame) == "w"

    floor[152:172, 279:319] = (200, 134, 64)
    assert _morphix_center_direction(frame) is None


def test_debtor_camera_looks_down_when_tatami_reaches_the_top_of_the_frame():
    from cloud_nte.game.modules.stamina.weekly_reward import _debtor_view_points_down

    frame = SimpleNamespace(pixels=np.full((270, 480, 3), (168, 48, 0), np.uint8))
    frame.pixels[150:, :] = (71, 123, 88)
    assert not _debtor_view_points_down(frame)
    frame.pixels[20:55, 270:405] = (71, 123, 88)
    assert _debtor_view_points_down(frame)


async def test_debtor_camera_raises_after_two_low_frames(monkeypatch):
    from cloud_nte.game.modules.stamina import weekly_reward

    monkeypatch.setattr(weekly_reward, "in_weekly_arena", lambda frame: True)
    monkeypatch.setattr(weekly_reward, "interaction_key_visible", lambda frame: False)
    monkeypatch.setattr(weekly_reward, "prompt_visible", lambda frame: False)
    monkeypatch.setattr(weekly_reward, "_debtor_view_points_down", lambda frame: frame.low)
    move = AsyncMock(return_value=True)
    monkeypatch.setattr(weekly_reward, "move_camera_trusted", move)
    frames = [
        SimpleNamespace(captured_at=1., low=True),
        SimpleNamespace(captured_at=2., low=True),
        SimpleNamespace(captured_at=3., low=False),
    ]
    game = SimpleNamespace(frame=AsyncMock(side_effect=frames), checkpoint=AsyncMock(),
                           ctx=SimpleNamespace(log=Mock()), current=frames[0])
    assert await weekly_reward._raise_debtor_view(game) == 1
    move.assert_awaited_once_with(game, 0, -.35)


def test_debtor_reposition_requires_an_open_tatami_lane():
    from cloud_nte.game.modules.stamina.weekly_reward import _debtor_reposition_direction

    floor = np.full((270, 480, 3), (71, 123, 88), np.uint8)
    floor[211:232, 210:239] = (168, 48, 0)
    frame = SimpleNamespace(pixels=floor)
    assert _debtor_reposition_direction(frame) == "d"

    floor[184:225, 315:360] = (168, 48, 0)
    assert _debtor_reposition_direction(frame) is None


def test_debtor_rail_reposition_requires_visible_floor_behind_the_player():
    from cloud_nte.game.modules.stamina.weekly_reward import _debtor_reposition_direction

    pixels = np.full((270, 480, 3), (71, 123, 88), np.uint8)
    pixels[105:126, 77:401] = (28, 46, 106)
    pixels[149:204, 77:401] = (70, 34, 20)
    frame = SimpleNamespace(pixels=pixels)
    assert _debtor_reposition_direction(frame) == "s"

    pixels[204:241, 185:293] = (0, 0, 0)
    assert _debtor_reposition_direction(frame) is None


@pytest.mark.parametrize("frame_at, prompt_visible, direction", [(1., False, None), (2., True, None), (2., False, "d")])
async def test_weekly_reposition_rechecks_new_frame_before_input(monkeypatch, frame_at, prompt_visible, direction):
    from cloud_nte.game.modules.stamina import weekly_reward

    monkeypatch.setattr(weekly_reward, "in_weekly_arena", lambda frame: True)
    monkeypatch.setattr(weekly_reward, "interaction_key_visible", lambda frame: prompt_visible)
    monkeypatch.setattr(weekly_reward, "prompt_visible", lambda frame: False)
    frame = SimpleNamespace(captured_at=1.)
    hold = AsyncMock()
    game = SimpleNamespace(
        frame=AsyncMock(return_value=SimpleNamespace(captured_at=frame_at)),
        checkpoint=AsyncMock(), ctx=SimpleNamespace(log=Mock()),
        browser=SimpleNamespace(input=SimpleNamespace(hold=hold)),
        current=frame,
    )
    move = await weekly_reward._reposition_for_weekly_search(game, "墨菲克斯", lambda _: "d", frame)
    assert move == direction
    if direction:
        hold.assert_awaited_once_with(direction, 2.15)
        assert game.current is None
    else:
        hold.assert_not_awaited()


def frame_sequence(monkeypatch, points, *, frozen_at=None):
    controls = SimpleNamespace(key_down=AsyncMock(), key_up=AsyncMock(),
                               move_relative=AsyncMock(), release=AsyncMock())
    game = SimpleNamespace(
        browser=SimpleNamespace(input=controls), last_video=None, press=AsyncMock(),
        find=AsyncMock(),
    )
    indexes = iter(range(len(points)))

    async def frame(fresh=True):
        index = next(indexes)
        stamp = min(index, frozen_at) if frozen_at is not None else index
        game.last_video = (stamp, stamp)
        game.current = SimpleNamespace(index=index, prompt=points[index] == "prompt")
        return game.current

    async def locate(frame):
        point = points[frame.index]
        if isinstance(point, tuple):
            return TextHit("treasure", .99, *point, .02, .02)
        return TextHit("treasure", .99, point, .4, .02, .02) if isinstance(point, float) else None

    game.frame = AsyncMock(side_effect=frame)
    game.find.side_effect = lambda *args, **kwargs: PROMPT if game.current.prompt else None
    monkeypatch.setattr(nav, "prompt_visible", lambda frame: frame.prompt)
    return game, controls, locate


async def test_w_stays_down_when_strafing_and_stops_on_prompt(monkeypatch):
    game, controls, locate = frame_sequence(monkeypatch, [.66, .63, .52, "prompt"])
    result = await nav.approach_marker(game, locate, nav.instance_prompt, timeout=2,
                                       error_code="treasure_unreachable")
    assert result == PROMPT
    assert controls.key_down.await_args_list == [call("w"), call("d")]
    assert controls.key_up.await_args_list == [call("d"), call("w")]
    controls.move_relative.assert_not_awaited()
    assert game.find.await_count == 2


@pytest.mark.parametrize("recognition_seconds, allotted_credit", [(0., 0.), (.08, .06)])
async def test_weekly_search_waits_on_same_heading_when_first_frame_misses(
    monkeypatch, recognition_seconds, allotted_credit,
):
    from cloud_nte.game.modules.overworld.overworld_field import CameraSweep

    game, controls, locate = frame_sequence(monkeypatch, [None, None, None, .52, "prompt"])
    game.ctx = SimpleNamespace(log=Mock())
    capture = game.frame.side_effect
    recognition_elapsed = 0.0
    real_monotonic = nav.time.monotonic
    monkeypatch.setattr(nav, "time", SimpleNamespace(monotonic=lambda: real_monotonic() + recognition_elapsed))

    async def frame(*, fresh):
        current = await capture(fresh=fresh)
        current.pixels = np.zeros((540, 960, 3), np.uint8)
        current.width, current.height = 960, 540
        current.captured_at = nav.time.monotonic()
        return current

    async def turn_once(sweep, game):
        sweep.attempts += 1

    async def recognize(frame):
        nonlocal recognition_elapsed
        if frame.index == 2:
            recognition_elapsed += recognition_seconds
        return await locate(frame)

    sweep = AsyncMock(side_effect=turn_once)
    monkeypatch.setattr(CameraSweep, "reward_step", lambda self, game: sweep(self, game))
    game.frame.side_effect = frame
    assert await nav.approach_marker(
        game, recognize, nav.instance_prompt, timeout=3, error_code="weekly_reward_unreachable",
        sweep_when_lost=True, short_sweep=True, reward_sweep=True, reward_turn_dwell=.06,
    ) == PROMPT
    sweep.assert_awaited_once()
    report = game.treasure_navigation_performance
    assert report["reward_turn_rechecks"] == 1
    assert report["reward_turn_dwell_credit_seconds"] == pytest.approx(allotted_credit, abs=.01)
    assert "recheck_after_reward_turn" in report["decisions"]
    controls.key_down.assert_awaited_once_with("w")


async def test_weekly_repeat_sweep_reverses_and_widens_the_turn(monkeypatch):
    from cloud_nte.game.modules.overworld.overworld_field import CameraSweep

    game, _, locate = frame_sequence(monkeypatch, [None] * 7 + [.52, "prompt"])
    game.ctx = SimpleNamespace(log=Mock())
    capture = game.frame.side_effect
    turns = []

    async def frame(*, fresh):
        current = await capture(fresh=fresh)
        current.pixels = np.zeros((540, 960, 3), np.uint8)
        current.width, current.height = 960, 540
        current.captured_at = nav.time.monotonic()
        return current

    async def turn(sweep, game, *, degrees=30):
        turns.append((sweep.direction, degrees))
        sweep.attempts += 1

    game.frame.side_effect = frame
    monkeypatch.setattr(CameraSweep, "REWARD_STEP_LIMIT", 1)
    monkeypatch.setattr(CameraSweep, "reward_step", turn)
    assert await nav.approach_marker(
        game, locate, nav.instance_prompt, timeout=4, error_code="weekly_reward_unreachable",
        sweep_when_lost=True, short_sweep=True, reward_sweep=True, reward_turn_dwell=.01,
        retry_reward_sweep=True,
    ) == PROMPT
    assert turns == [(1, 30), (-1, 36)]
    assert locate.wide_scan is True
    assert "search_drop_second_round" in game.treasure_navigation_performance["decisions"]


def test_weekly_tiles_ignore_large_scenery_and_foreground_after_enlarging(monkeypatch):
    from cloud_nte.game.modules.stamina import weekly_reward

    model = Mock(return_value={"predictions": np.array([[
        [120, 440, 390], [200, 480, 248], [260, 32, 24], [233, 30, 27], [.52, .57, .38],
    ]], dtype=np.float32)})
    model.input.return_value.shape = (1, 3, 640, 640)
    model.output.return_value = "predictions"
    monkeypatch.setattr(weekly_reward, "detector", lambda: model)
    frame = SimpleNamespace(pixels=np.zeros((540, 960, 3), np.uint8), height=540, width=960)

    coal = weekly_reward._candidate(frame, region=(.09, .24, .58, .75))
    assert coal is not None and coal.score == pytest.approx(.38)


def test_weekly_clipped_silhouette_is_kept_only_as_an_edge_bearing(monkeypatch):
    from cloud_nte.game.modules.stamina import weekly_reward

    model = Mock(return_value={"predictions": np.array([[
        [215], [200], [460], [410], [.73],
    ]], dtype=np.float32)})
    model.input.return_value.shape = (1, 3, 640, 640)
    model.output.return_value = "predictions"
    monkeypatch.setattr(weekly_reward, "detector", lambda: model)
    pixels = np.full((540, 960, 3), 180, np.uint8)
    pixels[220:322, :110] = 10
    frame = SimpleNamespace(pixels=pixels, height=540, width=960)

    edge, reads = weekly_reward._clipped_edge_drop(frame)
    assert reads == 1 and weekly_reward._edge_drop(edge) and not weekly_reward._valid_drop(edge)
    assert edge.score == pytest.approx(.73) and .06 < edge.x < .10


@pytest.mark.parametrize("target", [None, "墨菲克斯"])
async def test_weekly_tile_candidate_requires_consistent_position_and_one_strong_frame(monkeypatch, target):
    from cloud_nte.game.modules.stamina import weekly_reward

    first = TextHit("boss_claim_tile", .354, .246, .411, .04, .05)
    second = TextHit("boss_claim_tile", .158, .258, .424, .04, .05)
    weak = TextHit("boss_claim_tile", .175, .63, .49, .04, .05)
    monkeypatch.setattr(weekly_reward, "locate_reward", lambda frame: None)
    monkeypatch.setattr(weekly_reward, "_candidate", lambda frame, **kwargs: None)
    tiles = Mock(side_effect=lambda frame: (frame.hit, 2))
    monkeypatch.setattr(weekly_reward, "_coal_candidate", lambda frame: None)
    monkeypatch.setattr(weekly_reward, "_clipped_edge_drop", lambda frame: (None, 0))
    monkeypatch.setattr(weekly_reward, "_tile_drop", tiles)
    clock = Mock(return_value=1.)
    monkeypatch.setattr(weekly_reward, "time", SimpleNamespace(monotonic=clock))

    async def try_locate(game, locate, *args, **kwargs):
        if target is None:
            locate.wide_scan = True
        else:
            assert await locate(SimpleNamespace(hit=first)) is None and not locate.pending
            tiles.assert_not_called()
            clock.return_value += weekly_reward.MORPHIX_TILE_DELAY
        for hit in (weak, weak):
            assert await locate(SimpleNamespace(hit=hit)) is None
        assert await locate(SimpleNamespace(hit=first)) is None and locate.pending
        assert await locate(SimpleNamespace(hit=second)) == second
        return PROMPT

    monkeypatch.setattr(weekly_reward, "approach_marker", try_locate)
    assert await weekly_reward.approach_weekly_reward(None, target_name=target) == PROMPT


async def test_stale_video_releases_all_keys(monkeypatch):
    game, controls, locate = frame_sequence(monkeypatch, [.66, .62], frozen_at=0)
    with pytest.raises(TaskError) as error:
        await nav.approach_marker(game, locate, nav.instance_prompt, timeout=2,
                                   error_code="treasure_unreachable")
    assert error.value.code == "video_stalled"
    assert {entry.args[0] for entry in controls.key_up.await_args_list} == {"w", "d"}
    controls.move_relative.assert_not_awaited()


async def test_hunter_turns_before_walking_and_stops_at_prompt(monkeypatch):
    game, controls, locate = frame_sequence(monkeypatch, [.13, .30, .52, "prompt"])
    game.checkpoint = AsyncMock()
    async def turn_without_walking(*args):
        controls.key_down.assert_not_awaited()
    controls.move_relative.side_effect = turn_without_walking
    assert await nav.approach_marker(game, locate, nav.instance_prompt, timeout=3,
                                     error_code="hunter_reward_unreachable", align_camera=True) == PROMPT
    assert controls.move_relative.await_count == 2
    controls.key_down.assert_awaited_once_with("w")
    controls.key_up.assert_awaited_once_with("w")


@pytest.mark.parametrize("start,shoulder", [(.50, .64), (.38, .36), (.25, .36)])
async def test_hunter_keeps_drop_on_shoulder_and_walks(monkeypatch, start, shoulder):
    game, controls, locate = frame_sequence(monkeypatch, [start, shoulder, "prompt"])
    move = AsyncMock(return_value=True)
    monkeypatch.setattr(nav, "move_camera_trusted", move)
    assert await nav.approach_marker(
        game, locate, nav.instance_prompt, timeout=3, error_code="hunter_reward_unreachable",
        align_camera=True, tracked_bearing_turn=True, align_offcenter=True, shoulder_offset=.14,
    ) == PROMPT
    if abs(start - shoulder) > .045:
        move.assert_awaited_once_with(game, pytest.approx((start - shoulder) * .39), 0)
    else:
        move.assert_not_awaited()
    controls.move_relative.assert_not_awaited()
    controls.key_down.assert_awaited_once_with("w")


async def test_hunter_alternating_small_turns_break_into_one_bounded_step(monkeypatch):
    game, controls, locate = frame_sequence(monkeypatch, [.42, .58, .42, .58, "prompt"])
    move = AsyncMock(return_value=True)
    monkeypatch.setattr(nav, "move_camera_trusted", move)
    assert await nav.approach_marker(
        game, locate, nav.instance_prompt, timeout=3, error_code="hunter_reward_unreachable",
        align_camera=True, tracked_bearing_turn=True,
    ) == PROMPT
    assert [entry.args[1] for entry in move.await_args_list] == pytest.approx([-.0312, .0312, -.0312])
    controls.move_relative.assert_not_awaited()
    controls.key_down.assert_awaited_once_with("w")
    controls.key_up.assert_awaited_once_with("w")
    assert game.treasure_navigation_performance["waypoints"][0]["lease"] <= .16


async def test_hunter_empty_frames_only_read_prompt_every_seven_seconds(monkeypatch):
    game, _, locate = frame_sequence(monkeypatch, [None] * 10 + ["prompt"])
    monkeypatch.setattr(nav, "turn", AsyncMock())
    monkeypatch.setattr(nav, "time", SimpleNamespace(monotonic=lambda: getattr(game, "current", None).index
                                                     if hasattr(game, "current") else 0))
    checks = []

    async def prompt(game):
        checks.append(game.current.index)
        return PROMPT if game.current.prompt else None

    assert await nav.approach_marker(
        game, locate, prompt, timeout=20, error_code="hunter_reward_unreachable",
        align_camera=True, reward_sweep=True,
    ) == PROMPT
    assert checks == [0, 7, 10]


async def test_hunter_uses_larger_trusted_turn_for_a_detected_drop(monkeypatch):
    game, controls, locate = frame_sequence(monkeypatch, [.19, .51, "prompt"])
    trusted = AsyncMock(return_value=True)
    monkeypatch.setattr(nav, "_align_camera_trusted", trusted)
    result = await nav.approach_marker(
        game, locate, nav.instance_prompt, timeout=3, error_code="hunter_reward_unreachable",
        align_camera=True, tracked_bearing_turn=True,
    )
    assert result == PROMPT
    trusted.assert_awaited_once_with(game, pytest.approx(-.31), max_fraction=.15, gain=.39)
    controls.move_relative.assert_not_awaited()
    controls.key_down.assert_awaited_once_with("w")
    controls.key_up.assert_awaited_once_with("w")


async def test_hunter_continues_forward_toward_verified_slightly_offset_drop(monkeypatch):
    game, controls, locate = frame_sequence(monkeypatch, [.409, .46, "prompt"])
    locate.verified_bearing = True
    assert await nav.approach_marker(
        game, locate, nav.instance_prompt, timeout=2, error_code="hunter_reward_unreachable",
        align_camera=True, tracked_bearing_turn=True,
    ) == PROMPT
    controls.move_relative.assert_not_awaited()
    assert controls.key_down.await_args_list == [call("w"), call("a")]
    assert game.treasure_navigation_performance["waypoints"][0]["keys"] == ["w", "a"]


@pytest.mark.parametrize("tracked_bearing_turn", [False, True])
async def test_centered_rear_pointer_still_turns_before_w(monkeypatch, tracked_bearing_turn):
    game, controls, locate = frame_sequence(monkeypatch, [.50, .492, "prompt"])
    capture = game.frame.side_effect

    async def recorded_frame(*, fresh):
        frame = await capture(fresh=fresh)
        frame.width, frame.height = 1920, 1080
        frame.captured_at = nav.time.monotonic()
        frame.pixels = np.zeros((1080, 1920, 3), np.uint8)
        if not frame.prompt:
            name = ("rear", "front")[frame.index]
            crop = load_template(
                Path(__file__).parent / "fixtures" / f"hunter_direction_{name}.png"
            )
            x = round((.50, .492)[frame.index] * 1920)
            frame.pixels[392:473, x-40:x+41] = crop
        return frame

    game.frame.side_effect = recorded_frame
    trusted = AsyncMock(return_value=True)
    monkeypatch.setattr(nav, "move_camera_trusted", trusted)
    game.checkpoint = AsyncMock()
    monkeypatch.setattr(nav, "waypoint_distance", AsyncMock(return_value=12))
    assert await nav.approach_marker(game, locate, nav.instance_prompt, timeout=3,
                                     error_code="hunter_reward_unreachable", align_camera=True,
                                     tracked_bearing_turn=tracked_bearing_turn) == PROMPT
    if tracked_bearing_turn:
        trusted.assert_awaited_once()
        assert -.15 <= trusted.await_args.args[1] <= -.025
        controls.move_relative.assert_not_awaited()
    else:
        controls.move_relative.assert_awaited_once_with(-120, 0)
    controls.key_down.assert_awaited_once_with("w")
    controls.key_up.assert_awaited_once_with("w")


def test_drop_pointer_ignores_colored_or_elongated_background_triangles():
    marker = TextHit("boss_treasure", .95, .5, .4, .01, .02)
    # Bright pink elongated shard like 黑之书 floating decor must not trigger rear-turn oscillation.
    pink = np.zeros((1080, 1920, 3), np.uint8)
    cv2.fillPoly(pink, [np.array([[965, 444], [975, 444], [970, 464]])], (226, 188, 248))
    assert nav.drop_pointer(SimpleNamespace(pixels=pink, width=1920, height=1080), marker) is None

    # Compact neutral-white triangle beside the drop remains recognized.
    white = np.zeros((1080, 1920, 3), np.uint8)
    cv2.fillPoly(white, [np.array([[982, 427], [982, 437], [991, 432]])], (236, 236, 236))
    pointer = nav.drop_pointer(SimpleNamespace(pixels=white, width=1920, height=1080), marker)
    assert pointer is not None and pointer > 20


async def test_near_reward_releases_forward_then_observes_after_each_short_step(monkeypatch):
    game, controls, locate = frame_sequence(
        monkeypatch, [.52, (.61, .64), (.62, .66), "prompt"],
    )
    capture = game.frame.side_effect

    async def check_keys(*, fresh):
        frame = await capture(fresh=fresh)
        if frame.index == 2:
            controls.key_up.assert_awaited_once_with("w")
        if frame.index == 3:
            assert controls.key_up.await_args_list == [call("w"), call("d")]
        return frame

    game.frame.side_effect = check_keys
    result = await nav.approach_marker(game, locate, nav.instance_prompt, timeout=2,
                                       error_code="treasure_unreachable")
    assert result == PROMPT
    assert controls.key_down.await_args_list == [call("w"), call("d")]
    step = game.treasure_navigation_performance["waypoints"][-1]
    assert step["near"] and step["lease"] <= .22
    controls.move_relative.assert_not_awaited()


async def test_low_reward_waypoint_uses_reverse_instead_of_more_forward_or_strafe(monkeypatch):
    game, controls, locate = frame_sequence(
        monkeypatch, [(.635, .854), (.635, .854), "prompt"],
    )
    assert await nav.approach_marker(
        game, locate, nav.instance_prompt, timeout=2, error_code="treasure_unreachable",
    ) == PROMPT
    controls.key_down.assert_awaited_once_with("s")
    controls.key_up.assert_awaited_once_with("s")
    controls.move_relative.assert_not_awaited()


@pytest.mark.parametrize("options", [{}, {"align_camera": True}, {"short_sweep": True, "shoulder_offset": .16}])
async def test_lost_close_waypoint_reverses_last_step_before_camera_search(monkeypatch, options):
    game, controls, locate = frame_sequence(
        monkeypatch, [(.51, .64), (.51, .64), None, None, "prompt"],
    )
    # The prompt text can be legible even when the visual bubble detector misses.
    monkeypatch.setattr(nav, "prompt_visible", lambda _: False)
    assert await nav.approach_marker(
        game, locate, nav.instance_prompt, timeout=3, error_code="treasure_unreachable", **options,
    ) == PROMPT
    assert controls.key_down.await_args_list == [call("w"), call("s")]
    assert controls.key_up.await_args_list == [call("w"), call("s")]
    controls.move_relative.assert_not_awaited()


@pytest.mark.parametrize("mode,options,expected_reverse", [
    ("treasure", {}, ["s", "a"]),
    ("hunter", {"align_camera": True}, ["s"]),
    ("weekly", {"short_sweep": True, "shoulder_offset": .16}, ["s", "a"]),
])
async def test_named_reward_passed_mid_stride_backtracks_before_search(monkeypatch, mode, options, expected_reverse):
    marker = .5 if mode == "hunter" else .68
    game, controls, locate = frame_sequence(monkeypatch, [
        marker, "prompt", None, None, None, "prompt", "prompt",
    ])
    assert await nav.approach_marker(
        game, locate, nav.instance_prompt, timeout=5, error_code=mode,
        confirm_twice=True, reward_sweep=True, **options,
    ) == PROMPT
    downs = [entry.args[0] for entry in controls.key_down.await_args_list]
    assert downs == (["w"] if mode == "hunter" else ["w", "d"]) + expected_reverse * 2
    assert controls.key_down.await_count == controls.key_up.await_count
    controls.move_relative.assert_not_awaited()
    game.press.assert_not_awaited()


async def test_passed_reward_reverses_only_forward_when_strafe_has_ended(monkeypatch):
    game, controls, locate = frame_sequence(monkeypatch, [.60, "prompt", None, None, "prompt", "prompt"])
    capture = game.frame.side_effect

    async def frame(*, fresh):
        current = await capture(fresh=fresh)
        if current.index == 1:
            # The lateral lease is ~.23s; the forward lease is .9s.
            await nav.asyncio.sleep(.36)
        return current

    game.frame.side_effect = frame
    assert await nav.approach_marker(game, locate, nav.instance_prompt, timeout=4,
                                     error_code="treasure_unreachable", confirm_twice=True) == PROMPT
    assert controls.key_down.await_args_list == [call("w"), call("d"), call("s")]
    controls.move_relative.assert_not_awaited()


async def test_repeated_low_left_waypoint_corrects_side_while_backing(monkeypatch):
    game, controls, locate = frame_sequence(
        monkeypatch, [(.404, .865), (.404, .865), (.404, .865), "prompt"],
    )
    assert await nav.approach_marker(
        game, locate, nav.instance_prompt, timeout=2, error_code="treasure_unreachable",
    ) == PROMPT
    assert controls.key_down.await_args_list == [call("s"), call("s"), call("a")]
    assert controls.key_up.await_args_list == [call("s"), call("s"), call("a")]


@pytest.mark.parametrize("label", ["领取", "领取纪念品", "收取奖励", "炭团的谢礼"])
async def test_reward_prompt_can_open_immediately_after_release(monkeypatch, label):
    game, controls, _ = frame_sequence(monkeypatch, [])
    await nav.open_reward_panel(game, SimpleNamespace(text=label), allowed=())
    controls.release.assert_awaited_once()
    game.frame.assert_not_awaited()
    game.press.assert_awaited_once_with("f", settle=.4)


async def test_verified_prompt_opens_panel_once(monkeypatch):
    game, controls, _ = frame_sequence(monkeypatch, ["prompt"])
    await nav.open_reward_panel(game, PROMPT)
    controls.release.assert_awaited_once()
    game.press.assert_awaited_once_with("f", settle=.4)


@pytest.mark.parametrize("second,opens", [("收容", True), ("其他交互", False), (None, False)])
async def test_boss_prompt_reread_on_miss_never_replays_f(second, opens):
    prompt = TextHit("收容", .99, .70, .55, .1, .03)
    delayed = TextHit(second, .99, .70, .55, .1, .03) if second else None
    read = AsyncMock(side_effect=[None, delayed])
    game = SimpleNamespace(browser=SimpleNamespace(input=SimpleNamespace(release=AsyncMock())),
                           frame=AsyncMock(), press=AsyncMock())
    opening = nav.open_reward_panel(game, prompt, read_prompt=read, allowed=["收容"])
    if opens:
        await opening
        game.press.assert_awaited_once_with("f", settle=.4)
    else:
        with pytest.raises(TaskError, match="未发送 F"):
            await opening
        game.press.assert_not_awaited()


@pytest.mark.parametrize("drop,persistent,title,presses", [
    (True, True, False, 2), (False, True, False, 1),
    (True, False, False, 1), (True, True, True, 1),
])
async def test_boss_f_retry_requires_same_drop_and_prompt_and_no_panel(drop, persistent, title, presses):
    prompt = TextHit("收容", .99, .70, .55, .1, .03)
    game = SimpleNamespace(browser=SimpleNamespace(input=SimpleNamespace(release=AsyncMock())),
                           frame=AsyncMock(), press=AsyncMock(),
                           wait_text=AsyncMock(side_effect=TaskError("game_page_not_recognized", "timeout")),
                           find=AsyncMock(side_effect=lambda label, *args, **kw: title and label == "领取奖励"))
    await nav.open_reward_panel(game, prompt, read_prompt=AsyncMock(side_effect=[prompt, prompt if persistent else None]),
                                allowed=["收容"], retry_drop_visible=lambda frame: drop)
    assert game.press.await_args_list == [call("f", settle=.4)] * presses


@pytest.mark.parametrize("title,currency,cleared,still_prompt,expected", [
    (True, False, True, True, 1), (False, True, True, True, 1),
    (False, False, False, True, 1), (False, False, True, False, 1),
    (False, False, True, True, 2),
])
async def test_missed_domain_f_retries_in_place_only_on_same_cleared_prompt(
    monkeypatch, title, currency, cleared, still_prompt, expected,
):
    game, controls, _ = frame_sequence(monkeypatch, ["prompt"] * 5)
    game.wait_text = AsyncMock(side_effect=[TaskError("game_page_not_recognized", "timeout"), True])
    def find(labels, *args, **kwargs):
        if labels == "领取奖励":
            return title
        if labels == "本性像素":
            return currency
        return cleared
    game.find.side_effect = find
    read = AsyncMock(side_effect=lambda _: PROMPT if still_prompt else None)
    opening = nav.open_reward_panel(game, PROMPT, read_prompt=read, allowed=[PROMPT.text],
                                    retry_domain_prompt=True)
    if not still_prompt and cleared and not (title or currency):
        with pytest.raises(TaskError, match="重新核对领奖位置"):
            await opening
    else:
        await opening
    assert game.press.await_args_list == [call("f", settle=.4)] * expected
    controls.key_down.assert_not_awaited()


@pytest.mark.parametrize("late_panel,presses", [(True, 1), (False, 2)])
async def test_domain_rechecks_panel_before_reversing(monkeypatch, late_panel, presses):
    from cloud_nte.game.modules.stamina import farming, reward_panel

    game, controls, _ = frame_sequence(monkeypatch, ["prompt"] * 8)
    controls.hold = AsyncMock()
    game.checkpoint = AsyncMock()
    game.ctx = SimpleNamespace(emit=Mock())
    game.capture_evidence = game.click_text = game.wait_map = AsyncMock()
    game.treasure_navigation_performance = {"last_movement_keys": ["w"]}
    game.find.side_effect = lambda label, *a, **kw: PROMPT if label == ["挑战成功", "挑战完成"] else None
    game.wait_text = AsyncMock(side_effect=[TaskError("game_page_not_recognized", "timeout"), True, True])
    monkeypatch.setattr(farming, "approach_treasure", AsyncMock(return_value=PROMPT))
    monkeypatch.setattr(reward_panel, "panel_visible", AsyncMock(side_effect=[False, late_panel, False, False]))
    submit = AsyncMock(return_value=(reward_panel.Offer("领取", 40, 1, .4, .6), None))
    monkeypatch.setattr(reward_panel, "submit", submit)
    monkeypatch.setattr(reward_panel, "finish_submission", AsyncMock())
    monkeypatch.setattr(farming, "read_stamina", AsyncMock(return_value=(160, 360)))
    ledger = farming.StaminaLedger(200, 0)
    claim = farming.claim_domain(game, {"target_name": "硬币记", "stamina": 200}, ledger)
    await claim
    assert ledger.current_stamina == 160 and ledger.spent == 40
    submit.assert_awaited_once()
    if late_panel:
        controls.hold.assert_not_awaited()
    else:
        controls.hold.assert_awaited_once_with("s", .16)
    assert game.press.await_count == presses


def test_distances_give_faster_near_target_stop():
    marker = SimpleNamespace(y=.65)
    assert nav.movement_lease(14, SimpleNamespace(y=.40)) == 1.2
    assert nav.movement_lease(14, marker) == .4
    assert nav.movement_lease(4, marker) == pytest.approx(.367, abs=.001)
    assert nav.movement_lease(2, marker) < nav.movement_lease(None, marker)


async def test_entrance_rechecks_same_frame_before_walking_past_prompt():
    interaction = TextHit("兔子洞", 0.85, 0.65, 0.55, 0.1, 0.02)
    game = SimpleNamespace(
        find=AsyncMock(side_effect=[None, interaction]),
        press=AsyncMock(),
        browser=SimpleNamespace(input=SimpleNamespace(hold=AsyncMock())),
    )
    await approach_interaction(game, "兔子洞")
    game.press.assert_awaited_once_with("f", settle=1.5)
    game.browser.input.hold.assert_not_awaited()


@pytest.mark.parametrize(("text", "confidence"), [("免子洞", .90), ("兔子洞", .839)])
async def test_rabbit_hole_name_is_verified_in_the_prompt_strip(text, confidence):
    interaction = TextHit(text, confidence, .64, .55, .04, .02)
    game = SimpleNamespace(find=AsyncMock(side_effect=[None, None, interaction]), press=AsyncMock())
    await approach_interaction(game, "兔子洞")
    assert game.find.await_args == call(["兔子洞", "免子洞"], (.61, .52, .095, .055), score=.8)
    game.press.assert_awaited_once_with("f", settle=1.5)


@pytest.mark.parametrize("label_delayed", [False, True])
async def test_entrance_walks_past_unrelated_prompt_then_stops_on_target(monkeypatch, label_delayed):
    from cloud_nte.game.modules.stamina import treasure

    label = TextHit("贵腐巢母", .99, .65, .55, .1, .02)
    controls = SimpleNamespace(key_down=AsyncMock(), key_up=AsyncMock())
    reads = iter([None, None, None, None, label, *([None, None] if label_delayed else []), label])

    async def read(*args, **kwargs):
        value = next(reads)
        if not value and controls.key_down.await_count and game.frame.await_count == 1:
            controls.key_up.assert_not_awaited()
        return value

    game = SimpleNamespace(
        find=AsyncMock(side_effect=read), frame=AsyncMock(return_value=SimpleNamespace()),
        browser=SimpleNamespace(input=controls), press=AsyncMock(),
    )
    monkeypatch.setattr(treasure, "interaction_key_visible", lambda _: True)
    await approach_interaction(game, ["巢母入口", "贵腐巢母"])
    controls.key_down.assert_awaited_once_with("w")
    game.press.assert_awaited_once_with("f", settle=1.5)


async def test_pinned_rear_arrow_changes_view_once_after_three_backsteps(monkeypatch):
    game, controls, locate = frame_sequence(monkeypatch, [(.51, .876)] * 5 + [(.53, .54), "prompt"])
    game.checkpoint = AsyncMock()
    assert await nav.approach_marker(game, locate, nav.instance_prompt, timeout=5,
                                     error_code="treasure_unreachable") == PROMPT
    controls.move_relative.assert_awaited_once_with(120, 0)
    assert controls.key_up.await_count == controls.key_down.await_count
    game.press.assert_not_awaited()


@pytest.mark.parametrize("after_turn", [[None, None], [(.51, .876), (.51, .876)]])
async def test_unresolved_rear_bearing_stops_after_one_view_change(monkeypatch, after_turn):
    game, controls, locate = frame_sequence(monkeypatch, [(.51, .876)] * 5 + after_turn + [None])
    game.checkpoint = AsyncMock()
    game.capture_evidence = AsyncMock()
    with pytest.raises(TaskError, match="领奖交互"):
        await nav.approach_marker(game, locate, nav.instance_prompt, timeout=5,
                                  error_code="treasure_unreachable")
    assert "rear_bearing_unresolved" in game.treasure_navigation_performance["decisions"]
    controls.move_relative.assert_awaited_once()
    assert controls.key_down.await_count == controls.key_up.await_count

async def test_domain_resumes_search_after_rear_bearing_stays_pinned(monkeypatch):
    game, controls, locate = frame_sequence(monkeypatch, [(.51, .876)] * 15 + ["prompt"])
    game.checkpoint = AsyncMock()
    assert await nav.approach_marker(game, locate, nav.instance_prompt, timeout=10,
                                     error_code="treasure_unreachable", sweep_when_lost=True) == PROMPT
    assert "rear_bearing_unresolved" in game.treasure_navigation_performance["decisions"]
    assert controls.move_relative.await_count > 1
    assert controls.key_down.await_count == controls.key_up.await_count


def test_weekly_distant_coal_visible_in_matchmaking_replay():
    from cloud_nte.game.modules.stamina.weekly_reward import _coal_candidate

    pixels = np.zeros((1080, 1920, 3), np.uint8)
    frame = SimpleNamespace(pixels=pixels)
    assert _coal_candidate(frame) is None
    pixels[362:550, 1360:1630] = load_template(
        Path(__file__).parent / "fixtures" / "weekly_coal_distant.png"
    )
    observed = _coal_candidate(SimpleNamespace(pixels=pixels))
    assert observed and abs(observed.x - .783) < .01 and abs(observed.y - .413) < .01


async def test_weekly_strong_full_view_hit_is_immediately_usable(monkeypatch):
    from cloud_nte.game.modules.stamina import weekly_reward

    hit = TextHit("boss_claim", .55, .64, .46, .05, .09)
    detect = Mock(return_value=hit)

    async def observe(game, locate, *args, **kwargs):
        frame = SimpleNamespace(pixels=np.zeros((540, 960, 3), np.uint8))
        assert await locate(frame) == hit and not locate.pending and not locate.turn_only
        detect.assert_called_once_with(frame, full_view=True)
        assert weekly_reward._gray_960(frame) is frame._weekly_gray_960

    monkeypatch.setattr(weekly_reward, "_candidate", detect)
    monkeypatch.setattr(weekly_reward, "approach_marker", observe)
    await weekly_reward.approach_weekly_reward(None)


async def test_weekly_wide_scan_bounds_tiles_and_clipped_inferences(monkeypatch):
    from cloud_nte.game.modules.stamina import weekly_reward

    detect = Mock(return_value=None)
    game = SimpleNamespace(treasure_navigation_performance={})

    async def observe(game, locate, *args, **kwargs):
        locate.wide_scan = True
        for clipped in (False, True):
            detect.reset_mock()
            frame = SimpleNamespace(pixels=np.zeros((540, 960, 3), np.uint8))
            assert await locate(frame) is None
            assert detect.call_count == 3
            calls = detect.call_args_list
            assert calls[0].kwargs == {"full_view": True}
            assert all(c.kwargs.get("clipped_edge", False) == clipped for c in calls[1:])

    monkeypatch.setattr(weekly_reward, "_candidate", detect)
    monkeypatch.setattr(weekly_reward, "_coal_candidate", lambda frame: None)
    monkeypatch.setattr(weekly_reward, "approach_marker", observe)
    await weekly_reward.approach_weekly_reward(game, target_name="墨菲克斯")
    assert game.treasure_navigation_performance["weekly_detector_reads"] == 6
    detect.reset_mock()
    detect.return_value = TextHit("boss_claim_tile", .46, .25, .45, .04, .05)
    assert weekly_reward._tile_drop(object()) == (detect.return_value, 1)
    detect.assert_called_once()


async def test_weekly_weak_drop_must_stay_in_place_before_approach(monkeypatch):
    from cloud_nte.game.modules.stamina import weekly_reward

    searched = []
    positions = iter([.45, .59, .60])

    def candidate(frame, *, full_view=False):
        searched.append(full_view)
        if full_view:
            return TextHit("boss_claim", .38, next(positions), .39, .06, .14)
        return None

    async def observe(game, locate, read_prompt, **options):
        assert not options["confirm_twice"] and options["sweep_when_lost"]
        for _ in range(2):
            assert await locate(object()) is None
        assert locate.pending
        hit = await locate(object())
        assert hit.x == .60 and not locate.pending
        return PROMPT

    monkeypatch.setattr(weekly_reward, "_candidate", candidate)
    monkeypatch.setattr(weekly_reward, "approach_marker", observe)
    assert await weekly_reward.approach_weekly_reward(None) == PROMPT
    assert searched == [True, True, True]


async def test_weekly_local_tracking_refreshes_after_five_fast_frames(monkeypatch):
    from cloud_nte.game.modules.stamina import weekly_reward

    frame = SimpleNamespace(pixels=np.zeros((540, 960, 3), dtype=np.uint8))
    confirmed = TextHit("boss_claim", .98, .37, .44, .06, .10)
    tracked = TextHit("tracked_coal", .91, .39, .45, .06, .10)
    detect = Mock(return_value=confirmed)
    track = Mock(return_value=tracked)

    async def observe(game, locate, read_prompt, **options):
        assert await locate(frame) == confirmed
        for _ in range(5):
            assert await locate(frame) == tracked
        assert detect.call_count == 1
        assert await locate(frame) == confirmed
        return PROMPT

    monkeypatch.setattr(weekly_reward, "_candidate", detect)
    monkeypatch.setattr(weekly_reward, "_track_drop", track)
    monkeypatch.setattr(weekly_reward, "approach_marker", observe)
    assert await weekly_reward.approach_weekly_reward(None) == PROMPT
    assert detect.call_count == 2
    assert all(call.kwargs == {"min_score": .84} for call in track.call_args_list)


async def test_weekly_confirms_a_clipped_drop_before_using_its_bearing(monkeypatch):
    from cloud_nte.game.modules.stamina import weekly_reward

    edge = TextHit("boss_claim", .835, .06, .57, .09, .10)
    centered = TextHit("boss_claim", .91, .42, .57, .09, .10)
    monkeypatch.setattr(weekly_reward, "locate_reward", Mock(return_value=None))
    monkeypatch.setattr(weekly_reward, "_candidate", Mock(side_effect=[edge, edge, centered]))

    async def observe(game, locate, read_prompt, **options):
        assert await locate(object()) is None
        assert locate.pending and not locate.turn_only
        assert await locate(object()) == edge
        assert locate.turn_only and not locate.pending
        assert await locate(object()) == centered
        assert not locate.turn_only
        return PROMPT

    monkeypatch.setattr(weekly_reward, "approach_marker", observe)
    assert await weekly_reward.approach_weekly_reward(None) == PROMPT


async def test_edge_drop_can_turn_but_cannot_start_walking(monkeypatch):
    game, controls, sample = frame_sequence(monkeypatch, [.06, .48, "prompt"])

    async def locate(frame):
        locate.turn_only = frame.index == 0
        return await sample(frame)

    async def turn_without_walking(*args, **kwargs):
        controls.key_down.assert_not_awaited()
        return True

    trusted = AsyncMock(side_effect=turn_without_walking)
    monkeypatch.setattr(nav, "_align_camera_trusted", trusted)
    assert await nav.approach_marker(game, locate, nav.instance_prompt, timeout=3,
                                     error_code="weekly_reward_unreachable") == PROMPT
    trusted.assert_awaited_once_with(game, pytest.approx(-.44), gain=.39)
    controls.key_down.assert_awaited_once_with("w")


async def test_weekly_leaving_arena_stops_before_search_or_interaction(monkeypatch):
    from cloud_nte.game.modules.stamina import weekly_reward

    async def observe(game, locate, read_prompt, **options):
        check = options["check_scene"]
        assert not check(False)
        assert check(True)
        assert not check(False)
        assert not check(False)
        with pytest.raises(TaskError) as error:
            check(False)
        assert error.value.code == "weekly_arena_lost"

    monkeypatch.setattr(weekly_reward, "approach_marker", observe)
    monkeypatch.setattr(weekly_reward, "in_weekly_arena", bool)
    await weekly_reward.approach_weekly_reward(None)

async def test_debt_weekly_reward_prompt_is_safe_to_open(monkeypatch):
    from cloud_nte.game.modules.stamina.catalog import SAFE_REWARD_PROMPTS
    from cloud_nte.game.modules.stamina.weekly_reward import weekly_prompt

    hit = TextHit("炭团的谢礼", .99, .64, .54, .07, .03)
    async def find(labels, region, *, score, contains):
        assert contains and "谢礼" in labels and hit.score >= score
        x, y, width, height = region
        assert x <= hit.x <= x + width and y <= hit.y <= y + height
        return hit

    assert await weekly_prompt(SimpleNamespace(find=find)) == hit
    assert hit.text in SAFE_REWARD_PROMPTS["讨债人"]
    assert hit.text not in nav.REWARD_PROMPTS


async def test_grounded_weekly_marker_runs_continuously_before_higher_near_y(monkeypatch):
    game, controls, locate = frame_sequence(monkeypatch, [(.70, .60), (.60, .60), "prompt"])
    result = await nav.approach_marker(
        game,
        locate,
        nav.instance_prompt,
        timeout=5,
        error_code="weekly_reward_unreachable",
        near_y=0.72,
        default_lease=1.6,
    )
    assert result == PROMPT
    assert controls.key_down.await_args_list == [call("w"), call("d")]
    assert controls.key_up.await_args_list == [call("w"), call("d")]
    waypoints = game.treasure_navigation_performance["waypoints"]
    assert all(not wp["near"] for wp in waypoints)
    assert waypoints[0]["lease"] == 1.6


@pytest.mark.parametrize("center,shoulder", [(.51, .66), (.49, .34)])
async def test_weekly_turns_away_from_center_then_walks_with_drop_in_view(monkeypatch, center, shoulder):
    game, controls, locate = frame_sequence(monkeypatch, [center, shoulder, None, shoulder, "prompt"])
    turn = AsyncMock(return_value=True)
    monkeypatch.setattr(nav, "_align_camera_trusted", turn)
    result = await nav.approach_marker(
        game, locate, nav.instance_prompt, timeout=5, error_code="weekly_reward_unreachable",
        short_sweep=True, sweep_when_lost=True, align_offcenter=True, fine_turn_fraction=.016,
        shoulder_offset=.16,
    )
    assert result == PROMPT
    assert turn.await_count == 1
    assert turn.await_args.args[1] == pytest.approx(center - shoulder)
    assert turn.await_args.kwargs["max_fraction"] == .016
    assert "recheck_last_drop" in game.treasure_navigation_performance["decisions"]
    assert all(w["x"] == shoulder for w in game.treasure_navigation_performance["waypoints"])
    assert controls.key_down.await_count == controls.key_up.await_count


async def test_medium_distance_eight_metres_keeps_continuous_forward_run(monkeypatch):
    game, controls, locate = frame_sequence(monkeypatch, [(.52, .45), (.51, .50), "prompt"])
    tracker = SimpleNamespace(
        distance_frame=None,
        metres=8.0,
        local_searches=0,
        global_searches=0,
        tracked_frames=0,
        distance_checks=0,
        distance_ms=0.0,
        shape_ms=0.0,
    )
    capture = game.frame.side_effect

    async def frame_with_distance(*, fresh=True):
        frame = await capture(fresh=fresh)
        frame.captured_at = nav.time.monotonic()
        tracker.distance_frame = frame
        return frame

    game.frame = AsyncMock(side_effect=frame_with_distance)
    result = await nav.approach_marker(
        game,
        locate,
        nav.instance_prompt,
        timeout=5,
        error_code="treasure_unreachable",
        tracker=tracker,
    )
    assert result == PROMPT
    assert controls.key_down.await_args_list == [call("w")]
    assert controls.key_up.await_args_list == [call("w")]
    waypoints = game.treasure_navigation_performance["waypoints"]
    assert all(not wp["near"] for wp in waypoints)


async def test_weekly_rejects_bottom_right_hud_false_positive_marker(monkeypatch):
    from cloud_nte.game.modules.stamina import weekly_reward

    assert not weekly_reward._valid_drop(TextHit("boss_claim", 0.9, 0.873, 0.884, 0.05, 0.08))
    assert not weekly_reward._valid_drop(TextHit("boss_claim", 0.9, 0.78, 0.78, 0.05, 0.08))
    assert weekly_reward._valid_drop(TextHit("boss_claim", 0.9, 0.76, 0.585, 0.05, 0.08))


async def test_far_marker_resets_near_mode_and_short_sweep_keeps_clockwise_trusted(monkeypatch):
    from cloud_nte.game.modules.overworld import overworld_field

    steps = []

    class FakeSweep:
        def __init__(self, mini, direction):
            self.direction = direction
            self.trusted = False
            self.attempts = 0
            self.degrees = 0.0
            self.complete = False

        def observe(self, mini):
            return 0.0

        async def step(self, game, *, short=False):
            self.attempts += 1
            steps.append((self.direction, short, self.trusted))
            self.trusted = True

    monkeypatch.setattr(overworld_field, "CameraSweep", FakeSweep)
    monkeypatch.setattr(overworld_field, "minimap", lambda img: img[:76, :76])

    game, controls, _ = frame_sequence(
        monkeypatch, [(.70, .68), None, None, (.30, .58), None, None, "prompt"]
    )
    base_frame = game.frame.side_effect

    async def frame_with_pixels(*, fresh=True):
        frame = await base_frame(fresh=fresh)
        frame.pixels = np.zeros((1080, 1920, 3), dtype=np.uint8)
        return frame

    game.frame = AsyncMock(side_effect=frame_with_pixels)
    points = [(.70, .68), None, None, (.30, .58), None, None, "prompt"]

    async def locate(frame):
        p = points[frame.index]
        return TextHit("boss_claim", 0.9, *p, 0.04, 0.06) if isinstance(p, tuple) else None

    result = await nav.approach_marker(
        game,
        locate,
        nav.instance_prompt,
        timeout=5,
        error_code="weekly_reward_unreachable",
        sweep_when_lost=True,
        short_sweep=True,
        near_y=0.66,
        default_lease=1.6,
    )
    assert result == PROMPT
    assert steps == [(1, True, True), (1, True, True)]
    waypoints = game.treasure_navigation_performance["waypoints"]
    assert len(waypoints) == 1
    assert waypoints[0]["keys"] == ["w", "a"]
    assert waypoints[0]["near"] is False
    assert "near_reset_far_marker" in game.treasure_navigation_performance["decisions"]


async def test_camera_sweep_short_mode_adapts_fraction_when_delta_is_small():
    from cloud_nte.game.modules.overworld.overworld_field import CameraSweep

    sweep = CameraSweep(np.zeros((76, 76, 3), dtype=np.uint8), 1)
    sweep.trusted = True
    sweep._last_delta = 3.0
    moves = []

    class FakeLocator:
        async def bounding_box(self):
            return {"x": 0.0, "y": 0.0, "width": 1000.0, "height": 500.0}

    class FakeMouse:
        async def move(self, x, y, *, steps=1):
            moves.append((x, steps))

    game = SimpleNamespace(
        checkpoint=AsyncMock(),
        browser=SimpleNamespace(
            input=SimpleNamespace(key_down=AsyncMock(), key_up=AsyncMock()),
            page=SimpleNamespace(
                locator=lambda _sel: FakeLocator(),
                mouse=FakeMouse(),
            ),
        ),
    )
    await sweep.step(game, short=True)
    assert sweep.short_fraction == pytest.approx(0.084)
    assert moves[-1] == pytest.approx((584.0, 2))


@pytest.mark.parametrize("turns,found", [(3, True), (12, False)])
async def test_instance_chest_search_stops_on_prompt_or_twelfth_turn(monkeypatch, turns, found):
    from cloud_nte.game.modules.overworld.overworld_field import CameraSweep

    tail = ["prompt", "prompt"] if found else [None]
    game, controls, _ = frame_sequence(monkeypatch, [None] * (turns + 2) + tail)
    game.ctx = SimpleNamespace(log=lambda _: None)
    game.capture_evidence = AsyncMock()
    next_frame = game.frame.side_effect
    pixels = np.zeros((1080, 1920, 3), dtype=np.uint8)

    async def frame_with_static_view(*, fresh=True):
        frame = await next_frame(fresh=fresh)
        frame.pixels = pixels
        return frame

    modes = []

    async def step(sweep, game, still_searching=None, *, mouse_fraction):
        modes.append((sweep.trusted, mouse_fraction))
        sweep.attempts += 1

    game.frame.side_effect = frame_with_static_view
    monkeypatch.setattr(CameraSweep, "step", step)
    monkeypatch.setattr(nav, "observed_waypoints", AsyncMock(return_value=[]))
    if found:
        assert await nav.approach_treasure(game, timeout=6) == PROMPT
    else:
        with pytest.raises(TaskError) as exc:
            await nav.approach_treasure(game, timeout=6)
        assert exc.value.code == "treasure_unreachable"
    assert modes == [(True, pytest.approx(.199, abs=.001))] * turns
    controls.key_down.assert_not_awaited()


@pytest.mark.parametrize("dx", [-40, 0, 40])
def test_arena_shift_reports_observed_direction(dx):
    pixels = np.random.default_rng(42).integers(0, 256, (270, 480, 3), dtype=np.uint8)
    moved = np.roll(pixels, dx, axis=1)
    assert nav._arena_shift(nav._arena_features(pixels), nav._arena_features(moved)) == pytest.approx(dx, abs=1)


async def test_full_sweep_reposition_walks_forward_before_retrying_scan(monkeypatch):
    from cloud_nte.game.modules.overworld import overworld_field

    class DoneSweep:
        def __init__(self, mini, direction):
            self.direction = direction
            self.trusted = True
            self.attempts = 0
            self.degrees = 360.0
            self.complete = True

        def observe(self, mini):
            return 0.0

        async def step(self, game, *, short=False):
            self.attempts += 1

    monkeypatch.setattr(overworld_field, "CameraSweep", DoneSweep)
    monkeypatch.setattr(overworld_field, "minimap", lambda img: img[:76, :76])

    walk_points = [None, None, None, None, None, None, (.52, .50), "prompt"]
    game, controls, _ = frame_sequence(monkeypatch, walk_points)
    calls = 0

    async def fast_frame(*, fresh=True):
        nonlocal calls
        idx = min(calls, len(walk_points) - 1)
        calls += 1
        frame = SimpleNamespace(index=idx, prompt=walk_points[idx] == "prompt", pixels=np.zeros((1080, 1920, 3), dtype=np.uint8))
        game.last_video = (calls, calls)
        game.current = frame
        return frame

    game.frame = AsyncMock(side_effect=fast_frame)

    async def locate(frame):
        p = walk_points[frame.index]
        return TextHit("boss_claim", 0.9, *p, 0.04, 0.06) if isinstance(p, tuple) else None

    result = await nav.approach_marker(
        game,
        locate,
        nav.instance_prompt,
        timeout=6,
        error_code="weekly_reward_unreachable",
        sweep_when_lost=True,
        short_sweep=True,
        near_y=0.68,
        default_lease=2.2,
    )
    assert result == PROMPT
    assert "search_reposition_walk:1" in game.treasure_navigation_performance["decisions"]
    assert call("w") in controls.key_down.await_args_list


async def test_search_timeout_extends_deadline_once_marker_found(monkeypatch):
    clock = SimpleNamespace(now=0.0)
    monkeypatch.setattr(nav, "time", SimpleNamespace(monotonic=lambda: clock.now))

    points = [(.52, .50), "prompt"]
    game, controls, _ = frame_sequence(monkeypatch, points)
    frame_times = iter([118.0, 125.0, 126.0])
    step_idx = iter([0, 1, 1])

    async def timed_frame(*, fresh=True):
        clock.now = next(frame_times)
        idx = next(step_idx)
        game.last_video = (clock.now, clock.now)
        game.current = SimpleNamespace(index=idx, prompt=points[idx] == "prompt")
        return game.current

    async def locate(frame):
        p = points[frame.index]
        return TextHit("boss_claim", 0.9, *p, 0.04, 0.06) if isinstance(p, tuple) else None

    game.frame = AsyncMock(side_effect=timed_frame)
    result = await nav.approach_marker(
        game,
        locate,
        nav.instance_prompt,
        timeout=30,
        search_timeout=120,
        error_code="weekly_reward_unreachable",
        near_y=0.68,
        default_lease=2.2,
    )
    assert result == PROMPT
    assert controls.key_down.await_args_list == [call("w")]


async def test_weekly_misses_use_one_inference_and_alternate_coal_checks(monkeypatch):
    from cloud_nte.game.modules.stamina import weekly_reward

    searched = []

    def candidate(frame, *, full_view=False):
        searched.append(full_view)
        return None

    async def observe(game, locate, read_prompt, **options):
        assert options["search_timeout"] == 180
        assert options["align_offcenter"] is True
        assert options["fine_turn_fraction"] == .032 and options["reward_turn_dwell"] == .35
        for _ in range(3):
            await locate(object())
        return PROMPT

    coal = Mock(return_value=None)
    monkeypatch.setattr(weekly_reward, "_coal_candidate", coal)
    monkeypatch.setattr(weekly_reward, "_candidate", candidate)
    monkeypatch.setattr(weekly_reward, "approach_marker", observe)
    assert await weekly_reward.approach_weekly_reward(None) == PROMPT
    assert searched == [True] * 3
    coal.assert_called_once()


async def test_prefer_keyboard_rotate_uses_key_middle_click_then_falls_back_to_mouse(monkeypatch):
    from cloud_nte.game.modules.overworld import overworld_field

    steps = []

    class StalledSweep:
        def __init__(self, mini, direction):
            self.direction = direction
            self.trusted = False
            self.attempts = 0
            self.degrees = 0.0
            self.complete = False
            self.stalled = 0

        def observe(self, mini):
            self.stalled += 1
            return 0.0

        async def step(self, game, *, short=False):
            self.attempts += 1
            steps.append((self.direction, short))

    monkeypatch.setattr(overworld_field, "CameraSweep", StalledSweep)
    monkeypatch.setattr(overworld_field, "minimap", lambda img: img[:76, :76])

    points = [None, None, None, None, "prompt"]
    controls = SimpleNamespace(
        key_down=AsyncMock(),
        key_up=AsyncMock(),
        hold=AsyncMock(),
        move_relative=AsyncMock(),
        release=AsyncMock(),
    )
    taps = []

    async def fake_tap(x, y, *, button="left", settle=0.8):
        taps.append((x, y, button))

    indexes = iter(range(len(points)))

    async def frame(*, fresh=True):
        idx = next(indexes)
        game.last_video = (idx, idx)
        game.current = SimpleNamespace(
            index=idx,
            prompt=points[idx] == "prompt",
            pixels=np.zeros((1080, 1920, 3), dtype=np.uint8),
        )
        return game.current

    async def locate_none(_frame):
        return None

    game = SimpleNamespace(
        browser=SimpleNamespace(input=controls),
        last_video=None,
        press=AsyncMock(),
        tap=AsyncMock(side_effect=fake_tap),
        find=AsyncMock(side_effect=lambda *a, **kw: PROMPT if game.current.prompt else None),
        frame=AsyncMock(side_effect=frame),
    )
    monkeypatch.setattr(nav, "prompt_visible", lambda f: f.prompt)

    result = await nav.approach_marker(
        game,
        locate_none,
        nav.instance_prompt,
        timeout=5,
        error_code="weekly_reward_unreachable",
        sweep_when_lost=True,
        short_sweep=True,
        prefer_keyboard_rotate=True,
    )
    assert result == PROMPT
    assert controls.hold.await_count == 2
    assert controls.hold.await_args_list[0].args[0] == "a"
    assert taps == [(0.5, 0.5, "middle"), (0.5, 0.5, "middle")]
    assert "keyboard_rotate_fallback_mouse" in game.treasure_navigation_performance["decisions"]
    assert steps == [(1, True)]


async def test_short_sweep_tolerates_single_miss_while_walking(monkeypatch):
    game, controls, locate = frame_sequence(
        monkeypatch, [(.52, .50), (.51, .52), None, (.51, .55), "prompt"]
    )
    result = await nav.approach_marker(
        game,
        locate,
        nav.instance_prompt,
        timeout=5,
        error_code="weekly_reward_unreachable",
        sweep_when_lost=True,
        short_sweep=True,
        near_y=0.76,
    )
    assert result == PROMPT
    assert "transient_miss_hold" in game.treasure_navigation_performance["decisions"]
    assert controls.key_down.await_args_list == [call("w")]
    assert controls.key_up.await_args_list == [call("w")]


async def test_stationary_short_sweep_reduces_fallback_ocr_frequency(monkeypatch):
    clock = SimpleNamespace(now=0.0)
    monkeypatch.setattr(nav, "time", SimpleNamespace(monotonic=lambda: clock.now))
    monkeypatch.setattr(nav, "interaction_key_visible", lambda _: False)

    points = [None, None, None, "prompt"]
    times = iter([0.0, 0.5, 1.0, 4.0])
    game, _, locate = frame_sequence(monkeypatch, points)
    game.checkpoint = AsyncMock()
    base_frame = game.frame.side_effect

    async def timed_frame(*, fresh=True):
        f = await base_frame(fresh=fresh)
        clock.now = next(times)
        return f

    game.frame = AsyncMock(side_effect=timed_frame)
    result = await nav.approach_marker(
        game,
        locate,
        nav.instance_prompt,
        timeout=10,
        error_code="weekly_reward_unreachable",
        short_sweep=True,
    )
    assert result == PROMPT
    # Frame 0 (t=0.0, initial read) and Frame 3 (t=4.0 >= 3.5s cooldown) only;
    # intermediate t=0.5 / t=1.0 frames do not fire redundant OCR.
    assert game.treasure_navigation_performance["interaction_checks"] == 2


async def test_near_bottom_y_keeps_tall_weekly_drop_continuous_until_close(monkeypatch):
    controls = SimpleNamespace(
        key_down=AsyncMock(),
        key_up=AsyncMock(),
        move_relative=AsyncMock(),
        release=AsyncMock(),
    )
    points = [(.51, .70, .06, .14), (.51, .75, .08, .20), "prompt"]
    indexes = iter(range(len(points)))

    async def frame(*, fresh=True):
        idx = next(indexes)
        game.last_video = (idx, idx)
        game.current = SimpleNamespace(index=idx, prompt=points[idx] == "prompt")
        return game.current

    async def locate(f):
        p = points[f.index]
        return TextHit("boss_claim", .95, *p) if isinstance(p, tuple) else None

    game = SimpleNamespace(
        browser=SimpleNamespace(input=controls),
        last_video=None,
        press=AsyncMock(),
        find=AsyncMock(side_effect=lambda *a, **kw: PROMPT if game.current.prompt else None),
        frame=AsyncMock(side_effect=frame),
    )
    monkeypatch.setattr(nav, "prompt_visible", lambda f: f.prompt)
    result = await nav.approach_marker(
        game,
        locate,
        nav.instance_prompt,
        timeout=5,
        error_code="weekly_reward_unreachable",
        near_y=0.76,
        near_bottom_y=0.83,
        near_lease=0.32,
        default_lease=2.4,
    )
    assert result == PROMPT
    waypoints = game.treasure_navigation_performance["waypoints"]
    assert waypoints[0]["near"] is False and waypoints[0]["lease"] == 2.4
    assert len(waypoints) == 1

async def test_reward_row_does_not_require_stable_highlight(monkeypatch):
    game, controls, _ = frame_sequence(monkeypatch, [])
    game.wait_text = AsyncMock()
    await nav.open_reward_panel(game, PROMPT, retry_domain_prompt=True)
    controls.key_down.assert_not_awaited()
    game.press.assert_awaited_once_with("f", settle=.4)


@pytest.mark.parametrize("fail", [True, False])
async def test_reward_process_frames_only_written_on_failure(fail):
    from cloud_nte.game.common.visual import GameFrame
    from cloud_nte.game.modules.stamina.reward_trace import remember, trace_claim

    game = SimpleNamespace(capture_evidence=AsyncMock(side_effect=lambda name, **kw: name + ".png"))
    async def round_trip():
        async with trace_claim(game):
            for tick in range(20):
                game.current = GameFrame(None, b"captured", 1920, 1080, tick)
                remember(game, "start")
                remember(game, "search")
            if fail:
                raise TaskError("weekly_reward_unreachable", "未确认")
    if fail:
        with pytest.raises(TaskError) as error:
            await round_trip()
        assert [s["at"] for s in error.value.details["reward_trace"]] == [0, 19]
        assert game.capture_evidence.await_count == 2
    else:
        await round_trip()
        game.capture_evidence.assert_not_awaited()
    assert game.reward_trace is None
