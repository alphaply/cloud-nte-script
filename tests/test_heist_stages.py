from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from cloud_nte.game.heist_stages import run_staged_route
from scripts.audit_heist_routes import RouteTrace, browser_digest


class StageTrace(RouteTrace):
    def __init__(self, method, exit_number):
        super().__init__(method, exit_number, asynchronous=True)
        self.floor = 0
        self.held, self.mouse_held, self.pick = set(), set(), False
        self.game = SimpleNamespace(ctx=SimpleNamespace(log=Mock()))

    async def wait_team_ui_settle(self):
        self.invoke("wait_team_ui_settle")
        self.floor += 1

    def checkpoint(self, label):
        pass

    async def wait_for_gallery_scanner(self):
        # The browser samples a stationary aisle. No upstream movement is added.
        pass

    async def scene_checkpoint(self, label, *, wait=0.):
        if wait:
            self.invoke("sleep", wait)


@pytest.mark.parametrize("method", [0, 1])
@pytest.mark.parametrize("exit_number", [1, 2, 3])
async def test_stage_boundaries_preserve_both_routes_and_closed_exit_fallback(method, exit_number):
    adapter = StageTrace(method, exit_number)
    result = await run_staged_route(adapter, {"route": "B"})
    assert adapter.digest() == await browser_digest("HeistPathB", method, exit_number)
    assert [stage["stage"] for stage in result["stages"]] == ["elevator1", "elevator2", "loot"]
    assert result["extraction_panel"] and not result["stages"][-1]["verified"]


async def test_route_a_uses_its_own_lobby_and_shift_branch():
    adapter = StageTrace(0, 2)
    result = await run_staged_route(adapter, {"route": "A"})
    assert adapter.digest() == await browser_digest("HeistPathA", 0, 2)
    assert result["extraction_panel"]


@pytest.mark.parametrize("stage,floor", [("elevator1", 1), ("elevator2", 2)])
async def test_diagnostic_stops_at_confirmed_floor_without_claiming_extraction(stage, floor):
    adapter = StageTrace(0, 3)
    result = await run_staged_route(adapter, {"route": "B"}, stop_after=stage)
    assert result["stopped_after"] == stage and adapter.floor == floor
    assert result["stages"][-1] == {"stage": stage, "verified": True, "floor": floor}
    assert not result["extraction_panel"] and adapter.exit_probes == 0


async def test_zankou_confirms_second_floor_before_loot():
    adapter = StageTrace(2, 3)
    result = await run_staged_route(adapter, {"route": "C"}, stop_after="elevator2")
    assert adapter.floor == 2 and result["stopped_after"] == "elevator2"
    assert adapter.exit_probes == 0


@pytest.mark.parametrize("start_floor", [1, 2])
async def test_resume_skips_completed_elevators_and_preserves_remaining_stages(start_floor):
    adapter = StageTrace(0, 3)
    adapter.floor = start_floor
    result = await run_staged_route(adapter, {"route": "B"}, start_floor=start_floor)
    assert adapter.floor == 2
    assert [s["stage"] for s in result["stages"]] == (["elevator2", "loot"] if start_floor == 1 else ["loot"])
    assert result["extraction_panel"]
