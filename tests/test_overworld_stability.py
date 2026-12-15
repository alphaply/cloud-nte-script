"""Replay stopped map fixes from partial patrols without a game session."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import numpy as np
import pytest

from cloud_nte.game.modules.overworld import overworld_navigation as nav
from cloud_nte.game.modules.overworld_v2 import camp_drive as drive
from cloud_nte.game.modules.overworld_v2 import routes
from cloud_nte.runtime.browser import TaskError

ENTRY = (.857709, .312890)
RAIL = (.868082, .382906)
SIGN = (.429319, .380033)


def cruiser(monkeypatch, point, heading):
    parked = np.zeros((1080, 1920, 3), np.uint8)
    game = SimpleNamespace(
        browser=SimpleNamespace(input=SimpleNamespace(release=AsyncMock())),
        ctx=SimpleNamespace(log=lambda _: None), capture_evidence=AsyncMock(return_value="scene.png"),
        last_parked_world_map=(0, None, parked), patrol_map_relocalizations=0, camp_waits=[],
    )
    car = drive.CampCar(game, None, point, heading)
    car.keys = AsyncMock(return_value=1)
    monkeypatch.setattr(drive.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(drive, "_brake_to_rest", AsyncMock(return_value=parked))
    return car


def replay(car, poses):
    samples = iter(poses)

    async def measure(**_):
        car.position, car.heading = next(samples)
        car.observed_heading = car.heading
        return "zero"

    car.measure = measure


@pytest.mark.parametrize("heading,corrections", [(123.41, 0), (114., 1)])
async def test_bridge_entry_requires_a_confirmed_stop_and_measured_exit(monkeypatch, heading, corrections):
    leg = routes.build_demo_route()[8]
    car = cruiser(monkeypatch, ENTRY, heading)
    exit_pose = ((leg.end[0] + .002, leg.end[1] + .004), 155.)
    poses = [(ENTRY, heading)]
    if corrections:
        poses.append(((.847, .304), 155.))
    replay(car, [*poses, (ENTRY, 123.41), (leg.points[3], 155.), (leg.points[4], 155.), exit_pose])
    monkeypatch.setattr(drive, "vehicle_map_fix", AsyncMock(side_effect=[*poses, exit_pose]))
    result = await drive.drive_leg(car, leg, (), 2, False, 2)
    assert result.stuck_recoveries == corrections
    assert [event["name"] for event in result.bridge_events] == ["东北斜桥入口", "东北斜桥驶出"]
    assert [stop["map_pose"]["heading"] for stop in car.game.camp_waits] == [poses[-1][1]]
    assert sum(call.kwargs["reverse"] for call in car.keys.await_args_list) == corrections
    assert all(call.args[1] <= 7. for call in car.keys.await_args_list)


@pytest.mark.parametrize("heading,budget,attempts", [(114., 5, 2), (114., 0, 0), (85., 5, 0)])
async def test_bridge_failed_adjustment_preserves_evidence_and_never_counts_stop(
        monkeypatch, heading, budget, attempts):
    car = cruiser(monkeypatch, ENTRY, heading)
    car.measure = AsyncMock(return_value="zero")
    monkeypatch.setattr(drive, "vehicle_map_fix", AsyncMock(return_value=(ENTRY, heading)))
    with pytest.raises(TaskError) as failure:
        await drive.drive_leg(car, routes.build_demo_route()[8], (), 2, False, budget)
    assert failure.value.code == "overworld_v2_bridge_off_deck"
    assert failure.value.details["map_pose"]["heading"] == heading
    assert not car.game.camp_waits and car.keys.await_count == attempts
    assert all(call.kwargs["reverse"] for call in car.keys.await_args_list)


async def test_bridge_rail_requires_continuous_deck_and_verified_retreat(monkeypatch):
    leg = routes.build_demo_route()[8]
    car = cruiser(monkeypatch, (.867, .373), 155.)
    exit_pose = ((leg.end[0] + .002, leg.end[1] + .004), 155.)
    backed = ((.866, .369), 166.)
    replay(car, [((.867, .373), 155.), (RAIL, 153.89), backed, (leg.points[4], 155.), exit_pose])
    monkeypatch.setattr(drive, "vehicle_map_fix", AsyncMock(side_effect=[(RAIL, 153.89), backed, exit_pose]))
    result = await drive.drive_leg(car, leg, (), 5, False, 2)
    assert result.completed and result.stuck_recoveries == 1
    assert result.bridge_events[0]["point"] == exit_pose[0]
    reverse, = [call for call in car.keys.await_args_list if call.kwargs["reverse"]]
    assert reverse.args[1] <= 7. and reverse.args[0] > 155.


async def test_bridge_account_loss_releases_without_further_map_input(monkeypatch):
    car = cruiser(monkeypatch, ENTRY, 114.)
    car.measure = AsyncMock(side_effect=["zero", TaskError("account_in_use", "账号占用")])
    fix = AsyncMock(return_value=(ENTRY, 114.))
    monkeypatch.setattr(drive, "vehicle_map_fix", fix)
    with pytest.raises(TaskError) as failure:
        await drive.drive_leg(car, routes.build_demo_route()[8], (), 2, False, 2)
    assert failure.value.code == "account_in_use"
    assert car.game.browser.input.release.await_count == 2
    fix.assert_awaited_once()


@pytest.mark.parametrize("clearance", [True, False])
async def test_west_row_sign_reenters_east_bypass_only_after_measured_retreat(monkeypatch, clearance):
    leg = routes.build_demo_route()[15]
    car = cruiser(monkeypatch, SIGN, 202.93)
    car.relocalize = AsyncMock()
    now = 0.

    async def tick(_):
        nonlocal now
        now += 4.

    async def back(car, aim, axis, *, stop_at, seconds):
        assert axis == 1 and stop_at <= .365 and seconds < 3.
        if clearance:
            car.position = (.438, .362)

    replay(car, [(SIGN, 202.93), *((point, 185.) for point in leg.points[1:])])
    monkeypatch.setattr(drive, "time", SimpleNamespace(monotonic=lambda: now, time_ns=lambda: 1))
    monkeypatch.setattr(drive.asyncio, "sleep", tick)
    monkeypatch.setattr(drive, "back_to_clearance", back)
    if clearance:
        result = await drive.drive_leg(car, leg, (), 2, False, 1)
        assert result.completed and result.stuck_recoveries == 1
    else:
        with pytest.raises(TaskError) as failure:
            await drive.drive_leg(car, leg, (), 2, False, 1)
        assert failure.value.details["waypoint_index"] == 2
        car.keys.assert_not_awaited()


@pytest.mark.parametrize("status", ["取消追踪", "追踪", "unknown", "account_in_use"])
async def test_untrack_reopens_once_and_only_uses_new_camp_fix(monkeypatch, status):
    frame = SimpleNamespace(pixels=np.zeros((1080, 1920, 3), np.uint8))
    game = SimpleNamespace(
        frame=AsyncMock(return_value=frame), find=AsyncMock(return_value=None),
        ctx=SimpleNamespace(log=lambda _: None), tap=AsyncMock(), ensure_map=AsyncMock(),
        capture_evidence=AsyncMock(return_value="failed.png"),
    )
    missing = TaskError("game_page_not_recognized", "未见面板")
    panel = SimpleNamespace(text="废弃演训场")
    button = SimpleNamespace(text=status, x=.85, y=.89)
    game.wait_text = AsyncMock(side_effect=[missing, missing, missing if status == "unknown" else panel,
                                           button, SimpleNamespace(text="追踪")])
    opened, closed = AsyncMock(), AsyncMock()
    select = AsyncMock(return_value=True)
    if status == "account_in_use":
        select.side_effect = TaskError(status, "账号占用")
    monkeypatch.setattr(nav, "open_map", opened)
    monkeypatch.setattr(nav, "close_guidance_map", closed)
    monkeypatch.setattr(nav, "cancel_pin_editor", AsyncMock(return_value=False))
    monkeypatch.setattr(nav, "map_zoom_controls", lambda _: True)
    monkeypatch.setattr(nav, "camp_map_marker", lambda _: None)
    monkeypatch.setattr(nav, "find_north", AsyncMock(side_effect=[(800, 300), (801, 301), (940, 470)]))
    monkeypatch.setattr(nav, "tap_landmark", select)
    monkeypatch.setattr(nav.asyncio, "sleep", AsyncMock())
    if status in {"unknown", "account_in_use"}:
        with pytest.raises(TaskError) as failure:
            await nav.untrack_ground(game)
        if status == "account_in_use":
            assert failure.value.code == status
            closed.assert_not_awaited()
            return
        assert failure.value.code == "overworld_map_location"
    else:
        await nav.untrack_ground(game)
        game.ensure_map.assert_awaited_once()
    assert opened.await_count == 2
    closed.assert_awaited_once_with(game)
    assert select.await_args.args == (game, (940, 470), "camp")
    assert game.tap.await_count == int(status == "取消追踪")


@pytest.mark.parametrize("cleared", [True, False])
async def test_bridge_failure_requires_zero_stars_before_partial_result(monkeypatch, cleared):
    from contextlib import nullcontext

    from cloud_nte.game.modules.overworld_v2 import workflow

    game = SimpleNamespace(ctx=SimpleNamespace(account_state={}, persist_state=AsyncMock()),
                           browser=SimpleNamespace(input=SimpleNamespace(release=AsyncMock())))
    monkeypatch.setattr(workflow, "periods", lambda _: ["day:2026-12-15"])
    pickup = AsyncMock(return_value={"boarding": {}})
    monkeypatch.setattr(workflow, "pickup_with_retries", pickup)
    monkeypatch.setattr(workflow, "collect_patrol_pickups", lambda *_: nullcontext())
    monkeypatch.setattr(workflow, "_wanted_driver", AsyncMock(return_value=True))
    clear = AsyncMock(return_value={"wanted_cleared": cleared})
    monkeypatch.setattr(workflow, "stage_clear_wanted_via_tutorial", clear)

    async def blocked(*_, on_checkpoint, **kwargs):
        for leg in routes.build_demo_route()[:8]:
            on_checkpoint(leg.to_name)
        raise TaskError("overworld_v2_bridge_off_deck", "东北斜桥入口停车复核未对正桥面")

    monkeypatch.setattr(workflow, "stage_drive_to_gate_and_patrol", blocked)
    if cleared:
        result = await workflow.run(game, SimpleNamespace())
        assert result.status == "partial" and len(result.details["run_visited_legs"]) == 8
    else:
        with pytest.raises(TaskError) as failure:
            await workflow.run(game, SimpleNamespace())
        assert failure.value.code == "overworld_v2_bridge_off_deck"
    clear.assert_awaited_once_with(game, from_driver=True)
    pickup.assert_awaited_once()


@pytest.mark.parametrize("position,reverse", [((.845, .296), False), ((.861, .330), True)])
async def test_early_or_late_stop_requires_another_stationary_fix(monkeypatch, position, reverse):
    leg = routes.build_demo_route()[8]
    car = cruiser(monkeypatch, ENTRY, 155.)
    exit_pose = ((leg.end[0] + .002, leg.end[1] + .004), 155.)
    replay(car, [(ENTRY, 155.), (ENTRY, 155.), (leg.points[3], 155.), (leg.points[4], 155.), exit_pose])
    monkeypatch.setattr(drive, "vehicle_map_fix", AsyncMock(side_effect=[(position, 155.), (ENTRY, 155.), exit_pose]))
    result = await drive.drive_leg(car, leg, (), 2, False, 1)
    assert result.stuck_recoveries == 1
    car.keys.assert_awaited_once()
    assert car.keys.await_args.kwargs["reverse"] is reverse
    assert car.game.camp_waits[0]["position"] == ENTRY


async def test_rail_contact_without_measured_clearance_cannot_resume(monkeypatch):
    leg = routes.build_demo_route()[8]
    car = cruiser(monkeypatch, (.867, .373), 155.)
    replay(car, [((.867, .373), 155.), (RAIL, 153.89), ((.866, .369), 166.)])
    monkeypatch.setattr(drive, "vehicle_map_fix", AsyncMock(return_value=(RAIL, 153.89)))
    with pytest.raises(TaskError) as failure:
        await drive.drive_leg(car, leg, (), 5, False, 3)
    assert failure.value.code == "overworld_v2_bridge_off_deck"
    assert failure.value.details["map_pose"]["position"] == RAIL
    assert [call.kwargs["reverse"] for call in car.keys.await_args_list] == [False, True]
