"""Vehicle pose, map registration and bounded driving inputs."""

from __future__ import annotations

import asyncio
import math
import time
from functools import cache, wraps
from zipfile import BadZipFile

import cv2
import numpy as np

from cloud_nte.game.common.account_guard import NOTICE_REGION, stop_if_account_in_use
from cloud_nte.game.common.minimap import MINIMAP_ARROW_CENTER, vehicle_minimap_gray
from cloud_nte.game.modules.overworld.overworld_navigation import (
    MAP_LABEL,
    map_zoom_controls,
    reference,
)
from cloud_nte.runtime.browser import TaskError

from .routes import (
    GATE,
    INNER_FORK,
    ROUTE_REVISION,
    Point,
    RouteLeg,
    angle_diff_deg,
    bearing_deg,
    distance,
    segment_progress,
)
from .speed_control import dashboard_kmh
from .vision import (
    centered_road_map_fix,
    cruiser_speed_band,
    detect_vehicle_hud,
    detect_wanted_state,
    driver_damage_number,
    large_cruiser_hit,
    patrol_speed_kmh,
    police_driver_meter,
    road_map_at_max_zoom,
    south_gate_map_fix,
    south_gate_marker_below_arrow,
    stopped_police_meter,
    vehicle_landmark_fix,
    vehicle_minimap_fix,
    vehicle_minimap_step,
)

CHECKPOINT_REANCHOR_RADIUS = .030
DRIVE_VIDEO_WAIT_SECONDS = 30.
SEGMENT_STOP_REUSE_SECONDS = 5 * 60
ROAD_SPEED_RATES = {"zero": 0., "1-9": .009, "10-19": .020, "20+": .035}
ROAD_FIX_LIMITS = {"zero": .012, "1-9": .024, "10-19": .034, "20+": .046, "unknown": .028}
ROAD_BRIDGE_SECONDS = 1.25


async def driving_sample(game, source, previous, position):
    """Return a tile sample, or signal that a resumed stream needs a stopped map."""
    try:
        sample = await source.capture()
    except TaskError as error:
        if error.code != "no_video":
            raise
    else:
        if sample is not None or time.monotonic() - previous < .5:
            return sample, False

    await game.browser.input.release()
    started = time.monotonic()
    game.ctx.log(f"驾驶画面中断，已松键，在原会话等待视频恢复，最多 {DRIVE_VIDEO_WAIT_SECONDS:g} 秒")
    try:
        async with asyncio.timeout(DRIVE_VIDEO_WAIT_SECONDS):
            last = await game.site.video_status()
            while True:
                await asyncio.sleep(.5)
                await game.site.raise_service_error()
                video = await game.site.video_status()
                advanced = (video["current_time"] > last["current_time"] and
                            video["frames"] - video["dropped_frames"] > last["frames"] - last["dropped_frames"])
                last = video
                if not advanced or video["paused"]:
                    continue
                # A stalled canvas and the first dark frame after a map fade
                # cannot authorize input. frame() also verifies the bound UID.
                pixels = reference(await game.frame(fresh=True))
                await stop_if_account_in_use(game, await game.texts(NOTICE_REGION, fresh=False))
                if police_driver_meter(pixels) or stopped_police_meter(pixels):
                    game.ctx.log(f"等待 {time.monotonic()-started:.1f} 秒后已确认驾驶位，停稳复核车位")
                    return None, True
    except TimeoutError as error:
        raise TaskError("no_video", "等待超时，未确认驾驶画面恢复",
                        details={"position": position, "wait_seconds": DRIVE_VIDEO_WAIT_SECONDS}) from error


def limit_gate_map_reads(drive):
    @wraps(drive)
    async def limited(game, *args, **kwargs):
        game.gate_map_reads = {}
        game.gate_entry_fix = None
        game.gate_drive_stage = "警车起步"
        game.gate_approach_fixes = []
        game.gate_obstacle_recoveries = []
        game.gate_reentry_attempts = []
        game.gate_map_phase = "driving"
        try:
            result = await drive(game, *args, **kwargs)
            return {**result, "obstacle_recoveries": game.gate_obstacle_recoveries,
                    "gate_reentry_attempts": game.gate_reentry_attempts, "gate_map_reads": dict(game.gate_map_reads),
                    "gate_entry_fix": game.gate_entry_fix}
        except TaskError as exc:
            exc.details["gate_map_reads"] = dict(game.gate_map_reads)
            exc.details["gate_entry_fix"] = game.gate_entry_fix
            exc.details["drive_stage"] = game.gate_drive_stage
            exc.details["obstacle_recoveries"] = game.gate_obstacle_recoveries
            exc.details["gate_reentry_attempts"] = game.gate_reentry_attempts
            if game.gate_approach_fixes:
                exc.details["approach_fixes"] = game.gate_approach_fixes[-24:]
            raise
        finally:
            game.gate_map_phase = None
    return limited


async def _capture_failure_evidence(game, label: str, *, frame=None) -> str | None:
    capture = getattr(game, "capture_evidence", None)
    if not callable(capture):
        return None
    try:
        if frame is not None:
            return await capture(label, frame=frame, required=True)
        return await capture(label, fresh=True, required=True)
    except TypeError:
        try:
            return await capture(label)
        except Exception:
            return None
    except Exception:
        return None


