import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import cv2
import numpy as np
import pytest

from cloud_nte.browser import TaskError
from cloud_nte.game import heist_combat


def test_cloud_enemy_bar_and_red_carpet_do_not_confuse_the_detector():
    crop = cv2.imread(str(Path(__file__).parent / "fixtures/heist_enemy_bar.png"))
    carpet = cv2.imread(str(Path(__file__).parent / "fixtures/heist_red_carpet.png"))
    scene = np.zeros((1080, 1920, 3), dtype=np.uint8)
    scene[80:120, 840:1010] = crop
    scene[700:820, 800:1200] = carpet
    assert heist_combat.enemy_bars(scene, minimum_width=30) == [(864, 96, 122, 4)]
    scene[80:120, 840:1010] = 0
    assert not heist_combat.enemy_bars(scene)
    # A nearly depleted enemy remains relevant, but the player's HUD does not.
    scene[200:204, 700:712] = (40, 40, 240)
    scene[1010:1014, 810:930] = (40, 40, 240)
    assert heist_combat.enemy_bars(scene) == [(700, 200, 12, 4)]


@pytest.fixture
def combat_route(monkeypatch):
    clock = SimpleNamespace(now=0.)
    monkeypatch.setattr(heist_combat, "time", SimpleNamespace(monotonic=lambda: clock.now))
    route = SimpleNamespace(
        roles={"fighters": [3, 4], "runner": 2}, ROLE_FIGHTER="fighter", active_slot=4,
        held={"w"}, mouse_held=set(), pick=True, combat_mode=False,
        frames=SimpleNamespace(layout={"hud": (0, 0, 1, 1, 0, 0)}, size=(1, 1)),
        pixels=None, controls=SimpleNamespace(release=AsyncMock()),
        f_lock=asyncio.Lock(), observation_lock=asyncio.Lock(),
        game=SimpleNamespace(ctx=SimpleNamespace(log=Mock())),
        mouse_down=AsyncMock(), mouse_up=AsyncMock(), send_key=AsyncMock(),
        send_key_down=AsyncMock(), send_key_up=AsyncMock(),
        read_checkpoint=AsyncMock(),
    )
    async def read():
        route.pixels = np.zeros((1080, 1920, 3), dtype=np.uint8)
    async def sleep(seconds):
        clock.now += seconds
    async def switch(role, slots, confirmed):
        route.active_slot = slots[0]
    route.read_checkpoint.side_effect = read
    route.sleep = sleep
    route._begin_character_switch = AsyncMock(side_effect=switch)
    async def runner(**_):
        route.active_slot = 2
    route.switch_to_runner = AsyncMock(side_effect=runner)
    return route


async def test_absent_enemy_never_attacks_and_restores_route_capture(combat_route, monkeypatch):
    monkeypatch.setattr(heist_combat, "enemy_bars", lambda *_, **__: [])
    assert not await heist_combat.clear_door_combat(combat_route)
    combat_route.mouse_down.assert_not_awaited()
    combat_route._begin_character_switch.assert_not_awaited()
    assert combat_route.frames.size == (1, 1) and not combat_route.combat_mode
    assert combat_route.pick
    combat_route.send_key_down.assert_awaited_once_with("w")


