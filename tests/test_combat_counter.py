"""Counter OCR regression from the real 2026-11-16 headless 合订本 failure."""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import cv2
import numpy as np
import pytest

from cloud_nte.game.combat_capture import ATLAS_SIZE, TILES, VideoTiles
from cloud_nte.game.combat_observer import CombatObserver, counter_progress, split_counter_digits

FIXTURES = Path(__file__).parent / "fixtures"


def captured_counter():
    pixels = cv2.imread(str(FIXTURES / "combat_counter_chessboard.png"))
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
async def test_fallback_status_builds_visual_anchors_but_complete_count_needs_victory(done, total):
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


async def test_real_rapidocr_recovers_recorded_zero_of_four_with_geometric_split():
    from cloud_nte.vision import Vision

    runtime = Path(__file__).resolve().parents[1] / ".runtime"
    if not (runtime / "ocr-config.yaml").is_file():
        pytest.skip("Local OCR runtime is not installed")
    pytest.importorskip("rapidocr")
    pixels, _ = captured_counter()
    observer = CombatObserver(SimpleNamespace(vision=Vision(runtime)))
    result = await observer.read_counter(as_tiles(pixels))
    assert counter_progress(result)[0] == (0, 4)
    assert observer.ocr_calls == 3
    assert result["texts"][-1] == "0/4" and result["scores"][-1] >= 0.85