async def preserve_drive_failure(game, error, *, frame=None):
    """Keep the failing scene as the step screenshot before F1 changes the HUD."""
    details = error.details
    if details.get("screenshot"):
        return
    scene = details.get("scene") or details.get("evidence")
    if not scene:
        scene = await _capture_failure_evidence(game, f"police_drive_failure_{time.time_ns()}", frame=frame)
    if scene:
        details.update(scene=scene, screenshot=scene, screenshot_source="before_wanted_recovery")


async def _capture_parked_failure_map(game, label: str, position: Point | None):
    opened = False
    try:
        frame = await game.frame(fresh=True)
        pixels = reference(frame)
        if not stopped_police_meter(pixels):
            if cruiser_speed_band(pixels) == "unknown":
                return None, None
            await game.browser.input.hold("Space", .45)
            frame = await game.frame(fresh=True)
            if not stopped_police_meter(reference(frame)):
                return None, None
        recent = getattr(game, "last_parked_world_map", None)
        if (recent and position is not None and distance(position, recent[1]) <= .003
                and time.monotonic() - recent[0] <= 6.):
            return await _capture_failure_evidence(game, label, frame=recent[2]), recent[2]
        if getattr(game, "gate_map_phase", None):
            return None, None
        await game.press("m", settle=.55)
        for _ in range(3):
            frame = await game.frame(fresh=True)
            if map_zoom_controls(reference(frame)):
                opened = True
                return await _capture_failure_evidence(game, label, frame=frame), frame
            await asyncio.sleep(.15)
        if await game.find("都市闲趣", MAP_LABEL, contains=True, fresh=True):
            opened = True
            frame = await game.frame(fresh=True)
            return await _capture_failure_evidence(game, label, frame=frame), frame
    except Exception:
        # Missing evidence must preserve the failure that stopped the patrol.
        return None, None
    finally:
        if opened:
            game.vehicle_map_opens = getattr(game, "vehicle_map_opens", 0) + 1
            try:
                await game.press("Escape", settle=.65)
                pixels = reference(await game.frame(fresh=True))
                if not stopped_police_meter(pixels) and map_zoom_controls(pixels):
                    await game.press("Escape", settle=.55)
            except Exception:
                pass
    return None, None


async def stop_if_driver_in_danger(game, frame, point, *, blocked_reason=None, repeated_contact=False):
    """Let the car escape an isolated hit; record sustained fire while barely moving."""
    pixels = reference(frame)
    slow = point is not None and cruiser_speed_band(pixels) in ("zero", "1-9")
    large = (getattr(game, "gate_crossing_only", False) or slow) and large_cruiser_hit(pixels)
    hit = large or driver_damage_number(pixels)
    prior = getattr(game, "police_last_vehicle_hit", None)
    now = time.monotonic()
    recent_contact_damage = bool(repeated_contact and blocked_reason and prior and point is not None
                                 and now - prior[0] <= 8. and distance(prior[1], point) <= .05)
    if not (hit or recent_contact_damage) or not detect_wanted_state(pixels).active:
        return False
    if large and point is not None:
        impacts = [(at, p) for at, p in getattr(game, "gate_large_impacts", []) if now - at <= 20.]
        if not impacts or now - impacts[-1][0] >= 1.25:
            impacts.append((now, point))
        game.gate_large_impacts = impacts
        stationary_hits = len(impacts) >= 2 and distance(impacts[-2][1], point) <= .012
        if (len(impacts) >= 3 or stationary_hits) and slow:
            blocked_reason = "低速下连续遭受大额车损"
    if hit and point is not None:
        game.police_last_vehicle_hit = (now, point)
    first_hit = getattr(game, "police_vehicle_damage", None) is None
    if not first_hit and not blocked_reason:
        return True
    if blocked_reason:
        await game.browser.input.release()
    scene = await game.capture_evidence(f"police_vehicle_damage_{time.time_ns()}", frame=frame, required=True)
    if first_hit:
        game.police_vehicle_damage = {"scene": scene, "position": point}
        game.ctx.log("观察到警车车身受击")
    if blocked_reason:
        raise TaskError("overworld_v2_driver_danger", blocked_reason + "，已确认车身受击，释放按键并立即消星",
                        details={"position": point, "scene": scene, "state": {"danger": blocked_reason}})
    return True


async def safe_abort(
    game,
    code: str,
    message: str,
    *,
    evidence_label: str = "overworld_v2_blocked",
    leg: RouteLeg | None = None,
    waypoint_index: int | None = None,
    position: Point | None = None,
    state: dict | None = None,
    capture_map: bool = False,
) -> None:
    """Immediately release all inputs, capture diagnostic evidence, and raise TaskError."""
    input_ctl = getattr(getattr(game, "browser", None), "input", None)
    if input_ctl is not None:
        await input_ctl.release()
    paired_evidence = capture_map or leg is not None
    if paired_evidence:
        evidence_label = f"{evidence_label}_{time.time_ns()}"
    evidence = await _capture_failure_evidence(game, evidence_label)
    details = {
        "leg_index": leg.index if leg else None,
        "leg_name": f"{leg.from_name}->{leg.to_name}" if leg else None,
        "terrain": leg.terrain if leg else None,
        "waypoint_index": waypoint_index,
        "position": list(position) if position is not None else None,
        "evidence": evidence,
        "state": state or {},
    }
    if paired_evidence:
        details["map_evidence"], map_frame = await _capture_parked_failure_map(game, f"{evidence_label}_map", position)
        if map_frame is not None:
            try:
                fix = _world_map_vehicle_fix(reference(map_frame))
                if fix is not None:
                    heading = math.degrees(fix[1]) % 360
                    details["map_pose"] = {"position": list(fix[0]), "heading": heading}
                    if leg is not None and waypoint_index is not None:
                        await record_segment_stop(game, leg.index, fix[0], heading, target=leg.points[waypoint_index])
            except Exception:
                # A resume reference is optional and must preserve the original failure.
                pass
    raise TaskError(code, message, details=details)


