"""Full state machine and diagnostic survey entrypoint for police-car overworld v2."""

from __future__ import annotations

import asyncio
import time
from copy import deepcopy
from dataclasses import dataclass, replace
from itertools import count
from typing import Any, Literal

import cv2
import numpy as np

from cloud_nte.game.common.party import prepare_combat_party
from cloud_nte.game.common.results import StepResult, complete, skip
from cloud_nte.game.common.visual import GameFrame, normalized_text
from cloud_nte.game.modules.overworld.overworld_field import field_hud, minimap
from cloud_nte.game.modules.overworld.overworld_minimap import minimap_position
from cloud_nte.game.modules.overworld.overworld_navigation import (
    DRIVE_HELP,
    autodrive,
    clear_quest,
    mount,
    phone_gate,
    reference,
    track_ground,
    untrack_ground,
)
from cloud_nte.game.modules.overworld.overworld_progress import periods, total_drops
from cloud_nte.game.modules.overworld_v2.vision import (
    DOOR_TILE,
    EXIT_CONFIRM_ROI,
    F1_GUIDE_TITLE_ROI,
    F1_TUTORIAL_LIST_ROI,
    F1_TUTORIAL_TAB_ROI,
    INTERACT_ROI,
    PHONE_MENU_ROI,
    TIME_CONFIRM_ROI,
    TIME_DIAL_OCR_ROI,
    TIME_TITLE_ROI,
    WANTED_BANNER_ROI,
    bike_offset,
    clock_target_point,
    detect_exit_confirm,
    detect_tutorial_screen,
    detect_wanted_state,
    filter_drive_interaction,
    find_cruiser,
    flashing_roof_vehicle,
    front_door_landmark,
    highlighted_interaction_y,
    interaction_bar_visible,
    melee_flag_offset,
    melee_minimap,
    melee_offset,
    nearby_vehicle,
    parse_time_display,
    patrol_indicator_side,
    police_driver_hud,
    police_driver_meter,
    positive_police_speed,
    read_party_vitality,
    rear_plate_visible,
    road_cross_section,
    road_geometry,
    sample_frame_diagnostics,
    scenery_shift,
    selected_drive_row,
    selected_drive_tile,
    stealth_ready,
    stopped_police_meter,
    track_cruiser,
    vehicle_candidates,
    wanted_from_corner,
)
from cloud_nte.runtime.browser import TaskError

from .departure import departure_mode, start_toward_camp
from .driving import CruiseResult, at_calibrated_fork_start, cruise_route
from .routes import (
    GATE,
    INNER_FORK,
    ROUTE_REVISION,
    angle_diff_deg,
    bearing_deg,
    build_route,
    distance,
    SHALLOW_WATER_EXIT,
    segment_progress,
    shallow_bank_recovery,
    south_exit_leg,
)
from .south_gate import drive_to_camp_gate
from . import parking
from .vehicle_control import (
    _brake_to_rest,
    _roadside_pose,
    launch_reference,
    record_segment_stop,
    resume_segment_stop,
    safe_abort,
    set_patrol_reference,
    vehicle_map_fix,
)

POLICE_ROUND_TARGET_SECONDS = 20 * 60
POLICE_ACCEPTANCE_LIMIT_SECONDS = 30 * 60

SURVEY_STAGES = (
    "manual_handoff",
    "manual_drive", "survey_lane",
    "plan",
    "prepare",
    "flag",
    "camp_ride",
    "untrack_camp",
    "time_10am",
    "wanted",
    "npc_jump",
    "acquire",
    "accept_boarding",
    "camera_motion_probe",
    "detention",
    "boarding",
    "stealth",
    "stealth_probe",
    "driving",
    "gate",
    "tutorial",
    "returned",
)


@dataclass(frozen=True)
class OverworldV2Defaults:
    wanted_method: Literal["npc_attack"] = "npc_attack"
    include_northwest: bool = False
    cruise_throttle_sec: float = 0.28
    cruise_coast_sec: float = 0.22
    max_stuck_retries: int = 3
    target_camp_hour: int = 10


def get_settings(config: Any) -> OverworldV2Defaults:
    """Resolve `config.overworld_v2` with safe fallbacks when absent."""
    raw = getattr(config, "overworld_v2", None)
    if raw is None:
        return OverworldV2Defaults()
    return OverworldV2Defaults(
        wanted_method="npc_attack",
        cruise_throttle_sec=float(getattr(raw, "cruise_throttle_sec", 0.28)),
        cruise_coast_sec=float(getattr(raw, "cruise_coast_sec", 0.22)),
        max_stuck_retries=int(getattr(raw, "max_stuck_retries", 3)),
        target_camp_hour=int(getattr(raw, "target_camp_hour", 10)),
    )


class OverworldV2Journal:
    """Daily persistence adapter storing v2 progress under `overworld_v2` (`v2:YYYY-MM-DD`)."""

    def __init__(self, game, config):
        self.ctx = game.ctx
        self.config = config
        day_iso = periods(config)[0].removeprefix("day:")
        self.day = f"v2:{day_iso}"
        state = (getattr(self.ctx, "account_state", None) or {}).get("overworld_v2", {})
        self.daily = deepcopy(state.get(self.day, {"rounds": []}))
        self.daily.setdefault("rounds", [])
        self.before_run = deepcopy(self.daily)

    async def commit(self):
        key, value = self.day, self.daily
        persist = getattr(self.ctx, "persist_state", None)
        if persist is None:
            raise TaskError("state_unconfirmed", "当前会话无法保存锄地 v2 进度")
        await persist("overworld_v2", key, deepcopy(value))
        if self.ctx.account_state is None:
            self.ctx.account_state = {}
        self.ctx.account_state.setdefault("overworld_v2", {})[key] = deepcopy(value)

    def current_round(self, maximum: int = 1) -> dict | None:
        rounds = self.daily["rounds"]
        if rounds and not rounds[-1].get("finished"):
            current = rounds[-1]
            if current.get("route_revision") != ROUTE_REVISION:
                current.pop("position", None)
                current.pop("patrol_photos", None)
                current.pop("telemetry", None)
                current.update(route_revision=ROUTE_REVISION, stage="init", visited_legs=[], stuck_recoveries=0)
            return current
        if len(rounds) >= maximum:
            return None
        entry = {
            "stage": "init",
            "route_revision": ROUTE_REVISION,
            "visited_legs": [],
            "materials": {},
            "stuck_recoveries": 0,
            "finished": False,
        }
        rounds.append(entry)
        return entry


def report(journal: OverworldV2Journal, settings: OverworldV2Defaults, reason: str) -> dict:
    """Build structured StepResult/error summary for overworld_v2."""
    rounds = journal.daily.get("rounds", [])
    before = journal.before_run.get("rounds", [])
    old_materials = total_drops({"rounds": before})
    materials = total_drops({"rounds": rounds})
    planned_legs = len(
        build_route(
            cruise_throttle_sec=settings.cruise_throttle_sec,
            cruise_coast_sec=settings.cruise_coast_sec,
        )
    )
    visited = []
    for index, round_data in enumerate(rounds):
        old = before[index].get("visited_legs", ()) if index < len(before) else ()
        visited.extend(leg for leg in round_data.get("visited_legs", ()) if leg not in old)
    last = rounds[-1] if rounds else {}
    return {
        "route": "废弃演训场（警车版 v2）",
        "game_day": journal.day.removeprefix("v2:").removeprefix("day:"),
        "stop_reason": reason,
        "wanted_method": settings.wanted_method,
        "include_northwest": False,
        "route_revision": ROUTE_REVISION,
        "total_legs": planned_legs,
        "completed_legs": len(last.get("visited_legs", [])) if last.get("route_revision") == ROUTE_REVISION else 0,
        "run_visited_legs": visited,
        "materials": materials,
        "run_materials": {
            name: count - old_materials.get(name, 0)
            for name, count in materials.items()
            if count > old_materials.get(name, 0)
        },
        "rounds": [deepcopy(r) for r in rounds],
    }


async def _log(game, msg: str) -> None:
    log_fn = getattr(getattr(game, "ctx", None), "log", None)
    if callable(log_fn):
        log_fn(msg)


async def select_canhong(game):
    for attempt in range(3):
        vitality = read_party_vitality(reference(await game.frame(fresh=True)))
        if vitality.active_slot == 1:
            return
        if attempt < 2:
            await game.press("1", settle=.45)
    await safe_abort(game, "overworld_v2_character_unconfirmed", "未确认残虹已在场")


async def verify_canhong_party(game):
    party = await prepare_combat_party(game, 1)
    if party.get("slot") != 1:
        await safe_abort(
            game,
            "overworld_v2_party_mismatch",
            "未确认已启用第 1 队",
            evidence_label="overworld_v2_party_mismatch",
            state={"party": party},
        )
    members = party.get("members", ())
    if not members or members[0] != "残虹":
        await safe_abort(game, "overworld_v2_canhong_mismatch", "第 1 队 1 号位未确认是残虹",
                         state={"members": members})
    return party


async def stage_prepare(game) -> dict:
    """Stage 1: teleport to the south phone booth before activating Canhong."""
    await _log(game, "v2 准备阶段：先传送演训场南侧电话亭，到站后核对第 1 队和残虹")
    await game.dismiss_reward()
    if await game.find("使用复活道具", (.25, .16, .50, .16), fresh=True, score=.90):
        await game.click_text("取消", (.18, .58, .36, .22), timeout=4)
    if await game.find("下车", DRIVE_HELP, contains=True, fresh=True):
        await game.press("f", settle=1.0)
    detention_info = None
    from cloud_nte.game.modules.overworld_v2.detention import detention_entry, leave_detention

    if await detention_entry(game):
        await _log(game, "v2 准备阶段：检测到当前位于拘留所，执行交罚款出狱并传送电话亭")
        detention_info = await leave_detention(game, teleport=True)

    await clear_quest(game)
    phone = "active" if detention_info is not None and detention_info.get("phone") == "active" else None
    if phone is None:
        phone = await phone_gate(game, teleport=True)
    if phone == "locked":
        return {"detention": detention_info, "phone": phone, "arrival": None}

    party = await verify_canhong_party(game)
    await select_canhong(game)
    return {"detention": detention_info, "party": party, "phone": phone, "arrival": "演训场南侧电话亭"}


async def stage_flag_and_camp(game) -> dict:
    await _log(game, "追踪废弃演训场，在 v1 公路停车点下车")
    await track_ground(game, reuse_guidance=True)
    await mount(game)
    await autodrive(game)
    pixels = reference(await game.frame(fresh=True))
    if not field_hud(pixels):
        await safe_abort(game, "overworld_v2_parking_unknown", "停车后未确认角色已下车")
    parking = await game.capture_evidence(f"police_parking_{time.time_ns()}", fresh=False, required=True)
    await _log(game, f"已在演训场停车点下车，保存现场 {parking}")
    await _log(game, "打开大地图，选择废弃演训场并取消目的地追踪")
    try:
        await untrack_ground(game)
    except TaskError as exc:
        await _log(game, f"取消演训场追踪未完成：{exc.message}")
        await game.ensure_map()
        raise
    await _log(game, "已核对废弃演训场目的地追踪关闭，开始步行准备")
    return {"parking": "废弃演训场公路停车点", "evidence": parking}


