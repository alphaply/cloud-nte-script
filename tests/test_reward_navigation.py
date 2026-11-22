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


async def test_lost_close_waypoint_reverses_last_step_before_camera_search(monkeypatch):
    game, controls, locate = frame_sequence(
        monkeypatch, [(.51, .64), (.51, .64), None, None, "prompt"],
    )
    assert await nav.approach_marker(
        game, locate, nav.instance_prompt, timeout=2, error_code="treasure_unreachable",
    ) == PROMPT
    assert controls.key_down.await_args_list == [call("w"), call("s")]
    assert controls.key_up.await_args_list == [call("w"), call("s")]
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