def _world_map_vehicle_fix(pixels):
    from cloud_nte.game.modules.overworld.overworld_patrol import camp_fix

    return centered_road_map_fix(pixels) or south_gate_map_fix(pixels) or camp_fix(pixels)


async def _camp_map_view(game, frame):
    from cloud_nte.game.modules.overworld.overworld_patrol import camp_fix, direction_marker

    too_small = False
    for zoom in (.369, .405, .448, .478):
        await game.tap(.05, 364 / 1080 if too_small else zoom, settle=.58)
        frame = await game.frame(fresh=True)
        pixels = reference(frame)
        if direction_marker(pixels, (960, 150)):
            await game.drag((.48, .23), (.48, .65), settle=.55)
            frame = await game.frame(fresh=True)
        elif direction_marker(pixels, (960, 930)):
            await game.drag((.48, .72), (.48, .32), settle=.55)
            frame = await game.frame(fresh=True)
        pixels = reference(frame)
        # A .010 parking radius spans fewer than four pixels on the wide map.
        # camp_fix uses an independent atlas calibrated to a width of 1030 px.
        fix = south_gate_map_fix(pixels, min_width=700) or camp_fix(pixels)
        if fix is not None:
            game.last_parked_world_map = time.monotonic(), fix[0], frame
            game.ctx.log("放大地图已按营区尺度和车位箭头配准")
            return fix[0], math.degrees(fix[1]) % 360
        wide = south_gate_map_fix(pixels)
        too_small = wide is not None
        if wide and distance(wide[0], GATE) > .22 and game.gate_map_phase in {"recovery", "alignment", "entry"}:
            game.last_parked_world_map = time.monotonic(), wide[0], frame
            game.ctx.log(f"宽图已确认当前位置 {wide[0][0]:.3f},{wide[0][1]:.3f}，位于门前校准区外")
            return wide[0], math.degrees(wide[1]) % 360
    await safe_abort(game, "overworld_v2_camp_map_unknown", "本次地图未同时确认营区边界与车位箭头，已停车留图",
                     evidence_label="overworld_v2_camp_map_unknown")


def _parked_map_state(frame, previous=None):
    """Only advancing video can confirm that a map toggle was missed."""
    if getattr(frame, "stale", False):
        return "stale"
    before = getattr(previous, "video_frames", None)
    now = getattr(frame, "video_frames", None)
    if previous is not None and (before is None or now is None or now <= before):
        return "unchanged"
    pixels = reference(frame)
    if map_zoom_controls(pixels):
        return "map"
    return "stopped" if stopped_police_meter(pixels) else "unknown"


async def _recheck_stopped_car(game, previous):
    # M is a toggle. Give the stream time to leave the dashboard, then check
    # for a forced logout even if the zero-speed digits are still visible.
    await stop_if_account_in_use(game, await game.texts(NOTICE_REGION, fresh=False))
    await asyncio.sleep(.4)
    frame = await game.frame(fresh=True)
    state = _parked_map_state(frame, previous)
    await stop_if_account_in_use(game, await game.texts(NOTICE_REGION, fresh=False))
    if state == "stopped" and await game.find("都市闲趣", MAP_LABEL, contains=True, fresh=False):
        state = "conflicting"
    return frame, state


async def _wait_for_parked_map(game, *, presses=1):
    """Wait out a fade. Allow one delayed retry only from a verified parked car."""
    for attempt in range(2):
        for _ in range(3):
            await asyncio.sleep(.2)
            frame = await game.frame(fresh=True)
            if _parked_map_state(frame) == "map":
                if attempt:
                    await stop_if_account_in_use(game, await game.texts(NOTICE_REGION, fresh=False))
                return frame
        try:
            await game.wait_text("都市闲趣", MAP_LABEL, contains=True, timeout=7)
        except TaskError as error:
            if error.code != "game_page_not_recognized":
                raise
            failure = error
        else:
            # Do not replace the OCR-confirmed frame with an unchecked capture.
            frame = await game.frame(fresh=False)
            await stop_if_account_in_use(game, await game.texts(NOTICE_REGION, fresh=False))
            if _parked_map_state(frame) in {"map", "unknown"}:
                return frame
            failure = TaskError("game_page_not_recognized", "地图文字与驾驶画面不一致",
                                details={"expected_text": "都市闲趣", "region": MAP_LABEL})

        # A delayed transition can outlast one slow OCR call or several
        # normal ones. Check both signals on the same new frame either way.
        frame = await game.frame(fresh=True)
        state = _parked_map_state(frame)
        if not attempt and state == "stopped":
            frame, state = await _recheck_stopped_car(game, frame)
        else:
            await stop_if_account_in_use(game, await game.texts(NOTICE_REGION, fresh=False))
        if state == "map":
            game.ctx.log("地图文字识别超时，新画面已确认缩放控件，继续核对车位")
            return frame
        if state == "unknown" and await game.find("都市闲趣", MAP_LABEL, contains=True, fresh=False):
            game.ctx.log("已在新画面确认地图文字，继续核对车位")
            return frame
        if not attempt and state == "stopped":
            game.ctx.log("等待开图超时，新画面仍为零速驾驶位，最后补按一次 M")
            await game.press("m", delay=200, settle=.8)
            presses += 1
            continue
        hits = await game.texts(MAP_LABEL, fresh=False)
        failure.details.update(
            map_open_presses=presses, map_open_state=state,
            map_video_frame=getattr(frame, "video_frames", None),
            map_ocr=[{"text": hit.text, "score": round(hit.score, 4)} for hit in hits],
        )
        await preserve_drive_failure(game, failure, frame=frame)
        raise failure


