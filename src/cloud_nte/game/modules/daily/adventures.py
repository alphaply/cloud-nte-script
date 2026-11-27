"""Explicit route availability until browser checkpoints pass acceptance."""

from cloud_nte.planning.plans import PENDING_MODULES
from cloud_nte.runtime.browser import TaskError


async def run_adventure(game, config, kind):
    if kind == "overworld":
        from cloud_nte.game.modules.overworld.overworld import overworld

        return await overworld(game, config)
    if kind == "overworld_v2":
        from cloud_nte.game.modules.overworld_v2 import run

        return await run(game, config)
    if kind == "witch":
        from cloud_nte.game.modules.daily.witch import witch

        return await witch(game, config)
    if kind == "heist":
        from cloud_nte.game.modules.heist.task import heist

        return await heist(game, config)
    raise TaskError("module_unavailable", PENDING_MODULES.get(kind, "此路线尚未就绪"))
