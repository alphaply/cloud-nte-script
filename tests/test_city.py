import importlib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call

import pytest

from cloud_nte.game.common.visual import TextHit, load_template, pixel_roi
from cloud_nte.game.inspection import actions
from cloud_nte.game.modules.city import city, city_performance
from cloud_nte.planning.routine import RoutineConfig
from cloud_nte.runtime.browser import TaskError


def hit(text, score=0.99):
    return TextHit(text, score, 0.1, 0.4, 0.05, 0.03)


def game_stub():
    return SimpleNamespace(
        texts=AsyncMock(return_value=[]),
        find=AsyncMock(return_value=False),
        markers=AsyncMock(return_value=[]),
        tap=AsyncMock(),
        scroll=AsyncMock(),
        wait_text=AsyncMock(),
        click_text=AsyncMock(),
        capture_evidence=AsyncMock(),
        dismiss_reward=AsyncMock(),
        ctx=SimpleNamespace(log=Mock(), emit=Mock()),
        step_results=[],
    )


def configured(**changes):
    return RoutineConfig(city={"afk_build_ready": True, **changes})


@pytest.mark.parametrize("still_list,recovered", [(True, True), (True, False), (False, False)])
async def test_dropped_stage_click_only_reselects_on_verified_list(still_list, recovered):
    game = game_stub()
    game.ctx.ocr_profile = "low_cpu"
    game.find.side_effect = [True, True, still_list, still_list]
    target, previous = [hit("1-1 新品练习I")], [hit("1-5 咖啡机关枪")]
    game.texts.side_effect = [target, previous, target, target if recovered else previous]
    if recovered:
        await city.select_owner_stage(game)
    else:
        with pytest.raises(TaskError) as error:
            await city.select_owner_stage(game)
        assert error.value.code == "owner_stage_unconfirmed"
    assert game.tap.await_count == (2 if still_list else 1)
    game.click_text.assert_not_awaited()