async def _open_stopped_map(game):
    await game.press("m", settle=.5)
    presses = 1
    first_frame = await game.frame(fresh=True)
    state = _parked_map_state(first_frame)
    if state == "stopped":
        first_frame, state = await _recheck_stopped_car(game, first_frame)
        if state == "stopped":
            game.ctx.log("大地图未打开，仪表仍为零速，重发一次 M")
            await game.press("m", settle=.65)
            presses += 1
            first_frame = await game.frame(fresh=True)
            state = _parked_map_state(first_frame)
    if state != "map":
        first_frame = await _wait_for_parked_map(game, presses=presses)
    game.vehicle_map_opens = getattr(game, "vehicle_map_opens", 0) + 1
    game.vehicle_map_visible = True
    return first_frame


async def _recenter_stopped_map(game):
    # Zooming sometimes keeps the last motorcycle at the center. Reopening
    # once at the saved zoom centers on the stationary cruiser, without a
    # long drag whose inertia varies with the frame rate.
    await game.press("Escape", settle=.7)
    game.vehicle_map_visible = False
    for _ in range(4):
        frame = await game.frame(fresh=True)
        if not getattr(frame, "stale", False) and stopped_police_meter(reference(frame)):
            game.ctx.log("放大后车位箭头在视野外，已核实零速，按当前缩放重新居中一次")
            return await _open_stopped_map(game)
        await asyncio.sleep(.2)
    await safe_abort(game, "overworld_v2_vehicle_map_unknown", "地图关闭后未确认零速驾驶画面",
                     evidence_label="overworld_v2_vehicle_map_return")


async def vehicle_map_fix(game):
    """Read the north-up map with the vehicle stationary. Close only the verified map."""
    from cloud_nte.game.modules.overworld.overworld_patrol import direction_marker

    phase = getattr(game, "gate_map_phase", None)
    if phase:
        reads = game.gate_map_reads
        if phase == "driving":
            await safe_abort(game, "overworld_v2_gate_map_limit", "南门行驶中禁止再次开图",
                             state={"phase": phase, "map_reads": dict(reads)})
        reads[phase] = reads.get(phase, 0) + 1
    first_frame = await _open_stopped_map(game)
    first = reference(first_frame)
    try:
        if phase in {"entry", "runup", "doorway", "alignment", "recovery", "final", "final_verify"}:
            return await _camp_map_view(game, first_frame)
        # Register the wide view only if the zoomed fix fails. The first
        # frame remains available for the same fallback after zooming.
        @cache
        def initial_map_fix():
            return _world_map_vehicle_fix(first) if phase == "road" else centered_road_map_fix(first)

        # At 9.1 the saved view was already at maximum zoom. Tapping the
        # thumb shrank the map and moved a stationary fix by .036. Still
        # require two stable fresh frames before reading the arrow below.
        if phase is not None or not (map_zoom_controls(first) and road_map_at_max_zoom(first)):
            await game.tap(.05, .369, settle=.35)
        previous = None
        recentered = False
        remaining = 7
        while remaining:
            remaining -= 1
            frame = await game.frame(fresh=True)
            if getattr(frame, "stale", False):
                previous = None
                continue
            pixels = reference(frame)
            sample = pixels[100:975:8,180:1730:8]
            stable = previous is not None and cv2.norm(sample, previous, cv2.NORM_L1) / sample.size < .65
            previous = sample.copy()
            if not stable:
                await asyncio.sleep(.09)
                continue
            fix = _world_map_vehicle_fix(pixels)
            if fix is not None:
                game.last_parked_world_map = time.monotonic(), fix[0], frame
                game.ctx.log("放大地图视野已稳定，已重新读取车位和车头")
                return fix[0], math.degrees(fix[1]) % 360
            if recentered:
                break
            # The edge indicator is not the vehicle. A wide map placed the
            # same stopped car .034 off the zoomed position on the north road.
            if (phase is None and map_zoom_controls(pixels)
                    and (direction_marker(pixels, (960, 150)) or direction_marker(pixels, (960, 930)))):
                centered = await _recenter_stopped_map(game)
                previous = reference(centered)[100:975:8,180:1730:8].copy()
                recentered = True
                remaining = 7
                continue
            if initial_map_fix() is not None:
                break
            if phase == "road" and remaining <= 4:
                # A saved, zoomed map can place both the road and camp beyond
                # the viewport. Recover from the same opening at a wider scale.
                await game.tap(.05, .53, settle=.55)
                wide_frame = await game.frame(fresh=True)
                wide_fix = _world_map_vehicle_fix(reference(wide_frame))
                if wide_fix is not None:
                    game.last_parked_world_map = time.monotonic(), wide_fix[0], wide_frame
                    return wide_fix[0], math.degrees(wide_fix[1]) % 360
                break
            await game.drag((.47, .30), (.47, .42), settle=.35)
            previous = None
        registered = None if recentered else initial_map_fix()
        if registered is not None:
            game.last_parked_world_map = time.monotonic(), registered[0], first_frame
            game.ctx.log("放大图未能配准，沿用本次停车时的全图定位")
            return registered[0], math.degrees(registered[1]) % 360
        await safe_abort(game, "overworld_v2_vehicle_map_unknown", "未确认警车在营区地图上的位置",
                         evidence_label="overworld_v2_vehicle_map_unknown")
    finally:
        try:
            if game.vehicle_map_visible:
                await game.press("Escape", settle=.40)
        finally:
            game.vehicle_map_visible = False


