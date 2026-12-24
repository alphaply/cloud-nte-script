from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call

import numpy as np
import pytest

from cloud_nte.game.common.exit_dialog import EXIT_REGION
from cloud_nte.game.common.visual import TextHit
from cloud_nte.game.modules.stamina import (
    hunter,
    hunter_combat,
    hunter_rewards,
    reward_navigation,
    reward_panel,
)
from cloud_nte.game.modules.stamina.budget import StaminaLedger
from cloud_nte.game.modules.stamina.task import checklist_stamina
from cloud_nte.planning.routine import FarmTarget, RoutineConfig
from cloud_nte.runtime.browser import TaskError


def hit(text, x=.5, y=.48):
    return TextHit(text, .99, x, y, .1, .03)


EXIT = [hit("是否退出异象空间？"), hit("取消", .39, .66), hit("确认", .6, .66)]


@pytest.mark.parametrize("mode", ["explicit", "icon", "dialog", "ambiguous"])
async def test_arena_reward_never_recovers_world(monkeypatch, mode):
    hits = EXIT if mode == "dialog" else EXIT[::2] if mode == "ambiguous" else []
    frame = object()
    game = SimpleNamespace(current=frame, ensure_map=AsyncMock(), tap=AsyncMock(), press=AsyncMock(),
                           capture_evidence=AsyncMock(), texts=AsyncMock(return_value=hits),
                           find=AsyncMock(return_value=None))
    monkeypatch.setattr(reward_panel, "panel_visible", AsyncMock(return_value=False))
    monkeypatch.setattr(hunter_combat, "hunter_arena_visible", lambda f: f is frame and mode == "icon")
    monkeypatch.setattr(hunter_rewards, "approach_reward", AsyncMock(return_value=hit("炭团的谢礼")))
    monkeypatch.setattr(reward_navigation, "open_reward_panel", AsyncMock())
    if mode == "ambiguous":
        with pytest.raises(TaskError, match="取消按钮"):
            await hunter_rewards.inspect_reward(game)
        game.tap.assert_not_awaited()
        hunter_rewards.approach_reward.assert_not_awaited()
    else:
        await hunter_rewards.inspect_reward(game, in_arena=mode == "explicit")
        reward_navigation.open_reward_panel.assert_awaited_once()
        if mode == "dialog":
            game.tap.assert_awaited_once_with(.39, .66)
    game.ensure_map.assert_not_awaited()
    game.press.assert_not_awaited()


@pytest.mark.parametrize("source", ["flag", "details", "frame"])
async def test_arena_retreat_does_not_teleport(monkeypatch, source):
    game = SimpleNamespace(browser=SimpleNamespace(input=SimpleNamespace(release=AsyncMock())),
                           frame=AsyncMock(return_value=source == "frame"))
    monkeypatch.setattr(hunter, "hunter_arena_visible", bool)
    monkeypatch.setattr(hunter, "leave_hunter_arena", AsyncMock())
    monkeypatch.setattr(hunter, "teleport_nearby_tower", AsyncMock())
    await hunter.retreat(game, {"hunter_arena_entered": source == "details"}, in_arena=source == "flag")
    hunter.leave_hunter_arena.assert_awaited_once_with(game)
    hunter.teleport_nearby_tower.assert_not_awaited()


