import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import cv2
import numpy as np
import pytest

from cloud_nte.game.common.visual import TextHit, VisualGame, load_template
from cloud_nte.game.modules.stamina import reward_navigation as targets
from cloud_nte.game.modules.stamina.treasure import (
    TreasureTracker,
    core_waypoints,
    observed_waypoints,
    waypoints,
)
from cloud_nte.runtime.vision import Vision

REGION = (0.09, 0.10, 0.82, 0.75)
CROPS = {
    "far": (900, 75, 1090, 190),
    "near": (430, 160, 570, 275),
    "background": (1470, 120, 1720, 300),
    "minimap": (0, 0, 330, 270),
    "distance": (1180, 360, 1310, 455),
    "offscreen": (180, 580, 280, 675),
    "resumed": (675, 490, 785, 585),
    "cleared": (715, 530, 825, 625),
    "close": (675, 640, 790, 740),
    "compact": (1250, 860, 1350, 940),
    "low_liquid": (986, 902, 1086, 982),
}


def replay(kind, width=1920):
    pixels = np.zeros((1080, 1920, 3), np.uint8)
    x, y, right, bottom = CROPS[kind]
    pixels[y:bottom, x:right] = load_template(
        Path(__file__).parent / "fixtures" / f"treasure_chess_{kind}.png"
    )
    pixels = cv2.resize(pixels, (width, round(width * 9 / 16)), interpolation=cv2.INTER_AREA)
    return SimpleNamespace(pixels=pixels, width=width, height=pixels.shape[0])


@pytest.mark.parametrize("width", [1920, 1280])
@pytest.mark.parametrize(
    "kind,center",
    [
        ("far", (999, 136)),
        ("near", (499, 220)),
        ("distance", (1248, 418)),
        ("offscreen", (235, 627)),
    ],
)
async def test_real_cloud_reward_markers_at_high_and_regular_positions(width, kind, center):
    frame = replay(kind, width)
    game = SimpleNamespace(frame=AsyncMock(return_value=frame))
    hits = await VisualGame.markers(game, "treasure", REGION)
    assert hits
    best = max(hits, key=lambda hit: hit.score)
    assert best.score >= 0.9
    assert abs(best.x - center[0] / 1920) < 0.005
    assert abs(best.y - center[1] / 1080) < 0.005
    if kind == "far":
        assert waypoints(frame, (0.09, 0.15, 0.8, 0.7)) == []


@pytest.mark.parametrize("width", [1920, 1280])
@pytest.mark.parametrize("kind", ["background", "minimap"])
def test_real_background_and_minimap_are_not_reward_waypoints(width, kind):
    assert waypoints(replay(kind, width), REGION) == []


@pytest.mark.parametrize("position", [(240, 120), (180, 268), (1500, 110)])
def test_top_hud_regions_cannot_supply_a_waypoint_even_for_a_perfect_shape(position):
    frame = replay("background")
    marker = load_template(Path("src/cloud_nte/game/modules/stamina/assets/treasure_far.png"))
    x, y = position
    frame.pixels[y : y + marker.shape[0], x : x + marker.shape[1]] = marker
    assert waypoints(frame, REGION) == []


async def test_high_reward_marker_starts_continuous_approach_and_requires_interaction(monkeypatch):
    frame = replay("far")
    interaction = TextHit("领取纪念品", 0.99, 0.7, 0.5, 0.1, 0.02)

    async def markers(game, region, tracker, **kwargs):
        return waypoints(frame, region)

    clock = [0.0]
    monkeypatch.setattr(targets, "time", SimpleNamespace(
        monotonic=lambda: clock[0], perf_counter=time.perf_counter,
    ))

    async def capture(*, fresh):
        clock[0] += 2
        frame.captured_at = clock[0]
        return frame

    game = SimpleNamespace(
        frame=AsyncMock(side_effect=capture),
        find=AsyncMock(side_effect=[None, interaction, interaction]),
        browser=SimpleNamespace(input=SimpleNamespace(key_down=AsyncMock(), key_up=AsyncMock())),
    )
    monkeypatch.setattr(targets, "waypoint_distance", AsyncMock(return_value=14))
    monkeypatch.setattr(targets, "observed_waypoints", markers)
    turn = AsyncMock()
    monkeypatch.setattr(targets, "turn", turn)
    assert await targets.approach_treasure(game) == interaction
    game.browser.input.key_down.assert_awaited_once_with("w")
    game.browser.input.key_up.assert_awaited_once_with("w")
    turn.assert_not_awaited()


