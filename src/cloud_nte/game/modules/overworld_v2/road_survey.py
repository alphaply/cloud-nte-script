"""Survey low-speed patrol inputs against stationary north-up map fixes."""
import asyncio
import json
import time

import cv2

from cloud_nte.game.common.minimap import minimap_patch
from cloud_nte.game.inspection.control import InspectionControl
from cloud_nte.game.modules.overworld.overworld_navigation import reference
from cloud_nte.runtime.browser import TaskError

from .routes import PATROL_BRAKE_RELEASE_SEC, distance
from .vehicle_control import (
    _brake_to_rest,
    patrol_start_taps,
    set_patrol_reference,
    vehicle_map_fix,
)


class PatrolSamplingControl(InspectionControl):
    segment = ""

    async def dispatch(self, event):
        result = await super().dispatch(event)
        if event["type"] == "take" and result:
            self.segment = str(event.get("segment", ""))[:24]
        return result


async def supervised_lane(game, cmd):
    """Allow takeover during a live survey and end the step on handback."""
    from cloud_nte.game.inspection.viewer import InspectionViewer

    from .routes import build_route
    viewer = InspectionViewer(game.browser, game.ctx.artifact_dir, control=True)
    continuous = cmd["stage"] == "manual_handoff" and cmd.get("continuous") is True
    if continuous:
        viewer.control = PatrolSamplingControl(game.browser)
    viewer.loop = asyncio.get_running_loop()
    control = viewer.control
    task = None
    try:
        viewer.start_server()
        control.ready = True
        path = game.ctx.artifact_dir / "manual_handoff.json"
        pending = path.with_suffix(".tmp")
        pending.write_text(json.dumps({"url": viewer.control_url}), encoding="utf-8")
        pending.replace(path)
        if cmd["stage"] == "survey_lane":
            legs = build_route()
            index = int(cmd["leg_index"])
            if not 1 <= index <= len(legs):
                raise ValueError("踩点路段越界")
            task = control.start_step(survey_lane(game, legs[index - 1], int(cmd["first"]), int(cmd["last"])),
                                      "营内低速巡线")
        else:
            game.ctx.log("正在等待人工接管警车，交还后停在当前现场")
        while not control.quit_requested:
            if control.returned:
                if not continuous:
                    break
                try:
                    await record_handback(game, cmd, control.segment)
                except TaskError as exc:
                    game.ctx.log(f"停车采样未完成，可再次接管：{exc}")
                if control.segment.strip() == "结束采样":
                    break
                control.returned = False
                control.ready = True
                game.ctx.log("本段已交还，可以接管下一段")
            if task and task.done() and not control.active:
                return task.result()
            await control.expire()
            await asyncio.sleep(.10)
    finally:
        await viewer.__aexit__(None, None, None)
    if continuous:
        return {"stage": cmd["stage"], "finished": True}
    return await record_handback(game, cmd, cmd.get("checkpoint"))


async def record_handback(game, cmd, checkpoint):
    result = {"stage": cmd["stage"], "handed_back": True,
              "evidence": await game.capture_evidence(f"police_manual_handoff_{time.time_ns()}", fresh=True)}
    if cmd.get("sample_stop") is True:
        from cloud_nte.game.inspection.pause import PHONE_REGION

        from .vision import police_driver_meter
        result["checkpoint"] = checkpoint
        try:
            if not police_driver_meter(reference(await game.frame(fresh=True))) and await game.find(
                "环期赏令", PHONE_REGION, fresh=True, score=.9
            ):
                await game.press("Escape", settle=.4)
            pos, heading = await vehicle_map_fix(game)
            result.update(position=pos, heading=heading)
        except TaskError as exc:
            result.update(position=None, heading=None, error=exc.code)
        with (game.ctx.artifact_dir / "manual_patrol_stops.jsonl").open("a", encoding="utf-8") as out:
            print(json.dumps(dict(time=time.time(), **result), ensure_ascii=False), file=out)
        if result.get("error"):
            game.ctx.log(f"人工巡点 {checkpoint} 已留图，停车坐标未取得：{result['error']}")
        else:
            game.ctx.log(f"人工巡点 {checkpoint} 已记录，停车位置 {pos}，车头 {heading:.0f}°")
    return result


