"""Recover a defeated party at a verified teleport tower, without consumables."""

import asyncio
import time
from dataclasses import asdict

from cloud_nte.browser import TaskError

RECOVERABLE = {"combat_defeat", "combat_party_down"}


async def revive_party(game, target, info):
    from cloud_nte.game.automatic_combat import prepare
    from cloud_nte.game.city import teleport_owner_tower
    from cloud_nte.game.combat_hud import observe
    from cloud_nte.game.farming import abandon_domain
    from cloud_nte.game.navigation import goto_domain
    from cloud_nte.routine import CombatConfig

    await game.browser.input.release()
    game.ctx.log("已停止战斗输入，退出挑战后传送恢复队伍")
    if target.category == "hunter":
        await game.ensure_map()
    else:
        await abandon_domain(game)
    await prepare(game, CombatConfig(), force=True)
    names = game.ctx.combat_party
    # Domain entrances also offer teleportation, but the live weekly entrance
    # did NOT revive a fallen character. Use an explicitly identified tower.
    await teleport_owner_tower(game)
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