@pytest.mark.parametrize("width", [1920, 1280])
def test_real_offscreen_shape_translated_right_retains_the_entire_glyph(width):
    # The source glyph is from the newer live failure, not one of the matcher
    # templates. Translation exercises the right clamp seen during navigation.
    pixels = np.zeros((1080, 1920, 3), np.uint8)
    crop = load_template(Path(__file__).parent / "fixtures" / "treasure_chess_offscreen.png")
    pixels[460:555, 1644:1744] = crop
    pixels = cv2.resize(pixels, (width, round(width * 9 / 16)), interpolation=cv2.INTER_AREA)
    frame = SimpleNamespace(pixels=pixels, width=width, height=pixels.shape[0])
    hits = waypoints(frame, REGION)
    assert hits and abs(max(hits, key=lambda h: h.score).x - 1699 / 1920) < 0.005
    assert not waypoints(frame, (0.09, 0.10, 0.8, 0.75))


@pytest.fixture(scope="module")
def local_vision():
    runtime = Path(__file__).parents[1] / ".runtime"
    if not (runtime / "ocr-config.yaml").exists():
        pytest.skip("Local OCR models are not installed")
    return Vision(runtime)


@pytest.mark.parametrize("width", [1920, 1280])
@pytest.mark.parametrize(
    "kind,center", [("resumed", (729, 553)), ("cleared", (769, 595)), ("close", (730, 704))]
)
async def test_real_resampled_shape_requires_same_frame_distance_evidence(local_vision, width, kind, center):
    frame = replay(kind, width)
    frame.regions = {}
    game = SimpleNamespace(
        frame=AsyncMock(return_value=frame),
        vision=local_vision,
        ctx=SimpleNamespace(emit=Mock()),
        browser=SimpleNamespace(frames=SimpleNamespace(last_latency_ms=0)),
    )
    game.texts = lambda region: VisualGame.texts(game, region)
    if width == 1920:
        assert waypoints(frame, REGION) == []
    hits = await observed_waypoints(game, REGION)
    assert hits
    best = max(hits, key=lambda hit: hit.score)
    assert abs(best.x - center[0] / 1920) < 0.005
    assert abs(best.y - center[1] / 1080) < 0.005
    # Every read uses the original frame; no screenshot is requested by fallback.
    assert not any(call.kwargs.get("fresh") for call in game.frame.await_args_list)


@pytest.mark.parametrize("label", [
    TextHit("14m", 0.99, 0.7, 0.48, 0.02, 0.01),  # Unrelated distance elsewhere.
    TextHit("14m", 0.6, 729 / 1920, 524 / 1080, 0.02, 0.01),
    TextHit("14", 0.99, 729 / 1920, 524 / 1080, 0.02, 0.01),
])
async def test_weak_shape_without_matching_confident_metre_label_is_not_a_waypoint(label):
    frame = replay("resumed")
    game = SimpleNamespace(frame=AsyncMock(return_value=frame), texts=AsyncMock(return_value=[label]))
    assert await observed_waypoints(game, REGION) == []


async def test_strong_shape_does_not_run_distance_ocr():
    frame = replay("far")
    game = SimpleNamespace(frame=AsyncMock(return_value=frame), texts=AsyncMock())
    assert await observed_waypoints(game, REGION)
    game.texts.assert_not_awaited()


@pytest.mark.parametrize("width", [1920, 1280])
async def test_offscreen_spiral_waypoint_can_be_seen_without_distance(width):
    frame = replay("compact", width)
    region = (0.09, 0.10, 0.82, 0.81)
    game = SimpleNamespace(frame=AsyncMock(return_value=frame), texts=AsyncMock(return_value=[]))
    assert waypoints(frame, region) == []
    tracker = TreasureTracker()
    hits = await observed_waypoints(game, region, tracker)
    assert len(hits) == 1
    assert abs(hits[0].x - 0.677) < 0.005
    assert abs(hits[0].y - 0.837) < 0.005
    tracker.verified_at -= 9
    assert await observed_waypoints(game, region, tracker, frame=replay("compact", width))
    assert tracker.local_searches == 1 and tracker.global_searches == 1
    game.texts.assert_not_awaited()


@pytest.mark.parametrize("width", [1920, 1280])
async def test_close_core_alone_is_insufficient_without_distance(width, monkeypatch):
    frame = replay("close", width)
    assert not waypoints(frame, REGION, minimum=0.84)
    assert core_waypoints(frame, REGION)
    game = SimpleNamespace(frame=AsyncMock(return_value=frame), texts=AsyncMock(return_value=[]))
    monkeypatch.setattr("cloud_nte.game.modules.stamina.treasure._distance_labels", AsyncMock(return_value=[]))
    assert await observed_waypoints(game, REGION) == []


@pytest.mark.parametrize("width", [1920, 1280])
@pytest.mark.parametrize("kind", ["background", "minimap"])
def test_core_fallback_does_not_accept_background_or_hud(width, kind):
    assert core_waypoints(replay(kind, width), REGION) == []