def _driving_minimap(pixels):
    return vehicle_minimap_gray(pixels)


def launch_reference(pixels, pose):
    """Pair the stationary world-map pose with the minimap before the first W."""
    from cloud_nte.game.modules.overworld.overworld_patrol import arrow
    mini = _driving_minimap(pixels)
    yaw = arrow(pixels, MINIMAP_ARROW_CENTER)
    bias = angle_diff_deg(pose[1], math.degrees(yaw)) if yaw is not None else 0.
    return pose, mini, bias


async def set_patrol_reference(game, position, heading):
    """Calibrate the minimap from a parked patrol starting position."""
    from cloud_nte.game.modules.overworld.overworld_patrol import arrow

    game.patrol_landmark_offset = None
    game.patrol_map_anchor = None
    game.gate_previous_mini = None
    game.gate_heading_bias = 0.
    game.patrol_last_pose_at = None
    for _ in range(8):
        pixels = reference(await game.frame(fresh=True))
        if stopped_police_meter(pixels) and arrow(pixels, MINIMAP_ARROW_CENTER) is not None:
            _, game.gate_previous_mini, game.gate_heading_bias = launch_reference(pixels, (position, heading))
            game.patrol_map_anchor = position, game.gate_previous_mini
            game.gate_last_fix_at = time.monotonic()
            game.patrol_last_pose_at = game.gate_last_fix_at
            landmark = vehicle_landmark_fix(pixels, with_name=True)
            if landmark and distance(position, landmark[1]) <= .04:
                offset = tuple(a - b for a, b in zip(position, landmark[1]))
                game.patrol_landmark_offset = landmark[0], offset
                game.ctx.log(f"停车标定，小地图车位修正 {offset[0]:+.3f},{offset[1]:+.3f}，车头修正 {game.gate_heading_bias:+.0f}°")
            return
        await asyncio.sleep(.12)


def _patrol_checkpoint_path(game, checkpoint):
    profile = getattr(game.browser, "profile", None)
    if profile is None:
        return None
    return profile / "police-checkpoints" / f"{ROUTE_REVISION}-{checkpoint[0]:.6f}-{checkpoint[1]:.6f}.npz"


def remember_patrol_checkpoint(game, checkpoint, position):
    """Keep only the local minimap crop from a map-confirmed, stationary visit."""
    path = _patrol_checkpoint_path(game, checkpoint)
    mini = getattr(game, "gate_previous_mini", None)
    if path is None or mini is None or distance(position, checkpoint) > CHECKPOINT_REANCHOR_RADIUS:
        return
    try:
        path.parent.mkdir(exist_ok=True)
        pending = path.with_suffix(".tmp")
        with pending.open("wb") as stream:
            np.savez_compressed(stream, minimap=mini, position=position)
        pending.replace(path)
    except OSError:
        game.ctx.log("停车点小地图参考未保存，本轮继续巡场")


def _checkpoint_motion(before, live, *, max_distance=.035):
    movement = vehicle_minimap_step(before, live, patrol=True, allow_sparse=True)
    if movement is None or math.hypot(*movement) > max_distance:
        return None
    reverse = vehicle_minimap_step(live, before, patrol=True, allow_sparse=True)
    if reverse is not None and math.hypot(*(a + b for a, b in zip(movement, reverse))) <= .005:
        return movement
    return None


def _checkpoint_vision_match(pixels, checkpoint, saved_reference):
    if saved_reference is not None:
        before, anchor = saved_reference
        movement = _checkpoint_motion(before, _driving_minimap(pixels))
        if movement is not None:
            return tuple(float(x + delta) for x, delta in zip(anchor, movement))
    return vehicle_minimap_fix(pixels, checkpoint, radius=.055)


async def record_segment_stop(game, next_leg, position, heading, *, target=None):
    """Pair the segment's freshly verified world-map stop with its driving frame."""
    from cloud_nte.game.modules.overworld.overworld_patrol import arrow

    game.browser.police_segment_stop = None
    for _ in range(4):
        pixels = reference(await game.frame(fresh=True))
        yaw = arrow(pixels, MINIMAP_ARROW_CENTER)
        if yaw is not None and stopped_police_meter(pixels):
            checkpoint = (next_leg, target) if target is not None else next_leg
            game.browser.police_segment_stop = (ROUTE_REVISION, checkpoint, time.monotonic(),
                                                position, heading, yaw, _driving_minimap(pixels))
            return
        if yaw is not None and cruiser_speed_band(pixels) in ("1-9", "10-19", "20+"):
            return
        await asyncio.sleep(.12)