async def sample_drive(game, gear, steer, seconds, waypoint=None, taps=1, groups=1):
    ctl = game.browser.input
    if gear not in ("w", "s") or steer not in (None, "a", "d") or not 0 <= seconds <= 4:
        raise ValueError("手动挪车需要 W/S、可选 A/D 及 0–4 秒时长")
    from .vision import (
        cruiser_speed_band,
        detect_vehicle_hud,
        police_driver_meter,
        stopped_police_meter,
    )
    for _ in range(10):
        frame = reference(await game.frame(fresh=True))
        if police_driver_meter(frame) or stopped_police_meter(frame) or detect_vehicle_hud(frame):
            break
        await asyncio.sleep(.15)
    else:
        raise TaskError("manual_drive_meter", "手动挪车前未读到驾驶仪表")
    samples = game.ctx.artifact_dir / "patrol-road-samples"
    samples.mkdir(exist_ok=True)
    stamp = time.time_ns()
    def save_minimap(pixels, label):
        tile = minimap_patch(pixels, 60, 45, 253, 235)
        (samples / f"{stamp}-{label}.png").write_bytes(cv2.imencode(".png", tile)[1].tobytes())

    save_minimap(frame, "before")
    bands = []
    for _ in range(groups):
        try:
            if waypoint:
                await patrol_start_taps(ctl, steer, taps)
            else:
                if steer:
                    await ctl.key_down(steer)
                if seconds:
                    await ctl.hold(gear, seconds)
        finally:
            await ctl.release()
        rolling = reference(await game.frame(fresh=True))
        band = cruiser_speed_band(rolling)
        bands.append(band)
        if waypoint and band == "1-9":
            await asyncio.sleep(.30)
        await _brake_to_rest(game, "Space")
        if band != "1-9":
            break
    (samples / f"{stamp}-meter.png").write_bytes(cv2.imencode(".png", rolling[920:1020,750:1120])[1].tobytes())
    stopped = reference(await game.frame(fresh=True))
    save_minimap(stopped, "after")
    pos, heading = await vehicle_map_fix(game)
    with (samples / "samples.jsonl").open("a", encoding="utf-8") as out:
        print(json.dumps(dict(stamp=stamp, gear=gear, steer=steer, seconds=seconds,
                              position=pos, heading=heading, waypoint=waypoint, taps=taps,
                              groups=len(bands), speed_bands=bands, speed_band=band)), file=out)
    return {"stage": "manual_drive", "position": pos, "heading": heading, "speed_band": band}


async def sample_brake_gate(game, gear):
    """Try one short release of the service brake with the accelerator held."""
    from .vision import cruiser_speed_band, stopped_police_meter

    if gear not in ("w", "s"):
        raise ValueError("油门刹车测试需要 W 或 S")
    start = reference(await game.frame(fresh=True))
    if not stopped_police_meter(start):
        raise TaskError("manual_drive_meter", "油门刹车测试需要先停稳车辆")
    ctl = game.browser.input
    frames = {}
    release_seconds = None

    try:
        await ctl.key_down("Space")
        await ctl.key_down(gear)
        await asyncio.sleep(PATROL_BRAKE_RELEASE_SEC)
        frames["brake_held"] = await game.frame(fresh=True)
        if cruiser_speed_band(reference(frames["brake_held"])) == "zero":
            await ctl.key_up("Space")
            released_at = time.monotonic()
            await asyncio.sleep(PATROL_BRAKE_RELEASE_SEC)
            await ctl.key_down("Space")
            reapplied_at = time.monotonic()
            release_seconds = round(reapplied_at - released_at, 3)
            # The screenshot request can delay key events on the same browser.
            # Capture only after sending the brake key so it cannot lengthen the release.
            frames["near_reapply"] = await game.frame(fresh=True)
            await asyncio.sleep(max(0., PATROL_BRAKE_RELEASE_SEC - (time.monotonic() - reapplied_at)))
            frames["brake_reapplied"] = await game.frame(fresh=True)
            if not stopped_police_meter(reference(frames["brake_reapplied"])):
                await asyncio.sleep(.50)
                frames["brake_settled"] = await game.frame(fresh=True)
    finally:
        await ctl.release()
    await _brake_to_rest(game, "Space")
    bands = {phase: cruiser_speed_band(reference(frame)) for phase, frame in frames.items()}
    stamp = time.time_ns()
    evidence = {phase: await game.capture_evidence(f"patrol_brake_{stamp}_{phase}", frame=frame, required=True)
                for phase, frame in frames.items()}
    game.ctx.log(f"原地 Space 刹车测试，{gear.upper()} 保持，松刹 {release_seconds} 秒，仪表 {bands}")
    return {"stage": "manual_drive", "gear": gear, "release_seconds": release_seconds,
            "speed_bands": bands, "evidence": evidence}


async def survey_lane(game, leg, first, last):
    if not 1 <= first <= last < len(leg.points):
        raise ValueError("踩点起止折点超出当前路段")
    pos, heading = await vehicle_map_fix(game)
    game.patrol_last_map_recovery = None
    game.patrol_map_relocalizations = 0
    game.patrol_odometry_distance = 0.
    await set_patrol_reference(game, pos, heading)
    from dataclasses import replace

    from .driving import cruise_leg
    road = replace(leg, points=leg.points[:last + 1])
    result = await cruise_leg(game, road, first_waypoint=first, start_position=pos,
                              initial_heading=heading, stop_at_end=True,
                              outgoing_point=leg.points[last + 1] if last + 1 < len(leg.points) else None)
    await _brake_to_rest(game, "Space")
    pos, heading = await vehicle_map_fix(game)
    error = distance(pos, road.end)
    evidence = await game.capture_evidence(f"police_road_{leg.index}_{last}", fresh=True, required=True)
    if error > .035:
        raise TaskError("patrol_checkpoint_offset", f"停车核对偏离路段终点 {error:.3f}",
                        details={"position": pos, "minimap_position": result.position, "evidence": evidence})
    game.ctx.log(f"路段 {leg.index} 巡点 {last} 已停车核对，车位 {pos[0]:.3f},{pos[1]:.3f}")
    return {"stops": [dict(index=last, position=pos, heading=heading, evidence=evidence)],
            "pulses": result.pulses, "speed_band_samples": dict(result.speed_samples),
            "map_relocalizations": game.patrol_map_relocalizations}