async def test_upstream_jump_attack_cadence_returns_to_runner(combat_route, monkeypatch):
    monkeypatch.setattr(heist_combat, "enemy_bars", lambda *_, **__: [1] if
                        combat_route.mouse_down.await_count == 0 else [])
    events = []
    for name in ("send_key_down", "send_key_up", "mouse_down", "mouse_up", "send_key"):
        getattr(combat_route, name).side_effect = lambda *args, _name=name, **kw: events.append((_name, args, kw))
    original_sleep = combat_route.sleep
    async def sleep(seconds):
        events.append(("sleep", seconds))
        await original_sleep(seconds)
    combat_route.sleep = sleep
    assert await heist_combat.clear_door_combat(combat_route)
    assert combat_route._begin_character_switch.await_args_list == [
        (("fighter", [3], True), {})]
    assert events[:9] == [
        ("send_key_down", ("space",), {}), ("sleep", .05),
        ("mouse_down", (), {}), ("sleep", .05),
        ("send_key_up", ("space",), {}), ("sleep", .05),
        ("mouse_up", (), {}), ("sleep", .5),
        ("send_key", ("3",), {"down_time": .02})]
    combat_route.switch_to_runner.assert_awaited_once_with(check_switched=True)
    assert combat_route.active_slot == 2 and combat_route.pick
    assert not combat_route.combat_mode and combat_route.pixels is None
    assert combat_route.send_key_down.await_args.args == ("w",)


async def test_second_elevator_rotates_bursts_without_jump(combat_route, monkeypatch):
    monkeypatch.setattr(heist_combat, "skill_reading", lambda *args: SimpleNamespace(ready=True))
    monkeypatch.setattr(heist_combat, "enemy_bars", lambda *args, **kw:
                        [1] if combat_route.mouse_down.await_count < 6 else [])
    assert await heist_combat.clear_door_combat(combat_route, rotation=True)
    switches = [call.args[1][0] for call in combat_route._begin_character_switch.await_args_list]
    assert 3 in switches and 4 in switches
    keys = [call.args[0] for call in combat_route.send_key.await_args_list]
    assert "q" in keys and "e" in keys
    assert all(call.args[0] != "space" for call in combat_route.send_key_down.await_args_list)
    combat_route.switch_to_runner.assert_awaited_once_with(check_switched=True)


async def test_rotation_does_not_spam_unavailable_skills(combat_route, monkeypatch):
    monkeypatch.setattr(heist_combat, "skill_reading", lambda *args: SimpleNamespace(ready=False))
    await heist_combat.rotation_turn(combat_route, 4, {})
    combat_route.send_key.assert_not_awaited()
    assert combat_route.mouse_down.await_count == 3


@pytest.mark.parametrize("returns_to_fighter", [True, False])
async def test_ultimate_portrait_transition_never_attacks_with_the_wrong_slot(
        combat_route, monkeypatch, returns_to_fighter):
    monkeypatch.setattr(heist_combat, "skill_reading", lambda *args: SimpleNamespace(ready=True))
    async def ultimate(key, **_):
        if key == "q":
            combat_route.active_slot = 1
    async def settle(predicate, **_):
        assert not predicate()
        combat_route.active_slot = 3 if returns_to_fighter else 1
        return predicate()
    combat_route.send_key.side_effect = ultimate
    combat_route.wait_until = AsyncMock(side_effect=settle)
    await heist_combat.rotation_turn(combat_route, 3, {})
    combat_route.wait_until.assert_awaited_once()
    assert combat_route.mouse_down.await_count == (3 if returns_to_fighter else 0)


@pytest.mark.parametrize("failure", ["timeout", "cancel", "switch_back"])
async def test_combat_failure_releases_inputs_without_resuming_movement(
        combat_route, monkeypatch, failure):
    monkeypatch.setattr(heist_combat, "enemy_bars", lambda *_, **__: [1] if
                        failure != "switch_back" or combat_route.mouse_down.await_count == 0 else [])
    if failure == "cancel":
        combat_route.mouse_down.side_effect = asyncio.CancelledError
    elif failure == "switch_back":
        combat_route.switch_to_runner.side_effect = TaskError("switch", "switch failed")
    with pytest.raises(asyncio.CancelledError if failure == "cancel" else TaskError):
        await heist_combat.clear_door_combat(combat_route)
    combat_route.controls.release.assert_awaited()
    assert not combat_route.held and not combat_route.mouse_held and not combat_route.pick
    assert not combat_route.combat_mode and combat_route.frames.size == (1, 1)
    assert all(call.args != ("w",) for call in combat_route.send_key_down.await_args_list)
