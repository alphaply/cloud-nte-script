from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, call

import cv2
import numpy as np
import pytest

from cloud_nte.game.common.navigation import approach_interaction
from cloud_nte.game.common.visual import TextHit
from cloud_nte.game.modules.stamina import reward_navigation as nav
from cloud_nte.runtime.browser import TaskError

PROMPT = TextHit("领取纪念品", .99, .7, .55, .1, .03)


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


async def test_centered_rear_pointer_still_turns_before_w(monkeypatch):
    game, controls, locate = frame_sequence(monkeypatch, [.50, .492, "prompt"])
    capture = game.frame.side_effect

    async def recorded_frame(*, fresh):
        frame = await capture(fresh=fresh)
        frame.width, frame.height = 1920, 1080
        frame.captured_at = nav.time.monotonic()
        frame.pixels = np.zeros((1080, 1920, 3), np.uint8)
        if not frame.prompt:
            name = ("rear", "front")[frame.index]
            crop = cv2.imread(str(Path(__file__).parent / "fixtures" / f"hunter_direction_{name}.png"))
            x = round((.50, .492)[frame.index] * 1920)
            frame.pixels[392:473, x-40:x+41] = crop
        return frame

    game.frame.side_effect = recorded_frame
    game.checkpoint = AsyncMock()
    monkeypatch.setattr(nav, "waypoint_distance", AsyncMock(return_value=12))
    assert await nav.approach_marker(game, locate, nav.instance_prompt, timeout=3,
                                     error_code="hunter_reward_unreachable", align_camera=True) == PROMPT
    controls.move_relative.assert_awaited_once_with(-120, 0)
    controls.key_down.assert_awaited_once_with("w")
    controls.key_up.assert_awaited_once_with("w")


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


async def test_prompt_must_still_be_visible_after_release(monkeypatch):
    game, controls, _ = frame_sequence(monkeypatch, [None])
    with pytest.raises(TaskError, match="未发送 F"):
        await nav.open_reward_panel(game, PROMPT)
    controls.release.assert_awaited_once()
    game.press.assert_not_awaited()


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
    game, controls, _ = frame_sequence(monkeypatch, ["prompt", "prompt"])
    game.wait_text = AsyncMock(side_effect=TaskError("game_page_not_recognized", "timeout"))
    def find(labels, *args, **kwargs):
        if labels == "领取奖励":
            return title
        if labels == "本性像素":
            return currency
        return cleared
    game.find.side_effect = find
    read = AsyncMock(side_effect=[PROMPT, PROMPT if still_prompt else None])
    await nav.open_reward_panel(game, PROMPT, read_prompt=read, allowed=[PROMPT.text],
                                retry_domain_prompt=True)
    assert game.press.await_args_list == [call("f", settle=.4)] * expected
    controls.key_down.assert_not_awaited()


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


@pytest.mark.parametrize("label_delayed", [False, True])
async def test_entrance_keycap_releases_movement_before_name_ocr(monkeypatch, label_delayed):
    from cloud_nte.game.modules.stamina import treasure

    label = TextHit("贵腐巢母", .99, .65, .55, .1, .02)
    controls = SimpleNamespace(key_down=AsyncMock(), key_up=AsyncMock())
    reads = iter([None, None, label, *([None, None] if label_delayed else []), label])

    async def read(*args, **kwargs):
        value = next(reads)
        if value:
            controls.key_up.assert_awaited_once_with("w")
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

def test_weekly_distant_coal_visible_in_matchmaking_replay():
    from cloud_nte.game.modules.stamina.weekly_reward import _coal_candidate

    pixels = np.zeros((1080, 1920, 3), np.uint8)
    frame = SimpleNamespace(pixels=pixels)
    assert _coal_candidate(frame) is None
    pixels[362:550, 1360:1630] = cv2.imread(str(Path(__file__).parent / "fixtures" / "weekly_coal_distant.png"))
    observed = _coal_candidate(frame)
    assert observed and abs(observed.x - .783) < .01 and abs(observed.y - .413) < .01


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
        assert options["confirm_twice"] and options["sweep_when_lost"]
        for _ in range(3):
            assert await locate(object()) is None
        assert locate.pending
        hit = await locate(object())
        assert hit.x == .60 and not locate.pending
        return PROMPT

    monkeypatch.setattr(weekly_reward, "_candidate", candidate)
    monkeypatch.setattr(weekly_reward, "approach_marker", observe)
    assert await weekly_reward.approach_weekly_reward(None) == PROMPT
    assert searched == [False, True, True, True]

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
    async def find(labels, region, *, score):
        assert hit.text in labels and hit.score >= score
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


async def test_weekly_locate_stays_in_full_view_after_miss(monkeypatch):
    from cloud_nte.game.modules.stamina import weekly_reward

    searched = []

    def candidate(frame, *, full_view=False):
        searched.append(full_view)
        return None

    async def observe(game, locate, read_prompt, **options):
        assert options["search_timeout"] == 120
        assert options["align_offcenter"] is True
        await locate(object())
        await locate(object())
        await locate(object())
        return PROMPT

    monkeypatch.setattr(weekly_reward, "_candidate", candidate)
    monkeypatch.setattr(weekly_reward, "approach_marker", observe)
    assert await weekly_reward.approach_weekly_reward(None) == PROMPT
    assert searched == [False, True, True]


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
