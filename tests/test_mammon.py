from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import cv2
import numpy as np
import pytest

from cloud_nte.game.modules.daily import mammon
from cloud_nte.runtime.browser import TaskError


@pytest.mark.parametrize("scale", [1, 2 / 3])
@pytest.mark.parametrize("name", ["enter", "done", "blank", "prefix"])
def test_single_zero_is_not_an_empty_crop_or_a_suffix(name, scale):
    image = np.zeros((1080, 1920, 3), np.uint8)
    if name != "blank":
        fixture = (
            Path(__file__).parent
            / "fixtures"
            / f"mammon_{'done' if name == 'done' else 'enter'}.png"
        )
        image[664:718, 1230:1450] = cv2.imread(str(fixture))
    if name == "prefix":
        image[675:700, 1380:1390] = 30
    frame = SimpleNamespace(pixels=cv2.resize(image, None, fx=scale, fy=scale))
    assert bool(mammon.single_zero(frame)) == (name == "enter")


def test_reward_requires_matching_new_reward_and_run_amount():
    def hit(text, x=0, y=0):
        return SimpleNamespace(text=text, score=0.99, x=x, y=y)

    rows = [hit("新奖励"), hit("本次夺金记录"), hit("56,500", 0.5, 0.508)]
    assert not mammon.reward_amount(rows)
    assert not mammon.reward_amount([*rows, hit("5650", 0.67, 0.61)])
    assert mammon.reward_amount([*rows, hit("56500", 0.67, 0.61)]) == 56500


@pytest.mark.parametrize("previous", [56500, 0])
async def test_weekly_record_guards_challenge_and_collection(monkeypatch, previous):
    game = SimpleNamespace(press=AsyncMock(), wait_map=AsyncMock(), click_text=AsyncMock())
    monkeypatch.setattr(mammon, "overview_entry", AsyncMock(return_value=False))
    monkeypatch.setattr(mammon, "inspect_entry", AsyncMock(return_value=previous))
    monkeypatch.setattr(mammon, "challenge", AsyncMock(return_value={"cleared": True}))
    monkeypatch.setattr(mammon, "collect", AsyncMock(return_value={"claimed": 56500}))
    result = await mammon.weekly_vault(game, object(), "维纳公寓")
    assert result["previous"] == previous
    if previous:
        game.click_text.assert_awaited_once_with("取消", mammon.CANCEL, timeout=5)
        mammon.challenge.assert_not_awaited()
        mammon.collect.assert_not_awaited()
    else:
        assert result["claimed"] == 56500
        mammon.challenge.assert_awaited_once()
        mammon.collect.assert_awaited_once()


@pytest.mark.parametrize("label", ["挑战", "领取", "前往修理"])
async def test_overview_uses_only_mammon_row(label):
    frame = SimpleNamespace(pixels=np.zeros((1080, 1920, 3), np.uint8))
    frame.pixels[518:545, 1772:1826] = (34, 74, 94)
    game = SimpleNamespace(
        current=frame,
        find=AsyncMock(return_value=SimpleNamespace(y=531 / 1080)),
        vision=SimpleNamespace(text_line=Mock(return_value=(label, 0.99))),
    )
    button = await mammon.overview_button(game)
    assert button == ((531 / 1080, True) if label == "挑战" else None)
    assert np.all(game.vision.text_line.call_args.args[0][:, :, 2] == 94)


@pytest.mark.parametrize("drags", [0, 1, 2, None])
async def test_overview_selects_tile_then_drags_list_only_if_needed(monkeypatch, drags):
    tile = SimpleNamespace(x=0.24, y=0.36)
    game = SimpleNamespace(
        ctx=Mock(),
        tap=AsyncMock(),
        click_text=AsyncMock(),
        wait_text=AsyncMock(),
        capture_evidence=AsyncMock(),
        find=AsyncMock(side_effect=[tile, True, True]),
        drag=AsyncMock(),
    )
    reads = [None] * 4 if drags is None else [None] * (1 + drags) + [(0.49, True)]
    monkeypatch.setattr(mammon, "overview_button", AsyncMock(side_effect=reads))
    if drags is None:
        with pytest.raises(TaskError, match="未定位"):
            await mammon.overview_entry(game)
        game.tap.assert_awaited_once()
        game.wait_text.assert_not_awaited()
    else:
        assert await mammon.overview_entry(game)
        assert game.tap.await_count == 2
        game.tap.assert_awaited_with(0.937, 0.49)
    assert game.tap.await_args_list[0].args == (tile.x, tile.y - 0.075)
    assert game.drag.await_count == (2 if drags is None else drags)


