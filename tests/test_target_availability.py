from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from cloud_nte.game import runner
from cloud_nte.game.common import navigation
from cloud_nte.game.common.results import complete
from cloud_nte.game.common.visual import TextHit
from cloud_nte.game.modules.stamina import cultivation, farming, weekly
from cloud_nte.game.modules.stamina.availability import can_skip
from cloud_nte.game.modules.stamina.cultivation import CultivationRead
from cloud_nte.planning.routine import FarmTarget, RoutineConfig
from cloud_nte.runtime.browser import TaskError


def hit(text, y=0.88, score=0.99):
    return TextHit(text, score, 0.87, y, 0.1, 0.025)


@pytest.fixture
def game(mock_opening_heal):
    return SimpleNamespace(
        ensure_map=AsyncMock(),
        capture_evidence=AsyncMock(),
        ctx=SimpleNamespace(log=Mock(), emit=Mock()),
    )


@pytest.fixture
def clock(monkeypatch):
    state = SimpleNamespace(now=0.0)

    async def sleep(seconds):
        state.now += seconds

    monkeypatch.setattr(navigation, "time", SimpleNamespace(monotonic=lambda: state.now))
    monkeypatch.setattr(weekly, "time", SimpleNamespace(monotonic=lambda: state.now))
    monkeypatch.setattr(navigation.asyncio, "sleep", sleep)
    return state


async def test_named_panel_lock_requires_two_frames_and_prevents_teleport(game, clock):
    game.texts = AsyncMock(
        return_value=[hit("贵腐巢母", 0.1), hit("传送点尚未解锁"), hit("传送", 0.9)]
    )
    with pytest.raises(TaskError) as failure:
        await navigation.wait_teleport(game, "贵腐巢母")
    assert failure.value.code == "domain_locked" and can_skip(failure.value)
    assert game.texts.await_count == 2
    game.capture_evidence.assert_awaited_once()


@pytest.mark.parametrize(
    "case", ["low_confidence", "wrong_target", "missing_button", "one_bad_frame"]
)
async def test_uncertain_navigation_is_bounded_but_cannot_trigger_fallback(game, clock, case):
    named = [hit("其他副本" if case == "wrong_target" else "贵腐巢母", 0.1)]
    locked = hit("尚未解锁", score=0.4 if case == "low_confidence" else 0.99)
    frames = [named + [locked], named] if case == "one_bad_frame" else None

    async def texts(*args, **kwargs):
        if frames:
            return frames.pop(0) if len(frames) > 1 else frames[0]
        return named + ([] if case == "missing_button" else [locked])

    game.texts = AsyncMock(side_effect=texts)
    with pytest.raises(TaskError) as failure:
        await navigation.wait_teleport(game, "贵腐巢母", timeout=2)
    assert failure.value.code == "domain_navigation_unconfirmed"
    assert not can_skip(failure.value) and clock.now == 2


async def test_lock_text_from_description_above_action_area_does_not_block_teleport(game, clock):
    game.texts = AsyncMock(
        return_value=[hit("贵腐巢母", 0.1), hit("未解锁的奖励", 0.3), hit("传送")]
    )
    assert (await navigation.wait_teleport(game, "贵腐巢母")).text == "传送"
    game.capture_evidence.assert_not_awaited()


async def test_locked_guide_row_without_go_button_is_not_misreported_as_missing(game, clock):
    game.click_text, game.scroll, game.tap = AsyncMock(), AsyncMock(), AsyncMock()
    game.find = AsyncMock(return_value=hit("异象巡礼", 0.76))
    game.texts = AsyncMock(
        side_effect=lambda region, **kw: (
            [hit("贵腐巢母", 0.4)] if region[0] == 0.415 else [hit("未解锁", 0.41)]
        )
    )
    with pytest.raises(TaskError) as failure:
        await navigation.select_guide_target(
            game, FarmTarget(category="weekly", target_name="贵腐巢母")
        )
    assert can_skip(failure.value)
    game.click_text.assert_not_awaited()
    game.tap.assert_not_awaited()
    assert game.scroll.await_count == 1


def setup_rounds(monkeypatch, locked=("锁定副本",), error=None):
    attempts = []

    async def attempt(game, target, config, ledger, remaining=None):
        attempts.append(target.target_name)
        if target.target_name in locked:
            raise error or TaskError(
                "domain_locked", "传送点未解锁", details={"safe_to_skip": True}
            )
        cost = 60 if target.category == "weekly" else 40
        before = 360 - ledger.spent
        if not ledger.affordable(before, cost):
            return None
        ledger.confirm(before, before - cost, cost, reward_seen=True)
        receipt = {
            "target_name": target.target_name,
            "cost": cost,
            "before": before,
            "after": before - cost,
            "reward_verified": True,
        }
        if remaining is not None:
            ledger.weekly_claims += 1
            receipt["remaining"] = remaining - 1
        ledger.receipts.append(receipt)
        return receipt

    monkeypatch.setattr(farming, "domain_round", attempt)
    monkeypatch.setattr(farming, "weekly_round", attempt)
    monkeypatch.setattr(weekly, "weekly_round", attempt)
    monkeypatch.setattr(farming, "read_allowance", AsyncMock(return_value=3))
    monkeypatch.setattr(weekly, "read_allowance", AsyncMock(return_value=3))
    return attempts


