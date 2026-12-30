from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import cv2
import numpy as np
import pytest

from cloud_nte.game.common.visual import TextHit, load_template
from cloud_nte.game.modules.stamina import hunter_rewards
from cloud_nte.game.modules.stamina.hunter_rewards import (
    approach_reward,
    inspect_reward,
    reward_waypoint,
)
from cloud_nte.runtime.browser import TaskError


def replay(name="hunter_drop_region", width=1920):
    pixels = np.zeros((1080, 1920, 3), dtype=np.uint8)
    pixels[250:700, 1120:1670] = load_template(Path(f"tests/fixtures/{name}.png"))
    if width != 1920:
        pixels = cv2.resize(pixels, (width, round(width * 9 / 16)))
    return SimpleNamespace(pixels=pixels, width=width, height=pixels.shape[0], captured_at=1)


@pytest.mark.parametrize("width", [1920, 1280])
def test_real_drop_waypoint_is_distinct_from_boss_scene_and_interaction_icon(width):
    hit = reward_waypoint(replay(width=width))
    assert hit and abs(hit.x - 1602 / 1920) < 0.01 and abs(hit.y - 334 / 1080) < 0.01
    assert reward_waypoint(replay("hunter_no_drop_region", width)) is None
    # The nearby pink interaction icon alone must not act as the world waypoint.
    frame = replay()
    frame.pixels[310:360, 1580:1630] = 0
    assert reward_waypoint(frame) is None


@pytest.mark.parametrize("width", [1920, 1280])
def test_centered_seven_meter_drop_with_character_background(width):
    pixels = np.zeros((1080, 1920, 3), dtype=np.uint8)
    pixels[250:500, 720:1100] = load_template(Path("tests/fixtures/hunter_drop_center.png"))
    pixels = cv2.resize(pixels, (width, round(width * 9 / 16)))
    frame = SimpleNamespace(pixels=pixels, width=width, height=pixels.shape[0])
    marker = reward_waypoint(frame)
    assert marker and abs(marker.x - 0.5) < 0.01 and abs(marker.y - 0.347) < 0.01


@pytest.mark.parametrize("width", [1920, 1280])
def test_actual_twelve_meter_drop_over_character_hair(width):
    pixels = np.zeros((1080, 1920, 3), dtype=np.uint8)
    pixels[350:470, 870:1030] = load_template(Path("tests/fixtures/hunter_drop_over_hair.png"))
    pixels = cv2.resize(pixels, (width, round(width * 9 / 16)))
    frame = SimpleNamespace(pixels=pixels, width=width, height=pixels.shape[0])
    marker = reward_waypoint(frame)
    assert marker and abs(marker.x - 0.5) < 0.01 and abs(marker.y - 0.381) < 0.01


def test_relaxed_search_scores_three_bands_once_and_verifies_native_positions(monkeypatch):
    frame = replay()
    frame.pixels[250:500, 720:1100] = load_template(Path("tests/fixtures/hunter_drop_center.png"))
    frame.pixels[448:510, 416:483] = load_template(Path("tests/fixtures/hunter_drop_49m.png"))
    match = Mock(wraps=cv2.matchTemplate)
    blur = Mock(wraps=cv2.GaussianBlur)
    hunter_rewards.marker_variants(1920)
    monkeypatch.setattr(cv2, "matchTemplate", match)
    monkeypatch.setattr(cv2, "GaussianBlur", blur)
    candidates = hunter_rewards._relaxed_drop_candidates(frame)
    assert [h.x * 1920 for h in candidates] == pytest.approx([960, 449, 1602], abs=5)
    sizes = [entry.args[0].shape[1] for entry in match.call_args_list]
    assert sizes.count(768) == len(hunter_rewards._coarse_faces(1920))
    assert all(size == 768 or size <= 80 for size in sizes)
    for hit, (left, right) in zip(candidates, hunter_rewards.DROP_BANDS):
        native = hunter_rewards._native_drop(frame, (left, hunter_rewards.DROP_REGION[1], right, hunter_rewards.DROP_REGION[3]), .70)
        assert hit.score == pytest.approx(native.score, abs=1e-5)
        assert (hit.x, hit.y) == (native.x, native.y)
    blur.assert_called_once()


