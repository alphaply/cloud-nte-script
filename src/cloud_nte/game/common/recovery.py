"""Recover a defeated party at a verified teleport tower, without consumables."""

import asyncio
import time
from dataclasses import asdict

from cloud_nte.runtime.browser import TaskError

RECOVERABLE = {"combat_defeat", "combat_party_down"}


async def teleport_nearby_tower(game):
    """Leave world combat using a visible, named tower, without opening party UI."""
    from cloud_nte.game.common.map_icons import cancel_pin_editor
    from cloud_nte.game.common.navigation import wait_teleport
    from cloud_nte.game.modules.city.city import confirm_owner_tower

    await game.browser.input.release()
    await game.ensure_map()
    await game.press("m", settle=1)
    for _ in range(5):
        if await cancel_pin_editor(game):
            continue
        towers = await game.markers("map_tower", (0.08, 0.08, 0.62, 0.87), fresh=True)
        if not towers:
            await asyncio.sleep(0.4)
            continue
        tower = min(towers, key=lambda hit: (hit.x - 0.5) ** 2 + (hit.y - 0.5) ** 2)
        await game.tap(tower.x, tower.y)
        if await cancel_pin_editor(game):
            continue
        await confirm_owner_tower(game)
        button = await wait_teleport(game, "维特海默塔")
        await game.tap(button.x, button.y)
        await game.wait_map()
        return
    raise TaskError("recovery_tower_missing", "当前地图未确认海默塔，停止传送")


async def heal_party_at_tower(game) -> bool:
    """Try the known tower first; only a missing/unconfirmed route is optional."""
    from cloud_nte.game.modules.city.city import teleport_owner_tower

    game.ctx.log("清体力开局恢复，打开一咖舍（卷叶榕大道店）详情定位附近的维特海默塔")
    try:
        await teleport_owner_tower(game)
    except TaskError as error:
        if error.status == "waiting_login" or error.code not in {
            "owner_teleport_missing", "owner_teleport_unconfirmed", "game_page_not_recognized",
        }:
            raise
        game.ctx.log(f"一咖舍附近的海默塔未确认（{error}），改找当前地图的海默塔")
        try:
            await teleport_nearby_tower(game)
        except TaskError as fallback:
            if fallback.status == "waiting_login" or fallback.code not in {
                "recovery_tower_missing", "owner_teleport_unconfirmed", "game_page_not_recognized",
                "domain_navigation_unconfirmed", "domain_locked",
            }:
                raise
            game.ctx.emit({"type": "log", "level": "warning",
                           "message": f"未找到可传送的维特海默塔（{fallback}），跳过恢复并继续清体力"})
            return False
    game.ctx.log("清体力开局已传送维特海默塔恢复全队状态")
    return True


async def recover_before_combat(game, target, info, config):
    """Do not start a new encounter with teammates already confirmed unavailable."""
    from cloud_nte.game.combat.combat_hud import observe

    if not config.revive_by_teleport:
        return None
    names = game.ctx.combat_party
    first = await observe(game)
    if first.active_slot not in range(1, len(names) + 1) or first.health_ratio is None:
        return None
    suspect = {i for i, usable in enumerate(first.party_usable[: len(names)], 1) if usable is False}
    if not suspect:
        return None
    await asyncio.sleep(0.3)
    second = await observe(game)
    if second.active_slot not in range(1, len(names) + 1) or second.health_ratio is None:
        return None
    confirmed = [i for i in suspect if second.party_usable[i - 1] is False]
    if second.observed_at <= first.observed_at or not confirmed:
        return None
    game.ctx.emit(
        {
            "type": "combat_event",
            "message": "战前连续画面确认队友不可用，先传送恢复",
            "details": {"kind": "preflight_recovery", "depleted_slots": confirmed},
        }
    )
    return await revive_party(game, target, info)


async def revive_party(game, target, info):
    from cloud_nte.game.combat.automatic_combat import prepare
    from cloud_nte.game.combat.combat_hud import observe
    from cloud_nte.game.common.navigation import goto_domain
    from cloud_nte.game.modules.city.city import teleport_owner_tower
    from cloud_nte.game.modules.stamina.farming import abandon_domain
    from cloud_nte.planning.routine import CombatConfig

    await game.browser.input.release()
    game.ctx.log("已停止战斗输入，退出挑战后传送恢复队伍")
    if target.category == "hunter":
        await game.ensure_map()
    else:
        await abandon_domain(game)
    # Domain entrances also offer teleportation, but the live weekly entrance
    # did NOT revive a fallen character. Use an explicitly identified tower.
    await teleport_owner_tower(game)
    # The phone can open during world combat while its party button is disabled.
    # Leave combat first; reading the party must never block the recovery route.
    await prepare(game, CombatConfig(), force=True)
    names = game.ctx.combat_party
    deadline, confirmed, hud = time.monotonic() + 12, 0, None
    while time.monotonic() < deadline:
        hud = await observe(game)
        healthy = (
            hud.active_slot in range(1, len(names) + 1)
            and hud.health_ratio is not None
            and hud.health_ratio > 0
            and all(value is True for value in hud.party_usable[: len(names)])
        )
        confirmed = confirmed + 1 if healthy else 0
        if confirmed >= 2:
            receipt = {
                "method": "teleport",
                "destination": "维特海默塔",
                "party": list(names),
                "hud": asdict(hud),
            }
            game.ctx.log("传送后连续两帧确认全队可用，恢复完成")
            game.ctx.emit({"type": "combat_recovery", "details": receipt})
            await game.capture_evidence("combat_teleport_recovered")
            restored = await goto_domain(game, target)
            if (
                restored["target_name"] != info["target_name"]
                or restored["reward_cost"] != info["reward_cost"]
                or restored["stamina"] < info["stamina"]
            ):
                raise TaskError(
                    "combat_recovery_state_changed",
                    "传送后副本或体力状态与挑战前不符，停止重试",
                    details={"before": info, "after": restored, "recovery": receipt},
                )
            info.update(restored)
            return receipt
        await asyncio.sleep(0.3)
    raise TaskError(
        "combat_recovery_unconfirmed",
        "传送后未确认全队恢复，停止再次进入挑战",
        details={"hud": asdict(hud) if hud else None},
    )