def target(name, **kwargs):
    return FarmTarget(category="ability", target_name=name, **kwargs)


async def test_locked_target_only_tried_once_and_next_configured_target_runs(game, monkeypatch):
    attempts = setup_rounds(monkeypatch)
    config = RoutineConfig(
        prefer_game_cultivation=False,
        default_targets=[target("锁定副本"), target("可用副本"), target("锁定副本")],
        use_weekday_plan=True,
    )
    result = await farming.stamina(game, config)
    assert attempts == ["锁定副本", "可用副本"]
    assert result.status == "succeeded" and result.details["stamina_spent"] == 40
    assert len(result.details["unavailable_targets"]) == 1
    assert not result.details["fallbacks"]


@pytest.mark.parametrize(
    "policy,expected",
    [("configured_fallback", ["锁定副本"]), ("skip", ["锁定副本"])],
)
async def test_cultivation_unavailable_fallback_respects_policy_and_shared_budget(
    game, monkeypatch, policy, expected
):
    attempts = setup_rounds(monkeypatch)
    monkeypatch.setattr(
        farming,
        "read_cultivation",
        AsyncMock(return_value=CultivationRead("configured", [target("锁定副本")])),
    )
    config = RoutineConfig(
        unavailable_target_policy=policy,
        default_targets=[target("备用副本", runs=8)],
        stamina_budget=80,
    )
    result = await farming.stamina(game, config)
    assert attempts == expected
    assert result.details["stamina_spent"] == 0
    assert not result.details["fallbacks"]


async def test_weekday_rest_day_stops_fallback_to_default(game, monkeypatch):
    attempts = setup_rounds(monkeypatch)
    monkeypatch.setattr(
        farming,
        "read_cultivation",
        AsyncMock(return_value=CultivationRead("configured", [target("锁定副本")])),
    )
    config = RoutineConfig(
        use_weekday_plan=True,
        weekday_targets={day: [] for day in range(1, 8)},
        default_targets=[target("备用副本")],
    )
    result = await farming.stamina(game, config)
    assert attempts == []
    assert result.status == "skipped" and result.details["plan"]["source"] == "weekday"


async def test_weekday_all_locked_can_fall_back_without_repeating_same_target(game, monkeypatch):
    attempts = setup_rounds(monkeypatch)
    config = RoutineConfig(
        prefer_game_cultivation=False,
        use_weekday_plan=True,
        weekday_targets={day: [target("锁定副本")] for day in range(1, 8)},
        default_targets=[target("锁定副本"), target("备用副本")],
    )
    result = await farming.stamina(game, config)
    assert attempts == ["锁定副本", "备用副本"]
    assert result.details["fallbacks"][0]["from"] == "weekday"


@pytest.mark.parametrize(
    "code",
    [
        "domain_navigation_unconfirmed",
        "cultivation_unreadable",
        "reward_debit_unconfirmed",
        "video_stalled",
    ],
)
async def test_unknown_or_financial_result_never_runs_alternative_materials(
    game, monkeypatch, code
):
    attempts = setup_rounds(monkeypatch, error=TaskError(code, "不确定"))
    config = RoutineConfig(
        prefer_game_cultivation=False, default_targets=[target("锁定副本"), target("备用副本")]
    )
    with pytest.raises(TaskError) as failure:
        await farming.stamina(game, config)
    assert failure.value.code == code and attempts == ["锁定副本"]
    game.ensure_map.assert_not_awaited()


async def test_failed_return_to_world_prevents_fallback(game, monkeypatch):
    attempts = setup_rounds(monkeypatch)
    game.ensure_map.side_effect = TaskError("map_not_ready", "未返回")
    config = RoutineConfig(
        prefer_game_cultivation=False, default_targets=[target("锁定副本"), target("备用副本")]
    )
    with pytest.raises(TaskError) as failure:
        await farming.stamina(game, config)
    assert failure.value.code == "domain_exit_unconfirmed" and attempts == ["锁定副本"]


async def test_weekly_skips_locked_target_without_spending_reward_limit(game, monkeypatch):
    attempts = setup_rounds(monkeypatch)
    config = RoutineConfig(
        prefer_game_cultivation=False,
        weekly={"targets": ["锁定副本", "可用周本"], "max_rewards": 2},
    )
    result = await weekly.weekly(game, config)
    assert attempts == ["锁定副本", "可用周本", "可用周本"]
    assert result.details["remaining"] == 1 and result.details["stamina_spent"] == 120


