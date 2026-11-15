from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from cloud_nte.browser import TaskError
from cloud_nte.game import navigation
from cloud_nte.game.visual import TextHit
from cloud_nte.routine import FarmTarget


@pytest.mark.parametrize("row_y", [0.34, 0.432, 0.45])
@pytest.mark.parametrize("amounts", [[40], [], [40, 60]])
async def test_wrapped_map_description_keeps_cost_on_its_verified_row(monkeypatch, row_y, amounts):
    heading = TextHit("收取奖励消耗", 0.99, 0.79, row_y, 0.09, 0.025)

    async def wait_text(label, *args, **kwargs):
        return heading if label == heading.text else TextHit(label, 0.99, 0.85, 0.08, 0.1, 0.02)

    async def texts(region, **kwargs):
        x, y, width, height = region
        if region == navigation.DOMAIN_PANEL:
            return [
                heading,
                TextHit("合订本", 0.99, 0.8, 0.6, 0.08, 0.02),
                *[TextHit(f"x{n}", 0.99, 0.96, row_y, 0.03, 0.024) for n in amounts],
            ]
        if y < 0.1:
            return [TextHit("胡迪尼的魔术舞台", 0.99, 0.86, 0.08, 0.15, 0.03)]
        # Cropping any part of a glyph yields no trustworthy OCR. In the live
        # 720p frame, the fixed ROI ended above the lower half of x40.
        if x <= 0.96 <= x + width and y <= row_y - 0.012 and y + height >= row_y + 0.012:
            return [TextHit(f"x{n}", 0.99, 0.96, row_y, 0.03, 0.024) for n in amounts]
        return []

    game = SimpleNamespace(
        guide=AsyncMock(),
        wait_text=AsyncMock(side_effect=wait_text),
        texts=AsyncMock(side_effect=texts),
        click_text=AsyncMock(),
        wait_map=AsyncMock(),
    )
    monkeypatch.setattr(navigation, "read_stamina", AsyncMock(return_value=(200, 360)))
    monkeypatch.setattr(navigation, "select_guide_target", AsyncMock(return_value="合订本"))
    monkeypatch.setattr(navigation, "wait_teleport", AsyncMock())
    target = FarmTarget(category="character_exp", target_name="合订本")
    if len(amounts) != 1:
        with pytest.raises(TaskError) as error:
            await navigation.goto_domain(game, target)
        assert error.value.code == "domain_cost_unreadable"
        game.click_text.assert_not_awaited()
    else:
        result = await navigation.goto_domain(game, target)
        assert result["reward_cost"] == 40 and result["stamina"] == 200
        game.click_text.assert_awaited_once_with("传送", (0.72, 0.81, 0.27, 0.13))
        game.wait_map.assert_awaited_once_with(timeout=90)


def test_panel_cost_cannot_use_other_reward_quantity_or_another_row():
    heading = TextHit("收取奖励消耗", 0.99, 0.8, 0.4, 0.1, 0.02)
    reward = TextHit("x60", 0.99, 0.96, 0.6, 0.03, 0.02)
    assert navigation.map_reward_cost([heading, reward]) is None
    cost = TextHit("X40", 0.99, 0.96, 0.4, 0.03, 0.02)
    assert navigation.map_reward_cost([heading, cost, reward]) == 40
    assert navigation.map_reward_cost([heading, heading, cost]) is None
