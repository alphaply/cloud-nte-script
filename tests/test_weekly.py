from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import numpy as np
import pytest

from cloud_nte.core.resources import available_cpus
from cloud_nte.game.common import navigation
from cloud_nte.game.common.visual import TextHit
from cloud_nte.game.modules.stamina import farming, treasure, weekly
from cloud_nte.planning.routine import FarmTarget, RoutineConfig, WeeklyConfig
from cloud_nte.runtime.browser import TaskError


@pytest.mark.parametrize(("files", "threads"), [
    ({"cpu.max": "200000 100000"}, 2),
    ({"cpu.max": "50000 100000"}, 1),
    ({"cpu.cfs_quota_us": "300000", "cpu.cfs_period_us": "100000"}, 3),
    ({"cpu.max": "max 100000"}, 4),
])
def test_weekly_reward_inference_respects_container_quota(monkeypatch, files, threads):
    import openvino

    from cloud_nte.game.modules.stamina import weekly_reward

    monkeypatch.setattr("os.cpu_count", lambda: 10)
    monkeypatch.setattr("os.sched_getaffinity", lambda _: set(range(10)), raising=False)
    monkeypatch.setattr(
        weekly_reward, "available_cpus",
        lambda count: available_cpus(count, lambda path: files.get(Path(path).name, "")),
    )
    core = Mock()
    monkeypatch.setattr(openvino, "Core", lambda: core)
    weekly_reward.detector.__wrapped__()  # Compile without populating the process-wide cache.
    _, device, options = core.compile_model.call_args.args
    assert device == "CPU"
    assert options == {"INFERENCE_NUM_THREADS": threads, "PERFORMANCE_HINT": "LATENCY"}


@pytest.mark.parametrize("remaining", [1, 2, 3])
async def test_combat_probe_does_not_enter_when_rewards_are_available(monkeypatch, remaining):
    monkeypatch.setattr(weekly, "read_allowance", AsyncMock(return_value=remaining))
    navigate = AsyncMock()
    monkeypatch.setattr(navigation, "goto_domain", navigate)
    with pytest.raises(TaskError) as failure:
        await weekly.combat_probe(
            SimpleNamespace(),
            FarmTarget(category="weekly", target_name="贵腐巢母"),
            RoutineConfig(),
        )
    assert failure.value.code == "probe_requires_zero"
    navigate.assert_not_awaited()


@pytest.mark.parametrize(
    "code,should_exit", [("combat_switch_unconfirmed", True), ("video_stalled", False)]
)
async def test_failed_probe_exits_live_arena_without_hiding_original_error(
    monkeypatch, code, should_exit
):
    monkeypatch.setattr(weekly, "read_allowance", AsyncMock(return_value=0))
    monkeypatch.setattr(navigation, "goto_domain", AsyncMock(return_value={"reward_cost": 60}))
    original = TaskError(code, "stopped", details={"combat": {"attack_clicks": 97}})
    monkeypatch.setattr(weekly, "enter_and_fight_weekly", AsyncMock(side_effect=original))
    leave = AsyncMock()
    monkeypatch.setattr(farming, "abandon_domain", leave)
    with pytest.raises(TaskError) as failure:
        await weekly.combat_probe(
            SimpleNamespace(),
            FarmTarget(category="weekly", target_name="贵腐巢母"),
            RoutineConfig(),
        )
    assert failure.value is original
    assert leave.await_count == int(should_exit)


@pytest.mark.parametrize("after", [99, 100, 102])
async def test_probe_checks_unchanged_allowance_and_no_stamina_debit(monkeypatch, after):
    monkeypatch.setattr(weekly, "read_allowance", AsyncMock(return_value=0))
    monkeypatch.setattr(
        navigation,
        "goto_domain",
        AsyncMock(return_value={"target_name": "贵腐巢母", "stamina": 100, "reward_cost": 60}),
    )
    monkeypatch.setattr(weekly, "enter_and_fight_weekly", AsyncMock(return_value={"cleared": True}))
    monkeypatch.setattr(navigation, "read_stamina", AsyncMock(return_value=(after, 360)))
    leave = AsyncMock()
    monkeypatch.setattr(farming, "abandon_domain", leave)
    events = []
    game = SimpleNamespace(ctx=SimpleNamespace(emit=events.append), click_text=AsyncMock())
    call = weekly.combat_probe(
        game, FarmTarget(category="weekly", target_name="贵腐巢母"), RoutineConfig()
    )
    if after < 100:
        with pytest.raises(TaskError) as failure:
            await call
        assert failure.value.code == "weekly_probe_state_changed"
        assert failure.value.details["combat"]["cleared"]
    else:
        result = await call
        assert result["combat"]["cleared"] and result["remaining"] == 0
        assert not result["reward_verified"] and result["after"] == after
    leave.assert_awaited_once()
    game.click_text.assert_not_awaited()
    assert events[0]["details"]["step"] == "weekly_probe"
    assert not events[0]["details"]["details"]["reward_verified"]


