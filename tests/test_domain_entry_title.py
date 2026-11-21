"""Exact entrance-title verification, replayed from the official cloud capture."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from cloud_nte.game.common import navigation, visual
from cloud_nte.game.common.visual import TextHit, VisualGame
from cloud_nte.runtime.browser import TaskError
from cloud_nte.runtime.vision import Vision

TITLE = "泡影罐头·苹果核"
TITLE_REGION = navigation.ENTRY_TITLE_REGION


@pytest.fixture(scope="module")
def ocr():
    runtime = Path(__file__).resolve().parents[1] / ".runtime"
    if not (runtime / "ocr-config.yaml").is_file():
        pytest.skip("Local OCR runtime is not installed")
    pytest.importorskip("rapidocr")
    return Vision(runtime)


@pytest.mark.parametrize("size", [(1920, 1080), (1280, 720)])
async def test_real_arc_title_crop_matches_exact_name(ocr, size):
    import cv2
    import numpy as np

    # Only the title and surrounding padding are retained; no account identifiers.
    crop = ocr.decode(
        (Path(__file__).parent / "fixtures/domain_entry/arc_target_title.png").read_bytes()
    )
    frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    frame[80:240, 1200:1810] = crop
    if size != (1920, 1080):
        frame = cv2.resize(frame, size, interpolation=cv2.INTER_AREA)
    width, height = size
    x, y, w, h = TITLE_REGION
    result = ocr.text(frame, (int(x * width), int(y * height), int(w * width), int(h * height)))
    assert any(
        text == TITLE and score >= 0.95 for text, score in zip(result["texts"], result["scores"])
    ), result

    # The post-click observer must reuse the same verified crop. Otherwise a
    # missed initial click can leave this exact page classified as unknown.
    async def texts(region, **kwargs):
        if region == TITLE_REGION:
            return [
                TextHit(text, score, 0.8, 0.14, 0.2, 0.04)
                for text, score in zip(result["texts"], result["scores"])
            ]
        labels = {
            (0, 0, 0.25, 0.12): "异象界域",
            (0.02, 0.85, 0.94, 0.11): "进入",
        }
        text = labels.get(region)
        return [TextHit(text, 0.99, 0.8, 0.9, 0.1, 0.04)] if text else []

    game = object.__new__(VisualGame)
    game.texts = texts
    state = await navigation.observe_domain_entry(game, TITLE)
    assert state.phase == "entry" and state.button.text == "进入"


@pytest.mark.parametrize(
    "seen,allowed",
    [(TITLE, True), ("泡影罐头·猫鲨", False), ("泡影罐头", False), ("泡影罐头苹果核", False)],
)
async def test_only_exact_selected_title_permits_entry(monkeypatch, seen, allowed):
    clock = SimpleNamespace(now=0.0)

    async def sleep(seconds):
        clock.now += seconds

    monkeypatch.setattr(visual, "time", SimpleNamespace(monotonic=lambda: clock.now))
    monkeypatch.setattr(visual.asyncio, "sleep", sleep)
    monkeypatch.setattr(navigation, "approach_interaction", AsyncMock())
    game = object.__new__(VisualGame)
    game.ctx = SimpleNamespace(emit=Mock())
    game.click_text = AsyncMock()

    async def texts(region, **kwargs):
        labels = {
            (0, 0, 0.25, 0.12): "异象界域",
            TITLE_REGION: seen,
            (0.68, 0.82, 0.2, 0.06): "本性像素消耗",
            (0.83, 0.82, 0.07, 0.06): "x40",
        }
        text = labels.get(region)
        return [TextHit(text, 0.99, 0.8, 0.14, 0.2, 0.04)] if text else []

    game.texts = texts
    info = {"target_name": TITLE, "arena_name": "泡影罐头工厂", "reward_cost": 40}
    if allowed:
        await navigation.open_domain_entry(game, info)
        assert [call.args[0] for call in game.click_text.await_args_list] == [TITLE, "进入"]
    else:
        with pytest.raises(TaskError) as error:
            await navigation.open_domain_entry(game, info)
        assert error.value.code == "game_page_not_recognized"
        assert [call.args[0] for call in game.click_text.await_args_list] == [TITLE]


@pytest.mark.parametrize("title_matches", [True, False])
async def test_rabbit_hole_selects_known_slot_then_requires_exact_title(monkeypatch, title_matches):
    monkeypatch.setattr(navigation, "approach_interaction", AsyncMock())

    async def texts(region, **kwargs):
        if region == TITLE_REGION:
            return [
                TextHit("守卫萝", .99, .707, .147, .079, .05),
                TextHit("卜", .99, .761, .147 if title_matches else .195, .02, .05),
            ]
        return [TextHit("x40", .99, .86, .85, .03, .02)]

    game = SimpleNamespace(ctx=SimpleNamespace(emit=Mock()), tap=AsyncMock(),
                           click_text=AsyncMock(), wait_text=AsyncMock(), texts=texts)
    info = {"category": "console", "target_name": "守卫萝卜", "arena_name": "兔子洞", "reward_cost": 40}
    if title_matches:
        await navigation.open_domain_entry(game, info)
        assert game.click_text.await_args.args[0] == "进入"
    else:
        with pytest.raises(TaskError, match="未确认选中的守卫萝卜关名"):
            await navigation.open_domain_entry(game, info)
        game.click_text.assert_not_awaited()
    game.tap.assert_awaited_once_with(.085, .17 + 3 * .111, settle=.35)
