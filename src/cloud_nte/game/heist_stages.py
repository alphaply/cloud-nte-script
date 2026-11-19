"""Stage boundaries around the original route, without duplicating its inputs."""

from cloud_nte.browser import TaskError
from cloud_nte.game.heist_routes.HeistPathB import HeistPathB

STAGES = ("elevator1", "elevator2", "loot", "extraction")


class StageComplete(Exception):
    """An intentional diagnostic stop, followed by the caller's safe retreat."""


class BrowserHeistPathB(HeistPathB):
    async def lg2_wp1_remains(self):
        if not self.exit_state[1]:
            await self.wait_for_gallery_scanner()
        await super().lg2_wp1_remains()


async def run_staged_route(adapter, roles, *, stop_after=None, start_floor=0):
    if stop_after is not None and stop_after not in STAGES:
        raise ValueError(f"Unknown heist stage: {stop_after}")
    if start_floor not in (0, 1, 2) or adapter.floor != start_floor:
        raise ValueError("Resume requires the confirmed floor")
    if roles["route"] == "A":
        from cloud_nte.game.heist_routes.HeistPathA import HeistPathA
        route = HeistPathA(adapter)
    elif roles["route"] == "C":
        from cloud_nte.game.heist_routes.HeistPathC import HeistPathC
        route = HeistPathC(adapter)
    else:
        route = BrowserHeistPathB(adapter)
    adapter.game.ctx.log(f"粉爪 {roles['route']} 路线开始，从{('接待大厅', 'LG1', 'LG2')[start_floor]}执行")
    completed = []
    boundary = 0

    async def skipped():
        pass

    if start_floor:
        for name in dir(type(route)):
            if name.startswith("goto_lg1") or (start_floor == 2 and name.startswith("lg1_wp")):
                setattr(route, name, skipped)

    async def finish(stage, *, verified):
        if adapter.held or adapter.mouse_held or adapter.pick:
            raise TaskError("heist_stage_not_stationary", "阶段边界仍在输入，停止诊断")
        details = {"stage": stage, "verified": verified, "floor": adapter.floor}
        completed.append(details)
        adapter.checkpoint(f"stage_complete:{stage}")
        adapter.game.ctx.log(f"粉爪阶段完成：{stage}，楼层 LG{adapter.floor}")
        await adapter.scene_checkpoint(f"stage_complete_{stage}")
        if stage == stop_after:
            raise StageComplete

    async def floor_settled():
        nonlocal boundary
        boundary += 1
        if boundary <= start_floor:
            return
        await adapter.wait_team_ui_settle()
        await finish(f"elevator{adapter.floor}", verified=True)

    # Both B branches already wait at the two elevator destinations. Keep their
    # original run_path, including its clear-combat and exit-selection branches.
    route.wait_team_ui_settle = floor_settled
    if roles["route"] == "C":
        second_elevator = route.lg1_wp5_Cankou

        async def confirm_second_elevator():
            await second_elevator()
            await floor_settled()

        route.lg1_wp5_Cankou = confirm_second_elevator
    loot_end = route.lg2_wp4

    async def finish_loot():
        await loot_end()
        # Finishing recorded loot movement is not proof of an item count.
        # Rewards are only verified by the real extraction result screen.
        await finish("loot", verified=False)

    route.lg2_wp4 = finish_loot
    try:
        await route.run_path()
    except StageComplete:
        return {"stages": completed, "stopped_after": stop_after,
                "exit_state": route.exit_state, "extraction_panel": False}
    return {"stages": completed, "exit_state": route.exit_state,
            "extraction_panel": True}