@pytest.mark.parametrize("situation", ["dialog", "down", "blocked", "revive"])
async def test_exit_confirmation_and_living_character(monkeypatch, situation):
    from cloud_nte.game.combat import combat_hud

    controls = SimpleNamespace(release=AsyncMock(), key_down=AsyncMock(), key_up=AsyncMock())
    game = SimpleNamespace(browser=SimpleNamespace(input=controls), ctx=SimpleNamespace(log=Mock()),
                           tap=AsyncMock(), press=AsyncMock(), map_ready=AsyncMock(return_value=True))
    scenes = iter({"dialog": ["dialog"], "down": ["down", "alive", "dialog"],
                   "revive": ["revive", "down", "alive", "dialog"],
                   "blocked": ["alive", "blocked", "alive", "dialog"]}[situation] + ["arena", "world"])

    async def texts(region, *, fresh=False):
        if region == EXIT_REGION:
            assert fresh
            game.current = SimpleNamespace(state=next(scenes), pixels=np.zeros((1080, 1920, 3), np.uint8))
            return EXIT if game.current.state == "dialog" else []
        if game.current.state == "revive":
            assert region == hunter_combat.REVIVE_REGION and not fresh
            return [hit("使用复活道具", y=.23), hit("取消", .36, .7), hit("使用", .62, .7)]
        return [hit("0/900" if game.current.state == "down" else "800/900", y=.94)]

    game.texts = texts
    game.find = AsyncMock(side_effect=lambda *a, **kw: game.current.state == "blocked")
    monkeypatch.setattr(combat_hud, "portrait_state", lambda _: (2, (False, None, False, True), ()))
    monkeypatch.setattr(hunter_combat, "hunter_arena_visible", lambda f: f.state not in {"world", "revive"})
    monkeypatch.setattr(hunter_combat, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    await hunter_combat.leave_hunter_arena(game)
    assert game.current.state == "world"
    game.map_ready.assert_awaited_once()
    assert game.tap.await_args_list[-1] == call(.6, .66, settle=.6)
    if situation == "revive":
        assert game.tap.await_args_list == [call(.36, .7, settle=.6), call(.6, .66, settle=.6)]
    if situation == "dialog":
        game.press.assert_not_awaited()
        controls.key_down.assert_not_awaited()
    else:
        assert [c.args[0] for c in game.press.await_args_list] == ["4", "Escape"]
        assert controls.key_down.await_count == int(situation == "blocked")


@pytest.mark.parametrize("health,expected", [([.1, .4, .5], True), ([.05] * 5, False)])
async def test_respawn_requires_new_named_healthy_bar(monkeypatch, health, expected):
    now = 0

    async def sleep(seconds):
        nonlocal now
        now += seconds

    async def encounter(game):
        assert now >= 2
        observer.current_health = health.pop(0)
        return (0, 1)

    observer = SimpleNamespace(read_encounter=encounter)
    game = SimpleNamespace(ctx=SimpleNamespace(log=Mock()), checkpoint=AsyncMock())
    monkeypatch.setattr(hunter, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(hunter, "asyncio", SimpleNamespace(sleep=sleep))
    assert await hunter.wait_hunter_respawn(game, "囿巢鸟", observer, timeout=3) is expected
    assert game.checkpoint.await_count == 3


@pytest.mark.parametrize("mode", ["success", "timeout", "reserve", "budget", "unconfirmed"])
async def test_checklist_one_entry_and_one_exit(monkeypatch, mode, mock_opening_heal):
    order = []
    game = SimpleNamespace(ctx=SimpleNamespace(log=Mock(), emit=Mock(), account_state={}),
                           browser=SimpleNamespace(input=SimpleNamespace(release=AsyncMock())))
    target = FarmTarget(category="hunter", target_name="囿巢鸟", runs=2)
    config = RoutineConfig(prefer_game_cultivation=False, default_targets=[target],
                           stamina_budget=119 if mode == "budget" else 180,
                           stamina_reserve=40, hunter_respawn_timeout_seconds=18)
    balance = 159 if mode == "reserve" else 160

    async def enter(game, target, combat, *, open_reward, ledger, team_slot):
        assert open_reward
        order.append("enter_fight_open")
        return {"entry": {"hunter_arena_entered": True, "target_name": target.target_name,
                          "stamina": balance, "capacity": 300, "reward_cost": 60},
                "combat": {"cleared": True}}

    async def claim(game, info, ledger, *, dialog_open):
        assert dialog_open
        order.append("claim")
        if mode == "unconfirmed":
            game.ctx.pending_reward = {"cost": 60}
            raise TaskError("hunter_claim_unconfirmed", "未确认")
        after = ledger.record_reward(game, info["stamina"], 60, 300)
        receipt = {"after": after, "reward_verified": True, "cost": 60}
        info["confirmed_claim"] = receipt
        ledger.receipts.append(receipt)
        order.append("closed")
        return receipt

    async def wait(game, name, observer, *, timeout):
        assert timeout == 18 and name == target.target_name
        order.append("wait")
        return mode != "timeout"

    monkeypatch.setattr(hunter, "combat_probe", enter)
    monkeypatch.setattr(hunter, "claim_reward", claim)
    monkeypatch.setattr(hunter, "HunterObserver", lambda *args: SimpleNamespace(close=AsyncMock()))
    monkeypatch.setattr(hunter, "wait_hunter_respawn", wait)
    monkeypatch.setattr(hunter, "fight_hunter", AsyncMock(side_effect=lambda *a, **kw: order.append("fight") or {"cleared": True}))
    monkeypatch.setattr(hunter, "inspect_reward", AsyncMock(side_effect=lambda game, in_arena: order.append(("open", in_arena))))
    monkeypatch.setattr(hunter, "leave_hunter_arena", AsyncMock(side_effect=lambda game: order.append("exit")))
    if mode == "unconfirmed":
        with pytest.raises(TaskError) as error:
            await checklist_stamina(game, config)
        assert error.value.code == "hunter_claim_unconfirmed"
        assert error.value.details["stamina_spent"] == 0
        assert order == ["enter_fight_open", "claim"]
        return
    result = await checklist_stamina(game, config)
    expected = ["enter_fight_open", "claim", "closed"]
    if mode in {"success", "timeout"}:
        expected.append("wait")
    if mode == "success":
        expected.extend(["fight", ("open", True), "claim", "closed"])
    if mode == "timeout":
        assert result.details["stop_reason"] == "hunter_respawn_timeout"
    assert order == expected + ["exit"]
    count = 2 if mode == "success" else 1
    assert result.details["completed_count"] == count
    assert result.details["stamina_spent"] == count * 60
    assert result.details["stamina_after"] == balance - count * 60
    assert result.details["stamina_capacity"] == 300
    assert result.details["stamina_recovery_seconds"] == (300 - balance + count * 60) * 360
    assert result.details["stamina_full_at"] and "预计" in result.message


def test_ledger_locks_portions_before_regeneration_and_requires_feedback():
    ledger = StaminaLedger(240, 20)
    ledger.observe(139, 360)
    assert ledger.portions(60) == 1
    with pytest.raises(TaskError):
        ledger.confirm_claim(139, 60, reward_seen=False)
    assert ledger.current_stamina == 139 and ledger.spent == ledger.claims == 0
    assert ledger.confirm_claim(140, 60, reward_seen=True) == 80
    assert ledger.current_stamina == 80 and ledger.spent == 60 and ledger.claims == 1
    assert ledger.portions(60) == 0 and ledger.portions(40) == 1
    with pytest.raises(TaskError):
        ledger.confirm_claim(80, 60, reward_seen=True)
