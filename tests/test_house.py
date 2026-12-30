from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call

import pytest

from cloud_nte.game.common.visual import load_template
from cloud_nte.game.modules.daily import house
from cloud_nte.runtime.browser import TaskError


@pytest.mark.parametrize("duplicates", [False, True])
async def test_dim_room_requires_unique_furniture_shape(duplicates):
    import cv2
    import numpy as np

    from cloud_nte.game.common.visual import GameFrame, VisualGame

    path = Path(house.__file__).resolve().parents[2] / "assets" / "house_furniture.png"
    icon = cv2.convertScaleAbs(load_template(path), alpha=0.55)
    pixels = np.zeros((1080, 1920, 3), np.uint8)
    h, w = icon.shape[:2]
    for x in [868, 970] if duplicates else [868]:
        pixels[33 : 33 + h, x : x + w] = icon
    game = VisualGame.__new__(VisualGame)
    game.current = GameFrame(pixels, b"", 1920, 1080, 0)
    game.frame = AsyncMock(return_value=game.current)
    assert not await game.markers("house_furniture", (0.38, 0.01, 0.22, 0.10))
    hits = await house.furniture_icons(game)
    if duplicates:
        assert not hits
    else:
        assert len(hits) == 1
        assert hits[0].x == pytest.approx((868 + w / 2) / 1920)


@pytest.mark.parametrize("all_available", [False, True])
async def test_overview_then_cotton_then_mammon(monkeypatch, all_available):
    from cloud_nte.game.modules.daily import mammon

    monkeypatch.setattr(
        house, "open_furniture", AsyncMock(return_value={"house": "家", "remaining": 1})
    )
    monkeypatch.setattr(
        house, "pending_cotton", AsyncMock(side_effect=[] if all_available else [1])
    )
    weekly = AsyncMock(return_value={"reason": "本周已领取"})
    monkeypatch.setattr(mammon, "weekly_vault", weekly)
    button = SimpleNamespace(x=0.5, y=0.9) if all_available else None
    game = SimpleNamespace(
        click_text=AsyncMock(),
        tap=AsyncMock(),
        wait_text=AsyncMock(),
        find=AsyncMock(side_effect=[button, SimpleNamespace(text="玛门")]),
        capture_evidence=AsyncMock(),
        dismiss_reward=AsyncMock(),
    )
    result = await house.furniture(game)
    assert result.details["claimed_all"] is all_available
    assert [c.args[0] for c in game.click_text.await_args_list] == (
        ["赋能总览"] + ([] if all_available else ["棉棉", "领取"])
    )
    game.dismiss_reward.assert_awaited_once()
    weekly.assert_awaited_once()


@pytest.mark.parametrize("retry", [False, True, None])
async def test_furniture_waits_for_toolbar_and_rechecks_before_retry(monkeypatch, retry):
    location = {"house": "测试", "remaining": 1}
    monkeypatch.setattr(house, "cotton_house", AsyncMock(return_value=location))
    monkeypatch.setattr(house.asyncio, "sleep", AsyncMock())
    icon = SimpleNamespace(x=0.452, y=0.031)
    moved = SimpleNamespace(x=0.47, y=0.031)
    controls = SimpleNamespace(key_down=AsyncMock(), key_up=AsyncMock())
    timeout = TaskError("game_page_not_recognized", "面板未出现")
    game = SimpleNamespace(
        ctx=Mock(),
        browser=SimpleNamespace(input=controls),
        tap=AsyncMock(),
        click_text=AsyncMock(),
        wait_map=AsyncMock(),
        markers=AsyncMock(side_effect=[[], [], [icon], [moved] if retry else []]),
        wait_text=AsyncMock(side_effect=[None] if retry is False else [timeout, None]),
    )
    if retry is None:
        with pytest.raises(TaskError, match="面板未出现"):
            await house.open_furniture(game)
    else:
        assert await house.open_furniture(game) == location
    assert game.markers.await_count == (3 if retry is False else 4)
    assert all(c.kwargs["fresh"] for c in game.markers.await_args_list)
    click = dict(focus_game=False, hover_settle=.10, press_ms=80)
    assert game.tap.await_args_list == [call(icon.x, icon.y, **click)] + (
        [call(moved.x, moved.y, **click)] if retry else []
    )
    assert (
        controls.key_down.await_args_list
        == controls.key_up.await_args_list
        == [call("Alt")] * game.tap.await_count
    )


async def test_pending_cotton_recovers_after_three_fresh_retries(monkeypatch):
    monkeypatch.setattr(house.asyncio, "sleep", AsyncMock())
    count = SimpleNamespace(text="可领数量：2", score=.97)
    game = SimpleNamespace(texts=AsyncMock(side_effect=[[], [], [], [count]]))
    assert await house.pending_cotton(game) == 2
    assert all(c.kwargs["fresh"] for c in game.texts.await_args_list)