def test_coarse_hit_never_bypasses_strict_native_score(monkeypatch):
    frame = replay("hunter_no_drop_region")
    monkeypatch.setattr(hunter_rewards, "_drop_peaks", lambda *args: [(0, (.99, .5, .4))])
    assert reward_waypoint(frame) is None
    assert not hunter_rewards._relaxed_drop_candidates(frame)


def test_distant_rider_drop_on_original_failure_frame():
    pixels = np.zeros((1080, 1920, 3), dtype=np.uint8)
    pixels[448:510, 416:483] = load_template(Path("tests/fixtures/hunter_drop_49m.png"))
    marker = reward_waypoint(SimpleNamespace(width=1920, height=1080, pixels=pixels))
    assert marker and abs(marker.x * 1920 - 449) < 2 and abs(marker.y * 1080 - 490) < 2


def test_sea_prisoner_low_contrast_waypoint_meets_combat_clear_threshold():
    pixels = np.zeros((1080, 1920, 3), dtype=np.uint8)
    pixels[363:450, 1609:1710] = load_template(Path("tests/fixtures/hunter_sea_low_contrast.png"))
    frame = SimpleNamespace(width=1920, height=1080, pixels=pixels)
    roi = (.82, .32, .89, .43)
    marker = reward_waypoint(frame, region=roi)
    assert marker and marker.score >= .90 and abs(marker.x*1920 - 1662) < 2


def test_sea_prisoner_distant_drop_after_ultimate():
    pixels = np.zeros((1080, 1920, 3), dtype=np.uint8)
    pixels[310:430, 630:765] = load_template(Path("tests/fixtures/hunter_sea_distant.png"))
    marker = reward_waypoint(SimpleNamespace(width=1920, height=1080, pixels=pixels))
    assert marker and abs(marker.x * 1920 - 694) < 2 and abs(marker.y * 1080 - 349) < 2


def test_sea_prisoner_29m_drop_against_light_sky():
    pixels = np.zeros((1080, 1920, 3), dtype=np.uint8)
    pixels[598:694, 597:710] = load_template(Path("tests/fixtures/hunter_sea_29m.png"))
    marker = reward_waypoint(SimpleNamespace(width=1920, height=1080, pixels=pixels))
    assert marker and abs(marker.x * 1920 - 653) < 2 and abs(marker.y * 1080 - 649) < 2
    frame = SimpleNamespace(width=1920, height=1080, pixels=pixels)
    assert hunter_rewards.drop_face_visible(frame, marker)
    assert not hunter_rewards.drop_face_visible(replay("hunter_no_drop_region"), marker)


@pytest.mark.parametrize("face,distance,accepted", [(True, None, True), (False, 29, True), (False, None, False)])
async def test_post_clear_weak_marker_needs_time_fresh_frames_and_evidence(monkeypatch, face, distance, accepted):
    tick = [0]
    monkeypatch.setattr(hunter_rewards, "time", SimpleNamespace(monotonic=lambda: tick[0]))
    weak = TextHit("boss_treasure", .796, .34, .60, .01, .02)
    monkeypatch.setattr(hunter_rewards, "reward_waypoint",
                        lambda frame, *, threshold, **kw: weak if threshold <= weak.score else None)
    monkeypatch.setattr(hunter_rewards, "_relaxed_drop_candidates", lambda frame: [weak])
    monkeypatch.setattr(hunter_rewards, "drop_face_visible", lambda frame, hit: face)
    read_distance = AsyncMock(return_value=distance)
    monkeypatch.setattr("cloud_nte.game.modules.stamina.treasure.waypoint_distance", read_distance)
    game = SimpleNamespace(browser=SimpleNamespace(input=SimpleNamespace(key_down=AsyncMock(), key_up=AsyncMock())),
                           treasure_navigation_performance={})

    async def approach(game, locate, *args, **kwargs):
        assert kwargs["retry_reward_sweep"] and kwargs["reward_turn_dwell"] == .35
        assert kwargs["align_offcenter"] and kwargs["shoulder_offset"] == .14
        assert kwargs["fine_turn_fraction"] == .032
        frame = SimpleNamespace(captured_at=1)
        tick[0] = 3
        assert await locate(frame) is None and not locate.pending
        tick[0] = 4
        assert await locate(frame) is None and locate.pending
        assert await locate(frame) is None and locate.pending
        read_distance.assert_not_awaited()
        frame.captured_at = 2
        assert await locate(frame) == (weak if accepted else None)
        assert not locate.pending

    monkeypatch.setattr(hunter_rewards, "approach_marker", approach)
    await hunter_rewards.approach_reward(game)
    counters = game.treasure_navigation_performance["low_confidence_drop"]
    assert counters["face_confirmed"] + counters["distance_confirmed"] == int(accepted)


