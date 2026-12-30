"""Counter OCR regression from the real 2026-11-16 headless 合订本 failure."""

import asyncio
import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import cv2
import numpy as np
import pytest

from cloud_nte.game.combat.combat_capture import ATLAS_SIZE, TILES, VideoTiles
from cloud_nte.game.combat.combat_observer import (
    CombatObserver,
    counter_progress,
    domain_heading_visible,
    match_counter_digit,
    split_counter_digits,
)
from cloud_nte.game.common.visual import load_template

FIXTURES = Path(__file__).parent / "fixtures"


def captured_counter():
    pixels = load_template(FIXTURES / "combat_counter_chessboard.png")
    result = json.loads((FIXTURES / "combat_counter_chessboard.json").read_text(encoding="utf-8"))
    return pixels, result


def as_tiles(counter):
    pixels = np.zeros((ATLAS_SIZE[1], ATLAS_SIZE[0], 3), dtype=np.uint8)
    _, _, width, height, x, y = TILES["counter"]
    pixels[y : y + height, x : x + width] = counter
    return VideoTiles(pixels, 1, 1, 1, 1, "video_tiles")


def digits(text, score=0.99):
    return {"texts": [text], "scores": [score], "boxes": [[[0, 0], [20, 0], [20, 30], [0, 30]]]}


def test_original_recorded_ocr_is_not_silently_rewritten_or_accepted():
    pixels, raw = captured_counter()
    assert raw["texts"] == ["剩余敌人数", "014"]
    assert counter_progress(raw)[0] is None
    separated = split_counter_digits(pixels, raw)
    assert separated is not None
    crops, box = separated
    assert len(crops) == 2
    assert box == [[50, 65], [99, 65], [99, 88], [50, 88]]


def test_heading_and_visible_diagonal_slash_are_both_required():
    pixels, raw = captured_counter()
    without_label = {**raw, "texts": ["背景文字", "014"]}
    assert split_counter_digits(pixels, without_label) is None
    without_slash = pixels.copy()
    without_slash[65:89, 69:80] = 0
    assert split_counter_digits(without_slash, raw) is None


def test_normal_domain_combat_survives_missing_digits_only_with_current_battle_hud():
    pixels, _ = captured_counter()
    pixels[60:] = 0
    observer = CombatObserver(SimpleNamespace())
    observer.hud = SimpleNamespace(active_slot=3, health_ratio=.7)
    tiles = as_tiles(pixels)
    assert observer.matches(tiles)
    assert observer.input_allowed(tiles, True) and observer.progress is None
    observer.progress = (4, 4)
    assert not observer.input_allowed(tiles, True)
    observer.progress = None
    observer.hud.health_ratio = None
    assert not observer.input_allowed(tiles, observer.matches(tiles))
    for section in (slice(0, 40), slice(40, 185)):
        occluded = pixels.copy()
        occluded[:, section] = 0
        assert not domain_heading_visible(occluded)


async def test_unreadable_count_after_timeout_keeps_fighting_until_success_is_observed():
    pixels, raw = captured_counter()
    pixels[60:] = 0
    expired = -100.0
    game = SimpleNamespace(current=None, find=AsyncMock(side_effect=[None, None, True]))
    observer = CombatObserver(game)
    observer.latest = as_tiles(pixels)
    observer.hud = SimpleNamespace(active_slot=3, health_ratio=.7, health_approximate=False)
    observer.matches(observer.latest)
    observer.read_pixels = AsyncMock(return_value={**raw, "texts": ["剩余敌人数", "076"]})
    observer.missing_since = expired
    observer.request.set()
    task = asyncio.create_task(observer._status())
    try:
        for _ in range(80):
            await asyncio.sleep(.01)
            if observer.missing_since is None or observer.error:
                break
        observer.check()
        assert observer.missing_since is None and observer.outcome is None
        assert observer.input_allowed(observer.latest, observer.matches(observer.latest))
        observer.request.set()
        await asyncio.wait_for(task, 2)
        assert observer.outcome == "cleared"
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize("text", ["4/0", "5/4", "0/101", "014", "044", "编号0/4"])
def test_bad_counts_and_similar_text_do_not_open_combat_gate(text):
    _, raw = captured_counter()
    assert (
        counter_progress({**raw, "texts": ["剩余敌人数", text], "scores": [0.99, 0.99]})[0] is None
    )


async def test_normal_counter_needs_one_ocr_call_and_no_digit_fallback():
    pixels, raw = captured_counter()
    normal = {**raw, "texts": ["剩余敌人数", "0/4"], "scores": [0.99, 0.99]}
    observer = CombatObserver(
        SimpleNamespace(vision=SimpleNamespace(text=Mock(return_value=normal)))
    )
    result = await observer.read_counter(as_tiles(pixels))
    assert counter_progress(result)[0] == (0, 4)
    assert observer.ocr_calls == 1