async def resume_segment_stop(game, leg_index, *, target=None, leg_start=True):
    """Reuse a previous segment's map fix only while the vehicle is still there."""
    from cloud_nte.game.modules.overworld.overworld_patrol import arrow

    stop = getattr(game.browser, "police_segment_stop", None)
    game.browser.police_segment_stop = None
    checkpoints = [(leg_index, target)]
    if leg_start:
        checkpoints.append(leg_index)
    if (stop is None or stop[0] != ROUTE_REVISION or stop[1] not in checkpoints
            or time.monotonic() - stop[2] > SEGMENT_STOP_REUSE_SECONDS):
        return None
    _, _, _, position, heading, yaw, before = stop
    pixels = reference(await game.frame(fresh=True))
    if not stopped_police_meter(pixels):
        return None
    current = arrow(pixels, MINIMAP_ARROW_CENTER)
    if current is None or abs(angle_diff_deg(math.degrees(current), math.degrees(yaw))) > 8.:
        return None
    movement = _checkpoint_motion(before, _driving_minimap(pixels))
    if movement is None or math.hypot(*movement) > .004:
        return None
    game.ctx.log("小地图确认车辆仍停在原位，复用已核对的车位")
    return position, heading


async def reanchor_patrol_checkpoint(game, position, checkpoint, heading, stopped, *, require_reference=False):
    """Confirm a known road junction in two parked minimap frames before reopening the map."""
    from cloud_nte.game.modules.overworld.overworld_patrol import arrow

    if heading is None:
        return None
    saved_reference = None
    path = _patrol_checkpoint_path(game, checkpoint)
    if path is not None:
        try:
            with np.load(path, allow_pickle=False) as cached:
                mini, point = cached["minimap"], cached["position"]
                if (mini.shape == (176, 176) and mini.dtype == np.uint8 and point.shape == (2,)
                        and np.isfinite(point).all() and distance(point, checkpoint) <= CHECKPOINT_REANCHOR_RADIUS):
                    saved_reference = mini, point
        except (OSError, ValueError, KeyError, TypeError, EOFError, BadZipFile):
            pass
    if require_reference and saved_reference is None:
        return None
    first = _checkpoint_vision_match(stopped, checkpoint, saved_reference)
    if first is None or distance(first, checkpoint) > CHECKPOINT_REANCHOR_RADIUS or distance(first, position) > .015:
        return None
    pixels = reference(await game.frame(fresh=True))
    if not stopped_police_meter(pixels):
        return None
    point = _checkpoint_vision_match(pixels, checkpoint, saved_reference)
    yaw = arrow(pixels, MINIMAP_ARROW_CENTER)
    if (point is None or yaw is None or distance(point, first) > .007
            or distance(point, checkpoint) > CHECKPOINT_REANCHOR_RADIUS or distance(point, position) > .015):
        return None
    corrected_heading = (math.degrees(yaw) + getattr(game, "gate_heading_bias", 0.)) % 360
    if abs(angle_diff_deg(corrected_heading, heading)) > 18.:
        return None
    _, game.gate_previous_mini, _ = launch_reference(pixels, (point, corrected_heading))
    game.gate_last_fix_at = time.monotonic()
    game.patrol_last_pose_at = game.gate_last_fix_at
    game.patrol_odometry_distance = 0.
    game.patrol_local_checkpoints = getattr(game, "patrol_local_checkpoints", 0) + 1
    game.gate_speed_band = "zero"
    game.ctx.log(f"停车点已用小地图校准，车位 {point[0]:.3f},{point[1]:.3f}")
    return point, corrected_heading


async def relocalize_patrol(game, *, parked=False):
    if not parked:
        await _brake_to_rest(game, "Space")
    point, heading = await vehicle_map_fix(game)
    await set_patrol_reference(game, point, heading)
    game.patrol_odometry_distance = 0.
    game.patrol_last_map_recovery = point
    game.patrol_last_map_at = time.monotonic()
    game.patrol_map_relocalizations = getattr(game, "patrol_map_relocalizations", 0) + 1
    reason = "停车点校准" if parked else "小地图车位需复核"
    game.ctx.log(f"巡场定位恢复 #{game.patrol_map_relocalizations}，{reason}，车位 {point[0]:.3f},{point[1]:.3f}")
    game.gate_speed_band = "zero"
    return point, heading


def _road_speed_bridge(previous, point, heading, speed, now):
    """Use recent dashboard speed only until a minimap observation returns."""
    if previous is None or heading is None or speed not in ROAD_SPEED_RATES:
        return None
    old_point, old_heading, last_sample, visual_at = previous
    if old_point != point or now - visual_at > ROAD_BRIDGE_SECONDS:
        return None
    elapsed = now - last_sample
    if not 0. < elapsed <= .85:
        return None
    delta = angle_diff_deg(heading, old_heading)
    if abs(delta) > 45.:
        return None
    yaw = math.radians(old_heading + delta / 2)
    travel = min(elapsed, .65) * ROAD_SPEED_RATES[speed]
    return point[0] + travel * math.sin(yaw), point[1] - travel * math.cos(yaw)


