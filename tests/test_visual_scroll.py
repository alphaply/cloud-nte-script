from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from cloud_nte.game.common import visual


@pytest.mark.parametrize("slow", [False, True])
async def test_scroll_hover_settling_precedes_notches_and_profile_defaults(monkeypatch, slow):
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
            ("wait", 0.15),
            ("wait", 0.10),
            ("wait", 0.10),
            ("wait", 0.7),
        ]
        assert events[0][0] == "move" and events[2] == ("wheel", 0, 120)
    assert game.current is None


@pytest.mark.parametrize("profile,hover,mouse_delay,key_delay", [("low_cpu", .30, 150, 140), ("balanced", .25, 140, 120)])
async def test_focus_and_repeat_tap_stay_in_video(monkeypatch, profile, hover, mouse_delay, key_delay):
    sleep = AsyncMock()
    monkeypatch.setattr(visual.asyncio, "sleep", sleep)
    bounds = {"x": 10, "y": 20, "width": 100, "height": 100}
    page = SimpleNamespace(bring_to_front=AsyncMock(), evaluate=AsyncMock(),
                           mouse=SimpleNamespace(move=AsyncMock(), click=AsyncMock()),
                           keyboard=SimpleNamespace(press=AsyncMock()),
                           locator=Mock(return_value=SimpleNamespace(bounding_box=AsyncMock(return_value=bounds))))
    game = visual.VisualGame.__new__(visual.VisualGame)
    game.browser = SimpleNamespace(page=page)
    game.ctx = SimpleNamespace(ocr_profile=profile)
    game.checkpoint = AsyncMock()
    await game.tap(.98, .5)
    sleep.assert_any_await(hover)
    page.mouse.click.assert_awaited_once_with(108, 70, delay=mouse_delay, button="left")
    await game.tap(.99, .5, hover_settle=0, press_ms=35)
    assert [c.args for c in page.mouse.move.await_args_list] == [(108, 70), (105, 70), (109, 70)]
    page.mouse.click.assert_awaited_with(109, 70, delay=35, button="left")
    await game.press("l")
    page.keyboard.press.assert_awaited_once_with("l", delay=key_delay)
    assert page.bring_to_front.await_count == page.evaluate.await_count == 3
    assert page.mouse.click.await_count == 2


async def test_low_cpu_scroll_defaults(monkeypatch):
    sleep = AsyncMock()
    monkeypatch.setattr(visual.asyncio, "sleep", sleep)
    box = {"x": 0, "y": 0, "width": 960, "height": 540}
    page = SimpleNamespace(mouse=AsyncMock(), locator=Mock(return_value=SimpleNamespace(
        bounding_box=AsyncMock(return_value=box))))
    game = SimpleNamespace(ctx=SimpleNamespace(ocr_profile="low_cpu"), browser=SimpleNamespace(page=page),
                           checkpoint=AsyncMock())
    await visual.VisualGame.scroll(game, -240)
    assert [c.args[0] for c in sleep.await_args_list] == [.2, .12, .12, .7]