async def test_fallback_checks_independent_digits_without_lowering_confidence():
    pixels, raw = captured_counter()
    observer = CombatObserver(
        SimpleNamespace(vision=SimpleNamespace(text=Mock(side_effect=[raw, digits("0", 0.84)])))
    )
    result = await observer.read_counter(as_tiles(pixels))
    assert counter_progress(result)[0] is None
    assert observer.ocr_calls == 2


@pytest.mark.parametrize("done,total", [(0, 4), (4, 4)])
async def test_fallback_status_builds_visual_anchors_but_complete_count_needs_victory(done, total, monkeypatch):
    from cloud_nte.game.combat import combat_observer

    # This fixture's pixels remain 0/4 while the OCR mocks model both states.
    monkeypatch.setattr(combat_observer, "match_counter_digit", lambda crop: None)
    pixels, raw = captured_counter()
    game = SimpleNamespace(
        vision=SimpleNamespace(text=Mock(side_effect=[raw, digits(str(done)), digits(str(total))])),
        find=AsyncMock(return_value=None),
        current=None,
    )
    observer = CombatObserver(game)
    observer.latest = as_tiles(pixels)
    observer.request.set()
    task = asyncio.create_task(observer._status())
    try:
        for _ in range(100):
            if observer.progress is not None or observer.error:
                break
            await asyncio.sleep(0.01)
        observer.check()
        assert observer.progress == (done, total)
        assert observer.gate == (done < total)
        if done < total:
            assert observer.matches(observer.latest) and len(observer.anchors) == 2
            game.find.assert_not_awaited()
        else:
            assert observer.outcome is None and not observer.anchors
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize(
    "fixture,expected,calls",
    [
        ("chessboard", (0, 4), 1),
        ("surprise_party", (0, 6), 1),
        ("cold_dessert", (2, 7), 1),
        ("kaleidoscope", (0, 5), 1),
        ("liquid_dream_start", (0, 7), 1),
        ("liquid_dream_four", (4, 7), 1),
        ("apple", (1, 7), 1),
        ("apple_0", (0, 7), 1),
        ("apple_2", (2, 7), 1),
        ("apple_6", (6, 7), 1),
    ],
)
async def test_real_rapidocr_recognizes_recorded_counts(fixture, expected, calls):
    from cloud_nte.game.combat.combat import encounter_progress
    from cloud_nte.runtime.vision import Vision

    runtime = Path(__file__).resolve().parents[1] / ".runtime"
    if not (runtime / "ocr-config.yaml").is_file():
        pytest.skip("Local OCR runtime is not installed")
    pytest.importorskip("rapidocr")
    pixels = load_template(FIXTURES / f"combat_counter_{fixture}.png")
    vision = SimpleNamespace(text=Mock(wraps=Vision(runtime).text))
    observer = CombatObserver(SimpleNamespace(vision=vision))
    result = await observer.read_counter(as_tiles(pixels))
    assert counter_progress(result)[0] == expected
    assert observer.ocr_calls == calls
    assert result["texts"][-1] == f"{expected[0]}/{expected[1]}"
    assert result["scores"][-1] >= 0.85
    # Initial entry uses the same crop and strict parser, before any observer starts.
    full = np.zeros((1080, 1920, 3), dtype=np.uint8)
    x, y, width, height, _, _ = TILES["counter"]
    full[y : y + height, x : x + width] = pixels
    vision.text.reset_mock()
    game = SimpleNamespace(
        vision=vision, frame=AsyncMock(return_value=SimpleNamespace(pixels=full))
    )
    assert await encounter_progress(game) == expected
    assert vision.text.call_count == calls
    game.frame.assert_awaited_once_with(fresh=True)


@pytest.mark.parametrize("with_slash", [True, False])
async def test_inquisitor_clear_uses_both_digit_masks_only_with_a_visible_slash(with_slash):
    # A 37 x 22 foreground mask and the OCR boxes from the 1/1 frame.
    # The whole-line reading was below threshold and misread the pink 1 as 0.
    pixels = np.zeros((119, 270, 3), np.uint8)
    mask = load_template(FIXTURES / "combat_counter_inquisitor_mask.png", grayscale=True)
    pixels[85:107, 49:86] = mask[:, :, None]
    if not with_slash:
        pixels[:, 60:75] = 0
    raw = {
        "texts": ["剩余敌人数", "0/1"], "scores": [.995, .799],
        "boxes": [
            [[44, 44], [180, 44], [180, 72], [44, 72]],
            [[51, 85], [88, 85], [88, 107], [51, 107]],
        ],
    }
    observer = CombatObserver(SimpleNamespace(vision=SimpleNamespace(text=Mock(return_value=raw))))
    result = await observer.read_counter(as_tiles(pixels))
    assert counter_progress(result)[0] == ((1, 1) if with_slash else None)
    assert observer.ocr_calls == 1


