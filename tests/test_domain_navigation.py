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


@pytest.mark.parametrize("saved_name", ["兔子洞·钟表把戏", "钟表把戏"])
async def test_saved_console_alias_selects_actual_row_and_preserves_map_arena(
    monkeypatch, saved_name
):
    async def texts(region, **kwargs):
        if region == (0.415, 0.25, 0.19, 0.54):
            return [TextHit("钟表把戏", 0.99, 0.5, 0.4, 0.09, 0.03)]
        if region == (0.86, 0.25, 0.13, 0.54):
            return [TextHit("前往", 0.99, 0.93, 0.4, 0.04, 0.03)]
        if region == (0.8, 0.065, 0.18, 0.05):
            return [TextHit("兔子洞", 0.99, 0.86, 0.08, 0.1, 0.03)]
        if region == navigation.DOMAIN_PANEL:
            return [
                TextHit("钟表把戏", 0.99, 0.8, 0.6, 0.09, 0.03),
                TextHit("收取奖励消耗", 0.99, 0.79, 0.4, 0.09, 0.025),
                TextHit("x40", 0.99, 0.96, 0.4, 0.03, 0.025),
            ]
        return []

    game = SimpleNamespace(
        guide=AsyncMock(),
        texts=AsyncMock(side_effect=texts),
        wait_text=AsyncMock(),
        click_text=AsyncMock(),
        scroll=AsyncMock(),
        tap=AsyncMock(),
        wait_map=AsyncMock(),
    )
    monkeypatch.setattr(navigation, "read_stamina", AsyncMock(return_value=(200, 360)))
    teleport = AsyncMock()
    monkeypatch.setattr(navigation, "wait_teleport", teleport)
    saved = FarmTarget(category="console", target_name=saved_name)
    info = await navigation.goto_domain(game, saved)
    assert info["target_name"] == "钟表把戏"
    assert info["arena_name"] == "兔子洞" and info["reward_cost"] == 40
    assert saved.target_name == saved_name
    teleport.assert_awaited_once_with(game, "钟表把戏")
    game.tap.assert_awaited_once_with(0.93, 0.4, settle=1.5)


async def test_real_middle_dot_target_name_is_not_rewritten():
    async def texts(region, **kwargs):
        if region[0] == 0.415:
            return [TextHit("新目标·二阶段", 0.99, 0.5, 0.4, 0.12, 0.03)]
        return [TextHit("前往", 0.99, 0.93, 0.4, 0.04, 0.03)]

    game = SimpleNamespace(texts=texts, click_text=AsyncMock(), scroll=AsyncMock(), tap=AsyncMock())
    assert (
        await navigation.select_guide_target(
            game, FarmTarget(category="console", target_name="新目标·二阶段")
        )
        == "新目标·二阶段"
    )
    game.tap.assert_awaited_once_with(0.93, 0.4, settle=1.5)