@pytest.mark.parametrize(
    "texts,expected",
    [
        (["本周可领取奖励次数：0/3"], 0),
        (["本周可领取奖励次数：", "2", "/", "3"], 2),
        (["本周可领取奖励次数：0/3", "1/3"], None),
        (["本周领取奖励次数：0", "0/3"], 0),
        (["本周领取奖励次数：", "3/3"], 3),
        (["本周领取奖励次数：", "1", "/", "3"], 1),
        (["本周领取奖励次数：2/3"], 2),
        (["本周领取奖励次数：0/3", "1/3"], None),
        (["本周领取奖励次数：0/3", "0/3"], None),
        (["剩余体力", "0/3"], None),
    ],
)
def test_allowance_preserves_ocr_detection_boundaries(texts, expected):
    assert weekly.parse_allowance(texts) == expected


async def test_weekly_counter_refreshes_after_a_transition(monkeypatch):
    reads = [[], [], [TextHit("本周领取奖励次数：2/3", .99, .55, .23, .18, .016)]]
    game = SimpleNamespace(guide=AsyncMock(), click_text=AsyncMock(), texts=AsyncMock(side_effect=reads),
                           capture_evidence=AsyncMock())
    monkeypatch.setattr(weekly.asyncio, "sleep", AsyncMock())
    assert await weekly.read_allowance(game) == 2
    assert game.texts.await_args_list[-1].kwargs.get("fresh")


@pytest.mark.parametrize("named_tab", [True, False])
@pytest.mark.parametrize("merged_icon", [True, False])
async def test_untranslated_guide_counter_requires_weekly_tab(monkeypatch, named_tab, merged_icon):
    text = "<MISSING STRING TABLE ENTRY>O/3"

    async def hits(region, **_):
        read = "K" + text[1:] if merged_icon else text
        return [TextHit(read, .97, .57, .23, .18, .016)]

    game = SimpleNamespace(
        guide=AsyncMock(), click_text=AsyncMock(), find=AsyncMock(return_value=named_tab),
        texts=AsyncMock(side_effect=hits),
        capture_evidence=AsyncMock(),
    )
    monkeypatch.setattr(weekly.asyncio, "sleep", AsyncMock())
    if named_tab:
        assert await weekly.read_allowance(game) == 0
        game.capture_evidence.assert_awaited_once_with("weekly_allowance", fresh=False)
    else:
        with pytest.raises(TaskError, match="未进入周本"):
            await weekly.read_allowance(game)
        game.capture_evidence.assert_not_awaited()


@pytest.mark.parametrize("second", [(0, 1), (0, 7), None])
async def test_weekly_counter_logs_an_unexpected_enemy_total(monkeypatch, second):
    from cloud_nte.game.combat import combat

    read = AsyncMock(return_value=second)
    monkeypatch.setattr(combat, "encounter_progress", read)

    async def probe(game, config, *, evidence_prefix, progress_reader):
        return await progress_reader(game)

    monkeypatch.setattr(combat, "fight", probe)
    game = SimpleNamespace(ctx=Mock())
    assert await weekly.boss_encounter(game, "讨债人", RoutineConfig()) == second
    assert game.ctx.log.call_count == int(second == (0, 7))
    read.assert_awaited_once()


@pytest.mark.parametrize("wrong_cost", [False, True])
async def test_weekly_entry_tolerates_missing_fee_without_replaying_input(monkeypatch, wrong_cost):
    def hits(*labels):
        return [TextHit(text, .99, .8, .85, .04, .02) for text in labels]

    monkeypatch.setattr(navigation, "approach_interaction", AsyncMock())
    monkeypatch.setattr(navigation, "entry_phase", Mock())
    frames = [hits("x40")] if wrong_cost else [[], [], []]
    game = SimpleNamespace(wait_text=AsyncMock(), texts=AsyncMock(side_effect=frames), click_text=AsyncMock())
    entering = weekly.open_entry(game, {"target_name": "讨债人", "arena_name": "入口"}, 2)
    if wrong_cost:
        with pytest.raises(TaskError) as error:
            await entering
        assert error.value.code == "weekly_cost_unconfirmed"
    else:
        assert await entering == 2
    assert game.texts.await_count == len(frames)
    navigation.approach_interaction.assert_awaited_once()
    game.click_text.assert_not_awaited()