async def stage_set_camp_time(game, *, target_hour: int = 10, weather: str | None = None) -> dict:
    """Stage 3: open phone `时间系统`, drag clock clockwise to `target_hour`:00, optional weather, confirm."""
    await _log(game, f"v2 时间同步：打开手机时间系统，调整至 {target_hour:02d}:00" + (f"（{weather}）" if weather else ""))
    if not await game.find("时间系统", TIME_TITLE_ROI, contains=True, fresh=True):
        if not await game.find("时间系统", PHONE_MENU_ROI, contains=True, fresh=True):
            await game.phone()
        await game.click_text("时间系统", PHONE_MENU_ROI, contains=True, timeout=8, settle=0.9)
        await game.wait_text("时间系统", TIME_TITLE_ROI, contains=True, timeout=8)

    if weather:
        weather_hit = await game.find(weather, (0.15, 0.82, 0.56, 0.14), contains=True, fresh=True)
        if weather_hit is not None:
            await game.tap(weather_hit.x, weather_hit.y, settle=0.45)

    dial_center = (0.50, 0.47)
    dial_rx = 0.125
    dial_ry = dial_rx * 16.0 / 9.0

    def _within_target(obs: tuple[int, int] | None) -> bool:
        if obs is None:
            return False
        obs_min = obs[0] * 60 + obs[1]
        tgt_min = (target_hour % 24) * 60
        diff = abs(obs_min - tgt_min)
        return min(diff, 1440 - diff) <= 30

    observed_time = parse_time_display(await game.texts(TIME_DIAL_OCR_ROI, fresh=True))
    for _ in range(10):
        if _within_target(observed_time):
            break
        if observed_time is not None:
            current_hour = observed_time[0] + observed_time[1] / 60.0
            cw_hours = (target_hour - current_hour) % 24.0
            step_hours = min(5.0, max(0.5, cw_hours))
            start_pt = clock_target_point(current_hour, center=dial_center, rx=dial_rx, ry=dial_ry)
            end_pt = clock_target_point(
                (current_hour + step_hours) % 24.0, center=dial_center, rx=dial_rx, ry=dial_ry
            )
            await game.drag(start_pt, end_pt, settle=0.55)
        else:
            target_pt = clock_target_point(target_hour, center=dial_center, rx=dial_rx, ry=dial_ry)
            await game.tap(target_pt[0], target_pt[1], settle=0.55)
        time_hits = await game.texts(TIME_DIAL_OCR_ROI, fresh=True)
        observed_time = parse_time_display(time_hits)
        if _within_target(observed_time):
            break

    if not _within_target(observed_time):
        await safe_abort(
            game,
            "overworld_v2_time_sync_failed",
            f"未能将时间系统调整为 {target_hour:02d}:00",
            evidence_label="overworld_v2_time_failed",
            state={"observed_time": observed_time, "target_hour": target_hour},
        )

    confirmed = False
    if await game.find("确认", TIME_CONFIRM_ROI, contains=True, fresh=True):
        await game.click_text("确认", TIME_CONFIRM_ROI, contains=True, timeout=6, settle=1.0)
        confirmed = True
    # The clock can ignore close inputs throughout its time-change animation.
    close_deadline = time.monotonic() + (30 if confirmed else 8)
    while time.monotonic() < close_deadline:
        if field_hud(reference(await game.frame(fresh=True))):
            await asyncio.sleep(.30)
            if field_hud(reference(await game.frame(fresh=True))):
                break
            continue
        # Escape closes both the clock and the phone. The clock's visible ×
        # has ignored mouse clicks in the cloud client even after the animation.
        await game.press("Escape", settle=.7)
    else:
        await safe_abort(game, "map_not_ready", "调时后未确认已返回大世界",
                         evidence_label="overworld_v2_time_exit_failed")
    return {"target_hour": target_hour, "weather": weather, "observed_time": list(observed_time), "confirmed": confirmed}


async def _read_wanted_frame(game) -> tuple[bool, int, np.ndarray]:
    pixels = reference(await game.frame(fresh=True))
    wanted = detect_wanted_state(pixels)
    return wanted.active, wanted.stars, pixels


def _has_npc_interact(hits) -> bool:
    """Return True when the HUD `F 飞鸟` interaction bar is visible (rejecting distant overhead nameplates)."""
    excluded = ("配合调查", "调查", "驾驶", "乘坐", "下车")
    valid = [h for h in hits if h.score >= 0.65]
    texts = [normalized_text(h.text) for h in valid]
    if any(any(bad in t for bad in excluded) for t in texts):
        return False
    for h, t in zip(valid, texts):
        if "飞鸟" in t and "夜鸮" not in t and "队长" not in t:
            # Fixed HUD `F 飞鸟` pill sits around x in [0.56, 0.70], y in [0.50, 0.63];
            # distant world-space floating nameplates appear above y=0.50 or alongside `「夜鸮」队长`.
            if 0.56 <= h.x <= 0.70 and 0.50 <= h.y <= 0.63 and not any(
                "夜鸮" in other or "队长" in other for other in texts
            ):
                return True
    return False


def _minimap_heading_deg(pixels: np.ndarray) -> float | None:
    """Estimate current player heading (0=North, 90=East) from the yellow minimap arrow (head - tail)."""
    from cloud_nte.game.modules.overworld_v2.vision import minimap_arrow_heading

    return minimap_arrow_heading(pixels)


async def _turn_camera(ctl, total_dx: float) -> None:
    """Send relative horizontal mouse movement in safe ±100px pulses (Welink drops/clips huge deltas)."""
    remaining = float(total_dx)
    while abs(remaining) >= 4.0:
        step = max(-100.0, min(100.0, remaining))
        await ctl.move_relative(int(round(step)), 0)
        remaining -= step
        if abs(remaining) >= 4.0:
            await asyncio.sleep(0.04)


async def _turn_camera_deg(game, delta_deg: float) -> None:
    """Turn 3D camera by `delta_deg` using trusted browser mouse motion (with Alt recenter), matching CameraSweep."""
    ctl = game.browser.input
    profile = getattr(game.browser, "police_motion_profile", {}) or {}
    if getattr(game, "police_motion_method", profile.get("method", "relative")) == "relative":
        await _turn_camera(ctl, delta_deg * 7.)
        return
    page = getattr(getattr(game, "browser", None), "page", None)
    if page is None:
        await _turn_camera(ctl, delta_deg * 7.0)
        return
    bounds = await page.locator("#gameVideo video").bounding_box()
    if not bounds:
        await _turn_camera(ctl, delta_deg * 7.0)
        return
    remaining = float(delta_deg)
    mouse = page.mouse
    cx = bounds["x"] + bounds["width"] * 0.50
    cy = bounds["y"] + bounds["height"] * 0.48
    while abs(remaining) >= 4.0:
        chunk = max(-45.0, min(45.0, remaining))
        await ctl.key_down("Alt")
        try:
            await asyncio.sleep(0.08)
            await mouse.move(cx, cy)
        finally:
            await ctl.key_up("Alt")
        await asyncio.sleep(0.08)
        # Calibrated from CameraSweep: 0.016 widths ≈ 2.41 deg -> ~0.00664 widths/deg.
        await mouse.move(cx + bounds["width"] * (chunk * 0.00664), cy, steps=4)
        remaining -= chunk
        await asyncio.sleep(0.10)


STAR_TO_STEALTH_SECONDS = 15.0
CAMP_WALK = (("w", 16.4), ("d", .43), ("w", .51))


def jump_direction(offset, previous):
    # From the v1 stop the camera faces west. W/S travel west/east and D/A north/south.
    if offset is None or max(map(abs, offset)) < 1.5:
        return {"w": "s", "s": "w", "a": "d", "d": "a"}[previous]
    dx, dy = offset
    if abs(dx) >= abs(dy):
        return "s" if dx > 0 else "w"
    return "a" if dy > 0 else "d"


async def _wanted_banner(game, pixels):
    hits = await game.texts(WANTED_BANNER_ROI, fresh=True)
    return wanted_from_corner(pixels, banner_hits=hits)


async def stage_trigger_wanted(game, *, method="npc_attack", from_parking=True, align_endpoint=False):
    if method != "npc_attack":
        raise ValueError("警车版仅支持 npc_attack")
    if not field_hud(reference(await game.frame(fresh=True))):
        await game.ensure_map()
    if align_endpoint:
        wanted, stars, pixels = await _read_wanted_frame(game)
        if not wanted:
            wanted = (await _wanted_banner(game, pixels)).active
        if wanted:
            game.police_star_at = time.monotonic()
            await _log(game, "终点恢复：当前已经通缉，直接按 A 回公路")
            return await _return_from_feiniao(game, time.time_ns(), method, None, 0, stars or 1)
    await select_canhong(game)
    ctl = game.browser.input
    try:
        if from_parking:
            key, seconds = CAMP_WALK[0]
            await _log(game, f"从停车点去飞鸟，W 直行 {seconds:.1f} 秒，途中跳三次，再向右微调、短步上前")
            await ctl.key_down(key)
            try:
                start = time.monotonic()
                for jump_at in (5., 11., 16.):
                    await asyncio.sleep(max(0., start + jump_at - time.monotonic()))
                    await ctl.hold("Space", .08)
                await asyncio.sleep(max(0., start + seconds - time.monotonic()))
            finally:
                await ctl.key_up(key)
            for key, seconds in CAMP_WALK[1:]:
                await ctl.hold(key, seconds)
        if not from_parking and not align_endpoint:
            if not _has_npc_interact(await game.texts(INTERACT_ROI, fresh=True)):
                await safe_abort(game, "overworld_v2_npc_interact_missing", "未确认自由起点的飞鸟交互")
        token = time.time_ns()
        npc = await game.capture_evidence(f"police_{token}_feiniao", fresh=True, required=True)
        active, stars, pixels = await _read_wanted_frame(game)
        if active:
            await safe_abort(game, "overworld_v2_already_wanted", "开始跳攻前已有通缉星")
        corrections = []
        resume_at_bird = align_endpoint and _has_npc_interact(await game.texts(INTERACT_ROI, fresh=True))
        if from_parking or (align_endpoint and not resume_at_bird):
            # The fixed walk already reaches melee range. One short closing step
            # is enough here; later jumps keep steering toward the flag.
            offset = melee_flag_offset(pixels)
            if offset is not None and max(map(abs, offset)) > 14:
                key = jump_direction(offset, "s")
                seconds = min(.40, (max(map(abs, offset)) - 10) * .04)
                await ctl.hold(key, seconds)
                corrections.append((key, round(seconds, 2)))
                pixels = reference(await game.frame(fresh=True))
            await _log(game, f"固定步行结束，近旗补步 {len(corrections)} 次，直接跳攻")
        from cloud_nte.game.combat.basic_attack import basic_attack
        from cloud_nte.game.combat.combat_capture import VideoTileSource

        source = VideoTileSource(game, capture_key="__ntePoliceJump")
        source.set_extra_regions({"corner": (0, 0, 275, 290)}, include_combat=False)
        origin = melee_minimap(pixels)
        start_offset = melee_flag_offset(pixels) or (0, 0)
        offset = start_offset
        async def watch_star():
            nonlocal offset
            next_banner = time.monotonic()+2
            while True:
                sample = await source.capture()
                if sample is not None:
                    corner = sample.tile("corner")
                    state = wanted_from_corner(corner)
                    if not state.active and time.monotonic() >= next_banner:
                        state = await _wanted_banner(game, corner)
                        next_banner = time.monotonic()+2
                    if state.active:
                        game.police_star_at = time.monotonic()
                        return state.stars
                    offset = melee_flag_offset(corner)
                    if offset is None:
                        drift = melee_offset(origin, corner)
                        offset = tuple(a+b for a,b in zip(start_offset, drift)) if drift is not None else None
                await asyncio.sleep(.06)

        await _log(game, "已到攻击位置，残虹开始连续跳 A")
        monitor = asyncio.create_task(watch_star())
        direction = "s"
        count = 0
        try:
            next_progress = time.monotonic() + 5
            last_correction_at = -3
            while not monitor.done():
                if time.monotonic() >= next_progress:
                    await _log(game, f"残虹已跳攻 {count} 次，尚未确认一星，继续攻击")
                    next_progress = time.monotonic() + 5
                if count - last_correction_at >= 3 and offset is not None and max(map(abs, offset)) > 17:
                    key = jump_direction(offset, direction)
                    seconds = min(.45, (max(map(abs, offset)) - 12) * .045)
                    await _log(game, f"跳攻后偏离旗标，按 {key.upper()} {seconds:.2f} 秒回旗")
                    await ctl.key_down(key)
                    try:
                        await asyncio.wait({monitor}, timeout=seconds)
                    finally:
                        await ctl.key_up(key)
                    await asyncio.wait({monitor}, timeout=.12)
                    corrections.append((key, round(seconds, 2)))
                    last_correction_at = count
                    continue
                direction = jump_direction(offset, direction)
                await ctl.key_down(direction)
                try:
                    await ctl.hold("Space", .06)
                    await asyncio.sleep(.08)
                    if monitor.done():
                        break
                    await basic_attack(game, .055)
                    count += 1
                finally:
                    await ctl.key_up(direction)
                await asyncio.wait({monitor}, timeout=.28)
            if not monitor.done():
                await asyncio.wait({monitor}, timeout=.45)
            active = monitor.done()
            stars = monitor.result() if active else 0
        finally:
            monitor.cancel()
            await asyncio.gather(monitor, return_exceptions=True)
            await source.close()
        if not active:
            active, stars, pixels = await _read_wanted_frame(game)
            if not active:
                fallback = await _wanted_banner(game, pixels)
                active, stars = fallback.active, fallback.stars
            if active:
                game.police_star_at = time.monotonic()
        if not active:
            await safe_abort(game, "overworld_v2_wanted_unconfirmed", "跳攻后未确认一星", state={"npc": npc})
        result = await _return_from_feiniao(game, token, method, npc, count, stars)
        result["endpoint_corrections"] = corrections
        return result
    finally:
        await ctl.release()