async def test_owner_benchmark_counts_ten_consecutive_rounds(monkeypatch):
    game = game_stub()
    now = 0

    async def open_selection(game):
        nonlocal now
        now += 40

    async def select_stage(game):
        nonlocal now
        now += 5

    async def settle(game, vitality, *, round_number, minimum_stars, cycle_started):
        nonlocal now
        assert vitality == 0 and minimum_stars == 3
        now += 30
        return {"stars": 3, "cost": 0, "cycle_seconds": now - cycle_started, "round_number": round_number}

    monkeypatch.setattr(importlib, "reload", lambda module: module)
    monkeypatch.setattr(actions, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(city, "open_owner_selection", AsyncMock(side_effect=open_selection))
    monkeypatch.setattr(city, "read_vitality", AsyncMock(return_value=0))
    monkeypatch.setattr(city, "select_owner_stage", AsyncMock(side_effect=select_stage))
    monkeypatch.setattr(city, "owner_round", AsyncMock(side_effect=settle))

    result = await actions.owner_benchmark(game, {"rounds": 10, "cold_setup": True, "keep_verified_team": True})

    city.open_owner_selection.assert_awaited_once_with(game)
    assert city.select_owner_stage.await_count == 10
    assert [row["round_number"] for row in result["rounds"]] == list(range(1, 11))
    assert result["entry_seconds"] == 40
    assert result["batch_seconds"] == 350
    assert result["batch_seconds_per_round"] == 35
    assert result["module_seconds"] == 390


@pytest.mark.parametrize(
    "text,expected",
    [
        ("1-1 新品练习I", True),
        ("1-1新品练习Ⅰ", True),
        ("1-1 新品练习", True),
        ("1-10新品练习I", False),
        ("1-1 咖啡机关枪", False),
        ("新品练习I", False),
    ],
)
def test_stage_requires_exact_number_and_name(text, expected):
    assert city.stage_one(text) is expected


@pytest.mark.parametrize(
    "text,capacity,overflow,expected",
    [
        ("0 / 700", 700, False, 0),
        ("700/700", 700, False, 700),
        ("701/700", 700, False, None),
        ("40/360", 700, False, None),
        ("0/7000", 700, False, None),
        ("120/100", 100, True, 120),
        ("120/100", 100, False, None),
        ("120", 100, True, None),
    ],
)
def test_counters_require_expected_capacity(text, capacity, overflow, expected):
    assert city.parse_ratio(text, capacity, overflow=overflow) == expected


async def test_ambiguous_vitality_never_chooses_a_counter():
    game = game_stub()
    game.texts.return_value = [hit("4/700"), hit("40/700")]
    with pytest.raises(TaskError) as error:
        await city.read_vitality(game)
    assert error.value.code == "city_vitality_unreadable"
    assert game.texts.await_count == 1


async def test_fading_counter_retries_only_reading(monkeypatch):
    monkeypatch.setattr(city, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    game = game_stub()
    game.texts.side_effect = [[], [hit("0/700", 0.6)], [hit("0/700")]]
    assert await city.read_vitality(game, fresh=False) == 0
    assert [call.kwargs["fresh"] for call in game.texts.call_args_list] == [False, True, True]
    game.click_text.assert_not_awaited()
    game.tap.assert_not_awaited()


async def test_unconfirmed_build_does_not_navigate(monkeypatch):
    opening = AsyncMock()
    monkeypatch.setattr(city, "open_owner_selection", opening)
    result = await city.city_vitality(game_stub(), RoutineConfig())
    assert result.status == "skipped" and not result.verified
    opening.assert_not_awaited()


async def test_other_stage_is_rejected_before_navigation(monkeypatch):
    opening = AsyncMock()
    monkeypatch.setattr(city, "open_owner_selection", opening)
    with pytest.raises(TaskError) as error:
        await city.city_vitality(game_stub(), configured(stage_name="1-10"))
    assert error.value.code == "owner_stage_unsupported"
    opening.assert_not_awaited()


@pytest.mark.parametrize("count", [1, 2])
async def test_owner_navigation_requires_one_distinct_tower_then_named_confirmation(
    monkeypatch, count
):
    monkeypatch.setattr(city, "open_city", AsyncMock())
    confirm = AsyncMock()
    monkeypatch.setattr(city, "confirm_owner_tower", confirm)
    game = game_stub()
    game.wait_map = AsyncMock()
    game.markers.return_value = [
        TextHit("map_tower", 0.99, 0.467 + i * 0.024, 0.509, 0.02, 0.04) for i in range(count)
    ]
    if count == 1:
        await city.teleport_owner_tower(game)
        confirm.assert_awaited_once_with(game)
        game.tap.assert_any_await(0.467, 0.509)
        assert game.click_text.call_args.args[0] == "传送"
    else:
        with pytest.raises(TaskError) as error:
            await city.teleport_owner_tower(game)
        assert error.value.code == "owner_teleport_missing"
        assert game.tap.await_count == 1  # Only the city-leisure entry was opened.
        confirm.assert_not_awaited()
        assert all(call.args[0] != "传送" for call in game.click_text.call_args_list)


async def test_empty_vitality_stops_before_stage_selection(monkeypatch):
    monkeypatch.setattr(city, "open_owner_selection", AsyncMock())
    monkeypatch.setattr(city, "read_vitality", AsyncMock(return_value=0))
    select = AsyncMock()
    monkeypatch.setattr(city, "select_owner_stage", select)
    game = game_stub()
    result = await city.city_vitality(game, configured())
    assert result.status == "skipped" and result.verified
    select.assert_not_awaited()
    game.click_text.assert_not_awaited()


def receipt(before=8, after=4):
    return {
        "before": before,
        "after": after,
        "cost": before - after,
        "settlement_verified": True,
        "reward_verified": True,
    }


async def test_each_round_reselects_stage_and_stops_at_zero(monkeypatch):
    monkeypatch.setattr(city, "require_afk_staff", AsyncMock(return_value=["白藏", "娜娜莉", "海月"]))
    monkeypatch.setattr(city, "open_owner_selection", AsyncMock())
    monkeypatch.setattr(city, "read_vitality", AsyncMock(return_value=8))
    select = AsyncMock()
    monkeypatch.setattr(city, "select_owner_stage", select)
    rounds = AsyncMock(side_effect=[receipt(), receipt(4, 0)])
    monkeypatch.setattr(city, "owner_round", rounds)
    result = await city.city_vitality(game_stub(), configured(max_rounds=5))
    assert result.verified and result.details["vitality_spent"] == 8
    assert result.details["stop_reason"] == "vitality_empty"
    assert select.await_count == rounds.await_count == 2
    assert [call.args[1] for call in rounds.call_args_list] == [8, 4]


async def test_later_failure_keeps_previous_settlement(monkeypatch):
    monkeypatch.setattr(city, "require_afk_staff", AsyncMock(return_value=["白藏", "娜娜莉", "海月"]))
    monkeypatch.setattr(city, "open_owner_selection", AsyncMock())
    monkeypatch.setattr(city, "read_vitality", AsyncMock(return_value=8))
    monkeypatch.setattr(city, "select_owner_stage", AsyncMock())
    rounds = AsyncMock(side_effect=[receipt(), TaskError("owner_goal_failed", "未达标")])
    monkeypatch.setattr(city, "owner_round", rounds)
    with pytest.raises(TaskError) as error:
        await city.city_vitality(game_stub(), configured())
    assert error.value.details["city_rounds"] == [receipt()]
    assert error.value.details["vitality_spent"] == 4
    assert rounds.await_count == 2


async def test_time_reserve_prevents_starting_an_unfinishable_round(monkeypatch):
    monkeypatch.setattr(city, "open_owner_selection", AsyncMock())
    monkeypatch.setattr(city, "read_vitality", AsyncMock(return_value=8))
    rounds = AsyncMock()
    monkeypatch.setattr(city, "owner_round", rounds)
    result = await city.city_vitality(game_stub(), configured(max_minutes=1))
    assert result.status == "skipped" and result.details["stop_reason"] == "time_limit"
    rounds.assert_not_awaited()


def setup_round(monkeypatch, *, before=4, after=0, reward=True):
    from cloud_nte.game.modules.city import city_performance

    monkeypatch.setattr(city_performance, "settlement_stars", lambda _: 3)
    monkeypatch.setattr(city_performance, "single_vitality_icon", lambda _: True)
    monkeypatch.setattr(city, "require_stage", AsyncMock())
    monkeypatch.setattr(city, "read_vitality", AsyncMock(side_effect=[before, before, after]))
    monkeypatch.setattr(city, "require_afk_staff", AsyncMock(return_value=["白藏", "海月", "早雾"]))
    monkeypatch.setattr(city, "wait_owner_goal", AsyncMock(return_value={"revenue": 120}))
    monkeypatch.setattr(city, "selection_ready", AsyncMock(return_value=True))
    game = game_stub()
    game.frame = AsyncMock(return_value=SimpleNamespace(stale=False))
    game.texts.return_value = [hit(str(before))]
    game.find.return_value = reward
    return game


async def test_staff_selection_time_is_rechecked_before_start(monkeypatch):
    game = setup_round(monkeypatch)
    monkeypatch.setattr(city.time, "monotonic", lambda: 100)
    with pytest.raises(TaskError) as error:
        await city.owner_round(game, 4, deadline=250)
    assert error.value.code == "owner_time_reserve"
    game.click_text.assert_not_awaited()


async def test_time_spent_selecting_staff_stops_cleanly_without_claim(monkeypatch):
    monkeypatch.setattr(city, "require_afk_staff", AsyncMock(return_value=["白藏", "娜娜莉", "海月"]))
    monkeypatch.setattr(city, "open_owner_selection", AsyncMock())
    monkeypatch.setattr(city, "read_vitality", AsyncMock(return_value=8))
    monkeypatch.setattr(city, "select_owner_stage", AsyncMock())
    monkeypatch.setattr(
        city, "owner_round", AsyncMock(side_effect=TaskError("owner_time_reserve", "未开局"))
    )
    result = await city.city_vitality(game_stub(), configured())
    assert result.status == "skipped" and result.verified
    assert result.details["stop_reason"] == "time_limit"
    assert result.details["city_rounds"] == [] and result.details["vitality_spent"] == 0


@pytest.mark.parametrize("public", [False, True])
async def test_positive_claim_requires_reward_and_exact_deduction(monkeypatch, public):
    game = setup_round(monkeypatch)
    if public:
        monkeypatch.setattr(city, "open_owner_selection", AsyncMock())
        monkeypatch.setattr(city, "select_owner_stage", AsyncMock())
        monkeypatch.setattr(city, "read_vitality", AsyncMock(side_effect=[4, 4, 4, 0]))
        result = (await city.city_vitality(game, configured())).details["city_rounds"][0]
    else:
        result = await city.owner_round(game, 4)
    assert result["reward_verified"] and result["cost"] == 4
    assert game.city_receipts == [result]
    assert [call.args[0] for call in game.click_text.call_args_list] == ["开始营业", "领取"]
    game.ctx.emit.assert_called_once()
    assert game.ctx.emit.call_args.args[0]["details"]["details"] == result


async def test_no_reward_popup_records_consumption_and_never_retries(monkeypatch):
    game = setup_round(monkeypatch, reward=False)
    with pytest.raises(TaskError) as error:
        await city.owner_round(game, 4)
    assert error.value.code == "owner_reward_unconfirmed"
    assert game.city_receipts[0]["cost"] == 4
    assert not game.pending_step_results[0]["verified"]
    assert game.click_text.await_count == 2
    game.ctx.emit.assert_not_called()


@pytest.mark.parametrize("cost", [0, 5])
async def test_out_of_range_cost_does_not_claim(monkeypatch, cost):
    game = setup_round(monkeypatch)
    game.texts.return_value = [hit(str(cost))]
    with pytest.raises(TaskError) as error:
        await city.owner_round(game, 4)
    assert error.value.code == "owner_cost_unconfirmed"
    assert [call.args[0] for call in game.click_text.call_args_list] == ["开始营业"]


@pytest.mark.parametrize("before,cost,extra", [
    (140, 18, None), (178, 36, 18), (34, 34, 16), (14, 14, None), (8, 8, None), (3, 3, None),
])
async def test_owner_cost_is_the_full_price_including_event_extra(monkeypatch, before, cost, extra):
    game = setup_round(monkeypatch, before=before, after=before - cost, reward=not extra)
    game.ctx.ocr_profile = "low_cpu" if extra else "balanced"
    event = [hit(f"活力焕能活动期间，活力消耗效率提升至2倍，额外消耗{extra}体力，总计获得{cost}000方斯")]
    game.texts.side_effect = [[hit(str(cost))], event if extra else []]
    result = await city.owner_round(game, before, minimum_stars=3)
    assert result["cost"] == cost == before - result["after"]
    assert result["reward_verified"]
    if extra:
        assert result["vitality_multiplier"] == 2
        assert result["extra_cost"] == extra and result["base_cost"] == 18
        game.dismiss_reward.assert_not_awaited()
    assert [c.args[0] for c in game.click_text.await_args_list] == ["开始营业", "领取"]


@pytest.mark.parametrize("price,allowed", [(18, True), (61, False)])
async def test_obscured_settlement_counter_uses_bounded_launch_balance(monkeypatch, price, allowed):
    game = setup_round(monkeypatch)
    city.read_vitality.side_effect = [100, TaskError("city_vitality_unreadable", "遮挡"), 100 - price]
    game.texts.return_value = [hit(str(price))]
    if allowed:
        assert (await city.owner_round(game, 100))["cost"] == price
    else:
        with pytest.raises(TaskError, match="单一都市活力"):
            await city.owner_round(game, 100)
        game.click_text.assert_awaited_once_with("开始营业", city.START)


async def test_wrong_currency_is_not_claimed(monkeypatch):
    game = setup_round(monkeypatch)
    monkeypatch.setattr(city_performance, "single_vitality_icon", lambda _: False)
    with pytest.raises(TaskError, match="单一都市活力"):
        await city.owner_round(game, 4)
    game.click_text.assert_awaited_once_with("开始营业", city.START)


@pytest.mark.parametrize("width,height", [(1280, 720), (1920, 1080), (2560, 1440)])
def test_settlement_cost_excludes_vitality_icon_but_keeps_the_digit(width, height):
    left, top, span, rows = pixel_roi(city.COST, width, height)
    scale = height / 1080
    assert 1200 * scale <= left <= 1208 * scale
    assert left + span >= 1224 * scale
    assert top <= 888 * scale and top + rows >= 908 * scale


@pytest.mark.parametrize("cost", [[hit("0", 0.636)], [hit("0"), hit("0")], [hit("6")]])
async def test_zero_probe_still_rejects_unconfirmed_or_nonzero_cost(monkeypatch, cost):
    game = setup_round(monkeypatch, before=0, after=0, reward=False)
    game.texts.return_value = cost
    with pytest.raises(TaskError) as error:
        await city.settle_owner_round(game, {"before": 0}, minimum_stars=3)
    assert error.value.code == "owner_cost_unconfirmed"
    game.click_text.assert_not_awaited()


async def test_late_settlement_name_is_rechecked_before_single_claim(monkeypatch):
    game = setup_round(monkeypatch, before=0, after=0, reward=False)
    monkeypatch.setattr(city, "read_vitality", AsyncMock(side_effect=[0, 0]))
    require = AsyncMock(side_effect=[TaskError("owner_stage_unconfirmed", "名称尚未显示"), None])
    monkeypatch.setattr(city, "require_stage", require)
    result = await city.settle_owner_round(game, {"before": 0}, minimum_stars=3)
    assert result["settlement_verified"] and result["cost"] == result["after"] == 0
    assert require.call_args_list[0].kwargs == {"fresh": False}
    assert require.call_args_list[1].args == (game, city.SETTLEMENT_NAME)
    game.click_text.assert_awaited_once_with("领取", city.CLAIM)


async def test_wrong_balance_change_does_not_retry(monkeypatch):
    game = setup_round(monkeypatch, after=2)
    with pytest.raises(TaskError) as error:
        await city.owner_round(game, 4)
    assert error.value.code == "owner_claim_unconfirmed"
    assert game.click_text.await_count == 2


async def test_timeout_after_confirmation_keeps_receipt(monkeypatch):
    game = setup_round(monkeypatch)

    async def capture(label, *, fresh=True):
        if label.startswith("owner_returned"):
            raise TimeoutError

    game.capture_evidence.side_effect = capture
    with pytest.raises(TimeoutError):
        await city.owner_round(game, 4)
    assert game.pending_step_results[0]["details"]["vitality_spent"] == 4
    assert game.pending_step_results[0]["verified"]
    game.ctx.emit.assert_called_once()
    assert game.ctx.emit.call_args.args[0]["details"]["details"]["cost"] == 4


async def test_disconnect_after_observed_reward_recovers_without_another_click(monkeypatch):
    game = setup_round(monkeypatch)
    game.ctx.account_state = {}
    game.ctx.persist_state = AsyncMock()

    async def claim(label, _region):
        if label == "领取":
            assert game.ctx.account_state["pending_owner_reward"]["reward_seen"] is False

    game.click_text.side_effect = claim
    game.dismiss_reward.side_effect = TaskError("browser_disconnected", "连接中断")
    with pytest.raises(TaskError) as error:
        await city.owner_round(game, 4)
    assert error.value.code == "browser_disconnected"
    pending = game.ctx.account_state["pending_owner_reward"]
    assert pending["pending"] and pending["reward_seen"]

    monkeypatch.setattr(city, "open_owner_selection", AsyncMock())
    monkeypatch.setattr(city, "read_vitality", AsyncMock(return_value=0))
    recovered = game_stub()
    recovered.ctx.account_state = {"pending_owner_reward": pending}
    recovered.ctx.persist_state = AsyncMock()
    result = await city.city_vitality(recovered, configured(max_rounds=2))
    assert result.verified and result.details["vitality_spent"] == 4
    assert result.details["city_rounds"][0]["reconciled"]
    assert "pending_owner_reward" not in recovered.ctx.account_state
    kind, identifier, final = recovered.ctx.persist_state.await_args.args
    assert kind == "owner_reward" and identifier == pending["id"] and not final["pending"]
    recovered.click_text.assert_not_awaited()


@pytest.mark.parametrize("reward_seen, after", [(False, 0), (True, 4)])
async def test_unknown_owner_settlement_reads_vitality_and_stays_pending(monkeypatch, reward_seen, after):
    game = game_stub()
    pending = {"id": "previous", "round": {"before": 4, "cost": 4}, "reward_seen": reward_seen}
    game.ctx.account_state = {"pending_owner_reward": pending}
    monkeypatch.setattr(city, "open_owner_selection", AsyncMock())
    monkeypatch.setattr(city, "read_vitality", AsyncMock(return_value=after))
    with pytest.raises(TaskError) as failure:
        await city.city_vitality(game, configured(max_rounds=2))
    assert failure.value.code == "owner_claim_pending" and failure.value.details["vitality"] == after
    assert game.ctx.account_state["pending_owner_reward"] == pending
    game.click_text.assert_not_awaited()


async def test_first_round_checks_staff_once_and_keeps_reward_when_screenshot_write_fails(monkeypatch):
    game = setup_round(monkeypatch)
    monkeypatch.setattr(city, "open_owner_selection", AsyncMock())
    monkeypatch.setattr(city, "select_owner_stage", AsyncMock())
    monkeypatch.setattr(city, "read_vitality", AsyncMock(side_effect=[4, 4, 4, 0]))

    async def capture(label, *, fresh=True):
        if label.startswith("owner_reward"):
            raise OSError("disk unavailable")

    game.capture_evidence.side_effect = capture
    result = await city.city_vitality(game, configured(max_rounds=1))
    assert result.verified and result.details["vitality_spent"] == 4
    city.require_afk_staff.assert_awaited_once()
    assert game.click_text.await_count == 2
    assert game.ctx.emit.call_args.args[0]["details"]["details"]["reward_verified"]


async def test_zero_vitality_settlement_is_not_emitted_as_a_reward(monkeypatch):
    game = setup_round(monkeypatch, before=0, after=0, reward=False)
    result = await city.owner_round(game, 0)
    assert result["settlement_verified"] and not result["reward_verified"]
    game.ctx.emit.assert_not_called()


def business_game(monkeypatch, observations, *, hammer=False):
    """Replay fresh HUD frames with virtual timestamps and no real sleeps."""
    frames = iter(observations)
    clock = SimpleNamespace(now=0)

    async def frame(*, fresh):
        assert fresh
        clock.now, stars = next(frames)
        return SimpleNamespace(stale=stars == "stale", stars=stars)

    monkeypatch.setattr(city, "time", SimpleNamespace(monotonic=lambda: clock.now))
    monkeypatch.setattr(city, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    monkeypatch.setattr(city_performance, "business_stars", lambda frame: frame.stars)
    game = game_stub()
    game.frame = AsyncMock(side_effect=frame)
    game.owner_hammer_enabled = hammer
    game.texts.return_value = [hit("1-1 新品练习I"), hit("150/100")]
    return game


@pytest.mark.parametrize("hammer", [False, True])
async def test_waits_for_all_three_stars_then_exits_once_without_extra_ocr(monkeypatch, hammer):
    game = business_game(monkeypatch, [
        (0, 0), (.4, 1), (.51, 2), (1.2, "stale"), (63, 2), (64, 3),
    ], hammer=hammer)
    result = await city.wait_owner_goal(game)
    assert result["observed_goal_stars"] == 3 and result["business_seconds"] == 64
    assert result["revenue"] == 150
    # 0, .51, 63. The stale frame and the first frame at three stars never get a hammer click.
    hammers = [call(.0496, .4125, settle=.02)] * (3 if hammer else 0)
    assert game.tap.await_args_list == [*hammers, call(.023, .0361, settle=.1)]
    assert game.texts.await_args_list == [call(city.BUSINESS_STAGE, fresh=False)] * 2
    game.find.assert_not_awaited()
    game.capture_evidence.assert_awaited_once()
    assert game.capture_evidence.await_args.kwargs["frame"].stars == 3


async def test_high_revenue_without_goal_star_is_not_success(monkeypatch):
    game = business_game(monkeypatch, [(5, 0), (150, 1)])
    with pytest.raises(TaskError) as error:
        await city.wait_owner_goal(game)
    assert error.value.code == "owner_goal_timeout"
    game.tap.assert_not_awaited()


async def test_wrong_business_stage_never_exits_on_gold_pixels(monkeypatch):
    game = business_game(monkeypatch, [(1, 3)], hammer=True)
    game.texts.side_effect = [[hit("1-1 新品练习I")], [hit("1-10 新品练习I")]]
    with pytest.raises(TaskError) as error:
        await city.wait_owner_goal(game)
    assert error.value.code == "owner_stage_unconfirmed"
    game.tap.assert_not_awaited()


@pytest.mark.parametrize("result, code", [
    ("挑战成功", None), ("挑战失败", "owner_goal_failed"), (None, "owner_business_unconfirmed"),
])
async def test_missing_hud_never_causes_hammer_or_an_extra_exit(monkeypatch, result, code):
    game = business_game(monkeypatch, [(4, None), (8, None)], hammer=True)
    game.find.side_effect = lambda label, *args: label == result
    if code:
        with pytest.raises(TaskError) as error:
            await city.wait_owner_goal(game)
        assert error.value.code == code
    else:
        assert await city.wait_owner_goal(game) == {"elapsed_seconds": 4}
    game.tap.assert_not_awaited()


@pytest.mark.parametrize("member, settings, expected", [
    ("娜娜莉", {}, True), ("娜娜莉", {"use_hammer": False}, False), ("早雾", {}, False),
])
async def test_hammer_requires_the_actual_pair_and_respects_opt_out(monkeypatch, member, settings, expected):
    game = setup_round(monkeypatch)
    monkeypatch.setattr(city, "open_owner_selection", AsyncMock())
    monkeypatch.setattr(city, "select_owner_stage", AsyncMock())
    monkeypatch.setattr(city, "read_vitality", AsyncMock(side_effect=[4, 4, 4, 0]))
    city.require_afk_staff.return_value = ["白藏", "海月", member]
    result = await city.city_vitality(game, configured(**settings))
    assert game.owner_hammer_enabled is expected
    assert result.details["city_rounds"][0]["hammer_enabled"] is expected


@pytest.mark.parametrize("stars, stale", [(2, False), (3, True)])
async def test_claim_requires_three_fresh_settlement_stars(monkeypatch, stars, stale):
    game = setup_round(monkeypatch)
    city.wait_owner_goal.return_value = {"observed_goal_stars": 3, "elapsed_seconds": 12}
    game.frame.return_value.stale = stale
    monkeypatch.setattr(city_performance, "settlement_stars", lambda frame: stars)
    with pytest.raises(TaskError) as error:
        await city.owner_round(game, 4, minimum_stars=3)
    assert error.value.code == "owner_three_stars_unconfirmed"
    game.click_text.assert_awaited_once_with("开始营业", city.START)
    game.ctx.emit.assert_not_called()


@pytest.mark.parametrize("scale", [1, 2 / 3])
@pytest.mark.parametrize("gold", [True, False])
async def test_goal_marker_requires_gold_at_both_viewport_sizes(scale, gold):
    import cv2
    import numpy as np

    from cloud_nte.game.common.visual import GameFrame, VisualGame

    asset = load_template(Path("src/cloud_nte/game/assets/owner_goal.png"))
    asset = cv2.resize(asset, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    if not gold:
        asset = cv2.cvtColor(cv2.cvtColor(asset, cv2.COLOR_BGR2GRAY), cv2.COLOR_GRAY2BGR)
    width, height = round(1920 * scale), round(1080 * scale)
    pixels = np.zeros((height, width, 3), np.uint8)
    h, w = asset.shape[:2]
    pixels[100 : 100 + h, 100 : 100 + w] = asset
    game = object.__new__(VisualGame)
    game.frame = AsyncMock(return_value=GameFrame(pixels, b"", width, height, 0))
    assert bool(await game.markers("owner_goal", (0, 0, 0.3, 0.3))) is gold
