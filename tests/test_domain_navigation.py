from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from cloud_nte.game.common import navigation
from cloud_nte.game.common.visual import TextHit
from cloud_nte.planning.routine import FarmTarget
from cloud_nte.runtime.browser import TaskError
from cloud_nte.runtime.vision import Vision


async def test_stamina_read_waits_for_the_resource_bar(panel_clock):
    balance = TextHit("70/360", .99, .81, .05, .08, .03)
    game = SimpleNamespace(texts=AsyncMock(side_effect=[[], [balance]]))
    assert await navigation.read_stamina(game) == (70, 360)
    assert game.texts.await_count == 2
    assert all(call.kwargs["fresh"] for call in game.texts.await_args_list)


async def test_obscured_counter_never_becomes_a_balance_or_a_missing_asset(panel_clock):
    partial = TextHit("64(", .99, .79, .05, .03, .03)
    game = SimpleNamespace(texts=AsyncMock(return_value=[partial]))
    with pytest.raises(TaskError) as caught:
        await navigation.read_stamina(game)
    assert caught.value.code == "stamina_unreadable"
    assert game.texts.await_count == 3
    assert all(call.kwargs["fresh"] for call in game.texts.await_args_list)


@pytest.mark.parametrize("row_y", [0.34, 0.432, 0.45])
@pytest.mark.parametrize("amounts", [[40], [], [40, 60]])
async def test_wrapped_map_description_keeps_cost_on_its_verified_row(monkeypatch, row_y, amounts):
    heading = TextHit("收取奖励消耗", 0.99, 0.79, row_y, 0.09, 0.025)

    async def wait_text(label, *args, **kwargs):
        return heading if label == heading.text else TextHit(label, 0.99, 0.85, 0.08, 0.1, 0.02)

    async def texts(region, **kwargs):
        x, y, width, height = region
        if region == (0.85, 0.225, 0.14, 0.58):
            return [TextHit("前往", .99, .93, .4, .04, .03)]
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
        tap=AsyncMock(),
        scroll=AsyncMock(),
    )
    monkeypatch.setattr(navigation, "read_stamina", AsyncMock(return_value=(200, 360)))
    target = FarmTarget(category="character_exp", target_name="合订本")
    result = await navigation.goto_domain(game, target)
    assert result["reward_cost"] == 40 and result["stamina"] == 200
    game.click_text.assert_awaited_with("传送", (0.72, 0.81, 0.27, 0.13))
    game.wait_map.assert_awaited_once_with(timeout=90)


def test_panel_cost_cannot_use_other_reward_quantity_or_another_row():
    heading = TextHit("收取奖励消耗", 0.99, 0.8, 0.4, 0.1, 0.02)
    reward = TextHit("x60", 0.99, 0.96, 0.6, 0.03, 0.02)
    assert navigation.map_reward_cost([heading, reward]) is None
    cost = TextHit("X40", 0.99, 0.96, 0.4, 0.03, 0.02)
    assert navigation.map_reward_cost([heading, cost, reward]) == 40
    assert navigation.map_reward_cost([heading, heading, cost]) is None


@pytest.mark.parametrize("saved_name", ["兔子洞·钟表把戏", "钟表把戏"])
async def test_saved_console_alias_keeps_target_for_selection_after_entering_shared_portal(
    monkeypatch, saved_name
):
    async def texts(region, **kwargs):
        if region == (0.415, 0.25, 0.19, 0.54):
            return [TextHit("钟表把戏", 0.99, 0.5, 0.4, 0.09, 0.03)]
        if region == (0.85, 0.225, 0.14, 0.58):
            return [TextHit("前往", .99, .93, .6, .04, .03), TextHit("前往", .99, .93, .4, .04, .03)]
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
    teleport.assert_not_awaited()
    game.wait_text.assert_awaited_once_with("兔子洞", (0.79, 0.065, 0.2, 0.06))
    game.tap.assert_awaited_once_with(0.93, 0.4, settle=1)