async def read_vehicle_pose(
    game, *, last_position=None, map_fallback=False, patrol=False, minimap_travel_limit=.22, use_drive_help=True,
    motion_only=False, frame=None, pose_change_limit=None, road_bridge=False,
):
    from cloud_nte.game.modules.overworld.overworld_patrol import arrow
    if frame is None:
        frame = await game.frame(fresh=True)
    pixels = reference(frame)
    speed = cruiser_speed_band(pixels)
    # Sunlight can obscure the km/h label while both speed digits remain legible.
    if speed == "unknown" and (kmh := dashboard_kmh(pixels, speed)) is not None:
        speed = "20+" if kmh >= 20 else "10-19"
    if speed not in ("zero", "unknown"):
        game.last_parked_world_map = None
    in_vehicle = speed != "unknown" or police_driver_meter(pixels) or detect_vehicle_hud(pixels)
    if not in_vehicle and use_drive_help:
        in_vehicle = detect_vehicle_hud(pixels, drive_help_hits=await game.texts((.82,.45,.175,.45)))
    if not in_vehicle:
        return None, None, False
    game.gate_speed_band = speed
    road_tracking = not patrol and not motion_only and last_position is not None
    if road_tracking:
        game.gate_pose_estimated = False
    if patrol:
        game.patrol_speed_kmh = patrol_speed_kmh(pixels, speed)
    calibration = getattr(game, "patrol_landmark_offset", None) if patrol else None
    if motion_only:
        point = None
    elif calibration:
        landmark = vehicle_landmark_fix(pixels, with_name=True)
        point = landmark[1] if landmark else None
        if landmark and landmark[0] == calibration[0]:
            point = tuple(value + offset for value, offset in zip(point, calibration[1]))
    else:
        point = vehicle_landmark_fix(pixels)
    landmark_position = point
    if point is None and not motion_only and not patrol and last_position is not None:
        x, y = last_position
        if abs(x - GATE[0]) < .055 and INNER_FORK[1] - .025 <= y <= GATE[1] + .105:
            point = south_gate_marker_below_arrow(pixels)
    if point is None and not motion_only and last_position is not None:
        if road_tracking:
            point = vehicle_minimap_fix(pixels, last_position, radius=.095, allow_low_contrast=True)
        elif patrol and minimap_travel_limit > .22:
            point = vehicle_minimap_fix(pixels, last_position, allow_low_contrast=True)
        else:
            point = vehicle_minimap_fix(pixels, last_position)
    bearing = arrow(pixels, MINIMAP_ARROW_CENTER)
    heading = (math.degrees(bearing) + getattr(game, "gate_heading_bias", 0.)) % 360 if bearing is not None else None
    max_pose_change = .06 if patrol else .17
    if pose_change_limit is not None:
        max_pose_change = min(max_pose_change, pose_change_limit)
    sample_at = time.monotonic()
    last_pose_at = getattr(game, "patrol_last_pose_at", None) if patrol else None
    if last_pose_at is not None and speed in ("zero", "1-9"):
        # A recent low-speed frame should not jump across a parallel road.
        # Allow for template quantization and longer gaps during fixed input.
        max_pose_change = min(max_pose_change, .018 + .014 * (sample_at - last_pose_at))
    if point is not None and last_position is not None and distance(point, last_position) > max_pose_change:
        point = None
    mini = _driving_minimap(pixels)
    previous_mini = getattr(game, "gate_previous_mini", None)
    patrol_travel = getattr(game, "patrol_odometry_distance", 0.) if patrol else None
    tracked = None
    movement_length = 0.
    if (patrol or road_tracking or point is None) and previous_mini is not None and last_position is not None:
        can_track = (patrol_travel < minimap_travel_limit if patrol else
                     time.monotonic() - getattr(game, "gate_last_fix_at", 0) < (3 if map_fallback else 12))
        if can_track:
            if road_tracking:
                movement = _checkpoint_motion(previous_mini, mini, max_distance=min(.060, max_pose_change))
                if speed == "zero" and movement is not None and math.hypot(*movement) > ROAD_FIX_LIMITS[speed]:
                    movement = None
            else:
                movement = vehicle_minimap_step(previous_mini, mini, patrol=patrol or motion_only,
                                                allow_sparse=motion_only or patrol and minimap_travel_limit > .22)
            if movement is not None and math.hypot(*movement) <= max_pose_change:
                movement_length = math.hypot(*movement)
                tracked = tuple(float(a + b) for a, b in zip(last_position, movement))
    if patrol and point is None and tracked is None and last_position is not None:
        anchor = getattr(game, "patrol_map_anchor", None)
        if anchor is not None and distance(anchor[0], last_position) <= .045:
            motion = _checkpoint_motion(anchor[1], mini)
            if motion is not None:
                anchored = tuple(float(a + b) for a, b in zip(anchor[0], motion))
                if distance(anchored, last_position) <= max_pose_change:
                    tracked = anchored
                    movement_length = distance(anchored, last_position)
    tolerance = .010 if speed == "zero" else .018
    if (patrol or road_tracking) and point is not None and tracked is not None:
        disagreement = distance(point, tracked)
        if disagreement > tolerance:
            # The template can match a parallel road. Keep the measured motion instead.
            point = None
        elif landmark_position is None and disagreement:
            # Road matches are quantized to minimap pixels. An isolated match
            # should not jump the car across a waypoint while it is taking a bend.
            weight = min(.25, .003 / disagreement)
            point = tuple(a + weight * (b - a) for a, b in zip(tracked, point))
    if road_tracking and tracked is None and point is not None and distance(point, last_position) > ROAD_FIX_LIMITS[speed]:
        point = None
    if (road_tracking and point is None and landmark_position is not None and heading is not None
            and getattr(game, "police_pickup_position", None) is not None and distance(landmark_position, last_position) <= .12):
        # On the spawn bend a frozen track can disagree with the race flag.
        # Register the actual road in this frame before accepting the flag again.
        road = vehicle_minimap_fix(pixels, last_position, radius=.14, allow_low_contrast=True)
        if road is not None and distance(road, landmark_position) <= .020:
            point = landmark_position
            game.ctx.log("赛旗和公路形状已在同一帧确认车位，按当前车头继续驶向门口")
    if patrol and point is None and tracked is None and speed == "zero" and heading is not None:
        parked = getattr(game, "last_parked_world_map", None)
        if (parked is not None and last_position is not None and sample_at - parked[0] <= 6.
                and distance(last_position, parked[1]) <= .003):
            # Keep the stopped map anchor until a driving input invalidates it.
            point = parked[1]
    if point is not None:
        game.gate_last_fix_at = time.monotonic()
        if road_tracking:
            game.gate_pose_source = "landmark" if landmark_position is not None else "road"
        if patrol_travel is not None:
            game.patrol_odometry_distance = 0.
    elif tracked is not None:
        point = tracked
        if road_tracking:
            game.gate_pose_source = "minimap_motion"
        if patrol_travel is not None:
            game.patrol_odometry_distance = patrol_travel + movement_length
    if road_tracking and road_bridge and heading is not None:
        previous_road = getattr(game, "gate_road_motion", None)
        visual_at = sample_at
        if point is None:
            point = _road_speed_bridge(previous_road, last_position, heading, speed, sample_at)
            if point is not None:
                game.gate_pose_estimated = True
                game.gate_pose_source = "dashboard"
                visual_at = previous_road[3]
        if point is not None:
            game.gate_road_motion = point, heading, sample_at, visual_at
    if point is not None or (previous_mini is None and (heading is not None or not (patrol or motion_only))):
        game.gate_previous_mini = mini
        if patrol:
            game.patrol_last_pose_at = sample_at
    if (map_fallback and not patrol and heading is None and point is not None and last_position is not None
            and distance(last_position, point) > .004):
        heading = bearing_deg(last_position, point)
    if map_fallback and (point is None or heading is None):
        if patrol:
            game.ctx.log("连续小地图读数不足，停车复核一次")
            point, heading = await relocalize_patrol(game, parked=speed == "zero")
        else:
            await game.browser.input.hold("Space", .35)
            point, heading = await vehicle_map_fix(game)
            game.gate_heading_bias = 0.
            game.gate_previous_mini = None
        game.gate_last_fix_at = time.monotonic()
    return point, heading, True