async def test_unverified_high_edge_match_checks_other_bearings_before_turning(monkeypatch):
    tick = [0]
    monkeypatch.setattr(hunter_rewards, "time", SimpleNamespace(monotonic=lambda: tick[0]))
    decoy = TextHit("boss_treasure", .94, .12, .43, .01, .02)
    distant = TextHit("boss_treasure", .77, .564, .35, .01, .02)

    def find_waypoint(frame, *, threshold, region=hunter_rewards.DROP_REGION):
        for hit in (decoy, distant):
            if region[0] <= hit.x < region[2] and hit.score >= threshold:
                return hit
        return None

    monkeypatch.setattr(hunter_rewards, "reward_waypoint", find_waypoint)
    monkeypatch.setattr(hunter_rewards, "_relaxed_drop_candidates", lambda frame: [distant, decoy])
    monkeypatch.setattr(hunter_rewards, "drop_face_visible", lambda frame, hit: False)
    read_distance = AsyncMock(return_value=27)
    monkeypatch.setattr("cloud_nte.game.modules.stamina.treasure.waypoint_distance", read_distance)
    game = SimpleNamespace(browser=SimpleNamespace(input=SimpleNamespace(key_down=AsyncMock(), key_up=AsyncMock())),
                           treasure_navigation_performance={})

    async def approach(game, locate, *args, **kwargs):
        first = SimpleNamespace(captured_at=1)
        assert await locate(first) is None and locate.pending
        assert await locate(first) is None and locate.pending
        read_distance.assert_not_awaited()
        tick[0] = 1
        frame = SimpleNamespace(captured_at=2)
        assert await locate(frame) == distant and locate.verified_bearing
        assert await locate(SimpleNamespace(captured_at=3)) == distant and locate.verified_bearing
        read_distance.assert_awaited_once_with(game, frame, distant, enhance_small_text=True)

    monkeypatch.setattr(hunter_rewards, "approach_marker", approach)
    await hunter_rewards.approach_reward(game)
    counters = game.treasure_navigation_performance["low_confidence_drop"]
    assert counters["distance_confirmed"] == counters["tracked"] == 1
    assert counters["unverified_edge"] == 1