async def _return_from_feiniao(game, token, method, npc, count, stars):
    ctl = game.browser.input
    star_frame = await game.frame(fresh=True)
    reason = f"残虹第 {count} 次跳攻拿到一星" if count else "恢复现场已通缉"
    await _log(game, f"{reason}，按 A 2.95 秒返回路肩")
    await ctl.hold("a", 2.95)
    await _log(game, "回路肩 A 已松开，核对公路位置")
    road_at = time.monotonic()
    star = await game.capture_evidence(f"police_{token}_one_star", frame=star_frame, required=True)
    await asyncio.sleep(.18)
    pixels = reference(await game.frame(fresh=True))
    road = road_geometry(pixels)
    for _ in range(4):
        # Read ground to either side of the feet. A roadside guardrail can
        # overlap the center stripe on the minimap while we are still on grass.
        ground = cv2.cvtColor(pixels[772:874, 760:1160], cv2.COLOR_BGR2HSV)
        grass = cv2.inRange(ground, (30, 50, 35), (90, 255, 255)).mean() > 110
        if road is None or (abs(road[1]) <= 4 and not grass):
            break
        if time.monotonic() - getattr(game, "police_star_at", road_at) >= 11:
            break
        if grass and road[1] < -4:
            break  # Already on the far shoulder.
        key = "a" if grass or road[1] > 0 else "d"
        seconds = .45 if grass else min(.45, abs(road[1]) * .045)
        await ctl.key_down(key)
        try:
            if grass:
                await ctl.hold("Space", .08)
            await asyncio.sleep(seconds)
        finally:
            await ctl.key_up(key)
        road_at = time.monotonic()
        await asyncio.sleep(.12)
        pixels = reference(await game.frame(fresh=True))
        road = road_geometry(pixels)
    if road is not None:
        await _log(game, f"回公路完成，小地图距中心线 {road[1]:+.1f} 像素")
    if road is None or abs(road[1]) > 17:
        await safe_abort(game, "overworld_v2_return_road_missing", "返回公路后未确认路肩",
                         state={"road": road, "npc": npc, "star": star})
    game.police_road_at = road_at
    return {"method": method, "endpoint_corrections": [], "npc": npc, "star": star, "jump_attacks": count, "stars": stars,
            "at_road": True, "road_axis": road[0], "road_offset": road[1]}


def _drive_choice_ready(hits, choice, *, car):
    if car is None or car.area_fraction < .018:
        return False
    drive = choice.drive_hit
    if drive is None:
        return False
    if any(normalized_text(hit.text).lower() == "f" and hit.score >= .7
           and abs(hit.y - drive.y) < .013 for hit in hits):
        return True
    return False


async def _scan_road_sector(game, before, side, degrees=30, *, cruiser=None):
    degrees = min(30, max(6, abs(degrees)))
    await _turn_camera_deg(game, side * degrees)
    await _log(game, f"镜头输入已发送，目标向{'右' if side > 0 else '左'} {degrees:.0f}°")
    # A guardrail or sign can hide the original landmarks halfway through a turn.
    previous = None
    local_motion = 0.
    for attempt in range(4):
        if attempt:
            await asyncio.sleep(.10)
        after = await game.frame(fresh=True)
        pixels = reference(after)
        if selected_drive_row(pixels):
            return after
        shift = scenery_shift(before, pixels)
        if shift is None and previous is not None:
            step = scenery_shift(previous, pixels)
            local_motion = 0. if step is None else local_motion + step
            shift = local_motion if step is not None else None
        else:
            local_motion = shift or 0.
        previous = pixels
        if shift is not None and -side * shift >= min(.025, degrees*.001):
            await _log(game, f"画面已确认镜头移动，路景横移 {shift:+.1%}")
            return after
        if cruiser is not None:
            tracked = track_cruiser(before, pixels, cruiser)
            if tracked is not None:
                shift_x = tracked.center[0] - cruiser.center[0]
                if -side * shift_x >= min(.025, degrees*.001):
                    await _log(game, f"已确认同一警车在新画面横移 {shift_x:+.1%}，继续找车门")
                    return after
    visible = find_cruiser(pixels)
    if visible is not None or (cruiser is not None and tracked is not None):
        game.police_walk_after_scan = True
        await _log(game, "新画面仍见警车，按车身位置直接靠近前门")
        return after
    await safe_abort(game, "overworld_v2_camera_stalled", "30° 扫视后未确认路景朝预期方向移动",
                     state={"requested_degrees": side * degrees, "scenery_shift": shift})


async def stage_observe_stealth(game):
    """Scout during the remaining delay following the first star."""
    started = getattr(game, "police_star_at", None) or time.monotonic()
    road_at = getattr(game, "police_road_at", None) or started
    game.police_star_at = game.police_road_at = None
    game.police_search_side = None
    game.police_scout_lock = None
    frame = await game.frame(fresh=True)
    pixels = reference(frame)
    if not (detect_wanted_state(pixels).active or (await _wanted_banner(game, pixels)).active) or read_party_vitality(pixels).active_slot != 1:
        await safe_abort(game, "overworld_v2_stealth_precondition", "路肩未确认残虹和通缉星")
    seen = None

    async def scout():
        nonlocal seen
        current = pixels
        while True:
            car = await asyncio.to_thread(find_cruiser, current)
            if car is not None:
                seen = car
                game.police_scout_lock = (car, current, time.monotonic())
                game.police_search_side = -1 if car.center[0] < .5 else 1
            elif seen is None:
                game.police_search_side = patrol_indicator_side(current) or game.police_search_side
            await asyncio.sleep(.12)
            current = reference(await game.frame(fresh=True))

    observer = asyncio.create_task(scout())
    try:
        while (remaining := started + STAR_TO_STEALTH_SECONDS - time.monotonic()) > 0:
            done, _ = await asyncio.wait({observer}, timeout=remaining)
            if done:
                observer.result()
        game.police_g_at = time.monotonic()
        await game.browser.input.hold("g", .08)
    finally:
        observer.cancel()
        await asyncio.gather(observer, return_exceptions=True)
    elapsed = round(game.police_g_at - started, 3)
    await _log(game, f"确认一星后 {elapsed:.2f} 秒按 G，{'已看见警车' if seen else '开始靠车'}")
    return {"g_count": 1, "search_camera": "third_person", "star_to_g_seconds": elapsed,
            "pre_g_box": seen.bbox if seen else None,
            "wait_seconds": round(game.police_g_at-road_at, 3)}


async def _launch_locked_cruiser(game, token, pressed_at, *, to_camp=False):
    """Give throttle as soon as the driver controls appear."""
    ctl = game.browser.input
    deadline = time.monotonic() + 2.4
    while True:
        frame = await game.frame(fresh=True)
        pixels = reference(frame)
        if police_driver_meter(pixels) or positive_police_speed(pixels):
            break
        if time.monotonic() >= deadline:
            if (field_hud(pixels) and selected_drive_row(pixels)) or not police_driver_hud(await game.texts(DRIVE_HELP)):
                return None
            break
        await asyncio.sleep(.055)
    confirmed = time.monotonic()
    game.police_seated_at = confirmed
    game.police_seated_frame = frame
    departure = None
    mode = None
    if to_camp:
        game.police_first_gas_at = None
        game.gate_departure_turn_south = False
        for _ in range(5):
            launch_pixels = reference(await game.frame(fresh=True))
            pose = _roadside_pose(launch_pixels)
            if pose is not None:
                break
            await asyncio.sleep(.12)
        else:
            await safe_abort(game, "overworld_v2_departure_minimap", "入座后未读到公路小地图车位和车头")
        point, heading = pose
        mode = departure_mode(*pose)
        game.gate_launch_anchor = launch_reference(launch_pixels, pose)
        await _log(game, f"公路小地图定位完成，车位 {point}，车头 {heading:.1f}°，南门方位 {bearing_deg(point, GATE):.1f}°，起步选择 {mode}")
        if mode != "wall":
            departure = await start_toward_camp(game, launch_pixels, initial_pose=pose)
        gas_at = game.police_first_gas_at
    else:
        gas_at = time.monotonic()
        await ctl.key_down("w")

    async def release_throttle():
        if not to_camp:
            try:
                await asyncio.sleep(.9)
            finally:
                await ctl.key_up("w")

    released = asyncio.create_task(release_throttle())
    try:
        rolling = None
        if gas_at is not None:
            latency = round(gas_at - pressed_at, 3)
            await _log(game, f"驾驶 HUD 已确认，F 到首次给油 {latency:.3f} 秒")
            until = time.monotonic() + (.40 if to_camp else 1.6)
            while time.monotonic() < until:
                moving = await game.frame(fresh=True)
                if positive_police_speed(reference(moving)):
                    rolling = (time.monotonic(), moving)
                    break
                await asyncio.sleep(.05)
        else:
            latency = None
            await _log(game, "已保留静止车位，进营段将核对路线后给油")
        evidence = await game.capture_evidence(f"police_{token}_boarded", frame=frame, required=True)
        speed_evidence = None
        if rolling:
            speed_evidence = await game.capture_evidence(f"police_{token}_moving", frame=rolling[1], required=True)
        return {"boarded": True, "evidence": evidence, "f_to_throttle": latency,
                "positive_speed_evidence": speed_evidence,
                "f_to_moving_seconds": round(rolling[0]-pressed_at, 3) if rolling else None,
                "f_to_driver_seconds": round(confirmed-pressed_at, 3),
                "departure_mode": mode,
                "reverse_seconds": 0, "reverse": None,
                "seat_to_motion_seconds": round(rolling[0] - confirmed, 3) if rolling else None,
                "camp_departure": departure}
    finally:
        await released


async def _walk_to_locked_door(ctl, moves, source):
    """Release each pulse on its own clock; cut it short when the selected door appears."""
    if source is None:
        for key, duration in moves:
            await ctl.hold(key, duration)
        return None

    async def walk():
        for key, duration in moves:
            try:
                await ctl.key_down(key)
                await asyncio.sleep(duration)
            finally:
                await ctl.key_up(key)
    motion = asyncio.create_task(walk())
    try:
        while True:
            sample = await source.capture()
            if sample is not None and selected_drive_tile(sample.tile("door")):
                return sample
            if motion.done():
                await motion
                return None
            await asyncio.wait({motion}, timeout=.035)
    finally:
        if not motion.done():
            motion.cancel()
        await asyncio.gather(motion, return_exceptions=True)


def _along_road_key(before, after, road, reverse):
    from cloud_nte.game.modules.overworld.overworld_field import cone_bearing, cone_ring
    old, current = [cone_ring(minimap(px)) for px in (before, after)]
    heading = cone_bearing(current, np.minimum(old, current))
    if heading is None or road is None:
        return None
    target = road[0] + (180 if reverse else 0)
    keys = {"w": 0, "d": 90, "s": 180, "a": -90}
    error = {k: abs((heading+angle-target+180) % 360-180) for k, angle in keys.items()}
    key = min(error, key=error.get)
    return key if error[key] <= 22 else None


async def stage_board_police_car(game, *, to_camp=False):
    game.police_seated_frame = None
    try:
        return await _approach_police_car(game, to_camp=to_camp)
    except TaskError as exc:
        if exc.code == "account_in_use":
            raise
        seated = game.police_seated_frame is not None
        if seated:
            exc.details["driver_evidence"] = await game.capture_evidence(
                f"police_seated_{time.time_ns()}", frame=game.police_seated_frame, required=True)
            await _log(game, f"已确认入座，进营起步失败，{exc.message}。释放按键并进入试用消星")
        elif not exc.code.startswith("overworld_v2_"):
            await _log(game, f"取车中断，{exc.message}")
            raise
        else:
            await _log(game, f"取车未完成，{exc.message}。释放按键，立即进试用消星")
        exc.details["boarding_stopped_at"] = time.monotonic()
        exc.details["scene"] = await game.capture_evidence(f"police_failure_{time.time_ns()}", fresh=False, required=True)
        try:
            last_frame = getattr(game, "current", None)
            on_wanted_road = last_frame is not None and detect_wanted_state(reference(last_frame)).active
            if seated:
                exc.details["recovery"] = await stage_clear_wanted_via_tutorial(game, from_driver=True)
            else:
                exc.details["recovery"] = await stage_clear_wanted_via_tutorial(game, from_wanted_road=on_wanted_road)
            await _log(game, "已退出试用并确认零星")
        except TaskError as recovery_error:
            from .detention import detention_entry, leave_detention
            exc.details["recovery_error"] = recovery_error.message
            if await detention_entry(game):
                await _log(game, "已进入拘留所，执行交罚款返回电话亭")
                exc.details["detention"] = await leave_detention(game, teleport=True)
            else:
                await _log(game, f"试用消星未完成，{recovery_error.message}")
        raise
    finally:
        game.police_seated_frame = None