def _roadside_pose(pixels):
    from cloud_nte.game.modules.overworld.overworld_patrol import arrow
    point = (vehicle_landmark_fix(pixels)
             or vehicle_minimap_fix(pixels, (.28, 1.56), radius=.19)
             or vehicle_minimap_fix(pixels, (.573, 1.520), radius=.16))
    chassis = arrow(pixels, MINIMAP_ARROW_CENTER)
    if point is not None and chassis is not None:
        return point, math.degrees(chassis) % 360
    return None


async def _brake_to_rest(game, key, *, observe_frame=None):
    ctl = game.browser.input
    await ctl.key_down(key)
    try:
        if observe_frame is None:
            await asyncio.sleep(.4)
        started = time.monotonic()
        for _ in range(16 if observe_frame else 12):
            frame = await game.frame(fresh=True)
            stopped = reference(frame)
            if getattr(game, "police_pickup_position", None) is not None:
                await stop_if_driver_in_danger(game, frame, None)
            if observe_frame is not None:
                await observe_frame(frame)
                if time.monotonic() - started < .4:
                    await asyncio.sleep(.08)
                    continue
            if stopped_police_meter(stopped):
                return stopped
            await asyncio.sleep(.12)
    finally:
        await ctl.key_up(key)
    await safe_abort(game, "overworld_v2_reverse_stop", "制动后未读到零速仪表",
                     evidence_label=f"police_brake_stop_{time.time_ns()}")


async def patrol_start_taps(ctl, steer=None, count=8, *, seconds=.15):
    """Start a stationary cruiser with the tap train measured at the southwest barracks."""
    try:
        if steer:
            await ctl.key_down(steer)
        for index in range(count):
            await ctl.hold("w", seconds)
            if index + 1 < count:
                await asyncio.sleep(.06)
    finally:
        if steer:
            await ctl.key_up(steer)


async def pulse_throttle(
    game,
    throttle_sec: float,
    coast_sec: float,
    *,
    steer_key: str | None = None,
    steer_seconds: float = .14,
) -> None:
    """Execute one slow `慢慢挪` pulse (`W` hold + coast) so nearby mobs flee peacefully."""
    ctl = game.browser.input
    game.last_parked_world_map = None
    if getattr(game, "police_first_gas_at", None) is None:
        game.police_first_gas_at = time.monotonic()
    await ctl.key_down("w")
    try:
        if steer_key in {"a", "d"}:
            await ctl.hold(steer_key, min(throttle_sec, steer_seconds))
            remaining = max(0.0, throttle_sec - min(throttle_sec, steer_seconds))
            if remaining > 0:
                await asyncio.sleep(remaining)
        else:
            await asyncio.sleep(throttle_sec)
    finally:
        await ctl.key_up("w")
    if coast_sec > 0:
        await asyncio.sleep(coast_sec)


def _on_outgoing_road(point, bend, next_point, width):
    progress = segment_progress(point, bend, next_point)
    return 0 < progress["t_raw"] <= 1 and progress["deviation"] <= width