@pytest.fixture
def panel_clock(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(navigation, "time", SimpleNamespace(monotonic=lambda: now[0]))

    async def sleep(seconds):
        now[0] += seconds

    monkeypatch.setattr(navigation.asyncio, "sleep", sleep)
    return now


def panel_hits(names, *, title="胡迪尼的魔术舞台", cost=True, locked=False):
    hits = [
        TextHit(title, 0.99, 0.88, 0.09, 0.18, 0.03),
        TextHit("异象界域", 0.99, 0.84, 0.15, 0.1, 0.025),
        TextHit("概率获得", 0.99, 0.78, 0.51, 0.08, 0.025),
        TextHit("传送", 0.99, 0.86, 0.89, 0.07, 0.025),
        *[
            TextHit(name, 0.99, 0.79, 0.58 + index * 0.13, 0.1, 0.03)
            for index, name in enumerate(names)
        ],
    ]
    if cost:
        hits += [
            TextHit("收取奖励消耗", 0.99, 0.79, 0.435, 0.09, 0.025),
            TextHit("x40", 0.99, 0.96, 0.435, 0.03, 0.025),
        ]
    if locked:
        hits.append(TextHit("传送点尚未解锁", 0.99, 0.85, 0.83, 0.15, 0.03))
    return hits


async def test_hidden_coin_target_scrolls_only_detail_list_and_keeps_same_panel_cost(
    monkeypatch, panel_clock
):
    index = [0]
    frames = [panel_hits(["合订本", "万花筒"]), panel_hits(["硬币记"], cost=False)]

    async def scroll(amount, *, x, y, settle, hover_settle, notch_interval):
        assert amount == 120 and 0.72 < x < 0.99 and 0.5 < y < 0.84
        index[0] += 1
        panel_clock[0] += settle + hover_settle + notch_interval

    game = SimpleNamespace(
        guide=AsyncMock(),
        texts=AsyncMock(side_effect=lambda *a, **kw: frames[index[0]]),
        scroll=AsyncMock(side_effect=scroll),
        click_text=AsyncMock(),
        wait_map=AsyncMock(),
        wait_text=AsyncMock(side_effect=AssertionError("must not wait for the scrolled-away cost")),
    )
    info = {}
    hit = await navigation.wait_teleport(game, "硬币记", panel_evidence=info)
    assert hit.text == "传送"
    assert info["target_name"] == "硬币记" and info["reward_cost"] == 40
    assert info["arena_name"] == "胡迪尼的魔术舞台"
    game.scroll.assert_awaited_once_with(
        120,
        x=0.9,
        y=0.72,
        settle=0.35,
        hover_settle=1.0,
        notch_interval=1.0,
    )


async def test_wrong_target_remains_unconfirmed_after_bounded_panel_scroll(panel_clock):
    game = SimpleNamespace(
        texts=AsyncMock(return_value=panel_hits(["合订本", "硬币记·特别版"])),
        scroll=AsyncMock(),
    )
    with pytest.raises(TaskError) as failure:
        await navigation.wait_teleport(game, "硬币记", timeout=2)
    assert failure.value.code == "domain_navigation_unconfirmed"
    assert game.scroll.await_count == 4
    assert panel_clock[0] <= 18


async def test_map_without_verified_reward_panel_must_never_scroll(panel_clock):
    game = SimpleNamespace(
        texts=AsyncMock(return_value=[TextHit("海特洛", 0.99, 0.85, 0.09, 0.1, 0.03)]),
        scroll=AsyncMock(),
    )
    with pytest.raises(TaskError):
        await navigation.wait_teleport(game, "硬币记", timeout=1)
    game.scroll.assert_not_awaited()


async def test_panel_change_cannot_reuse_previous_reward_cost(panel_clock):
    game = SimpleNamespace(
        texts=AsyncMock(
            side_effect=[
                panel_hits(["合订本"]),
                panel_hits(["硬币记"], title="另一处地图面板", cost=False),
            ]
        ),
        scroll=AsyncMock(),
    )
    evidence = {}
    with pytest.raises(TaskError) as failure:
        await navigation.wait_teleport(game, "硬币记", panel_evidence=evidence)
    assert failure.value.code == "domain_panel_changed" and evidence == {}


async def test_scrolled_target_still_checks_explicit_lock_before_teleport(panel_clock):
    frames = [panel_hits(["合订本"]), panel_hits(["硬币记"], cost=False, locked=True)]
    game = SimpleNamespace(
        texts=AsyncMock(
            side_effect=lambda *a, **kw: frames.pop(0) if len(frames) > 1 else frames[0]
        ),
        scroll=AsyncMock(),
        capture_evidence=AsyncMock(),
    )
    with pytest.raises(TaskError) as failure:
        await navigation.wait_teleport(game, "硬币记")
    assert failure.value.code == "domain_locked"
    game.scroll.assert_awaited_once()


async def test_real_three_notch_panel_replay_confirms_coin_cost_and_unchanged_title(panel_clock):
    """Run actual OCR on our before/after cloud captures, not synthetic names."""
    import cv2

    runtime = Path(__file__).parents[1] / ".runtime"
    if not (runtime / "ocr-config.yaml").exists():
        pytest.skip("Local OCR runtime is not installed")
    vision = Vision(runtime)
    observed = {}
    for name in ("top", "one_notch", "three_notches"):
        pixels = cv2.imread(
            str(Path(__file__).parent / "fixtures" / "domain_panel" / f"coins_{name}.png")
        )
        recognized = vision.text(pixels)
        observed[name] = [
            TextHit(
                text,
                score,
                (sum(p[0] for p in box) / len(box) + 1382) / 1920,
                (sum(p[1] for p in box) / len(box) + 43) / 1080,
                (max(p[0] for p in box) - min(p[0] for p in box)) / 1920,
                (max(p[1] for p in box) - min(p[1] for p in box)) / 1080,
            )
            for text, score, box in zip(
                recognized["texts"], recognized["scores"], recognized["boxes"]
            )
        ]
    assert not any(h.text == "硬币记" and h.score >= 0.85 for h in observed["top"])
    assert any(h.text == "硬币记" and h.score >= 0.85 for h in observed["three_notches"])
    assert navigation.map_reward_cost(observed["top"]) == 40
    assert navigation.map_reward_cost(observed["three_notches"]) == 40
    # We have actual 0/1/3-notch frames. Repeat the first moved frame for one
    # pending cloud response; a wheel count alone must never confirm the target.
    frames = [
        observed["top"],
        observed["one_notch"],
        observed["one_notch"],
        observed["three_notches"],
    ]
    index = [0]

    async def scroll(amount, **kwargs):
        assert amount == 120 and kwargs["hover_settle"] == kwargs["notch_interval"] == 1
        index[0] += 1
        panel_clock[0] += 2.35

    async def texts(*args, **kwargs):
        assert kwargs["fresh"]
        panel_clock[0] += 0.8
        return frames[index[0]]

    game = SimpleNamespace(texts=texts, scroll=AsyncMock(side_effect=scroll))
    evidence = {}
    button = await navigation.wait_teleport(game, "硬币记", panel_evidence=evidence)
    assert button.text == "传送" and game.scroll.await_count == 3
    assert evidence == {
        "target_name": "硬币记",
        "arena_name": "胡迪尼的魔术舞台",
        "reward_cost": 40,
        "scrolls": 3,
    }
    assert 8 < panel_clock[0] <= 18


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
