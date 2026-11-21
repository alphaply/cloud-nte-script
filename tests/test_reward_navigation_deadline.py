import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from cloud_nte.game.common.visual import TextHit
from cloud_nte.game.modules.stamina import reward_navigation as nav
from cloud_nte.runtime.browser import TaskError
from cloud_nte.runtime.vision import Vision


@pytest.mark.parametrize("stage", ["prompt", "marker"])
async def test_reads_finishing_after_deadline_do_not_start_movement(monkeypatch, stage):
    clock = SimpleNamespace(now=0.0)
    monkeypatch.setattr(nav, "time", SimpleNamespace(monotonic=lambda: clock.now))
    controls = SimpleNamespace(key_down=AsyncMock(), key_up=AsyncMock(), move_relative=AsyncMock())
    game = SimpleNamespace(browser=SimpleNamespace(input=controls),
                           frame=AsyncMock(return_value=SimpleNamespace()),
                           capture_evidence=AsyncMock())

    async def prompt(_game):
        if stage == "prompt":
            clock.now = 2.0

    async def locate(_frame):
        clock.now = 2.0
        return TextHit("treasure", .95, .65, .5, .02, .02)

    with pytest.raises(TaskError, match="未在时限内"):
        await nav.approach_marker(game, locate, prompt, timeout=1, error_code="treasure_unreachable")
    controls.key_down.assert_not_awaited()
    controls.move_relative.assert_not_awaited()


async def test_cancel_while_waiting_for_new_frame_releases_w_and_strafe():
    started = asyncio.Event()
    controls = SimpleNamespace(key_down=AsyncMock(), key_up=AsyncMock(), move_relative=AsyncMock())
    game = SimpleNamespace(browser=SimpleNamespace(input=controls), frame=AsyncMock())

    async def capture(*, fresh):
        if controls.key_down.await_count:
            started.set()
            await asyncio.Future()
        return SimpleNamespace()

    game.frame.side_effect = capture
    locate = AsyncMock(return_value=TextHit("treasure", .95, .65, .5, .02, .02))
    task = asyncio.create_task(nav.approach_marker(
        game, locate, AsyncMock(return_value=None), timeout=10, error_code="treasure_unreachable",
    ))
    await asyncio.wait_for(started.wait(), 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert {entry.args[0] for entry in controls.key_up.await_args_list} == {"w", "d"}


def test_real_arc_last_step_interaction_is_readable_in_existing_roi():
    import cv2

    runtime = Path(__file__).parents[1] / ".runtime"
    if not (runtime / "ocr-config.yaml").exists():
        pytest.skip("Local OCR runtime is not installed")
    image = cv2.imread(str(Path(__file__).parent / "fixtures"
                           / "reward_navigation" / "arc_last_step_interaction.png"))
    result = Vision(runtime).text(image)
    assert any(text == "领取纪念品" and score >= .85
               for text, score in zip(result["texts"], result["scores"]))