async def test_cultivation_weekly_falls_back_only_to_configured_weeklies(game, monkeypatch):
    attempts = setup_rounds(monkeypatch)
    monkeypatch.setattr(
        cultivation,
        "read_cultivation",
        AsyncMock(
            return_value=CultivationRead(
                "configured", [FarmTarget(category="weekly", target_name="锁定副本")]
            )
        ),
    )
    config = RoutineConfig(weekly={"targets": ["备用周本"], "max_rewards": 1})
    result = await weekly.weekly(game, config)
    assert attempts == ["锁定副本", "备用周本"]
    assert result.details["fallbacks"][0]["to"] == "weekly"


async def test_unavailable_cache_is_shared_between_daily_and_weekly_but_not_next_run(
    game, monkeypatch
):
    attempts = setup_rounds(monkeypatch)
    config = RoutineConfig(
        prefer_game_cultivation=False,
        default_targets=[FarmTarget(category="weekly", target_name="锁定副本")],
        weekly={"targets": ["锁定副本"]},
    )
    await farming.stamina(game, config)
    result = await weekly.weekly(game, config)
    assert result.status == "skipped" and attempts == ["锁定副本"]
    next_game = SimpleNamespace(ensure_map=AsyncMock(), ctx=game.ctx)
    await weekly.weekly(next_game, config)
    assert attempts == ["锁定副本", "锁定副本"]


async def test_all_locked_stamina_step_does_not_prevent_coffee_even_with_stop_on_failure(
    game, monkeypatch
):
    setup_rounds(monkeypatch)
    coffee = AsyncMock(return_value=complete("已收菜"))
    monkeypatch.setattr(runner.daily, "coffee", coffee)
    config = RoutineConfig(
        prefer_game_cultivation=False,
        default_targets=[target("锁定副本")],
        continue_on_step_failure=False,
    )
    result = await runner.execute_steps(game, config, ["stamina", "coffee"])
    assert [step["status"] for step in result["steps"]] == ["skipped", "succeeded"]
    coffee.assert_awaited_once()


@pytest.mark.parametrize("race", [False, True])
async def test_matching_timeout_is_skippable_only_after_cancel_confirmation(
    game, clock, race, monkeypatch
):
    state = {"cancelled": False}

    async def wait_entry(*args, **kwargs):
        clock.now += kwargs["timeout"]
        raise TaskError("domain_entry_timeout", "timeout")

    async def find(label, *args, **kwargs):
        if label == "剩余敌人数":
            return hit(label) if state["cancelled"] and race else None
        if label == "取消匹配":
            return None if state["cancelled"] else hit(label)
        return hit(label) if state["cancelled"] else None

    async def tap(*args):
        state["cancelled"] = True

    game.find, game.tap = AsyncMock(side_effect=find), AsyncMock(side_effect=tap)
    monkeypatch.setattr(navigation, "wait_domain_entry", wait_entry)
    if race:
        assert await weekly.wait_matchmaking(game, 15) == 15
    else:
        with pytest.raises(TaskError) as failure:
            await weekly.wait_matchmaking(game, 15)
        assert failure.value.code == "weekly_match_timeout" and can_skip(failure.value)
    game.tap.assert_awaited_once()


async def test_matching_unknown_cancellation_cannot_fall_back(game, clock, monkeypatch):
    async def wait_entry(*args, **kwargs):
        clock.now += kwargs["timeout"]
        raise TaskError("domain_entry_timeout", "timeout")

    monkeypatch.setattr(navigation, "wait_domain_entry", wait_entry)
    game.find, game.tap = AsyncMock(return_value=None), AsyncMock()
    with pytest.raises(TaskError) as failure:
        await weekly.wait_matchmaking(game, 15)
    assert failure.value.code == "weekly_match_state_unknown" and not can_skip(failure.value)
    assert clock.now == 23
    game.tap.assert_not_awaited()


async def test_matching_reads_party_before_queue_and_fight(monkeypatch):
    from cloud_nte.game.combat import automatic_combat

    calls = []

    async def prepare(_game, _config, *, team_slot):
        calls.append(("party", team_slot))

    async def enter(*args, **kwargs):
        calls.append(kwargs["settings"].mode)
        return {"mode": "matchmaking", "wait_seconds": 2}

    async def fight(*args):
        calls.append("fight")
        return {"cleared": True}

    monkeypatch.setattr(automatic_combat, "prepare", prepare)
    monkeypatch.setattr(weekly, "enter_weekly", enter)
    monkeypatch.setattr(weekly, "boss_encounter", fight)
    result = await weekly.enter_and_fight_weekly(
        SimpleNamespace(),
        {"target_name": "贵腐巢母"},
        RoutineConfig(weekly={"mode": "matchmaking"}, combat_team_slot=5),
        3,
    )
    assert calls == [("party", 5), "matchmaking", "fight"]
    assert result["entries"][0]["wait_seconds"] == 2