async def test_isolated_core_with_blank_surroundings_is_only_a_candidate():
    frame = replay("background")
    glyph = load_template(Path("src/cloud_nte/game/modules/stamina/assets/treasure.png"))
    h, w = glyph.shape[:2]
    core = glyph[round(h * 0.25) : round(h * 0.75), round(w * 0.17) : round(w * 0.83)]
    frame.pixels[500 : 500 + core.shape[0], 800 : 800 + core.shape[1]] = core
    # The core has enough contrast to pass even on black surroundings. The
    # independent distance requirement, not the shape score, rejects it.
    assert core_waypoints(frame, REGION)
    game = SimpleNamespace(frame=AsyncMock(return_value=frame), texts=AsyncMock(return_value=[]))
    assert await observed_waypoints(game, REGION) == []


async def test_fresh_local_tracking_reuses_distance_but_periodically_revalidates(monkeypatch):
    frames = [replay("resumed") for _ in range(3)]
    distance = TextHit("14m", 0.99, 729 / 1920, 524 / 1080, 0.02, 0.01)
    read_distance = AsyncMock(return_value=[distance])
    monkeypatch.setattr("cloud_nte.game.modules.stamina.treasure._distance_labels", read_distance)
    game = SimpleNamespace(frame=AsyncMock(side_effect=frames))
    tracker = TreasureTracker()
    assert await observed_waypoints(game, REGION, tracker)
    assert read_distance.await_count == 1
    assert await observed_waypoints(game, REGION, tracker)
    assert read_distance.await_count == 1
    assert tracker.local_searches == 1 and tracker.tracked_frames == 1
    tracker.verified_at -= 9
    assert await observed_waypoints(game, REGION, tracker)
    assert read_distance.await_count == 2


async def test_tracking_never_reuses_an_old_frame_or_moves_toward_absent_shape(monkeypatch):
    frame = replay("resumed")
    distance = TextHit("14m", 0.99, 729 / 1920, 524 / 1080, 0.02, 0.01)
    monkeypatch.setattr("cloud_nte.game.modules.stamina.treasure._distance_labels", AsyncMock(return_value=[distance]))
    game = SimpleNamespace(frame=AsyncMock(side_effect=[frame, frame, replay("background")]))
    tracker = TreasureTracker()
    assert await observed_waypoints(game, REGION, tracker)
    assert await observed_waypoints(game, REGION, tracker) == []
    assert await observed_waypoints(game, REGION, tracker) == []
    assert tracker.tracked_frames == 0


def test_strong_native_match_stops_pyramid_before_remaining_templates(monkeypatch):
    frame = replay("near")
    native = waypoints(frame, (.21, .15, .12, .10))[0]
    match = Mock(wraps=cv2.matchTemplate)
    monkeypatch.setattr(cv2, "matchTemplate", match)
    hit, = waypoints(frame, REGION)
    assert hit.score >= .92 and hit.score == pytest.approx(native.score, abs=1e-5)
    assert (hit.x, hit.y) == (native.x, native.y)
    widths = [entry.args[0].shape[1] for entry in match.call_args_list]
    assert len(widths) < 28
    assert any(700 < w < 960 for w in widths) and any(w <= 76 for w in widths)
    assert max(widths) < 960


def test_core_search_reuses_gray_and_agrees_with_local_native_match():
    frame = replay("resumed")
    assert not waypoints(frame, REGION)
    small = frame._treasure_gray_960
    global_hit = core_waypoints(frame, REGION)[0]
    assert frame._treasure_gray_960 is small and small.shape == (540, 960)
    native = core_waypoints(frame, (.30, .40, .16, .2))[0]
    assert (global_hit.x, global_hit.y) == (native.x, native.y)
    assert global_hit.score == pytest.approx(native.score, abs=1e-5)


def test_whole_shape_scores_are_reused_within_a_frame(monkeypatch):
    frame = replay("resumed")
    match = Mock(wraps=cv2.matchTemplate)
    monkeypatch.setattr(cv2, "matchTemplate", match)
    assert waypoints(frame, REGION) == []
    count = match.call_count
    assert waypoints(frame, REGION, minimum=0.84)
    assert match.call_count == count


async def test_low_liquid_direction_glyph_needs_no_distance_ocr():
    frame = replay("low_liquid")
    game = SimpleNamespace(frame=AsyncMock(return_value=frame), texts=AsyncMock(return_value=[]))
    hits = await observed_waypoints(game, (0.09, 0.10, 0.82, 0.81), TreasureTracker())
    assert len(hits) == 1
    assert abs(hits[0].x - .539) < .005 and abs(hits[0].y - .874) < .005
    game.texts.assert_not_awaited()
