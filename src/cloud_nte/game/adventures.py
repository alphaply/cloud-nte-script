"""Explicit route availability until browser checkpoints pass acceptance."""

from cloud_nte.browser import TaskError
from cloud_nte.plans import PENDING_MODULES


async def run_adventure(game, config, kind):
    if kind == "weekly_safes":
        from cloud_nte.game.weekly_safes import weekly_safes

        return await weekly_safes(game, config)
    if kind == "overworld":
        from cloud_nte.game.overworld import overworld

        return await overworld(game, config)
    if kind == "witch":
        from cloud_nte.game.witch import witch

        return await witch(game, config)
    if kind == "heist":
        from cloud_nte.game.heist import heist

        return await heist(game, config)
    raise TaskError("module_unavailable", PENDING_MODULES.get(kind, "此路线尚未就绪"))
