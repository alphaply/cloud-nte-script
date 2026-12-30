from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import cv2
import numpy as np
import pytest

from cloud_nte.game.common.visual import load_template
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
        image[664:718, 1230:1450] = load_template(fixture)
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
    game = SimpleNamespace(press=AsyncMock(), wait_map=AsyncMock(), click_text=AsyncMock(),
                           find=AsyncMock(return_value=True))
    monkeypatch.setattr(mammon, "overview_entry", AsyncMock(return_value=False))
    monkeypatch.setattr(mammon, "panel_record", AsyncMock(return_value=previous))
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


@pytest.mark.parametrize("misses", [0, 1, 2, 3])
@pytest.mark.parametrize("dim", [True, False])
async def test_overview_toggles_left_cards_only_and_clicks_matching_row(monkeypatch, misses, dim):
    button = SimpleNamespace(x=.938, y=.301)

    async def find(label, region, **kwargs):
        if label == "挑战":
            assert region[1] < button.y < region[1] + region[3]
            return button
        return label == "赋能总览"

    game = SimpleNamespace(
        ctx=Mock(), tap=AsyncMock(), wait_text=AsyncMock(), capture_evidence=AsyncMock(),
        find=find, drag=AsyncMock(), scroll=AsyncMock(), press=AsyncMock(),
    )
    reads = [None] * misses + [(.30, dim)]
    monkeypatch.setattr(mammon, "overview_button", AsyncMock(side_effect=reads))
    clicks = [(.068, .356), (.242, .356)] * min(misses + 1, 3)
    if misses == 3:
        with pytest.raises(TaskError, match="未定位"):
            await mammon.overview_entry(game)
        game.wait_text.assert_not_awaited()
    else:
        await mammon.overview_entry(game)
        clicks.append((button.x, button.y))
        game.wait_text.assert_awaited_once_with("玛门", mammon.TITLE, timeout=18)
        game.capture_evidence.assert_awaited_once_with("mammon_overview", fresh=False, required=True)
    assert [c.args for c in game.tap.await_args_list] == clicks
    assert all(not c.kwargs["focus_game"] and c.kwargs["press_ms"] == 80 for c in game.tap.await_args_list)
    game.drag.assert_not_awaited()
    game.scroll.assert_not_awaited()
    game.press.assert_not_awaited()


@pytest.mark.parametrize("case", ["late_record", "still_overview", "unknown", "disconnected"])
async def test_mammon_panel_delay_rechecks_before_any_retry(monkeypatch, case):
    async def find(label, *args, **kwargs):
        if isinstance(label, list):
            return case == "late_record"
        return label == "一键领取" and case == "still_overview"

    code = "browser_disconnected" if case == "disconnected" else "game_page_not_recognized"
    game = SimpleNamespace(
        ctx=Mock(), tap=AsyncMock(), press=AsyncMock(), find=find,
        wait_text=AsyncMock(side_effect=[TaskError(code, "未进入"), None]),
        capture_evidence=AsyncMock(), click_text=AsyncMock(), wait_map=AsyncMock(),
    )
    monkeypatch.setattr(mammon, "overview_button", AsyncMock(return_value=(.49, True)))
    monkeypatch.setattr(mammon, "challenge", AsyncMock())
    monkeypatch.setattr(mammon, "read_record", AsyncMock(return_value=56500))
    action = mammon.weekly_vault(game, object(), "维纳公寓")
    if case in ("late_record", "still_overview"):
        assert (await action)["previous"] == 56500
        game.click_text.assert_awaited_once_with("取消", mammon.CANCEL, timeout=5)
        mammon.read_record.assert_awaited_once()
    else:
        with pytest.raises(TaskError) as exc:
            await action
        assert exc.value.code == ("mammon_panel_unknown" if case == "unknown" else code)
        game.click_text.assert_not_awaited()
        mammon.read_record.assert_not_awaited()
    assert [c.args for c in game.tap.await_args_list] == [
        (.068, .356), (.242, .356), (.937, .49)
    ] * (2 if case == "still_overview" else 1)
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


@pytest.mark.parametrize("entered", [False, True])
async def test_challenge_requires_current_counter_and_tolerates_late_weekly_label(monkeypatch, entered):
    game = SimpleNamespace(
        ctx=SimpleNamespace(combat_party=("角色",), log=lambda _: None),
        click_text=AsyncMock(),
        wait_text=AsyncMock(),
        find=AsyncMock(return_value=None),
        capture_evidence=AsyncMock(),
        browser=SimpleNamespace(input=SimpleNamespace(hold=AsyncMock())),
    )
    monkeypatch.setattr(mammon, "read_record", AsyncMock(return_value=0))
    monkeypatch.setattr(mammon, "fight_vault", AsyncMock(return_value={"cleared": True}))
    if entered:
        assert (await mammon.challenge(game, object()))["cleared"]
        game.browser.input.hold.assert_awaited_once_with("w", 2.35)
        region = game.find.await_args.args[1]
        assert region[1] < 429 / 1080 < region[1] + region[3]
    else:
        game.wait_text.side_effect = TaskError("game_page_not_recognized", "未进入宝库")
        with pytest.raises(TaskError, match="未进入宝库"):
            await mammon.challenge(game, object())
        game.browser.input.hold.assert_not_awaited()
        mammon.fight_vault.assert_not_awaited()
    game.click_text.assert_awaited_once()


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


@pytest.mark.parametrize("panel", [True, False])
async def test_diagnostic_only_reads_record_and_never_walks_or_claims(monkeypatch, panel):
    from cloud_nte.game.inspection.actions import mammon_probe

    monkeypatch.setattr("importlib.reload", lambda module: module)
    monkeypatch.setattr(mammon, "overview_entry", AsyncMock())
    monkeypatch.setattr(mammon, "panel_record", AsyncMock(return_value=0))
    monkeypatch.setattr(mammon, "challenge", AsyncMock())
    game = SimpleNamespace(find=AsyncMock(side_effect=[panel, False]), wait_text=AsyncMock(),
                           click_text=AsyncMock(), press=AsyncMock(), scroll=AsyncMock())
    assert await mammon_probe(game, {}) == {"record": 0, "submitted": False}
    if panel:
        game.click_text.assert_not_awaited()
        mammon.overview_entry.assert_not_awaited()
    else:
        assert [c.args[0] for c in game.click_text.await_args_list] == ["赋能总览"]
        mammon.overview_entry.assert_awaited_once_with(game)
    game.press.assert_not_awaited()
    game.scroll.assert_not_awaited()
    mammon.challenge.assert_not_awaited()