@pytest.fixture
def inquisitor_entry(monkeypatch):
    # Recreate the pink selected row and its F key without storing a game frame.
    pixels = np.zeros((1080, 1920, 3), np.uint8)
    pixels[575:605, 1200:1239] = (90, 0, 255)
    key = treasure._keycap_template(1920)
    pixels[577:577+key.shape[0], 1110:1110+key.shape[1]] = key[:, :, None]
    game = SimpleNamespace(
        ctx=SimpleNamespace(emit=Mock(), log=Mock()),
        current=SimpleNamespace(width=1920, height=1080, pixels=pixels),
        find=AsyncMock(return_value=TextHit("审判官", .99, .65, .546, .04, .02)),
        wait_text=AsyncMock(), press=AsyncMock(), click_text=AsyncMock(),
        texts=AsyncMock(),
    )
    monkeypatch.setattr(navigation, "approach_interaction", AsyncMock())
    monkeypatch.setattr(navigation, "wait_domain_entry", AsyncMock(return_value={"wait_seconds": 5}))
    monkeypatch.setattr(weekly.asyncio, "sleep", AsyncMock())
    return game, {"arena_name": "审判官", "target_name": "审判官"}


@pytest.mark.parametrize("mode,remaining", [("solo", 0), ("solo", 3), ("matchmaking", 1)])
async def test_inquisitor_enters_only_after_selected_prompt_cost_and_counter(inquisitor_entry, mode, remaining):
    game, info = inquisitor_entry
    game.texts.side_effect = [
        [TextHit("x60", .99, .86, .85, .02, .02)],
        [],  # The yellow counter can appear after the entry title.
        [TextHit(f"本周领取奖励次数：{remaining}/3", .99, .72, .59, .1, .02)],
    ]
    entry = await weekly.enter_weekly(
        game, info, remaining, allow_zero=remaining == 0, settings=WeeklyConfig(mode=mode)
    )
    assert entry["mode"] == mode and info["entry_allowance"] == remaining
    navigation.approach_interaction.assert_not_awaited()
    game.press.assert_awaited_once_with("f", settle=.5)
    assert game.wait_text.await_args_list[1].kwargs == {"contains": False}
    assert [call.args[0] for call in game.click_text.await_args_list] == ["进入" if mode == "solo" else "匹配"]
    assert navigation.wait_domain_entry.await_args.kwargs["allow_zero"] == (remaining == 0)


@pytest.mark.parametrize(
    "cost,counter,code",
    [
        ("", "1/3", "weekly_cost_unconfirmed"),
        ("×40", "1/3", "weekly_cost_unconfirmed"),
        ("×60", "0/3", "weekly_allowance_changed"),
        ("×60", "1/3、2/3", "weekly_allowance_unreadable"),
        ("×60", "1/5", "weekly_allowance_unreadable"),
    ],
)
async def test_inquisitor_stops_before_match_if_entrance_uncertain(inquisitor_entry, cost, counter, code):
    game, info = inquisitor_entry

    async def texts(region, **kwargs):
        if region == (.83, .82, .07, .06):
            return [TextHit(cost, .99, .86, .85, .02, .02)]
        assert region == (.661, .561, .2, .058)
        return [TextHit(f"本周领取奖励次数：{counter}", .99, .72, .59, .1, .02)]

    game.texts.side_effect = texts
    with pytest.raises(TaskError) as failure:
        await weekly.enter_weekly(game, info, 1, settings=WeeklyConfig(mode="matchmaking"))
    assert failure.value.code == code
    game.click_text.assert_not_awaited()
    navigation.wait_domain_entry.assert_not_awaited()


@pytest.mark.parametrize("key_visible", [False, True])
async def test_inquisitor_never_replays_or_sends_an_unlit_f(inquisitor_entry, key_visible):
    game, info = inquisitor_entry
    if not key_visible:
        game.current.pixels[:, :1200] = 0
    game.wait_text.side_effect = TaskError("game_page_not_recognized", "未确认入口")
    with pytest.raises(TaskError, match="未确认入口"):
        await weekly.open_entry(game, info, 1)
    assert game.press.await_count == int(key_visible)
    assert navigation.approach_interaction.await_count == int(not key_visible)
    game.click_text.assert_not_awaited()


