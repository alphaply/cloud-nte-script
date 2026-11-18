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
                           press=AsyncMock(), find=AsyncMock(return_value=False))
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
    game = SimpleNamespace(browser=SimpleNamespace(input=control), ctx=SimpleNamespace(log=Mock()),
                           press=AsyncMock(), find=AsyncMock(return_value=True))
    monkeypatch.setattr(heist, "entry_interaction", AsyncMock(return_value=False))
    await heist.walk_to_entry(game)
    game.press.assert_awaited_once_with("f", settle=.5)


async def test_fixed_entry_cancellation_releases_inputs_without_recognizing(monkeypatch):
    control = SimpleNamespace(hold=AsyncMock(side_effect=asyncio.CancelledError), release=AsyncMock())
    game = SimpleNamespace(browser=SimpleNamespace(input=control), ctx=SimpleNamespace(log=Mock()))
    recognize = AsyncMock()
    monkeypatch.setattr(heist, "entry_interaction", recognize)
    with pytest.raises(asyncio.CancelledError):
        await heist.walk_to_entry(game)
    control.release.assert_awaited_once()
    recognize.assert_not_awaited()
