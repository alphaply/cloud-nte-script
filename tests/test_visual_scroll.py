from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from cloud_nte.game.common import visual


@pytest.mark.parametrize("slow", [False, True])
async def test_scroll_hover_settling_precedes_notches_and_defaults_remain_fast(monkeypatch, slow):
    events = []

    async def sleep(seconds):
        events.append(("wait", seconds))

    mouse = SimpleNamespace(
        move=AsyncMock(side_effect=lambda *args: events.append(("move", *args))),
        wheel=AsyncMock(side_effect=lambda *args: events.append(("wheel", *args))),
    )
    bounds = {"x": 0, "y": 0, "width": 1920, "height": 1080}
    game = SimpleNamespace(
        checkpoint=AsyncMock(),
        current=object(),
        browser=SimpleNamespace(
            page=SimpleNamespace(
                mouse=mouse,
                locator=Mock(
                    return_value=SimpleNamespace(bounding_box=AsyncMock(return_value=bounds))
                ),
            )
        ),
    )
    monkeypatch.setattr(visual.asyncio, "sleep", sleep)
    if slow:
        await visual.VisualGame.scroll(
            game, 120, x=0.9, y=0.72, settle=0.35, hover_settle=1, notch_interval=1
        )
        assert events == [
            ("move", 1728, 777.6),
            ("wait", 1),
            ("wheel", 0, 120),
            ("wait", 1),
            ("wait", 0.35),
        ]
    else:
        await visual.VisualGame.scroll(game, 240)
        assert [e for e in events if e[0] == "wait"] == [
            ("wait", 0.08),
            ("wait", 0.08),
            ("wait", 0.7),
        ]
        assert events[0][0] == "move" and events[1] == ("wheel", 0, 120)
    assert game.current is None