async def test_visible_boss_without_drop_searches_camera_until_bounded_timeout(monkeypatch):
    from cloud_nte.game.common import targets

    turning = AsyncMock()
    monkeypatch.setattr(targets, "turn", turning)
    monkeypatch.setattr(
        hunter_rewards, "time", SimpleNamespace(monotonic=iter([0, 0, 0, 0, 0, 0, 0, 31]).__next__)
    )
    monkeypatch.setattr(hunter_rewards, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    frames = [replay("hunter_no_drop_region") for _ in range(3)]
    for index, frame in enumerate(frames, 1):
        frame.captured_at = index
        frame.pixels[20:105, 580:1340] = load_template(
            Path("tests/fixtures/hunter_header_battle.png")
        )
    game = SimpleNamespace(
        frame=AsyncMock(side_effect=frames),
        texts=AsyncMock(return_value=[]),
        capture_evidence=AsyncMock(),
    )
    with pytest.raises(TaskError) as error:
        await approach_reward(game)
    assert error.value.code == "hunter_reward_unreachable"
    assert len(error.value.details["observations"]) == 3
    assert all(
        row["boss_visible"] and row["marker"] is None and row["interaction"] is None
        for row in error.value.details["observations"]
    )
    assert game.texts.await_count == 3
    turning.assert_awaited_once_with(game, 60)
    game.capture_evidence.assert_awaited_once_with("hunter_reward_unreachable")


async def test_fresh_drop_and_interaction_are_not_vetoed_by_returned_bar():
    frames = [replay() for _ in range(3)]
    for number, frame in enumerate(frames, 1):
        frame.captured_at = number
        frame.pixels[20:105, 580:1340] = load_template(
            Path("tests/fixtures/hunter_header_battle.png")
        )
    label = TextHit("炭团的谢礼", 0.99, 0.66, 0.55, 0.1, 0.03)
    game = SimpleNamespace(
        frame=AsyncMock(side_effect=frames),
        texts=AsyncMock(return_value=[label]),
        ctx=SimpleNamespace(log=Mock()),
        browser=SimpleNamespace(input=SimpleNamespace(hold=AsyncMock())),
    )
    assert await approach_reward(game) == label
    assert game.frame.await_count == 2
    game.browser.input.hold.assert_not_awaited()
    game.ctx.log.assert_called_once()


async def test_returned_bar_with_vanished_drop_searches_without_walking_then_recovers(monkeypatch):
    from cloud_nte.game.common import targets

    turning = AsyncMock()
    monkeypatch.setattr(targets, "turn", turning)
    frames = [replay()] + [replay("hunter_no_drop_region") for _ in range(3)] + [replay(), replay()]
    for index, frame in enumerate(frames, 1):
        frame.captured_at = index
        frame.pixels[20:105, 580:1340] = load_template(
            Path("tests/fixtures/hunter_header_battle.png")
        )
    label = TextHit("收容", 0.99, 0.66, 0.55, 0.1, 0.03)
    game = SimpleNamespace(
        frame=AsyncMock(side_effect=frames),
        texts=AsyncMock(side_effect=[[], [], [], [], [label], [label]]),
        capture_evidence=AsyncMock(),
        ctx=SimpleNamespace(log=Mock()),
        browser=SimpleNamespace(input=SimpleNamespace(hold=AsyncMock())),
    )
    assert await approach_reward(game) == label
    turning.assert_awaited_once_with(game, 60)
    game.browser.input.hold.assert_not_awaited()


async def test_bar_with_occluded_drop_accepts_two_fresh_explicit_interactions():
    frames = [replay("hunter_no_drop_region") for _ in range(3)]
    for index, frame in enumerate(frames, 1):
        frame.captured_at = index
        frame.pixels[20:105, 580:1340] = load_template(
            Path("tests/fixtures/hunter_header_battle.png")
        )
    label = TextHit("收容", 0.99, 0.66, 0.55, 0.1, 0.03)
    game = SimpleNamespace(
        frame=AsyncMock(side_effect=frames),
        texts=AsyncMock(side_effect=[[], [label], [label]]),
        ctx=SimpleNamespace(log=Mock()),
        browser=SimpleNamespace(input=SimpleNamespace(hold=AsyncMock())),
    )
    assert await approach_reward(game) == label
    game.browser.input.hold.assert_not_awaited()


async def test_missing_interaction_on_first_marker_frame_resets_confirmation(monkeypatch):
    from cloud_nte.game.common import targets

    monkeypatch.setattr(targets, "turn", AsyncMock())
    frames = [replay("hunter_no_drop_region"), replay(), replay(), replay()]
    for index, frame in enumerate(frames, 1):
        frame.captured_at = index
        frame.pixels[20:105, 580:1340] = load_template(
            Path("tests/fixtures/hunter_header_battle.png")
        )
    label = TextHit("收容", 0.99, 0.66, 0.55, 0.1, 0.03)
    game = SimpleNamespace(
        frame=AsyncMock(side_effect=frames),
        texts=AsyncMock(side_effect=[[label], [], [label], [label]]),
        ctx=SimpleNamespace(log=Mock()),
        browser=SimpleNamespace(input=SimpleNamespace(hold=AsyncMock())),
    )
    assert await approach_reward(game) == label
    assert game.frame.await_count == 4
    game.browser.input.hold.assert_not_awaited()


async def test_repeated_capture_id_cannot_confirm_interaction_twice():
    frames = [replay(), replay(), replay()]
    frames[-1].captured_at = 2
    label = TextHit("收容", 0.99, 0.66, 0.55, 0.1, 0.03)
    game = SimpleNamespace(
        frame=AsyncMock(side_effect=frames),
        texts=AsyncMock(return_value=[label]),
        browser=SimpleNamespace(input=SimpleNamespace(hold=AsyncMock())),
    )
    assert await approach_reward(game) == label
    assert game.frame.await_count == 3
    game.browser.input.hold.assert_not_awaited()


@pytest.mark.parametrize("width", [1920, 1280])
def test_five_meter_drop_survives_cloud_video_edge_resampling(width):
    pixels = np.zeros((1080, 1920, 3), dtype=np.uint8)
    pixels[290:390, 950:1060] = load_template(Path("tests/fixtures/hunter_drop_five_meters.png"))
    pixels = cv2.resize(pixels, (width, round(width * 9 / 16)))
    frame = SimpleNamespace(pixels=pixels, width=width, height=pixels.shape[0])
    marker = reward_waypoint(frame)
    assert marker and abs(marker.x - 1002 / 1920) < 0.01


async def test_opening_drop_uses_identified_prompt_and_never_submits_a_claim(monkeypatch):
    monkeypatch.setattr("cloud_nte.game.modules.stamina.reward_panel.panel_visible", AsyncMock(return_value=False))
    frames = [replay(), replay(), replay()]
    frames[1].captured_at = 2
    frames[2].captured_at = 3
    label = TextHit("炭团的谢礼", 0.99, 0.66, 0.55, 0.1, 0.03)
    game = SimpleNamespace(
        ensure_map=AsyncMock(),
        frame=AsyncMock(side_effect=frames),
        texts=AsyncMock(return_value=[label]),
        browser=SimpleNamespace(input=SimpleNamespace(release=AsyncMock(), hold=AsyncMock())),
        press=AsyncMock(),
        wait_text=AsyncMock(),
        capture_evidence=AsyncMock(),
    )
    monkeypatch.setattr(hunter_rewards, "reward_waypoint", Mock(return_value=label))
    result = await inspect_reward(game)
    game.ensure_map.assert_awaited_once()
    assert game.frame.await_count == 3 and not result["claim_submitted"]
    assert not result["reward_verified"]
    game.press.assert_awaited_once_with("f", settle=0.8)
    game.browser.input.hold.assert_not_awaited()


def test_only_known_high_confidence_interaction_is_accepted():
    def hit(text, x=0.66, score=0.99):
        return TextHit(text, score, x, 0.55, 0.1, 0.03)

    assert hunter_rewards.reward_interaction([hit("炭团的谢礼")])
    assert hunter_rewards.reward_interaction([hit("收容")])
    assert not hunter_rewards.reward_interaction([hit("炭团的谢礼", x=0.2)])
    assert not hunter_rewards.reward_interaction([hit("炭团的谢礼", score=0.8)])
    assert not hunter_rewards.reward_interaction([hit("获得道具"), hit("阶段完成")])


@pytest.mark.parametrize("hud_state", ["live", "stale", "down", "hidden"])
async def test_drop_skips_ocr_only_with_fresh_living_hud(hud_state):
    from cloud_nte.game.modules.stamina.hunter_combat import HunterObserver

    frame = replay()
    game = SimpleNamespace(
        frame=AsyncMock(return_value=frame),
        ctx=SimpleNamespace(artifact_dir=None),
        vision=SimpleNamespace(text=Mock(return_value={"texts": [], "scores": [], "boxes": []})),
    )
    observer = HunterObserver(game, "音霸魔王")
    observer.hud = SimpleNamespace(
        active_slot=None if hud_state == "hidden" else 1,
        health_ratio=0 if hud_state == "down" else 1,
        observed_at=-1 if hud_state == "stale" else 0.9,
    )
    _, signal = await observer.read_end()
    assert signal == ("boss_reward_waypoint" if hud_state == "live" else None)
    assert observer.end_image_checks == 1
    assert observer.end_ocr_skipped == int(hud_state == "live")
    assert game.vision.text.call_count == int(hud_state != "live")


async def test_defeat_ocr_overrides_background_drop_when_hud_is_hidden():
    from cloud_nte.game.modules.stamina.hunter_combat import HunterObserver

    game = SimpleNamespace(
        frame=AsyncMock(return_value=replay()),
        ctx=SimpleNamespace(artifact_dir=None),
        vision=SimpleNamespace(
            text=Mock(
                return_value={
                    "texts": ["挑战失败"],
                    "scores": [0.99],
                    "boxes": [[[0, 0], [80, 0], [80, 20], [0, 20]]],
                }
            )
        ),
    )
    observer = HunterObserver(game, "音霸魔王")
    assert (await observer.read_end())[1] == "defeat"
    assert observer.end_ocr_skipped == 0


async def test_revive_overlay_stops_combat_and_only_fresh_cancel_is_clicked(monkeypatch):
    from cloud_nte.game.combat import continuous_combat
    from cloud_nte.game.modules.stamina import hunter_combat

    game = SimpleNamespace(
        frame=AsyncMock(return_value=replay()), ctx=SimpleNamespace(artifact_dir=None),
        vision=SimpleNamespace(text=Mock(return_value={
            "texts": ["使用复活道具", "取消"], "scores": [.99, .99],
            "boxes": [[[500, 130], [640, 150]], [[280, 620], [320, 640]]],
        })),
        browser=SimpleNamespace(input=SimpleNamespace(release=AsyncMock())), tap=AsyncMock(),
        texts=AsyncMock(return_value=[TextHit("使用复活道具", .99, .5, .23, .1, .03),
                                      TextHit("取消", .99, .39, .7, .1, .03),
                                      TextHit("使用", .99, .61, .7, .1, .03)]),
    )
    observer = hunter_combat.HunterObserver(game, "囿巢鸟")

    async def fight(*args, **kwargs):
        await observer.read_end()

    monkeypatch.setattr(continuous_combat, "fight", fight)
    with pytest.raises(TaskError) as error:
        await hunter_combat.fight_hunter(game, "囿巢鸟", None, observer=observer)
    assert error.value.code == "combat_party_down"
    game.browser.input.release.assert_awaited_once()
    game.texts.assert_awaited_once_with(hunter_combat.REVIVE_REGION, fresh=True)
    game.tap.assert_awaited_once_with(.39, .7, settle=.6)


async def test_image_worker_uses_hud_captured_before_its_async_processing(monkeypatch):
    from cloud_nte.game.modules.stamina import hunter_combat

    game = SimpleNamespace(
        frame=AsyncMock(return_value=replay()),
        ctx=SimpleNamespace(artifact_dir=None),
        vision=SimpleNamespace(text=Mock()),
    )
    observer = hunter_combat.HunterObserver(game, "音霸魔王")
    observer.hud = SimpleNamespace(active_slot=1, health_ratio=1, observed_at=0.9)

    def detect(frame):
        observer.hud = SimpleNamespace(active_slot=1, health_ratio=1, observed_at=1.05)
        return TextHit("boss_treasure", 0.99, 0.5, 0.3, 0.01, 0.03)

    monkeypatch.setattr(hunter_combat, "reward_waypoint", detect)
    assert (await observer.read_end())[1] == "boss_reward_waypoint"
    game.vision.text.assert_not_called()


async def test_distant_drop_can_confirm_combat_after_the_relaxation_delay(monkeypatch):
    from cloud_nte.game.modules.stamina import hunter_combat

    frame = replay("hunter_no_drop_region")
    frame.captured_at = 7
    game = SimpleNamespace(frame=AsyncMock(return_value=frame), ctx=SimpleNamespace(artifact_dir=None),
                           vision=SimpleNamespace(text=Mock(return_value={"texts": [], "scores": [], "boxes": []})))
    observer = hunter_combat.HunterObserver(game, "无首铁驭")
    observer.hud = SimpleNamespace(active_slot=1, health_ratio=1, observed_at=6.8)
    observer.encounter.missing_since = 0
    monkeypatch.setattr(hunter_combat, "hunter_arena_visible", lambda _: True)
    distant = TextHit("boss_treasure", .76, .564, .35, .01, .02)
    recover = AsyncMock(return_value=distant)
    monkeypatch.setattr(hunter_combat, "verified_relaxed_drop", recover)

    assert (await observer.read_end())[1] is None
    recover.assert_not_awaited()
    frame.captured_at = 9
    observer.hud.observed_at = 8.8
    assert (await observer.read_end())[1] == "boss_reward_waypoint"
    recover.assert_awaited_once_with(game, frame)
    assert game.hunter_drop_hint is not None
    game.browser = SimpleNamespace(input=SimpleNamespace(key_down=AsyncMock(), key_up=AsyncMock()))
    strict = Mock(side_effect=AssertionError("observer already finished strict search"))
    monkeypatch.setattr(hunter_rewards, "reward_waypoint", strict)
    monkeypatch.setattr(hunter_rewards, "_relaxed_drop_candidates", lambda frame: [distant])
    monkeypatch.setattr(hunter_rewards, "drop_face_visible", lambda frame, hit: True)

    async def approach(game, locate, *args, **kwargs):
        assert await locate(frame) is None and locate.pending
        assert await locate(SimpleNamespace(captured_at=10)) == distant
        assert locate.verified_bearing

    monkeypatch.setattr(hunter_rewards, "approach_marker", approach)
    await approach_reward(game)
    assert game.hunter_drop_hint is None


async def test_live_input_retains_local_roi_across_single_miss(monkeypatch):
    regions = []
    hits = [
        TextHit("boss_treasure", 0.95, 0.50, 0.40, 0.02, 0.02),
        None,  # local ROI miss
        None,  # full scan miss
        TextHit("boss_treasure", 0.94, 0.51, 0.41, 0.02, 0.02),  # expanded anchor ROI hit
    ]

    def fake_waypoint(frame, *, threshold=0.90, region=hunter_rewards.DROP_REGION):
        regions.append((threshold, region))
        return hits.pop(0)

    captured_locate = None

    async def fake_approach(game, locate, read_prompt, **kwargs):
        nonlocal captured_locate
        captured_locate = locate
        assert await locate(object()) is not None
        assert await locate(object()) is None
        assert await locate(object()) is not None
        return TextHit("收容", 0.99, 0.66, 0.55, 0.1, 0.03)

    monkeypatch.setattr(hunter_rewards, "reward_waypoint", fake_waypoint)
    monkeypatch.setattr(hunter_rewards, "approach_marker", fake_approach)
    game = SimpleNamespace(browser=SimpleNamespace(input=SimpleNamespace(key_down=AsyncMock(), key_up=AsyncMock())))
    await hunter_rewards.approach_reward(game)
    assert captured_locate is not None
    # Second miss frame still starts with expanded local ROI around retained anchor
    # before avoiding full-frame scan when the anchor recovers.
    assert len(regions) == 4
    assert regions[3][1] != hunter_rewards.DROP_REGION
    assert regions[3][1][2] - regions[3][1][0] == pytest.approx(0.36, abs=0.01)


@pytest.mark.parametrize("width", [1920, 1280])
def test_elevated_close_drop_above_point_15_remains_inside_drop_region(width):
    # Close tall-boss drops (e.g. 黑之书 at 5m) sit around y=0.149 while still below the boss header.
    crop = load_template(Path("tests/fixtures/hunter_drop_five_meters.png"))
    pixels = np.zeros((1080, 1920, 3), dtype=np.uint8)
    pixels[109:209, 1190:1300] = crop
    pixels = cv2.resize(pixels, (width, round(width * 9 / 16)))
    frame = SimpleNamespace(pixels=pixels, width=width, height=pixels.shape[0])
    marker = reward_waypoint(frame)
    assert marker is not None and 0.14 < marker.y < 0.155