@pytest.mark.parametrize("case", ["direct", "dim", "changed", "bright", "unreadable"])
async def test_overview_once_and_walk_only_after_confirmed_disabled(monkeypatch, case):
    dim = case != "bright"
    button = (0.49, dim)
    timeout = TaskError("game_page_not_recognized", "未进入")
    game = SimpleNamespace(
        ctx=Mock(),
        tap=AsyncMock(),
        press=AsyncMock(),
        wait_map=AsyncMock(),
        click_text=AsyncMock(),
        wait_text=AsyncMock(side_effect=None if case in ("direct", "unreadable") else timeout),
        capture_evidence=AsyncMock(),
        find=AsyncMock(return_value=True),
    )
    monkeypatch.setattr(
        mammon,
        "overview_button",
        AsyncMock(side_effect=[button, button, None if case == "changed" else button]),
    )
    monkeypatch.setattr(mammon, "inspect_entry", AsyncMock(return_value=56500))
    monkeypatch.setattr(mammon, "challenge", AsyncMock())
    record = AsyncMock(return_value=56500)
    if case == "unreadable":
        record.side_effect = TaskError("mammon_record_unreadable", "未读清")
    monkeypatch.setattr(mammon, "read_record", record)
    action = mammon.weekly_vault(game, object(), "维纳公寓")
    if case in ("direct", "dim"):
        assert (await action)["previous"] == 56500
        game.click_text.assert_awaited_once_with("取消", mammon.CANCEL, timeout=5)
    else:
        with pytest.raises(TaskError):
            await action
        game.press.assert_not_awaited()
        game.click_text.assert_not_awaited()
    game.tap.assert_awaited_once_with(0.937, 0.49)
    assert mammon.inspect_entry.await_count == int(case == "dim")
    assert record.await_count == int(case in ("direct", "unreadable"))
    mammon.challenge.assert_not_awaited()


async def test_unknown_or_changed_weekly_record_never_starts(monkeypatch):
    game = SimpleNamespace(
        ctx=SimpleNamespace(combat_party=("角色",)),
        click_text=AsyncMock(),
        find=AsyncMock(return_value=True),
        texts=AsyncMock(return_value=[]),
        current=None,
    )
    monkeypatch.setattr(mammon, "single_zero", lambda _: False)
    with pytest.raises(TaskError, match="未读清"):
        await mammon.challenge(game, object())
    monkeypatch.setattr(mammon, "read_record", AsyncMock(return_value=56500))
    with pytest.raises(TaskError, match="已变化"):
        await mammon.challenge(game, object())
    game.click_text.assert_not_awaited()


@pytest.mark.parametrize("paid", [False, True])
async def test_daily_empty_still_checks_weekly_from_overview(monkeypatch, paid):
    from cloud_nte.game.common.results import skip
    from cloud_nte.game.modules.daily import house

    location = {"house": "维纳公寓", "remaining": 0}
    game = SimpleNamespace(find=AsyncMock(side_effect=[None, SimpleNamespace(text="玛门")]))
    monkeypatch.setattr(house, "open_furniture", AsyncMock(return_value=location))
    monkeypatch.setattr(
        house, "collect_daily", AsyncMock(return_value=skip("今日已领", verified=True, **location))
    )
    vault = {"previous": 0, "claimed": 56500} if paid else {"previous": 56500, "reason": "已有记录"}
    monkeypatch.setattr(mammon, "weekly_vault", AsyncMock(return_value=vault))
    config = object()
    result = await house.furniture(game, config)
    mammon.weekly_vault.assert_awaited_once_with(game, config, "维纳公寓")
    assert result.details["mammon"] == vault
    assert result.status == ("succeeded" if paid else "skipped")
    assert ("56,500 方斯" if paid else "已有记录") in result.message


async def test_challenge_waits_for_both_arena_counters_before_walking(monkeypatch):
    game = SimpleNamespace(
        ctx=SimpleNamespace(combat_party=("角色",), log=lambda _: None),
        click_text=AsyncMock(),
        wait_text=AsyncMock(),
        find=AsyncMock(return_value=None),
        browser=SimpleNamespace(input=SimpleNamespace(hold=AsyncMock())),
    )
    monkeypatch.setattr(mammon, "read_record", AsyncMock(return_value=0))
    with pytest.raises(TaskError, match="两项夺金记录"):
        await mammon.challenge(game, object())
    game.click_text.assert_awaited_once()
    game.browser.input.hold.assert_not_awaited()