@pytest.mark.parametrize(
    "remaining,actual,probe", [(3, 0, False), (0, 0, False), (3, 3, False), (0, 0, True)]
)
async def test_entry_checks_remaining_allowance_and_handles_only_explicit_zero_probe(
    monkeypatch, remaining, actual, probe
):
    monkeypatch.setattr(navigation, "approach_interaction", AsyncMock())
    confirm_entry = AsyncMock(return_value={"entry_phases": ["party", "battle"]})
    monkeypatch.setattr(navigation, "wait_domain_entry", confirm_entry)
    fight = AsyncMock(return_value={"cleared": True})
    monkeypatch.setattr(weekly, "boss_encounter", fight)
    game = SimpleNamespace(
        wait_text=AsyncMock(),
        texts=AsyncMock(
            side_effect=[
                [TextHit("x60", 0.99, 0.86, 0.85, 0.02, 0.02)],
                [TextHit(f"本周领取奖励次数：{actual}/3", 0.99, 0.72, 0.59, 0.1, 0.02)],
            ]
        ),
        click_text=AsyncMock(),
        ctx=SimpleNamespace(emit=lambda event: None),
    )
    call = weekly.enter_and_fight_weekly(
        game,
        {"arena_name": "贵腐巢母", "target_name": "贵腐巢母"},
        RoutineConfig(combat={"mode": "sequence"}),
        remaining,
        allow_zero=probe,
    )
    if remaining == 0 and not probe:
        with pytest.raises(TaskError) as failure:
            await call
        assert failure.value.code == "weekly_allowance_changed"
        game.click_text.assert_not_awaited()
        fight.assert_not_awaited()
    else:
        assert (await call)["cleared"]
        assert [c.args[0] for c in game.click_text.await_args_list] == ["进入"]
        confirm_entry.assert_awaited_once_with(game, "贵腐巢母", weekly=True, allow_zero=probe)
        fight.assert_awaited_once()


async def test_weekly_round_retries_approach_on_reward_prompt_lost_without_abandoning(
    monkeypatch,
):
    from cloud_nte.game.modules.stamina import (
        catalog,
        farming,
        reward_panel,
        weekly_reward,
    )
    from cloud_nte.game.modules.stamina.budget import StaminaLedger
    from cloud_nte.planning.routine import FarmTarget

    info = {"target_name": "贵腐巢母", "reward_cost": 60, "stamina": 240}
    monkeypatch.setattr(catalog, "production_target", lambda _: True)
    monkeypatch.setattr(
        "cloud_nte.game.common.navigation.goto_domain",
        AsyncMock(return_value=dict(info)),
    )
    monkeypatch.setattr(
        "cloud_nte.game.common.navigation.read_stamina",
        AsyncMock(side_effect=TaskError("stamina_unreadable", "miss")),
    )
    monkeypatch.setattr(weekly, "enter_and_fight_weekly", AsyncMock(return_value={"cleared": True}))
    monkeypatch.setattr(weekly, "read_allowance", AsyncMock(return_value=2))
    monkeypatch.setattr(reward_panel, "panel_visible", AsyncMock(return_value=False))
    monkeypatch.setattr(
        reward_panel,
        "submit",
        AsyncMock(return_value=(SimpleNamespace(cost=60, portions=1), None)),
    )
    monkeypatch.setattr(reward_panel, "finish_submission", AsyncMock())
    abandon = AsyncMock()
    monkeypatch.setattr(farming, "abandon_domain", abandon)

    prompt = TextHit("炭团的谢礼", 0.99, 0.64, 0.54, 0.08, 0.03)
    approach = AsyncMock(return_value=prompt)
    monkeypatch.setattr(weekly_reward, "approach_weekly_reward", approach)
    monkeypatch.setattr(weekly_reward, "weekly_prompt", AsyncMock())
    open_panel = AsyncMock(
        side_effect=[TaskError("reward_prompt_lost", "松键后奖励交互已消失，未发送 F"), None]
    )
    monkeypatch.setattr("cloud_nte.game.modules.stamina.reward_navigation.open_reward_panel", open_panel)

    logs = []
    game = SimpleNamespace(
        ctx=SimpleNamespace(emit=Mock(), log=logs.append, account_state={}),
        wait_text=AsyncMock(),
        click_text=AsyncMock(),
        wait_map=AsyncMock(),
        capture_evidence=AsyncMock(),
    )
    ledger = StaminaLedger(240, 0)
    result = await weekly.weekly_round(
        game, FarmTarget(category="weekly", target_name="贵腐巢母"), RoutineConfig(), ledger, 3
    )
    assert result["after"] == 180 and result["remaining"] == 2
    weekly.read_allowance.assert_not_awaited()
    reward_panel.finish_submission.assert_awaited_once_with(game)
    assert approach.await_count == 2
    assert open_panel.await_count == 2
    abandon.assert_not_awaited()
    assert any("重新靠近领奖" in msg for msg in logs)