@pytest.mark.parametrize("digit", [2, 6])
async def test_verified_digit_template_precedes_confident_but_wrong_single_digit_ocr(digit):
    pixels = load_template(FIXTURES / f"combat_counter_apple_{digit}.png")
    raw = json.loads((FIXTURES / f"combat_counter_apple_{digit}.json").read_text(encoding="utf-8"))
    observer = CombatObserver(
        SimpleNamespace(vision=SimpleNamespace(text=Mock(side_effect=[raw, digits("7")]))),
    )
    result = await observer.read_counter(as_tiles(pixels))
    assert counter_progress(result)[0] == (digit, 7)
    assert observer.ocr_calls == 1  # Both separated numerals use verified glyph templates.


def test_digit_templates_reject_other_glyphs_and_ambiguous_candidates(monkeypatch):
    from cloud_nte.game.combat import combat_observer

    pixels, raw = captured_counter()
    left, _ = split_counter_digits(pixels, raw)[0]
    assert match_counter_digit(left)[0] == "0"
    assert match_counter_digit(np.full_like(left, 255)) is None
    pixels = load_template(FIXTURES / "combat_counter_apple_2.png")
    raw = json.loads((FIXTURES / "combat_counter_apple_2.json").read_text(encoding="utf-8"))
    left, right = split_counter_digits(pixels, raw)[0]
    assert match_counter_digit(right)[0] == "7"  # 7 must not become 2.
    mask, aspect = combat_observer.normalized_digit_mask(left)
    monkeypatch.setattr(
        combat_observer,
        "counter_digit_templates",
        lambda: [("2", mask, aspect), ("6", mask, aspect)],
    )
    assert match_counter_digit(left) is None


def test_real_apple_counter_requires_actual_diagonal_slash_before_templates():
    pixels = load_template(FIXTURES / "combat_counter_apple_2.png")
    raw = json.loads((FIXTURES / "combat_counter_apple_2.json").read_text(encoding="utf-8"))
    assert split_counter_digits(pixels, raw) is not None
    pixels[64:90, 65:79] = 0
    cv2.line(pixels, (72, 66), (72, 88), (255, 255, 255), 3)
    assert split_counter_digits(pixels, raw) is None


@pytest.mark.parametrize("misread", ["2", "6", "7"])
async def test_ocr_cannot_override_missing_confirmation_for_sampled_glyphs(monkeypatch, misread):
    from cloud_nte.game.combat import combat_observer

    pixels, raw = captured_counter()
    monkeypatch.setattr(combat_observer, "match_counter_digit", lambda crop: None)
    observer = CombatObserver(
        SimpleNamespace(vision=SimpleNamespace(text=Mock(side_effect=[raw, digits(misread)])))
    )
    result = await observer.read_counter(as_tiles(pixels))
    assert counter_progress(result)[0] is None
    assert observer.ocr_calls == 2


async def test_unreadable_counter_keeps_only_first_and_last_original_observations(tmp_path):
    pixels, raw = captured_counter()
    raw = {**raw, "texts": ["背景文字", "017"]}
    observer = CombatObserver(
        SimpleNamespace(
            vision=SimpleNamespace(text=Mock(return_value=raw)),
            ctx=SimpleNamespace(artifact_dir=tmp_path, run_id="counter_replay"),
        )
    )
    for frame_id in (1, 2, 3):
        result = await observer.read_counter(replace(as_tiles(pixels), frame_id=frame_id))
        assert counter_progress(result)[0] is None
    assert observer.ocr_calls == 3  # Diagnostics add neither OCR nor a fresh capture.
    assert len(list(tmp_path.iterdir())) == 4
    for slot, frame_id in [("first", 1), ("last", 3)]:
        prefix = tmp_path / f"counter_replay_counter_unreadable_{slot}"
        snapshot = json.loads(prefix.with_suffix(".json").read_text(encoding="utf-8"))
        assert snapshot["frame_id"] == snapshot["failure_index"] == frame_id
        assert snapshot["reason"] == "slash_geometry_unconfirmed"
        assert snapshot["counter_ocr"] == raw
        assert snapshot["digit_ocr"] == []
        np.testing.assert_array_equal(load_template(prefix.with_suffix(".png")), pixels)