async def _approach_police_car(game, *, attempts=None, to_camp=False):
    ctl = game.browser.input
    token = time.time_ns()
    last_car = previous = lock_evidence = None
    scout_lock = getattr(game, "police_scout_lock", None)
    game.police_scout_lock = None
    game.police_walk_after_scan = False
    if scout_lock and time.monotonic() - scout_lock[2] <= 2.:
        last_car, previous = scout_lock[:2]
    lost = knockbacks = misses = tracked_frames = 0
    started = time.monotonic()
    decisions = []
    milestones = {}
    game.police_boarding_times = milestones
    last_box = None
    next_frame = None
    near_lock = None
    near_since = float("-inf")
    last_scroll = 0
    near_steps = 0
    patrol_side = getattr(game, "police_search_side", None)
    game.police_search_side = None
    g_at = getattr(game, "police_g_at", None)
    game.police_g_at = None
    last_g_at = g_at or float("-inf")
    g_recasts = 0
    flank_key = None
    scan_count = 0
    road_step = None
    previous_video = None
    sector_samples = []
    pending_motion = None
    pending_key = None
    previous_door = None
    motion_start = None
    since_lock_walk = 0.
    stalled = 0
    stop_reason = "未能确认警车驾驶位"
    last_side = patrol_side or -1
    minimum_hp = None
    choice_text = ()
    missing_field_frames = 0
    clipped_side = None
    source = None
    if callable(getattr(getattr(game.browser, "page", None), "evaluate", None)):
        from cloud_nte.game.combat.combat_capture import VideoTileSource
        source = VideoTileSource(game, capture_key="__ntePoliceApproach")
        source.set_extra_regions({"door": DOOR_TILE}, include_combat=False)

    async def enter(decision, frame, seen_at):
        decision["input"] = "F"
        pressed_at = time.monotonic()
        decision["frame_to_f"] = round(pressed_at - seen_at, 4)
        if g_at is not None:
            decision["g_to_f_seconds"] = round(pressed_at - g_at, 3)
            observed = round(max(0., seen_at-g_at), 3)
            milestones.setdefault("g_to_drive_row_seconds", observed)
            if "g_to_beside_seconds" not in milestones:
                milestones.update(g_to_beside_seconds=observed, beside_source="驾驶交互范围")
        await game.press("f", settle=0)
        game.police_f_pressed_at = pressed_at
        await _log(game, f"警车驾驶行已选中，已按 F（识别到发键 {decision['frame_to_f']:.3f} 秒），等待驾驶 HUD")
        result = await _launch_locked_cruiser(game, token, pressed_at, to_camp=to_camp)
        if hasattr(frame, "tile"):
            tile = frame.tile("door")
            ok, image = cv2.imencode(".png", tile)
            if not ok:
                raise TaskError("overworld_v2_evidence_failed", "无法保存驾驶选项画面")
            frame = GameFrame(tile, image.tobytes(), tile.shape[1], tile.shape[0], seen_at)
        decision["evidence"] = await game.capture_evidence(
            f"police_{token}_drive_row_{attempt}", frame=frame, required=True)
        if result:
            if g_at is not None:
                result.update(milestones)
                result["g_to_f_seconds"] = decision["g_to_f_seconds"]
                if result.get("f_to_moving_seconds") is not None:
                    result["g_to_moving_seconds"] = round(pressed_at-g_at + result["f_to_moving_seconds"], 3)
                result["g_to_driver_seconds"] = round(pressed_at-g_at + result["f_to_driver_seconds"], 3)
            return {**result, "police_lock": lock_evidence or decision["evidence"], "attempts": attempt,
                    "knockbacks": knockbacks, "lost_count": lost, "minimum_hp": minimum_hp, "g_recasts": g_recasts,
                    "door_seconds": round(pressed_at-started + (result["f_to_throttle"] or result.get("f_to_driver_seconds", 0)), 2),
                    "decisions": decisions}
        await _log(game, "已发 F，仍未确认驾驶 HUD，继续沿同一辆警车找门")
        return None

    try:
        for attempt in (count(1) if attempts is None else attempts):
            frame = next_frame if next_frame is not None else await game.frame(fresh=True)
            next_frame = None
            pixels = reference(frame)
            elapsed = time.monotonic() - started
            video = getattr(game, "last_video", None)
            if video is not None and previous_video is not None and video[1] == previous_video[1]:
                await asyncio.sleep(.05)
                next_frame = None
                continue
            previous_video = video
            if selected_drive_row(pixels):
                decision = {"seconds": round(elapsed, 2), "selected_drive": True, "box": last_box}
                decisions.append(decision)
                result = await enter(decision, frame, started + elapsed)
                if result:
                    return result
                knockbacks += 1
                continue
            candidates = vehicle_candidates(pixels)
            car = None
            local_track = False
            if source is not None and last_car is not None and previous is not None and tracked_frames < 2:
                car = track_cruiser(previous, pixels, last_car)
                local_track = car is not None
            if car is None:
                car = find_cruiser(pixels, candidates)
            sector_done = False
            if car is None and sector_samples:
                for old in reversed(sector_samples):
                    car = flashing_roof_vehicle(old, pixels, candidates)
                    if car is not None:
                        break
                sector_done = not candidates or len(sector_samples) >= 3
            party = read_party_vitality(pixels)
            if party.hp_fraction is not None:
                minimum_hp = min(minimum_hp if minimum_hp is not None else 1., party.hp_fraction)
            if party.active_slot not in (None, 1) and not field_hud(pixels):
                missing_field_frames += 1
            else:
                missing_field_frames = 0
            if party.is_wiped or missing_field_frames >= 2:
                await safe_abort(game, "overworld_v2_party_wiped" if party.is_wiped else "overworld_v2_character_unavailable",
                                 "取车时未确认可行动的场上角色", state={"hp": minimum_hp, "slot": party.active_slot, "decisions": decisions, "knockbacks": knockbacks})
            if missing_field_frames:
                await ctl.release()
                continue
            fresh_identity = car is not None and not local_track
            if local_track:
                tracked_frames += 1
            elif car is not None:
                tracked_frames = 0
            elif last_car is not None and previous is not None and tracked_frames < 3:
                car = track_cruiser(previous, pixels, last_car) or nearby_vehicle(pixels, last_car, candidates)
                tracked_frames += 1
            if car is not None:
                if fresh_identity and g_at is not None:
                    milestones.setdefault("g_to_lock_seconds", round(started+elapsed-g_at, 3))
                if lock_evidence is None:
                    lock_evidence = await game.capture_evidence(f"police_{token}_lock", frame=frame, required=True)
                    await _log(game, f"已识别警车，车框 {car.bbox}")
                if fresh_identity and car.area_fraction >= .025:
                    near_lock, near_since = car, elapsed
                    since_lock_walk = 0.
            # At the door, the body can clip outside the camera. A continuous drive prompt
            # survives a missed vehicle box while the character is standing next to the locked cruiser.
            identity = car if car is not None and car.area_fraction >= .018 else (
                near_lock if elapsed-near_since <= 9 and since_lock_walk <= 1. else None)
            own = bike_offset(pixels)
            at_bike = own is not None and max(map(abs, own)) <= 3.5
            if identity is not None:
                # A second close car makes a single interaction row ambiguous.
                rivals = [v for v in candidates if v.area_fraction >= .025 and
                          abs(v.center[0]-identity.center[0]) > (v.bbox[2]+identity.bbox[2])*.40]
                if rivals or at_bike:
                    near_lock = identity = None
                    near_since = float("-inf")
            read_options = identity is not None and (source is None or (
                attempt % 3 == 0 and interaction_bar_visible(pixels)))
            hits = await game.texts(INTERACT_ROI) if read_options else []
            choice = filter_drive_interaction(hits)
            choice_text = choice.texts
            decision = {"seconds": round(elapsed, 2), "box": car.bbox if car else None, "interactions": choice_text,
                        "selected_drive": False, "near_own_vehicle": at_bike}
            decisions.append(decision)
            if not at_bike and _drive_choice_ready(hits, choice, car=identity):
                # OCR can finish after the officer has taken the F slot.
                frame = await game.frame(fresh=True)
                decision["selected_drive"] = selected_drive_row(reference(frame))
                if not decision["selected_drive"]:
                    last_hits = await game.texts(INTERACT_ROI)
                    if not _drive_choice_ready(last_hits, filter_drive_interaction(last_hits), car=identity):
                        continue
                result = await enter(decision, frame, started + elapsed)
                if result:
                    return result
                knockbacks += 1
                continue
            if party.active_slot == 1 and time.monotonic()-last_g_at >= 2 and stealth_ready(pixels):
                await ctl.hold("g", .08)
                last_g_at = time.monotonic()
                g_recasts += 1
                decision["g_recast"] = True
                await _log(game, "G 隐身图标已就绪，已补按 G")
            if car is None:
                pending_motion = None
                stalled = 0
                if last_car is not None and misses == 0:
                    lost += 1
                misses += 1
                near_steps = 0
                if misses <= 2 and last_car is not None and elapsed-near_since < 4 and identity is not None and not at_bike:
                    offset = last_car.center[0] - .5
                    if last_car.area_fraction >= .025:
                        last_target = previous_door["x"]-.5 if previous_door else offset
                        move = ("a" if last_target < 0 else "d", .20) if misses == 1 and abs(last_target) > .18 else ("w", .36)
                        if clipped_side:
                            # At the front wheel a forward step takes us beyond the hood.
                            move = ("s", .18) if misses == 1 else (clipped_side, .16)
                        since_lock_walk += move[1]
                        sector_samples.clear()
                        decision["moves"] = [move]
                        sample = await _walk_to_locked_door(ctl, [move], source)
                        if sample is not None:
                            result = await enter(decision, sample, sample.captured_at)
                            if result:
                                return result
                            knockbacks += 1
                        else:
                            await _log(game, f"车框暂失，沿最近车身移动 {move[0].upper()} {move[1]:.2f} 秒")
                        continue
                if misses > 1:
                    last_car = previous = None
                if road_step is not None:
                    key, baseline = road_step
                    road_step = None
                    section = road_cross_section(pixels)
                    if section and abs(section[1] - baseline) < 2.5 and abs(section[1]) < section[2]+3:
                        await ctl.hold(key, .22)
                        decision["road_search"] = key
                        decision["moves"] = [(key, .22)]
                        sector_samples.clear()
                        await _log(game, f"沿当前路肩 {key.upper()} 0.22 秒，松键重新找车")
                        continue
                if not sector_done:
                    sector_samples.append(pixels)
                    await asyncio.sleep(.12)
                    continue
                if last_box is None:
                    last_side = patrol_indicator_side(pixels) or last_side
                if scan_count >= 10:
                    last_side *= -1
                    scan_count = 0
                    await _log(game, "当前方向未见警车，换方向沿路查找")
                decision.update(turn=last_side * 30, lost=misses)
                # A camera-only turn clears the visual tracker but preserves proximity.
                last_car = previous = None
                after_turn = await _scan_road_sector(game, pixels, last_side)
                turned = reference(after_turn)
                section = road_cross_section(turned)
                key = _along_road_key(pixels, turned, section, (scan_count//3) % 2)
                road_step = (key, section[1]) if key else None
                sector_samples = [turned]
                if selected_drive_row(turned):
                    next_frame = after_turn
                    continue
                if game.police_walk_after_scan:
                    next_frame = after_turn
                    continue
                await asyncio.sleep(.12)
                scan_count += 1
                continue
            misses = 0
            road_step = None
            sector_samples.clear()
            scan_count = 0
            last_box = car.bbox
            last_car, previous = car, pixels
            offset = car.center[0] - .5
            walk_after_scan = game.police_walk_after_scan
            game.police_walk_after_scan = False
            door = front_door_landmark(pixels, car)
            x, y, width, height = car.bbox
            clipped_side = None
            if identity is not None and door is None and height >= .45 and y + height >= .78:
                if x >= .42 and x + width >= .92:
                    clipped_side = "d"
                elif x <= .08 and x + width <= .58:
                    clipped_side = "a"
            if door is not None:
                offset = door["x"] - .5
                decision["front_door"] = door
                await _log(game, f"车头朝{'左' if door['nose'] == 'left' else '右'}，前门目标位于屏宽 {door['x']:.0%}")
            rear_move = None
            if door is None and identity is not None and car.area_fraction >= .065 and rear_plate_visible(pixels, car):
                left, top, width, height = car.bbox
                right = left + width
                if top+height >= .69:
                    # W passes the rear corner towards the front door when the avatar is alongside.
                    if min(abs(.5-left), abs(.5-right)) <= .14:
                        rear_move = ("w", .24)
                    elif left < .5 < right:
                        rear_move = ("a" if .5-left < right-.5 else "d", .24)
            passed_car = False
            if pending_motion is not None:
                dx = car.center[0] - pending_motion.center[0]
                growth = car.area_fraction / pending_motion.area_fraction - 1
                decision.update(box_dx=round(dx, 3), area_change=round(growth, 3))
                await _log(game, f"移动后车框横移 {dx:+.1%} 屏宽，面积变化 {growth:+.0%}")
                static_box = abs(dx) < .015 and abs(growth) < .08
                if static_box and motion_start is not None:
                    from .motion import walking_expansion
                    expansion = walking_expansion(motion_start, pixels)
                    decision["scenery_expansion"] = expansion
                    if expansion is not None and abs(expansion) >= .004:
                        static_box = False
                stalled = stalled + 1 if static_box else 0
                passed_car = growth < -.20 and abs(dx) > .09 and abs(offset) > .12
                pending_motion = None
                if previous_door and door and pending_key in ("a", "d") and previous_door["nose"] == door["nose"]:
                    door_dx = door["x"] - previous_door["x"]
                    decision["door_dx"] = round(door_dx, 3)
                    wrong_way = door_dx < -.035 if pending_key == "a" else door_dx > .035
                    if not walk_after_scan and rear_move is None and wrong_way and abs(offset) > .06 and abs(offset) > abs(previous_door["x"]-.5)+.025:
                        last_side = 1 if offset > 0 else -1
                        decision["turn"] = last_side * min(30, abs(offset)*76)
                        next_frame = await _scan_road_sector(game, pixels, last_side, abs(decision["turn"]), cruiser=car)
                        continue
            if abs(offset) > .05:
                last_side = 1 if offset > 0 else -1
            if not walk_after_scan and not clipped_side and rear_move is None and passed_car and abs(offset) > .26:
                decision["turn"] = last_side * min(30, abs(offset)*76)
                next_frame = await _scan_road_sector(game, pixels, last_side, abs(decision["turn"]), cruiser=car)
                continue
            if choice.drive_hit and attempt - last_scroll >= 2:
                selected_key = next((h for h in hits if normalized_text(h.text).lower() == "f" and h.score >= .7), None)
                selected_y = selected_key.y if selected_key else highlighted_interaction_y(pixels, hits)
                if selected_y is not None and abs(selected_y - choice.drive_hit.y) > .02:
                    direction = 120 if choice.drive_hit.y > selected_y else -120
                    await game.browser.page.mouse.wheel(0, direction)
                    last_scroll = attempt
                    decision["scroll"] = direction
                    await asyncio.sleep(.15)
                    continue
            side_visible = door is not None or width * pixels.shape[1] > height * pixels.shape[0] * 1.60
            if side_visible and car.area_fraction >= .07 and y+height >= .68 and g_at is not None:
                milestones.setdefault("g_to_side_visible_seconds", round(started+elapsed-g_at, 3))
            if side_visible and car.area_fraction >= .09 and y+height >= .82 and abs(offset) <= .15 and g_at is not None:
                milestones.setdefault("g_to_beside_seconds", round(started+elapsed-g_at, 3))
                milestones.setdefault("beside_source", "车侧画面估计")
            if not walk_after_scan and not clipped_side and rear_move is None and abs(offset) > (.29 if car.area_fraction >= .04 else .16):
                decision["turn"] = last_side * min(30, abs(offset)*76)
                next_frame = await _scan_road_sector(game, pixels, last_side, abs(decision["turn"]), cruiser=car)
                continue
            if stalled >= 2:
                # Back clear of the body before changing the approach angle.
                stalled = 0
                side = "d" if offset > 0 else "a"
                moves = [("s", .32), (side, .20), ("w", .24)]
                await _log(game, f"车框连续变化小，退开后向{'右' if side == 'd' else '左'}绕一步，再靠近车门")
            elif rear_move:
                moves = [rear_move]
                decision["rear_corner"] = True
            elif clipped_side:
                moves = [(clipped_side, .16)]
                decision["clipped_side"] = clipped_side
            elif not side_visible and y+height < .80 and car.area_fraction >= .025 and abs(offset) > .14:
                moves = [("a" if offset < 0 else "d", .22), ("w", .36)]
            elif not side_visible and abs(offset) <= .14 and y+height < .80:
                moves = [("w", .45)]
            elif not side_visible and (abs(x-.5) < .06 or abs(x+width-.5) < .06):
                # Already level with one edge of the bumper. Move past it along the flank.
                moves = [("w", .45)]
            elif not side_visible:
                # Round the nearest bumper corner and inspect the new aspect before advancing.
                if flank_key is None:
                    flank_key = "a" if car.center[0] >= .5 else "d"
                moves = [(flank_key, .24)]
            elif door and car.area_fraction >= .09 and y+height >= .72 and (
                (door["nose"] == "right" and offset < -.055) or (door["nose"] == "left" and offset > .055)
            ):
                # Beside the hood: slide back towards the front door before walking into the car.
                moves = [("a" if offset < 0 else "d", .20)]
                decision["hood_to_door"] = True
            elif abs(offset) > .145:
                moves = [("a" if offset < 0 else "d", .24)]
            elif car.area_fraction < .09 or y+height < .82 or near_steps == 0:
                moves = [("w", .55 if y+height < .76 or car.area_fraction < .07 else .4)]
            else:
                if door is not None:
                    flank_key = "a" if door["x"] < .5 else "d"
                elif flank_key is None:
                    flank_key = "a" if offset <= 0 else "d"
                if near_steps % 5 == 0 and door is None:
                    flank_key = "d" if flank_key == "a" else "a"
                moves = [("w", .19)] if near_steps % 3 == 0 else [(flank_key, .24)]
                decision["flank"] = flank_key
            near_steps += 1
            decision["moves"] = moves
            since_lock_walk += sum(duration for _, duration in moves)
            sample = await _walk_to_locked_door(ctl, moves, source)
            if sample is not None:
                decision["selected_drive"] = True
                decision["during_approach"] = True
                result = await enter(decision, sample, sample.captured_at)
                if result:
                    return result
                knockbacks += 1
            else:
                pending_motion = car
                pending_key = moves[-1][0]
                previous_door = door
                motion_start = pixels
                executed = "、".join(f"{key.upper()} {duration:.2f} 秒" for key, duration in moves)
                action = "从后轮沿车侧走向前门" if decision.get("rear_corner") else ("沿车身找门" if "flank" in decision else "靠车")
                await _log(game, f"{action}已执行 {executed} 并松键，正在核对新画面")
            await asyncio.sleep(.10)
        heading = _minimap_heading_deg(pixels)
        await safe_abort(game, "overworld_v2_boarding_failed", stop_reason,
                         state={"heading": heading, "last_box": last_box,
                                "interactions": choice_text, "minimum_hp": minimum_hp, "lost_count": lost,
                                "police_lock": lock_evidence, "knockbacks": knockbacks, "g_recasts": g_recasts, "decisions": decisions})
    finally:
        await ctl.release()
        if source is not None:
            await source.close()


async def stealth_and_board(game, *, to_camp=False):
    stealth = await stage_observe_stealth(game)
    boarded = await stage_board_police_car(game, to_camp=to_camp)
    return {**stealth, **boarded}

async def park_after_boarding(game):
    await game.press("Escape", settle=.7)
    if await game.find("环期赏令", (.7, .20, .28, .50), fresh=True):
        scene = "phone"
    else:
        await game.press("m", settle=.6)
        scene = "map" if await game.find("都市闲趣", (.03, .84, .18, .15), contains=True, fresh=True) else None
    evidence = await game.capture_evidence("overworld_v2_boarding_stop", fresh=False, required=True)
    return {"pause_screen": scene, "pause_evidence": evidence}


async def stage_drive_to_gate_and_patrol(
    game,
    settings: OverworldV2Defaults,
    journal: OverworldV2Journal | None = None,
    current_round: dict | None = None,
    *, just_boarded=False, parked_gate=None, resume_leg=None, exit_after_patrol=False, end_leg_index=None,
) -> dict:
    """Stage 6: drive from road to South Gate (`南门`), then execute slow patrol route."""
    legs = build_route(cruise_throttle_sec=settings.cruise_throttle_sec, cruise_coast_sec=settings.cruise_coast_sec)
    patrol_count = len(legs)
    first_leg_index = resume_leg[0] if resume_leg else 1
    if end_leg_index is not None and (exit_after_patrol or not first_leg_index <= end_leg_index <= patrol_count):
        raise ValueError("分段停车点必须在起始路段之后或同一段，且不能同时选择驶出南门")
    if parked_gate is None:
        await _log(game, "v2 驶向南门并开始低速警车巡线")
        gate = await drive_gate_with_recovery(game, just_boarded=just_boarded)
    else:
        gate = parked_gate
    if resume_leg is None and end_leg_index is None and not exit_after_patrol:
        from .recording import replay, route_path

        browser = getattr(game, "browser", None)
        if getattr(browser, "profile", None) is not None:
            path = route_path(browser)
            if path.is_file():
                recorded = await replay(game, path)
                if current_round is not None:
                    current_round["position"] = recorded["final_position"]
                return {"gate": gate, **recorded}
    if resume_leg is None:
        await _log(game, "已确认警车抵达南门，切换营内低速巡线")
    else:
        await _log(game, f"从第 {resume_leg[0]} 段折点 {resume_leg[1]} 接续低速巡线")
    patrol_started = time.monotonic()
    patrol_maps_at_start = getattr(game, "vehicle_map_opens", 0)
    game.patrol_last_map_recovery = None
    game.patrol_odometry_distance = 0.
    game.patrol_map_relocalizations = 0
    game.patrol_local_checkpoints = 0
    game.patrol_start_fix = None
    if gate.get("heading") is not None:
        await set_patrol_reference(game, tuple(gate["gate"]), gate["heading"])
        game.patrol_start_fix = (tuple(gate["gate"]), gate["heading"])

    if exit_after_patrol:
        legs.append(south_exit_leg(legs))
    photos = []
    route_size = len(legs)
    if end_leg_index is not None:
        legs = legs[:end_leg_index]

    leg_started = patrol_started
    maps_at_leg_start = 0

    async def on_leg_done(result: CruiseResult) -> None:
        nonlocal leg_started, maps_at_leg_start
        reached = time.monotonic()
        leg_seconds = round(reached - leg_started, 1)
        map_checks = game.patrol_map_relocalizations - maps_at_leg_start
        await _log(game, f"巡场 {result.leg_index}/{route_size} 已到{result.to_name}，用时 {leg_seconds:.1f} 秒，"
                         f"驾驶操作 {result.pulses} 次，途中大地图复核 {map_checks} 次")
        if result.leg_index <= patrol_count:
            photo = await game.capture_evidence(f"police_patrol_{result.leg_index:02d}_{time.time_ns()}", fresh=True, required=True)
            photos.append({"leg": result.to_name, "file": photo, "position": list(result.position),
                           "elapsed_seconds": round(reached - patrol_started, 1), "leg_seconds": leg_seconds,
                           "map_relocalizations": map_checks})
            if current_round is not None:
                current_round["patrol_photos"] = list(photos)
        if current_round is not None:
            label = f"{result.from_name}->{result.to_name}"
            if label not in current_round["visited_legs"]:
                current_round["visited_legs"].append(label)
            current_round["stuck_recoveries"] = (
                current_round.get("stuck_recoveries", 0) + result.stuck_recoveries
            )
            current_round["position"] = list(result.position)
        if journal is not None:
            await journal.commit()
        leg_started = time.monotonic()
        maps_at_leg_start = game.patrol_map_relocalizations

    # The gate drive has already completed the uphill gate-to-fork segment.
    first_waypoint = 1
    if resume_leg is not None:
        leg_index, first_waypoint = resume_leg
        if not 1 <= leg_index <= len(legs) or not 1 <= first_waypoint < len(legs[leg_index-1].points):
            raise ValueError("巡场续跑路段或折点越界")
        legs = legs[leg_index-1:]
    else:
        first = legs[0]
        pos = tuple(gate["gate"])
        remaining = list(first.points[2:])
        while len(remaining) > 1:
            outgoing = segment_progress(pos, remaining[0], remaining[1])
            if outgoing["t_raw"] <= 0 or outgoing["deviation"] > .022:
                break
            remaining.pop(0)
        heading = gate.get("heading")
        aligned_with_left_branch = (heading is not None and pos[0] <= INNER_FORK[0] - .004
                                    and abs(angle_diff_deg(bearing_deg(pos, remaining[0]), heading)) <= 35.)
        if (len(remaining) == len(first.points) - 2 and pos[1] > INNER_FORK[1] + .010
                and pos[0] >= INNER_FORK[0] - .012
                and not aligned_with_left_branch and not at_calibrated_fork_start(pos, heading)):
            remaining.insert(0, INNER_FORK)
        legs[0] = replace(first, from_name="门内第一岔口", points=(pos, *remaining))
    results = await cruise_route(
        game,
        legs,
        max_stuck_retries=settings.max_stuck_retries,
        on_leg_done=on_leg_done,
        initial_heading=gate.get("heading"),
        first_waypoint=first_waypoint, start_position=tuple(gate["gate"]),
    )
    await _brake_to_rest(game, "Space")
    parked = await game.capture_evidence(f"police_patrol_end_{time.time_ns()}", fresh=True, required=True)
    exited = bool(results and results[-1].leg_index == patrol_count + 1 and results[-1].completed)
    last_leg_index = results[-1].leg_index if results else None
    final_position = results[-1].position if results else GATE
    if exited:
        final_position, _ = await vehicle_map_fix(game)
        if final_position[1] < GATE[1] + .025 or abs(final_position[0] - GATE[0]) > .05:
            raise TaskError(
                "overworld_v2_exit_unconfirmed", "已停车，但大地图未确认警车驶出南门",
                details={"position": final_position, "evidence": parked},
            )
        await _log(game, "巡场结束，已停车并在大地图确认驶出南门")
    elif results:
        final_position, final_heading = await vehicle_map_fix(game)
        if distance(final_position, legs[-1].end) > .035:
            await safe_abort(game, "overworld_v2_patrol_end_unconfirmed", "大地图未确认警车停在指定巡点",
                             leg=legs[-1], position=final_position, state={"speed": "zero"}, capture_map=True)
        if end_leg_index is not None and end_leg_index < patrol_count:
            await record_segment_stop(game, end_leg_index + 1, final_position, final_heading)
    elapsed = time.monotonic() - patrol_started
    if results and not exited:
        if end_leg_index is not None and end_leg_index < patrol_count:
            await _log(game, f"第 {end_leg_index} 段结束并停稳，本次分段用时 {elapsed:.1f} 秒")
        else:
            await _log(game, f"最后一个巡点已停车，营内驾驶用时 {elapsed:.1f} 秒")
    speed_samples: dict[str, int] = {}
    for leg in results:
        for band, samples in leg.speed_samples:
            speed_samples[band] = speed_samples.get(band, 0) + samples
    return {
        "gate": gate,
        "route_revision": ROUTE_REVISION,
        "parked_evidence": parked,
        "bridges": [event for leg in results for event in leg.bridge_events],
        "patrol_photos": photos,
        "legs_completed": sum(result.leg_index <= patrol_count and result.completed for result in results),
        "exited": exited,
        "patrol_seconds": round(elapsed, 1),
        "within_twenty_minutes": (elapsed <= POLICE_ROUND_TARGET_SECONDS if resume_leg is None and last_leg_index is not None
                                  and last_leg_index >= patrol_count else None),
        "last_leg_index": last_leg_index,
        "next_leg_index": last_leg_index + 1 if last_leg_index is not None and last_leg_index < patrol_count else None,
        "map_relocalizations": game.patrol_map_relocalizations,
        "patrol_world_map_opens": getattr(game, "vehicle_map_opens", 0) - patrol_maps_at_start,
        "local_checkpoint_calibrations": game.patrol_local_checkpoints,
        "speed_band_samples": speed_samples,
        "total_pulses": sum(r.pulses for r in results),
        "stuck_recoveries": sum(r.stuck_recoveries for r in results),
        "final_position": list(final_position),
    }


async def stage_clear_wanted_via_tutorial(game, *, from_driver=False, from_wanted_road=False) -> dict:
    """Stage 7: F1 `角色教学 -> 前往 -> Esc -> 确认退出`, verify HUD & 0 wanted stars."""
    await _log(game, "打开 F1 角色教学并退出，核对大世界 HUD 和零星")
    await game.browser.input.release()
    if from_wanted_road or not await game.find("探索指南", F1_GUIDE_TITLE_ROI, contains=True, fresh=True):
        if not (from_driver or from_wanted_road):
            await game.ensure_map()
        await game.press("F1", settle=.8)
        await game.wait_text("探索指南", F1_GUIDE_TITLE_ROI, contains=True, timeout=8)

    tab_hits = await game.texts(F1_TUTORIAL_TAB_ROI, fresh=True)
    role_tab = detect_tutorial_screen(tab_hits)["role_tab"]
    if role_tab is None:
        # The guide opens on the progress page; the fifth icon is 教学.
        await game.tap(.055, .696, settle=.5)
        tab_hits = await game.texts(F1_TUTORIAL_TAB_ROI, fresh=True)
        role_tab = detect_tutorial_screen(tab_hits)["role_tab"]
    if role_tab is not None:
        await game.tap(role_tab.x, role_tab.y, settle=0.6)
    else:
        await game.click_text("角色教学", F1_TUTORIAL_TAB_ROI, contains=True, timeout=6, settle=0.6)

    # Click first `前往` button in character tutorial list.
    list_hits = await game.texts(F1_TUTORIAL_LIST_ROI, fresh=True)
    go_button = detect_tutorial_screen(list_hits)["go_button"]
    if go_button is not None:
        await game.tap(go_button.x, go_button.y, settle=1.5)
    else:
        await game.click_text("前往", F1_TUTORIAL_LIST_ROI, timeout=8, settle=1.5)

    # Wait for tutorial trial to finish loading, then press Esc until the exit confirmation appears.
    await asyncio.sleep(1.2)
    confirm_exit = None
    for _ in range(10):
        await game.press("Escape", settle=0.9)
        exit_hits = await game.texts(EXIT_CONFIRM_ROI, fresh=True)
        confirm_exit = detect_exit_confirm(exit_hits)
        if confirm_exit is not None:
            break
        await asyncio.sleep(0.8)
    if confirm_exit is not None:
        await game.tap(confirm_exit.x, confirm_exit.y, settle=1.2)
    else:
        await game.click_text(["确认", "确定"], EXIT_CONFIRM_ROI, timeout=8, settle=1.2)

    await game.wait_map(timeout=20)
    frame = await game.frame(fresh=True)
    pixels = reference(frame)
    banner_hits = await game.texts(WANTED_BANNER_ROI, fresh=False)
    wanted = detect_wanted_state(pixels, banner_hits)
    if wanted.active or wanted.stars != 0:
        await safe_abort(
            game,
            "overworld_v2_wanted_not_cleared",
            f"退出角色教学后仍检测到 {wanted.stars} 星通缉",
            evidence_label="overworld_v2_stars_remaining",
            state={"stars": wanted.stars, "cyan_ratio": wanted.cyan_ratio},
        )
    camp_pos = minimap_position(minimap(pixels))
    return {
        "stars": wanted.stars,
        "hud_restored": True,
        "wanted_cleared": True,
        "camp_position": list(camp_pos) if camp_pos is not None else None,
    }


async def drive_gate_with_recovery(game, **kwargs):
    try:
        return await drive_to_camp_gate(game, **kwargs)
    except TaskError as exc:
        await game.browser.input.release()
        if exc.code in {"account_in_use", "no_video"}:
            raise
        try:
            frame = reference(await game.frame(fresh=True))
            if police_driver_meter(frame) or police_driver_hud(await game.texts(DRIVE_HELP, fresh=False)):
                exc.details["recovery"] = await stage_clear_wanted_via_tutorial(game, from_driver=True)
        except TaskError as recovery_error:
            exc.details["recovery_error"] = recovery_error.message
        raise


async def run(game, config) -> StepResult:
    """Execute the full police-car overworld_v2 workflow and return StepResult."""
    settings = get_settings(config)
    journal = OverworldV2Journal(game, config)
    v2_cfg = getattr(config, "overworld_v2", None)
    ow_cfg = getattr(config, "overworld", None)
    max_rounds = getattr(v2_cfg, "max_rounds", None)
    if max_rounds is None:
        max_rounds = getattr(ow_cfg, "max_rounds", 1)
    max_minutes = getattr(v2_cfg, "max_minutes", None)
    if max_minutes is None:
        max_minutes = getattr(ow_cfg, "max_minutes", 60)
    current = journal.current_round(max_rounds)
    if current is None:
        return skip("本游戏日的警车巡线已完成", verified=True, **report(journal, settings, "already_done"))

    started = time.monotonic()
    vehicle_maps_at_start = getattr(game, "vehicle_map_opens", 0)
    try:
        async with asyncio.timeout(max_minutes * 60):
            current["stage"] = "prepare"
            prep = await stage_prepare(game)
            if prep.get("phone") == "locked":
                return skip(
                    "请先激活废弃演训场南侧的电话亭",
                    verified=True,
                    **report(journal, settings, "phone_locked"),
                )

            current["stage"] = "flag"
            flag_info = await stage_flag_and_camp(game)

            current["stage"] = "time_10am"
            time_info = await stage_set_camp_time(game, target_hour=settings.target_camp_hour)

            current["stage"] = "wanted"
            wanted_info = await stage_trigger_wanted(game, method=settings.wanted_method)

            current["stage"] = "boarding"
            boarding_info = await stealth_and_board(game, to_camp=True)

            current["stage"] = "driving"
            current["telemetry"] = {
                "flag": flag_info, "time": time_info, "wanted": wanted_info, "boarding": boarding_info,
            }
            await journal.commit()
            driving_info = await stage_drive_to_gate_and_patrol(
                game, settings, journal=journal, current_round=current, just_boarded=True
            )

            current["stage"] = "tutorial"
            current["telemetry"]["driving"] = driving_info
            tutorial_info = await stage_clear_wanted_via_tutorial(game, from_driver=True)

            current["stage"] = "returned"
            current["finished"] = "route"
            current["telemetry"]["tutorial"] = tutorial_info
            round_elapsed = time.monotonic() - started
            current["telemetry"]["round_seconds"] = round(round_elapsed, 1)
            current["telemetry"]["round_within_twenty_minutes"] = round_elapsed <= POLICE_ROUND_TARGET_SECONDS
            current["telemetry"]["vehicle_world_map_opens"] = getattr(game, "vehicle_map_opens", 0) - vehicle_maps_at_start
            await journal.commit()
            result = complete(
                "已完成警车版废弃演训场巡线并消星返回",
                **report(journal, settings, "route"),
            )
    except TimeoutError:
        result = StepResult(
            "partial",
            "达到锄地 v2 时限，已保存当前巡线进度",
            False,
            report(journal, settings, "time_limit"),
        )
    except asyncio.CancelledError:
        raise
    except TaskError as exc:
        exc.details.update(report(journal, settings, exc.code))
        exc.details["elapsed_seconds"] = round(time.monotonic() - started, 1)
        raise
    finally:
        input_ctl = getattr(getattr(game, "browser", None), "input", None)
        if input_ctl is not None:
            await input_ctl.release()

    result.details["elapsed_seconds"] = round(time.monotonic() - started, 1)
    return result



async def acceptance_round(game, cmd):
    import json

    round_started = time.monotonic()
    vehicle_maps_at_start = getattr(game, "vehicle_map_opens", 0)
    directory = game.ctx.artifact_dir
    uid = game.ctx.expected_uid or "unknown"
    prefix = f"police-acceptance-{uid}-"
    previous = sorted(directory.glob(prefix + "*.json"))
    preceding = json.loads(previous[-1].read_text(encoding="utf-8")) if previous else {}
    path = directory / f"{prefix}{time.time_ns()}.json"
    result = {"attempt": int(preceding.get("attempt", 0)) + 1, "boarded": False, "consecutive": 0,
              "route_revision": ROUTE_REVISION}
    game.police_f_pressed_at = None
    result["hits_before_gate"] = None
    result["milestones_utc_epoch"] = {}
    epoch_offset = time.time() - time.monotonic()
    phone_at = g_at = None

    def save(stage):
        result["stage"] = stage
        elapsed = time.monotonic() - round_started
        result["round_seconds"] = round(elapsed, 1)
        result["vehicle_world_map_opens"] = getattr(game, "vehicle_map_opens", 0) - vehicle_maps_at_start
        if (stage == "complete" and result.get("patrol_route", {}).get("within_twenty_minutes") is not None
                and result["tutorial"].get("wanted_cleared")):
            result["round_within_twenty_minutes"] = elapsed <= POLICE_ROUND_TARGET_SECONDS
            phone_elapsed = time.monotonic() - phone_at
            result["phone_to_zero_star_seconds"] = round(phone_elapsed, 1)
            result["phone_to_zero_star_within_thirty_minutes"] = phone_elapsed <= POLICE_ACCEPTANCE_LIMIT_SECONDS
        temp = path.with_suffix(".tmp")
        temp.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        temp.replace(path)

    def save_crossing(crossing):
        result["gate"] = {"crossing": crossing, "stopped": False}
        result["milestones_utc_epoch"]["gate"] = epoch_offset + crossing["at"]
        save("gate")

    try:
        save("prepare")
        result["prepare"] = await stage_prepare(game)
        if result["prepare"].get("phone") != "active":
            raise TaskError("overworld_v2_phone_locked", "请先激活演训场南侧电话亭")
        phone_at = time.monotonic()
        result["milestones_utc_epoch"]["phone_ready"] = epoch_offset + phone_at
        save("parking")
        result["parking"] = await stage_flag_and_camp(game)
        save("time")
        result["time"] = await stage_set_camp_time(game, target_hour=int(cmd.get("target_camp_hour", 14)),
                                                  weather=cmd.get("weather", "晴"))
        save("wanted")
        result.update(await stage_trigger_wanted(game))
        if getattr(game, "police_star_at", None):
            result["milestones_utc_epoch"]["star"] = epoch_offset + game.police_star_at
        save("stealth")
        result.update(await stage_observe_stealth(game))
        g_at = getattr(game, "police_g_at", None)
        if g_at:
            result["milestones_utc_epoch"]["g"] = epoch_offset + g_at
        game.police_boarding_times = {}
        save("boarding")
        gate_only = cmd.get("gate_only") is True
        boarding = await stage_board_police_car(game, to_camp=gate_only or cmd.get("patrol") is True)
        if boarding.get("boarded") is not True or not boarding.get("evidence"):
            await safe_abort(game, "overworld_v2_unconfirmed_seat", "未取得警车驾驶位确认截图，本轮在取车阶段停止")
        result.update(boarding)
        for name, attr in (("f", "police_f_pressed_at"), ("seat", "police_seated_at")):
            stamp = getattr(game, attr, None)
            if stamp:
                result["milestones_utc_epoch"][name] = epoch_offset + stamp
        if g_at is not None and "g_to_driver_seconds" in result:
            result["phone_to_driver_seconds"] = round(g_at-phone_at + result["g_to_driver_seconds"], 3)
        result["consecutive"] = 1 + int(preceding.get("consecutive", 0))
        save("boarded")
        if gate_only or cmd.get("patrol") is True:
            save("gate")
            result["gate"] = await drive_to_camp_gate(game, just_boarded=True, on_crossing=save_crossing)
            if stopped_at := result["gate"].get("stopped_at"):
                result["milestones_utc_epoch"]["fork_stop"] = epoch_offset + stopped_at
            save("gate_stopped")
            if gate_only and cmd.get("measure_gate") is True:
                from .recording import confirm_zero, parked_pose

                gate = result["gate"]
                evidence = gate.get("map_evidence")
                try:
                    if evidence and gate.get("stopped"):
                        # The final map was captured after braking. No driving input has followed.
                        await confirm_zero(game)
                        x, y = gate["gate"]
                        heading = gate["heading"]
                    elif "gate_map_reads" in gate:
                        raise ValueError("门内停车复核缺少本次终点地图截图")
                    else:
                        x, y, heading = await parked_pose(game)
                        evidence = await game.capture_evidence(
                            f"police_fork_measurement_{time.time_ns()}", frame=game.last_parked_world_map[2], required=True)
                except ValueError as exc:
                    await safe_abort(game, "overworld_v2_gate_measurement", str(exc))
                position_error = distance((x, y), parking.TARGET)
                heading_error = abs(angle_diff_deg(heading, parking.HEADING))
                arrival_verified = bool(gate.get("stopped") and (gate.get("crossing") or {}).get("evidence"))
                crossing = gate.get("crossing") or {}
                result["gate_measurement"] = {
                    "position": [x, y], "heading": heading, "target": [*parking.TARGET, parking.HEADING],
                    "parking_bounds": list(parking.PARKING_BOUNDS), "inside_parking_area": parking.in_parking_area((x, y)),
                    "heading_tolerance": parking.HEADING_TOLERANCE,
                    "position_error": position_error, "heading_error": heading_error,
                    "arrival_verified": arrival_verified, "map_evidence": evidence,
                    "crossing_speed_band": crossing.get("speed_band"),
                    "crossing_20_kmh_observed": crossing.get("speed_band") == "20+",
                    "passed": arrival_verified and bool(evidence) and parking.parked((x, y), heading),
                }
                save("gate_measured")
                if not result["gate_measurement"]["passed"]:
                    await safe_abort(game, "overworld_v2_gate_parking_unconfirmed", "复测未确认固定停车点，保留驾驶现场",
                                     position=(x, y), state=result["gate_measurement"])
            if gate_only and cmd.get("hold_at_gate") is True:
                if cmd.get("brake_gate_probe") is True:
                    from .road_survey import sample_brake_gate

                    result["brake_gate_probe"] = await sample_brake_gate(game, "w")
                    save("gate_stopped")
                await _log(game, "本轮已在门内岔口停稳，保留驾驶现场")
                return {**result, "report": path.name}
        if not gate_only and cmd.get("patrol") is True:
            save("patrol")
            v2 = (getattr(game.ctx, "routine_config", None) or {}).get("overworld_v2", {})
            from cloud_nte.core.models import OverworldV2Settings
            settings = OverworldV2Settings.model_validate(v2)
            result["visited_legs"] = []
            patrol_test_started = time.monotonic()
            try:
                result["patrol_route"] = await stage_drive_to_gate_and_patrol(
                    game, settings, current_round=result, parked_gate=result["gate"],
                )
            finally:
                result["patrol_attempt_seconds"] = round(time.monotonic() - patrol_test_started, 1)
        save("tutorial")
        result["tutorial"] = await stage_clear_wanted_via_tutorial(game, from_driver=True)
        result["zero_star_evidence"] = await game.capture_evidence(f"police_zero_star_{time.time_ns()}", fresh=False, required=True)
        save("complete")
        return {**result, "report": path.name}
    except asyncio.CancelledError:
        result["interrupted_stage"] = result["stage"]
        save("interrupted")
        await _log(game, f"本轮编排中断，已记录阶段 {result['interrupted_stage']}，释放按键")
        raise
    except TaskError as exc:
        result["failure"] = {"code": exc.code, **exc.details}
        if result["stage"] == "boarding" and exc.details.get("driver_evidence"):
            result.update(boarded=True, evidence=exc.details["driver_evidence"], stage="departure_failed",
                          consecutive=1 + int(preceding.get("consecutive", 0)))
            if g_at is not None:
                result["g_to_driver_seconds"] = round(game.police_seated_at - g_at, 3)
        if g_at is not None:
            result.update(getattr(game, "police_boarding_times", {}))
        if g_at is not None and game.police_f_pressed_at is not None:
            result["g_to_f_seconds"] = round(game.police_f_pressed_at - g_at, 3)
        if g_at is not None and not result["boarded"]:
            result["g_to_stop_seconds"] = round(exc.details.get("boarding_stopped_at", time.monotonic())-g_at, 3)
        if exc.code == "account_in_use":
            result["failure"]["status"] = exc.status
            save(f"{result['stage']}_failed")
            exc.details["report"] = path.name
            raise
        save(result["stage"])
        if not result["failure"].get("scene") and exc.code != "no_video":
            result["failure"]["scene"] = await game.capture_evidence(f"police_failure_{time.time_ns()}", required=True)
        save(result["stage"])
        if result["stage"] in {"gate", "patrol"}:
            failed_stage = result["stage"]
            await game.browser.input.release()
            stage_message = ("已过南门并停到岔口，营内巡场未完成" if failed_stage == "patrol"
                             else f"{exc.details.get('drive_stage', '前往南门')}中断")
            await _log(game, f"{stage_message}，{exc.message}")
            try:
                from .detention import detention_entry

                if exc.code != "no_video" and await detention_entry(game):
                    result["detention"] = {"released": False}
                elif (failed_stage == "patrol" and cmd.get("hold_on_patrol_failure") is True
                      and stopped_police_meter(reference(await game.frame(fresh=True)))):
                    result["retained_patrol_scene"] = True
                    await _log(game, "巡场已停车，保留驾驶现场供同一会话接续")
                elif exc.code != "no_video":
                    result["recovery"] = await stage_clear_wanted_via_tutorial(game, from_driver=True)
            except TaskError as recovery_error:
                result["recovery_error"] = recovery_error.message
            finally:
                save(f"{failed_stage}_failed")
        exc.details["report"] = path.name
        raise
    finally:
        await game.browser.input.release()


async def survey(game, command: dict | None) -> dict:
    """Diagnostic entrypoint supporting plan/prepare/flag/time_10am/wanted/boarding/driving/tutorial/returned."""
    cmd = command or {}
    stage = cmd.get("stage")
    if stage not in SURVEY_STAGES:
        raise ValueError(f"未知的 overworld_v2 诊断阶段: {stage!r}")

    if stage == "plan":
        throttle = float(cmd.get("cruise_throttle_sec", 0.28))
        coast = float(cmd.get("cruise_coast_sec", 0.22))
        legs = build_route(
            cruise_throttle_sec=throttle,
            cruise_coast_sec=coast,
        )
        return {
            "stage": "plan",
            "include_northwest": False,
            "route_revision": ROUTE_REVISION,
            "total_legs": len(legs),
            "legs": [leg.to_dict() for leg in legs],
        }

    from cloud_nte.core.models import OverworldV2Settings

    config = (getattr(game.ctx, "routine_config", None) or {}).get("overworld_v2", {})
    settings = OverworldV2Settings.model_validate(config)
    if stage == "prepare":
        try:
            res = await stage_prepare(game)
            if res.get("phone") == "locked":
                raise TaskError("overworld_v2_phone_locked", "请先激活演训场南侧电话亭")
            return {"stage": "prepare", **res}
        except TaskError as error:
            error.details["stage"] = stage
            capture = getattr(game, "capture_evidence", None)
            if callable(capture):
                error.details["evidence"] = await capture("overworld_v2_prepare", required=True)
            raise
        finally:
            input_ctl = getattr(getattr(game, "browser", None), "input", None)
            if input_ctl is not None:
                await input_ctl.release()

    if stage == "detention":
        from cloud_nte.game.modules.overworld_v2.detention import inspect_detention, leave_detention

        if cmd.get("execute") is True:
            return {"stage": stage, **await leave_detention(game, teleport=cmd.get("teleport") is True)}
        return {"stage": stage, **await inspect_detention(game)}

    if cmd.get("execute") is True:
        if stage in ("manual_handoff", "survey_lane"):
            from .road_survey import supervised_lane
            return await supervised_lane(game, cmd)
        if stage == "manual_drive":
            from .road_survey import sample_brake_gate, sample_drive
            if cmd.get("brake_gate") is True:
                return await sample_brake_gate(game, cmd.get("gear", "w"))
            return await sample_drive(game, cmd.get("gear", "w"), cmd.get("steer"), float(cmd.get("seconds", 0)))
        if stage == "untrack_camp":
            await untrack_ground(game)
            await _log(game, "已核对废弃演训场目的地追踪关闭")
            return {"stage": stage, "tracking": False}
        if stage == "camera_motion_probe":
            from .motion import probe
            game.browser.police_motion_profile = {}
            start = reference(await game.frame(fresh=True))
            if (detect_wanted_state(start).active or road_geometry(start) is None
                    or read_party_vitality(start).active_slot is None):
                raise TaskError("motion_unsafe", "需要在零星公路步行 HUD 下开始探针")
            await verify_canhong_party(game)
            await select_canhong(game)
            return await probe(game, _turn_camera_deg, _log)
        if stage == "accept_boarding":
            if cmd.get("require_motion_probe") and not getattr(game.browser, "police_motion_profile", None):
                raise TaskError("motion_probe_required", "请在本次诊断台先通过零星公路镜头和步行验证")
            rounds = int(cmd.get("rounds", 1))
            measuring = cmd.get("measure_gate") is True
            handoff = cmd.get("hold_last_at_gate") is True
            if handoff and (not measuring or cmd.get("continue_on_failure")):
                raise ValueError("末轮接管需要逐轮验收停车位置，失败时停止编排")
            if measuring and (cmd.get("gate_only") is not True or cmd.get("patrol")
                              or (rounds > 1 and cmd.get("hold_at_gate"))):
                raise ValueError("多轮停车定位验收需要只进南门并在每轮结束后消星")
            limit = 10 if measuring else 3
            if not 1 <= rounds <= limit:
                raise ValueError(f"电话亭验收轮数范围为 1–{limit}")
            results = []
            for index in range(rounds):
                try:
                    round_cmd = {**cmd, "hold_at_gate": index + 1 == rounds} if handoff else cmd
                    results.append(await acceptance_round(game, round_cmd))
                except TaskError as exc:
                    if exc.code == "account_in_use" or not cmd.get("continue_on_failure") or not exc.details.get("report"):
                        raise
                    import json

                    receipt = game.ctx.artifact_dir / exc.details["report"]
                    failed = json.loads(receipt.read_text(encoding="utf-8"))
                    results.append({**failed, "report": receipt.name})
                    if not failed.get("recovery", {}).get("wanted_cleared"):
                        break
            timings = [{key: r.get(key) for key in ("attempt", "report", "boarded", "g_to_f_seconds",
                        "f_to_driver_seconds", "g_to_driver_seconds", "phone_to_driver_seconds",
                        "g_to_stop_seconds", "star_to_g_seconds", "g_to_side_visible_seconds", "g_to_beside_seconds",
                        "g_to_drive_row_seconds", "g_to_moving_seconds")} for r in results]
            poses = [r["gate_measurement"] for r in results if r.get("gate_measurement")]
            precision = {
                "requested": rounds, "measured": len(poses), "passed": sum(p["passed"] for p in poses),
                "max_position_error": max((p["position_error"] for p in poses), default=None),
                "max_heading_error": max((p["heading_error"] for p in poses), default=None),
                "max_pair_distance": max((distance(p["position"], q["position"])
                                          for i, p in enumerate(poses) for q in poses[:i]), default=None),
            } if measuring else None
            return {**results[-1], "stage": stage, "reports": [r["report"] for r in results],
                    **({"gate_precision": precision,
                        "status": "complete" if precision["passed"] == rounds else "failed"} if measuring else {}),
                    "round_count": len(results), "boarded_count": sum(bool(r["boarded"]) for r in results),
                    "failed_count": sum(bool(r.get("failure")) for r in results),
                    "gate_stopped_count": sum(bool(r.get("gate", {}).get("stopped")) for r in results),
                    "fast_gate_count": sum(
                        bool((r.get("gate", {}).get("crossing") or {}).get("fast_entry_verified")) for r in results
                    ),
                    "patrol_within_twenty_minutes_count": sum(
                        bool(r.get("patrol_route", {}).get("within_twenty_minutes"))
                        and bool(r.get("tutorial", {}).get("wanted_cleared")) for r in results
                    ),
                    "full_round_within_twenty_minutes_count": sum(
                        result.get("round_within_twenty_minutes") is True for result in results
                    ),
                    "departed_within_20s_count": sum(
                        bool(r.get("positive_speed_evidence")) and r.get("g_to_moving_seconds") is not None
                        and r["g_to_moving_seconds"] <= 20
                        for r in results),
                    "cleared_after_boarding_count": sum(bool(r.get("tutorial", {}).get("wanted_cleared"))
                                                        for r in results), "timings": timings}
        resume_endpoint = stage == "acquire" and cmd.get("start") == "endpoint"
        if stage in {"acquire", "stealth_probe", "wanted", "npc_jump"} and not resume_endpoint:
            await verify_canhong_party(game)
        if stage in {"wanted", "acquire"} and cmd.get("start") not in {"npc", "endpoint"}:
            road = road_geometry(reference(await game.frame(fresh=True)))
            if road is None or abs(road[0]-90) > 4 or abs(road[1]-6) > 4:
                await safe_abort(game, "overworld_v2_parking_unknown", "固定步行段起点与公路停车点不符",
                                 state={"road": road})
        if stage == "acquire":
            wanted = await stage_trigger_wanted(game, from_parking=cmd.get("start") not in {"npc", "endpoint"},
                                                align_endpoint=cmd.get("start") == "endpoint")
            boarded = await stealth_and_board(game, to_camp=cmd.get("patrol") is True or cmd.get("gate_only") is True)
            result = {"stage": stage, **wanted, **boarded}
            if cmd.get("gate_only") is True:
                result["gate"] = await drive_gate_with_recovery(game, just_boarded=True)
                if cmd.get("hold_at_gate") is not True:
                    result["tutorial"] = await stage_clear_wanted_via_tutorial(game, from_driver=True)
            elif cmd.get("patrol") is True:
                result["patrol_route"] = await stage_drive_to_gate_and_patrol(game, settings, just_boarded=True)
                result["tutorial"] = await stage_clear_wanted_via_tutorial(game, from_driver=True)
            return result
        if stage == "npc_jump":
            return {"stage": stage, **await stage_trigger_wanted(game, from_parking=False)}
        if stage == "flag":
            return {"stage": "flag", **(await stage_flag_and_camp(game))}
        if stage == "camp_ride":
            await game.wait_map(timeout=8)
            return {"stage": "camp_ride", **await stage_flag_and_camp(game)}
        if stage == "time_10am":
            hour = int(cmd.get("target_camp_hour", 10))
            weather = cmd.get("weather")
            return {"stage": "time_10am", **(await stage_set_camp_time(game, target_hour=hour, weather=weather))}
        if stage == "wanted":
            method = cmd.get("wanted_method", "npc_attack")
            return {"stage": "wanted", **(await stage_trigger_wanted(game, method=method, from_parking=cmd.get("start") != "npc"))}
        if stage == "stealth_probe":
            wanted = await stage_trigger_wanted(game, from_parking=False)
            return {"stage": stage, **wanted, **await stealth_and_board(game)}
        if stage == "stealth":
            return {"stage": stage, **await stealth_and_board(game)}
        if stage == "boarding":
            boarded = await stage_board_police_car(game)
            if cmd.get("park") is True:
                boarded.update(await park_after_boarding(game))
            return {"stage": "boarding", **boarded}
        if stage == "gate":
            gate = await drive_gate_with_recovery(game, just_boarded=cmd.get("confirmed_driver") is True,
                                            reposition_gate=cmd.get("reposition_gate") is True)
            parked_map = getattr(game, "last_parked_world_map", None)
            if gate.get("stopped") and parked_map is not None and distance(parked_map[1], gate["gate"]) <= .003:
                await record_segment_stop(game, 1, gate["gate"], gate["heading"])
            return {"stage": stage, **gate}
        if stage == "driving":
            vehicle_maps_at_start = getattr(game, "vehicle_map_opens", 0)
            settings = OverworldV2Defaults(
                cruise_throttle_sec=float(cmd.get("cruise_throttle_sec", 0.28)),
                cruise_coast_sec=float(cmd.get("cruise_coast_sec", 0.22)),
                max_stuck_retries=int(cmd.get("max_stuck_retries", 3)),
            )
            parked_gate = None
            resume_leg = None
            end_leg_index = cmd.get("end_leg_index")
            if end_leg_index is not None:
                start_index = int(cmd.get("leg_index", 1)) if cmd.get("start") == "patrol_checkpoint" else 1
                total_legs = len(build_route())
                if (type(end_leg_index) is not int or not start_index <= end_leg_index <= total_legs
                        or cmd.get("exit_after_patrol") is True):
                    raise ValueError("分段结束段号超出当前路线，或与驶出南门冲突")
                if end_leg_index < total_legs and cmd.get("clear_after_patrol") is True:
                    raise ValueError("请保留分段停车现场，消星可在最后一段或单独执行")
            if cmd.get("start") == "patrol_checkpoint":
                if cmd.get("route_revision") != ROUTE_REVISION:
                    raise ValueError("请先读取新路线预览，再选择当前版本的续跑路段和折点")
                plan = build_route()
                leg_index, waypoint_index = int(cmd["leg_index"]), int(cmd["waypoint_index"])
                if not 1 <= leg_index <= len(plan) or not 1 <= waypoint_index < len(plan[leg_index-1].points):
                    raise ValueError("巡场续跑路段或折点越界")
                leg = plan[leg_index-1]
                prior, target = leg.points[waypoint_index-1:waypoint_index+1]
                prior_stop = None
                if cmd.get("back_out") is not True:
                    prior_stop = await resume_segment_stop(game, leg_index, target=target, leg_start=waypoint_index == 1)
                position, heading = prior_stop if prior_stop is not None else await vehicle_map_fix(game)
                if (segment_progress(position, prior, target)["deviation"] > .05
                        and not (target == SHALLOW_WATER_EXIT and shallow_bank_recovery(position))):
                    raise TaskError("overworld_v2_checkpoint_offset", "当前车辆不在所选续跑路段",
                                    details={"position": position, "leg_index": leg_index,
                                             "waypoint_index": waypoint_index, "route_revision": ROUTE_REVISION})
                if cmd.get("back_out") is True:
                    from .driving import recover_from_stuck

                    await recover_from_stuck(game, 1, at_entry=(leg_index, waypoint_index) == (1, 1),
                                             turn_error=angle_diff_deg(bearing_deg(position, target), heading))
                    previous = position
                    position, heading = await vehicle_map_fix(game)
                    await _log(game, f"倒车前后地图位移 {distance(position, previous):.3f}")
                parked_gate = {"gate": position, "heading": heading}
                resume_leg = leg_index, waypoint_index
            if cmd.get("start") == "fork":
                from .south_gate import _at_fork

                for _ in range(8):
                    if stopped_police_meter(reference(await game.frame(fresh=True))):
                        break
                    await asyncio.sleep(.15)
                else:
                    await game.capture_evidence("police_fork_start_meter", fresh=False, required=True)
                    raise TaskError("overworld_v2_fork_start", "未确认岔口车辆零速")
                prior_stop = await resume_segment_stop(game, 1)
                position, heading = prior_stop if prior_stop is not None else await vehicle_map_fix(game)
                if not _at_fork(position):
                    await safe_abort(game, "overworld_v2_fork_start", "当前车位在岔口之外", position=position,
                                     state={"heading": heading, "speed": "zero"}, capture_map=True)
                parked_gate = {"gate": position, "heading": heading, "stopped": True}
            driven = await stage_drive_to_gate_and_patrol(
                game, settings, parked_gate=parked_gate, resume_leg=resume_leg,
                exit_after_patrol=cmd.get("exit_after_patrol") is True,
                end_leg_index=end_leg_index,
            )
            if cmd.get("clear_after_patrol") is True:
                driven["tutorial"] = await stage_clear_wanted_via_tutorial(game, from_driver=True)
            return {"stage": "driving", **driven,
                    "vehicle_world_map_opens": getattr(game, "vehicle_map_opens", 0) - vehicle_maps_at_start}
        if stage in {"tutorial", "returned"}:
            driver = police_driver_hud(await game.texts(DRIVE_HELP, fresh=True))
            return {"stage": stage, **(await stage_clear_wanted_via_tutorial(game, from_driver=driver))}

    evidence = await game.capture_evidence(f"overworld_v2_{stage}_{time.time_ns()}", fresh=True, required=True)
    observations = await sample_frame_diagnostics(game)
    return {"stage": stage, "evidence": evidence, **observations}