@pytest.mark.parametrize(
    "prompt,cleared,submitted",
    [("领取纪念品", True, True), ("领取纪念品", False, False), ("进入贪世宝库", True, False)],
)
async def test_receipt_interaction_once_only_after_clear(monkeypatch, prompt, cleared, submitted):
    from cloud_nte.game.modules.stamina import reward_navigation

    game = SimpleNamespace(
        press=AsyncMock(), wait_text=AsyncMock(), find=AsyncMock(return_value=cleared)
    )
    monkeypatch.setattr(reward_navigation, "approach_treasure", AsyncMock())
    monkeypatch.setattr(
        reward_navigation, "confirm_prompt", AsyncMock(return_value=SimpleNamespace(text=prompt))
    )
    monkeypatch.setattr(
        mammon, "settle", AsyncMock(side_effect=TaskError("mammon_payment_unknown", "无法核实"))
    )
    with pytest.raises(TaskError) as exc:
        await mammon.collect(game)
    if submitted:
        assert exc.value.code == "mammon_payment_unknown"
        game.press.assert_awaited_once_with("f")
    else:
        assert exc.value.code == "mammon_reward_unknown"
        game.press.assert_not_awaited()


@pytest.mark.parametrize("visible", ["开关", "其他"])
async def test_room_alignment_only_corrects_at_tv_and_never_uses_wrong_prompt(monkeypatch, visible):
    first = [SimpleNamespace(text=visible, score=0.97, y=0.52)]
    vault = [SimpleNamespace(text="进入贪世宝库", score=0.96, y=0.57)]
    move = AsyncMock()
    game = SimpleNamespace(
        browser=SimpleNamespace(input=SimpleNamespace(hold=move)),
        texts=AsyncMock(side_effect=[first, vault]),
        press=AsyncMock(),
        current=None,
        wait_text=AsyncMock(),
    )
    monkeypatch.setattr(mammon, "highlighted", lambda frame, y: True)
    monkeypatch.setattr(mammon, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    if visible == "开关":
        await mammon.room_entry(game, walk=True)
        assert [c.args[0] for c in move.await_args_list] == ["w", "a", "s"]
        game.press.assert_awaited_once_with("f")
        game.wait_text.assert_awaited_once_with("玛门", mammon.TITLE, timeout=6)
    else:
        with pytest.raises(TaskError, match="进入贪世宝库"):
            await mammon.room_entry(game, walk=True)
        game.press.assert_not_awaited()
        assert [c.args[0] for c in move.await_args_list] == ["w", "a"]


@pytest.mark.parametrize("case", ["chair", "blocked", "stationary"])
async def test_chair_detour_once_before_tv_alignment(monkeypatch, case):
    switch = SimpleNamespace(text="开关", score=0.97, x=0.65, y=0.52)
    vault = SimpleNamespace(text="进入贪世宝库", score=0.97, x=0.68, y=0.577)
    reads = [[], [switch], [switch, vault], [vault]] if case == "chair" else [[], []]
    move = AsyncMock()
    game = SimpleNamespace(
        browser=SimpleNamespace(input=SimpleNamespace(hold=move)),
        ctx=Mock(),
        texts=AsyncMock(side_effect=reads),
        press=AsyncMock(),
        scroll=AsyncMock(),
        current=None,
        wait_text=AsyncMock(),
    )
    monkeypatch.setattr(
        mammon, "highlighted", lambda _, y: y == reads[game.texts.await_count - 1][0].y
    )
    monkeypatch.setattr(mammon, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    action = mammon.room_entry(game, walk=case != "stationary")
    if case == "chair":
        await action
        assert [c.args[0] for c in move.await_args_list] == ["w", "a", "w", "a", "s"]
        game.scroll.assert_awaited_once_with(120, x=0.5, y=0.5)
        game.press.assert_awaited_once_with("f")
        game.wait_text.assert_awaited_once_with("玛门", mammon.TITLE, timeout=6)
    else:
        with pytest.raises(TaskError, match="进入贪世宝库"):
            await action
        assert move.await_count == (0 if case == "stationary" else 4)
        game.press.assert_not_awaited()
