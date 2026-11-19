import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import cv2
import numpy as np
import pytest

from cloud_nte.browser import TaskError
from cloud_nte.game import heist


def test_highlighted_participation_choice_has_an_ocr_independent_fallback():
    label = cv2.imread(str(Path(heist.__file__).parent / "assets/heist_participate_label.png"))
    frame = np.zeros((1080, 1920, 3), np.uint8)
    h, w = label.shape[:2]
    frame[495:495+h, 1364:1364+w] = label
    choice = heist.participation_choice(frame)
    assert choice is not None and .71 < choice.x < .76 and .45 < choice.y < .50
    frame[:] = 0
    assert heist.participation_choice(frame) is None


@pytest.mark.parametrize("recognized", [True, False])
async def test_fixed_entry_recognizes_only_after_all_movement_is_released(monkeypatch, recognized):
    events = []
    control = SimpleNamespace(hold=AsyncMock(side_effect=lambda *args: events.append(("move", args))),
                              release=AsyncMock(side_effect=lambda: events.append(("release",))))
    game = SimpleNamespace(browser=SimpleNamespace(input=control), ctx=SimpleNamespace(log=Mock()),
                           press=AsyncMock())
    monkeypatch.setattr(heist, "wait_for_participation_choice", AsyncMock(return_value=None))
    async def recognize(_):
        assert events == [("move", step) for step in heist.BANK_ENTRY_ROUTE]+[("release",)]
        return recognized
    monkeypatch.setattr(heist, "entry_interaction", recognize)
    if recognized:
        await heist.walk_to_entry(game)
    else:
        with pytest.raises(TaskError, match="固定路线已走完"):
            await heist.walk_to_entry(game)


async def test_occluded_npc_caption_can_be_confirmed_by_actual_participation_dialog(monkeypatch):
    control = SimpleNamespace(hold=AsyncMock(), release=AsyncMock())
    label = cv2.imread(str(Path(heist.__file__).parent / "assets/heist_participate_label.png"))
    pixels = np.zeros((1080, 1920, 3), np.uint8)
    height, width = label.shape[:2]
    pixels[495:495+height, 1364:1364+width] = label
    game = SimpleNamespace(browser=SimpleNamespace(input=control), ctx=SimpleNamespace(log=Mock()),
                           press=AsyncMock(), find=AsyncMock(return_value=None),
                           frame=AsyncMock(return_value=SimpleNamespace(pixels=pixels)))
    monkeypatch.setattr(heist, "entry_interaction", AsyncMock(return_value=False))
    choice = await heist.walk_to_entry(game)
    assert choice.text == "我要参加"
    game.press.assert_awaited_once_with("f", settle=.5)
    game.find.assert_not_awaited()


async def test_open_entry_panel_uses_already_open_dialog_without_pressing_f(monkeypatch):
    choice = SimpleNamespace(x=.73, y=.47)
    game = SimpleNamespace(find=AsyncMock(side_effect=[None, True]), press=AsyncMock(),
                           tap=AsyncMock(), wait_text=AsyncMock())
    monkeypatch.setattr(heist, "advance_dialog", AsyncMock(return_value=False))
    approach = AsyncMock()
    monkeypatch.setattr(heist, "approach_entry", approach)
    monkeypatch.setattr(heist, "find_participation_choice", AsyncMock(return_value=choice))
    await heist.open_entry_panel(game)
    game.tap.assert_awaited_once_with(choice.x, choice.y)
    game.press.assert_not_awaited()
    approach.assert_not_awaited()


async def test_entry_waits_for_choices_after_a_slow_intro(monkeypatch):
    clock = 0.
    expected = SimpleNamespace(x=.73, y=.47)

    async def draw_choice(*_, **__):
        return expected if clock >= 10 else None

    async def delay(seconds):
        nonlocal clock
        clock += seconds

    monkeypatch.setattr(heist, "time", SimpleNamespace(monotonic=lambda: clock))
    monkeypatch.setattr(heist.asyncio, "sleep", delay)
    monkeypatch.setattr(heist, "advance_dialog", AsyncMock(return_value=False))
    monkeypatch.setattr(heist, "find_participation_choice", draw_choice)
    assert await heist.wait_for_participation_choice(object()) is expected


async def test_confirmed_nearby_npc_needs_no_character_switch(monkeypatch):
    game = SimpleNamespace(ensure_map=AsyncMock())
    monkeypatch.setattr(heist, "entry_interaction", AsyncMock(return_value=True))
    adapter = Mock()
    monkeypatch.setattr(heist, "BrowserRoute", adapter)
    await heist.approach_entry(game, roles={"runner": 2})
    adapter.assert_not_called()


async def test_fixed_entry_cancellation_releases_inputs_without_recognizing(monkeypatch):
    control = SimpleNamespace(hold=AsyncMock(side_effect=asyncio.CancelledError), release=AsyncMock())
    game = SimpleNamespace(browser=SimpleNamespace(input=control), ctx=SimpleNamespace(log=Mock()))
    recognize = AsyncMock()
    monkeypatch.setattr(heist, "entry_interaction", recognize)
    with pytest.raises(asyncio.CancelledError):
        await heist.walk_to_entry(game)
    control.release.assert_awaited_once()
    recognize.assert_not_awaited()
