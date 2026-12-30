"""Independent near-diamond captures retain the existing strict shape gates."""

import hashlib
import json
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import cv2
import numpy as np
import pytest

from cloud_nte.game.common.visual import TextHit, VisualGame, load_template
from cloud_nte.game.modules.stamina.treasure import (
    TreasureTracker,
    core_waypoints,
    observed_waypoints,
    waypoints,
)
from cloud_nte.runtime.vision import Vision

FIXTURES = Path(__file__).parent / "fixtures"
REGION = (0.09, 0.10, 0.82, 0.75)


def replay(kind, width=1920):
    metadata = json.loads((FIXTURES / "treasure_diamond.json").read_text())[kind]
    x, y, right, bottom = metadata["crop_xyxy"]
    pixels = np.zeros((1080, 1920, 3), dtype=np.uint8)
    pixels[y:bottom, x:right] = load_template(FIXTURES / metadata["file"])
    if width != 1920:
        pixels = cv2.resize(pixels, (width, width * 9 // 16), interpolation=cv2.INTER_AREA)
    return SimpleNamespace(pixels=pixels, width=width, height=pixels.shape[0])


@pytest.mark.parametrize("width", [1920, 1280])
@pytest.mark.parametrize("kind,center", [("failure", (322, 529)), ("resumed", (293, 532))])
def test_two_actual_near_diamond_frames_retain_existing_shape_gates(width, kind, center):
    frame = replay(kind, width)
    hits = waypoints(frame, REGION) if kind == "failure" else core_waypoints(frame, REGION)
    assert hits
    best = max(hits, key=lambda hit: hit.score)
    assert best.score >= (0.9 if kind == "failure" else 0.75)
    assert abs(best.x - center[0] / 1920) < 0.003
    assert abs(best.y - center[1] / 1080) < 0.003


@pytest.fixture(scope="module")
def vision():
    runtime = Path(__file__).parents[1] / ".runtime"
    if not (runtime / "ocr-config.yaml").exists():
        pytest.skip("Local OCR models are not installed")
    return Vision(runtime)


@pytest.mark.parametrize("width", [1920, 1280])
async def test_independent_resumed_frame_requires_actual_same_frame_distance(vision, width):
    frame = replay("resumed", width)
    frame.regions = {}
    assert waypoints(frame, REGION) == []
    game = SimpleNamespace(
        frame=AsyncMock(return_value=frame),
        vision=vision,
        ctx=SimpleNamespace(emit=Mock()),
        browser=SimpleNamespace(frames=SimpleNamespace(last_latency_ms=0)),
    )
    game.texts = lambda region: VisualGame.texts(game, region)
    hits = await observed_waypoints(game, REGION)
    assert len(hits) == 1 and abs(hits[0].x * 1920 - 293) < 3
    assert not any(call.kwargs.get("fresh") for call in game.frame.await_args_list)


@pytest.mark.parametrize("width", [1920, 1280])
def test_reflective_floor_negative_never_supplies_whole_or_core_candidate(width):
    frame = replay("background", width)
    assert waypoints(frame, REGION) == []
    assert core_waypoints(frame, REGION) == []


async def test_real_shape_transition_tracks_new_position_without_coordinate_offset():
    frames = [replay("failure"), replay("resumed")]
    game = SimpleNamespace(
        frame=AsyncMock(side_effect=frames),
        texts=AsyncMock(side_effect=AssertionError("Strong observed shape needs no distance OCR")),
    )
    tracker = TreasureTracker(
        last=TextHit("treasure", 0.907, 0.119, 0.499, 0.02, 0.02),
        last_seen_at=time.monotonic(),
        verified_at=time.monotonic(),
    )
    first = await observed_waypoints(game, REGION, tracker)
    second = await observed_waypoints(game, REGION, tracker)
    assert len(first) == len(second) == 1
    assert abs(first[0].x * 1920 - 322) < 2
    assert abs(second[0].x * 1920 - 293) < 2
    assert tracker.local_searches == 2 and tracker.global_searches == 0
    game.texts.assert_not_awaited()


def test_template_and_independent_fixture_provenance_hashes():
    records = json.loads((FIXTURES / "treasure_diamond.json").read_text())
    assert (
        records["failure"]["source_capture_sha256"] != records["resumed"]["source_capture_sha256"]
    )
    for metadata in records.values():
        assert (
            hashlib.sha256((FIXTURES / metadata["file"]).read_bytes()).hexdigest()
            == metadata["sha256"]
        )
    assets = Path(__file__).parents[1] / "src/cloud_nte/game/modules/stamina/assets"
    entry = json.loads((assets / "manifest.json").read_text())["treasure_compact_diamond"]
    assert entry["source_capture_sha256"] == records["failure"]["source_capture_sha256"]
    assert hashlib.sha256((assets / entry["file"]).read_bytes()).hexdigest() == entry["sha256"]
