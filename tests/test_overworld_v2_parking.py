import math
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from cloud_nte.game.modules.overworld_v2 import parking


def test_red_box_and_heading_are_separate_parking_requirements():
    assert parking.parked(parking.TARGET, 359.)
    assert parking.parked(parking.TARGET, 2.)
    assert not parking.parked(parking.TARGET, 357.)
    assert not parking.parked((.502, .913), 0.)
    assert not parking.parked((.511, .959), 0.)


def test_runup_needs_a_clear_line_all_the_way_to_the_target():
    x, y = parking.RUNUP
    assert parking.aligned_runup((x, y), 359.)
    assert not parking.aligned_runup((x + .003, y), 2.)
    assert not parking.aligned_runup((x + .011, y), 0.)
    assert not parking.aligned_runup((x, y - .014), 0.)
    assert parking.parking_move((x, .96), 359.9, 900.)[1] == 0


@pytest.mark.parametrize(("point", "yaw", "runup"), [
    ((.511, .959), 343., False),
    ((.48129, .90785), 335.7, False),  # Round 140 stopped beyond the turn.
    ((.526, .927), 336., False),
    ((.546099, 1.05401), 337.14, True),  # Its initial diagonal gate approach.
    ((.53597, 1.012), 341.56, True),
    ((.501, 1.040), 0., True),  # Already parallel, but in the wrong lane.
])
def test_manoeuvres_reach_the_requested_pose_in_vehicle_model(point, yaw, runup):
    arrived = parking.aligned_runup if runup else parking.parked
    for _ in range(20):
        if arrived(point, yaw):
            break
        step, turn = parking.parking_move(point, yaw, 900., runup=runup)
        delta = turn * 900 * step
        mid = math.radians(yaw + delta / 2)
        point = point[0] + step * math.sin(mid), point[1] - step * math.cos(mid)
        yaw = (yaw + delta) % 360.
    assert arrived(point, yaw)


async def test_parking_rechecks_boundary_before_returning(monkeypatch):
    target = parking.TARGET, parking.HEADING
    game = SimpleNamespace(browser=SimpleNamespace(input=AsyncMock()), ctx=SimpleNamespace(log=lambda _: None))
    # The second map opening puts the car outside. Drive, brake and confirm again.
    fix = AsyncMock(side_effect=[target, ((.526, .934), 343.), target, target])
    brake = AsyncMock()
    monkeypatch.setattr(parking, "vehicle_map_fix", fix)
    monkeypatch.setattr(parking, "_brake_to_rest", brake)
    x, yaw, moves = await parking.align_parking(game)
    assert (x, yaw) == target and len(moves) == 1
    assert fix.await_count == 4
    brake.assert_awaited_once_with(game, "Space")
