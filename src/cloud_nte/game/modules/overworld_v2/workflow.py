"""Full state machine and diagnostic survey entrypoint for police-car overworld v2."""

from __future__ import annotations

import asyncio
import math
import time
from collections import deque
from copy import deepcopy
from dataclasses import dataclass, replace
from itertools import count
from typing import Any, Literal
from uuid import uuid4

import cv2
import numpy as np

from cloud_nte.game.combat.combat_capture import TILES
from cloud_nte.game.combat.combat_hud import red_health_bar
from cloud_nte.game.common.account_guard import NOTICE_REGION, stop_if_account_in_use
from cloud_nte.game.common.exit_dialog import exit_controls
from cloud_nte.game.common.minimap import WANTED_CORNER
from cloud_nte.game.common.party import (
    SLOT_Y,
    close_party,
    enable_selected,
    focus_preset,
    open_party,
    prepare_combat_party,
    read_party,
)
from cloud_nte.game.common.results import StepResult, complete, skip
from cloud_nte.game.common.visual import STALE_FRAME_BACKOFF_SECONDS, GameFrame, normalized_text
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
    F1_GUIDE_TITLE_ROI,
    F1_TUTORIAL_LIST_ROI,
    F1_TUTORIAL_TAB_ROI,
    INTERACT_ROI,
    PHONE_MENU_ROI,
    TIME_CONFIRM_ROI,
    TIME_DIAL_OCR_ROI,
    TIME_TITLE_ROI,
    WANTED_BANNER_ROI,
    beside_rear_wheel,
    bike_offset,
    clock_target_point,
    close_front_fender_side,
    detect_tutorial_screen,
    detect_wanted_state,
    drive_scroll_direction,
    filter_drive_interaction,
    find_cruiser,
    flashing_roof_vehicle,
    front_door_landmark,
    highlighted_interaction_y,
    interaction_bar_visible,
    match_scouted_body,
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
    recover_unboxed_body,
    road_cross_section,
    road_geometry,
    road_view_changed,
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
from cloud_nte.runtime.browser import TaskError, game_session_failure

from . import parking
from .camp_drive import CENTRAL_PARKING_RADIUS, WAIT_SECONDS, cruise_circuit
from .departure import departure_mode, start_toward_camp, westbound_pickup
from .doorstep import DOORSTEP_ROUTE, drive_to_doorstep, launch_toward_west
from .driving import CruiseResult, at_calibrated_fork_start, cruise_route
from .pickups import collect_patrol_pickups
from .routes import (
    DEMO_CIRCUIT_REVISION,
    GATE,
    INNER_FORK,
    ROUTE_REVISION,
    SHALLOW_WATER_EXIT,
    angle_diff_deg,
    bearing_deg,
    build_demo_route,
    build_route,
    distance,
    segment_progress,
    shallow_bank_recovery,
    south_exit_leg,
)
from .south_gate import _parking_hud_after_map, drive_to_camp_gate
from .vehicle_control import (
    _brake_to_rest,
    _roadside_pose,
    launch_reference,
    preserve_drive_failure,
    record_segment_stop,
    resume_segment_stop,
    safe_abort,
    set_patrol_reference,
    stop_if_driver_in_danger,
    vehicle_map_fix,
)

POLICE_FULL_ROUND_GOAL_SECONDS = 15 * 60
POLICE_ROUND_TARGET_SECONDS = 20 * 60
POLICE_ACCEPTANCE_LIMIT_SECONDS = 30 * 60
POLICE_NO_CAR_SECONDS = 60.
POLICE_BODY_REFERENCE_SECONDS = 15.
POLICE_BOARDING_LIMIT_SECONDS = 120.

SURVEY_STAGES = (
    "manual_handoff", "camp_reference", "camp_circuit",
    "manual_drive", "survey_lane", "gate_map_check",
    "plan",
    "prepare",
    "flag",
    "camp_ride",
    "untrack_camp",
    "time_10am",
    "wanted",
    "npc_jump",
    "observe_feiniao",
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
    max_stuck_retries: int = 5
    max_pickup_retries: int = 2
    target_camp_hour: int = 10
    team_slot: int | None = None
    has_canhong: bool = True
    canhong_slot: int = 1
    field_member_slot: int | None = None


def get_settings(config: Any) -> OverworldV2Defaults:
    """Resolve `config.overworld_v2` with safe fallbacks when absent."""
    raw = getattr(config, "overworld_v2", None)
    if raw is None:
        return OverworldV2Defaults()
    return OverworldV2Defaults(
        team_slot=getattr(raw, "team_slot", None),
        has_canhong=getattr(raw, "has_canhong", True),
        canhong_slot=getattr(raw, "canhong_slot", 1),
        field_member_slot=getattr(raw, "field_member_slot", None),
        wanted_method="npc_attack",
        cruise_throttle_sec=float(getattr(raw, "cruise_throttle_sec", 0.28)),
        cruise_coast_sec=float(getattr(raw, "cruise_coast_sec", 0.22)),
        max_stuck_retries=int(getattr(raw, "max_stuck_retries", OverworldV2Defaults.max_stuck_retries)),
        max_pickup_retries=int(getattr(raw, "max_pickup_retries", 2)),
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
        self.run_visited_legs: list[str] = []
        self.party_selection: dict | None = None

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
            if current.get("route_revision") != DEMO_CIRCUIT_REVISION:
                current.pop("position", None)
                current.pop("patrol_photos", None)
                current.pop("telemetry", None)
                current.update(route_revision=DEMO_CIRCUIT_REVISION, stage="init", visited_legs=[], stuck_recoveries=0)
            return current
        if len(rounds) >= maximum:
            return None
        entry = {
            "stage": "init",
            "route_revision": DEMO_CIRCUIT_REVISION,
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
        build_demo_route(
            cruise_throttle_sec=settings.cruise_throttle_sec,
            cruise_coast_sec=settings.cruise_coast_sec,
        )
    )
    last = rounds[-1] if rounds else {}
    return {
        "route": "废弃演训场（警车版 v2）",
        "game_day": journal.day.removeprefix("v2:").removeprefix("day:"),
        "stop_reason": reason,
        "wanted_method": settings.wanted_method,
        "include_northwest": True,
        "route_revision": DEMO_CIRCUIT_REVISION,
        "total_legs": planned_legs,
        "completed_legs": len(last.get("visited_legs", [])) if last.get("route_revision") == DEMO_CIRCUIT_REVISION else 0,
        "run_visited_legs": list(journal.run_visited_legs),
        "party_selection": journal.party_selection,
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


def partial_patrol_result(details: dict, reason: str) -> StepResult | None:
    completed = len(details.get("run_visited_legs", ()))
    if (details.get("stop_reason") in {"overworld_v2_reverse_off_lane", "overworld_v2_route_blocked",
                                       "overworld_v2_bridge_off_deck", "overworld_v2_patrol_end_unconfirmed"}
            and completed and (details.get("recovery") or {}).get("wanted_cleared")):
        location = ""
        if details.get("leg_index") and details.get("leg_name"):
            name = details["leg_name"].replace("->", "→")
            location = f"第 {details['leg_index']} 段「{name}」"
            if details.get("waypoint_index") is not None:
                location += f"折点 {details['waypoint_index']}"
            location += "，"
        return StepResult("partial", f"已巡 {completed}/{details['total_legs']}，{location}{reason}，已消星返回", False, details)
    return None


async def wait_at_central_parking(game, leg, position):
    # The final map has been measured and closed. Give the last patrol point its
    # full dwell in the driving world before any caller can open the tutorial.
    await _brake_to_rest(game, "Space")
    started = time.monotonic()
    stopped_at = time.time()
    await _log(game, f"中央终点已确认零速，在驾驶画面停留 {WAIT_SECONDS:.0f} 秒")
    await asyncio.sleep(WAIT_SECONDS)
    frame = await game.frame(fresh=True)
    if not stopped_police_meter(reference(frame)):
        frame, band = await _parking_hud_after_map(game)
        if band != "zero":
            await safe_abort(game, "overworld_v2_patrol_end_unconfirmed", "中央终点等候结束时未确认零速",
                             leg=leg, position=position)
    elapsed = time.monotonic() - started
    ended_at = time.time()
    scene = await game.capture_evidence(f"police_final_hold_{time.time_ns()}", frame=frame, required=True)
    await _log(game, f"中央终点已停满 {elapsed:.1f} 秒")
    detour = getattr(game, "camp_ramp_detour", None) or {}
    return {"leg": leg.index, "waypoint": detour.get("final_waypoint", len(leg.points)-1), "maneuver": "final_stop", "position": position,
            "stopped_utc_epoch": stopped_at, "completed_utc_epoch": ended_at,
            "stationary_seconds": round(elapsed, 3), "evidence": scene}


def pickup_member(game):
    return getattr(game, "police_pickup_member", None) or (1, "残虹")


def uses_pickup_stealth(game):
    return pickup_member(game)[1] == "残虹" and getattr(game, "police_allow_stealth", True)


async def select_pickup_member(game):
    slot, name = pickup_member(game)
    for attempt in range(3):
        vitality = read_party_vitality(reference(await game.frame(fresh=True)))
        if vitality.active_slot == slot:
            return
        if attempt < 2:
            await game.press(str(slot), settle=.45)
    await safe_abort(game, "overworld_v2_character_unconfirmed", f"未确认{name}已在场")


async def verify_canhong_party(game, settings=None):
    if settings is None:
        settings = OverworldV2Defaults()
    member = settings.canhong_slot
    state = await open_party(game)
    current = [state.slot] if state.active and state.slot else []
    presets = [settings.team_slot] if settings.team_slot else dict.fromkeys([*current, *range(1, len(SLOT_Y) + 1)])
    observed = {}
    try:
        for slot in presets:
            state = await focus_preset(game, slot)
            try:
                party = await read_party(game, require_full=False, require_active=state.active, slot=slot)
            except TaskError as error:
                if error.code not in {"combat_party_unreadable", "party_members_unreadable"}:
                    raise
                continue
            observed[slot] = party["members"]
            if party["members"][member-1:member] != ["残虹"]:
                continue
            if not state.active:
                await enable_selected(game, state)
                party = await read_party(game, require_full=False, require_active=True, slot=slot)
                if party["members"][member-1:member] != ["残虹"]:
                    await safe_abort(game, "overworld_v2_canhong_mismatch", f"启用第 {slot} 队后未确认 {member} 号位残虹",
                                     state={"party": party})
            await game.capture_evidence("combat_party", fresh=False)
            break
        else:
            target = f"第 {settings.team_slot} 队" if settings.team_slot else "现有编队"
            await safe_abort(game, "overworld_v2_canhong_mismatch", f"{target}未读到 {member} 号位残虹",
                             evidence_label="police_party_mismatch", state={"presets": observed})
    except TaskError as error:
        if error.code.startswith(("party_", "combat_party_", "overworld_v2_canhong_")):
            await close_party(game)
        raise
    await close_party(game)
    game.police_pickup_member = member, "残虹"
    await _log(game, f"已核对第 {party['slot']} 队，{member} 号位残虹")
    return party


async def stage_prepare(game, *, trial_slot=None, settings=None) -> dict:
    """Teleport to the south phone booth, confirm the preset and switch to the field member."""
    if settings is None:
        from cloud_nte.core.models import OverworldV2Settings

        config = getattr(game.ctx, "routine_config", None) or {}
        settings = OverworldV2Settings.model_validate(config.get("overworld_v2", {}))
    game.police_allow_stealth = settings.has_canhong
    member_slot = trial_slot
    if member_slot is None and not settings.has_canhong:
        member_slot = settings.field_member_slot or 1
    await _log(game, f"传送演训场南侧电话亭，到站后核对出场角色 {member_slot} 号位" if member_slot
               else "传送演训场南侧电话亭，到站后核对残虹的队伍和号位")
    await game.dismiss_reward()
    if await game.find("使用复活道具", (.25, .16, .50, .16), fresh=True, score=.90):
        await game.click_text("取消", (.18, .58, .36, .22), timeout=4)
    if await game.find("下车", DRIVE_HELP, contains=True, fresh=True):
        await game.press("f", settle=1.0)
    detention_info = None
    from cloud_nte.game.modules.overworld_v2.detention import detention_entry, leave_detention

    if await detention_entry(game):
        await _log(game, "v2 准备阶段：检测到当前位于拘留所")
        detention_info = await leave_detention(game, teleport=True)

    inherited_wanted = None
    # A disconnected drive can leave one star even when the quest page
    # opens normally. Clear it before the next attempt to summon a bike.
    active, _, _ = await _read_wanted_frame(game)
    if active:
        await _log(game, "进场 HUD 仍有通缉，先通过角色教学消星，再传送电话亭")
        inherited_wanted = await stage_clear_wanted_via_tutorial(game, from_wanted_road=True)
    phone = "active" if detention_info is not None and detention_info.get("phone") == "active" else None
    if phone is None:
        phone = await phone_gate(game, teleport=True)
    if phone == "locked":
        return {"detention": detention_info, "phone": phone, "arrival": None}

    await _log(game, "已到达演训场南侧电话亭，检查并取消任务追踪")
    try:
        await clear_quest(game)
    except TaskError as error:
        if (inherited_wanted is not None or error.code != "overworld_quest_unknown" or not await game.find(
                "通缉状态", (.46, .87, .51, .11), contains=True, fresh=True)):
            raise
        await _log(game, "任务页显示上次留下的通缉，通过角色教学消星后重新检查任务追踪")
        await game.press("Escape", settle=.4)
        inherited_wanted = await stage_clear_wanted_via_tutorial(game, from_wanted_road=True)
        await clear_quest(game)

    if member_slot:
        party = await prepare_combat_party(game, settings.team_slot, member_slot=member_slot)
        members = party["members"]
        if len(members) < member_slot or not members[member_slot-1]:
            raise TaskError("overworld_v2_member_missing", f"第 {party['slot']} 队未读到 {member_slot} 号位角色", details={"party": party})
        name = members[member_slot-1]
        if trial_slot and name == "残虹":
            raise TaskError("overworld_v2_trial_member_missing", "该位置是残虹，请选队内其他角色实测", details={"party": party})
        game.police_pickup_member = member_slot, name
    else:
        party = await verify_canhong_party(game, settings)
    slot, actor = pickup_member(game)
    members = party.get("members", [])
    canhong_slot = next((i for i, value in enumerate(members, 1) if value == "残虹"), None)
    roster_complete = len(members) == 4 and all(members)
    selection = {"team_slot": party["slot"], "slot": slot, "name": actor, "canhong_slot": canhong_slot,
                 "roster_complete": bool(roster_complete), "stealth": uses_pickup_stealth(game)}
    game.police_party_selection = selection
    canhong = f"残虹在 {canhong_slot} 号位" if canhong_slot else ("队内无残虹" if roster_complete else "未读到残虹")
    await _log(game, f"第 {party['slot']} 队 · 操控 {slot} 号{actor} · {canhong} · "
               + ("隐身取车" if selection["stealth"] else "直接取车"))
    await select_pickup_member(game)
    result = {"detention": detention_info, "party": party, "phone": phone, "arrival": "演训场南侧电话亭",
              "party_selection": selection}
    if member_slot:
        result["field_member"] = {"slot": member_slot, "name": name,
                                  "scene": await game.capture_evidence(f"police_field_member_{time.time_ns()}", fresh=True, required=True)}
    if inherited_wanted is not None:
        result["inherited_wanted"] = inherited_wanted
    return result


async def stage_flag_and_camp(game) -> dict:
    await _log(game, "追踪废弃演训场，在 v1 公路停车点下车")
    await track_ground(game, reuse_guidance=True)
    await mount(game, recover_spawn=True)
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


def _dial_point(hour, *, noon=False):
    x, y = clock_target_point(hour, center=(.50, .47), rx=.125, ry=.125 * 16 / 9)
    # The dial center falls between pixels. Select the first pixel of noon.
    return (x + 1 / 1920 if noon else x), y


async def _drag_clock_to_noon(game, current_hour):
    """Sweep a long clockwise interval once, keeping the pointer on the rim."""
    await game.checkpoint()
    page = game.browser.page
    bounds = await page.locator("#gameVideo video").bounding_box()
    if not bounds:
        raise TaskError("no_video", "调时前未找到游戏画面")
    hours = (12. - current_hour) % 24.
    steps = math.ceil(hours * 2)
    mouse = page.mouse

    async def move(hour, *, noon=False):
        x, y = _dial_point(hour, noon=noon)
        position = bounds["x"] + x * bounds["width"], bounds["y"] + y * bounds["height"]
        await mouse.move(*position)
        game._mouse_point = position

    await move(current_hour)
    await mouse.down()
    try:
        for i in range(1, steps + 1):
            await move(current_hour + hours * i / steps, noon=i == steps)
            await asyncio.sleep(.035)
        await asyncio.sleep(.25)
    finally:
        await mouse.up()
        game.current = None
    await asyncio.sleep(.25)


async def _open_camp_clock(game, app):
    # The stream can show the icon hover even when it lost the click.
    # Retry only the app launch, never a time or weather confirmation.
    before = getattr(game.current, "video_frames", None)
    await game.tap(app.x, app.y - .06, settle=.9)
    try:
        await game.wait_text("时间系统", TIME_TITLE_ROI, contains=True, timeout=8)
    except TaskError as error:
        if error.code != "game_page_not_recognized":
            raise
        frame = await game.frame(fresh=True)
        if frame.stale or (before is not None and (frame.video_frames is None or frame.video_frames <= before)):
            raise
        await stop_if_account_in_use(game, await game.texts(NOTICE_REGION))
        menu = await game.texts(PHONE_MENU_ROI)
        clocks = [h for h in menu if h.score >= .85 and normalized_text(h.text) == "时间系统"]
        if (len(clocks) != 1 or math.hypot(clocks[0].x - app.x, clocks[0].y - app.y) > .015
                or not any(h.score >= .9 and normalized_text(h.text) == "环期赏令" for h in menu)):
            raise
        await _log(game, "新画面仍停留在手机菜单，重新打开一次时间系统")
        await game.tap(clocks[0].x, clocks[0].y - .06, settle=.9)
        await game.wait_text("时间系统", TIME_TITLE_ROI, contains=True, timeout=8)


async def stage_set_camp_time(game, *, target_hour: int = 10, weather: str | None = None, daylight=False) -> dict:
    """Stage 3: open phone `时间系统`, drag clock clockwise to `target_hour`:00, optional weather, confirm."""
    if daylight:
        target_hour = 12
        weather = "晴"
    for attempt in range(2):
        result = await _set_camp_clock(game, target_hour, weather, daylight)
        if result is not None:
            return result
        if attempt or not daylight:
            await safe_abort(game, "overworld_v2_time_sync_failed", "任务追踪仍锁定时间系统",
                             evidence_label="overworld_v2_time_failed", state={"target_hour": target_hour})
        await _log(game, "任务追踪锁定了时间系统，返回大世界取消追踪后重新调时一次")
        await _close_camp_clock(game, confirmed=False)
        await clear_quest(game)


async def _set_camp_clock(game, target_hour, weather, daylight):
    await _log(game, f"v2 时间同步：打开手机时间系统，调整至 {target_hour:02d}:00" + (f"（{weather}）" if weather else ""))
    # A normal daylight run just returned from a verified destination map.
    # Recheck the field HUD before opening the phone, then confirm the app.
    field = getattr(game, "current", None)
    from_field = False
    if daylight and field is not None and not field.stale and field_hud(reference(field)):
        fresh = await game.frame(fresh=True)
        from_field = not fresh.stale and field_hud(reference(fresh))
    if from_field or not await game.find("时间系统", TIME_TITLE_ROI, contains=True, fresh=True):
        clock_app = None
        if from_field:
            await game.press("Escape", settle=.5)
            # The standard phone layout puts the clock in the rightmost column.
            clock_app = await game.find("时间系统", (.865, .56, .12, .14), fresh=True)
        if not clock_app:
            clock_app = await game.find("时间系统", PHONE_MENU_ROI, contains=True, fresh=False)
        if not clock_app:
            await game.phone()
            clock_app = await game.wait_text("时间系统", PHONE_MENU_ROI, contains=True, timeout=8)
        await _open_camp_clock(game, clock_app)

    if weather:
        weather_hit = await game.find(weather, (0.15, 0.82, 0.56, 0.14), contains=True, fresh=True)
        if weather_hit is None and daylight:
            weather_hit = await game.wait_text(weather, (0.15, 0.82, 0.56, 0.14), contains=True, timeout=6)
        if weather_hit is not None:
            await game.tap(weather_hit.x, weather_hit.y, settle=0.45)

    def _within_target(obs: tuple[int, int] | None) -> bool:
        if obs is None:
            return False
        obs_min = obs[0] * 60 + obs[1]
        if daylight:
            return obs == (12, 0)
        tgt_min = (target_hour % 24) * 60
        diff = abs(obs_min - tgt_min)
        return min(diff, 1440 - diff) <= 30

    observed_time = parse_time_display(await game.texts(TIME_DIAL_OCR_ROI, fresh=True))
    if daylight and observed_time is not None and not getattr(game.current, "stale", False):
        current_hour = observed_time[0] + observed_time[1] / 60.
        if (target_hour - current_hour) % 24. > 5.:
            await _drag_clock_to_noon(game, current_hour)
            # A missed grab or inaccurate dial still uses the short corrections below.
            observed_time = parse_time_display(await game.texts(TIME_DIAL_OCR_ROI, fresh=True))
    for _ in range(10):
        if _within_target(observed_time):
            break
        if observed_time is not None:
            current_hour = observed_time[0] + observed_time[1] / 60.0
            cw_hours = (target_hour - current_hour) % 24.0
            step_hours = min(5.0, cw_hours)
            start_pt = _dial_point(current_hour)
            end_pt = _dial_point((current_hour + step_hours) % 24., noon=daylight and step_hours == cw_hours)
            await game.drag(start_pt, end_pt, settle=.25)
        else:
            # The mission lock banner hides the dial digits. Read the whole
            # banner on this frame before sending any more clock input.
            if await game.find("任务时间已锁定", (.27, .45, .46, .10), contains=True, score=.85):
                return None
            target_pt = _dial_point(target_hour)
            await game.tap(target_pt[0], target_pt[1], settle=.25)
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
    confirm = await game.find("确认", TIME_CONFIRM_ROI, contains=True, fresh=True)
    if confirm:
        await game.tap(confirm.x, confirm.y, settle=1.0)
        confirmed = True
    await _close_camp_clock(game, confirmed=confirmed)
    return {"target_hour": target_hour, "weather": weather, "observed_time": list(observed_time), "confirmed": confirmed}


async def _close_camp_clock(game, *, confirmed):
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


STAR_TO_STEALTH_SECONDS = 17.0
JUMP_ATTACK_MAX_COUNT = 60
JUMP_ATTACK_MAX_SECONDS = 60.0
# With the normalized half-width of 8 px, +4.89 and +5.53 put the feet on
# the shoulder stripe. At +4.48 the cruiser still stopped against the camera.
PICKUP_ROAD_OFFSET = 5.7
PICKUP_ROAD_TOLERANCE = .6
CAMP_WALK = (("w", 8.5), ("w", 3.1))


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


async def walk_from_parking(game):
    ctl = game.browser.input
    key, seconds = CAMP_WALK[0]
    await _log(game, f"从停车点去飞鸟，W + Shift 冲刺 {seconds:.1f} 秒，向右斜跳越过护栏，绕开路牌")
    await ctl.key_down(key)
    try:
        start = time.monotonic()
        await asyncio.sleep(.4)
        await ctl.hold("Shift", .08)
        # Move across the rail before the chevron. A sideways step after
        # landing left the character running into the post for three seconds.
        await asyncio.sleep(max(0., start + 5.9 - time.monotonic()))
        await ctl.hold("Space", .08)
        await asyncio.sleep(max(0., start + 7.55 - time.monotonic()))
        await ctl.key_down("d")
        try:
            await ctl.hold("Space", .08)
            await asyncio.sleep(.36)
        finally:
            await ctl.key_up("d")
        await asyncio.sleep(max(0., start + seconds - time.monotonic()))
    finally:
        await ctl.key_up(key)
    for key, seconds in CAMP_WALK[1:]:
        await ctl.hold(key, seconds)


async def close_to_feiniao(game, pixels):
    steps = []
    for attempt in range(4):
        offset = melee_flag_offset(pixels, attack_side=True)
        if attempt == 3 or offset is None or max(map(abs, offset)) <= 2.5:
            break
        key = jump_direction(offset, "w")
        seconds = min(2.1, (max(map(abs, offset)) - 1) / 6.)
        await game.browser.input.hold(key, seconds)
        steps.append((key, round(seconds, 2)))
        await asyncio.sleep(.16)
        pixels = reference(await game.frame(fresh=True))
    near = _has_npc_interact(await game.texts((.56, .49, .15, .15)))
    return pixels, steps, near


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
    await select_pickup_member(game)
    ctl = game.browser.input
    try:
        if from_parking:
            await walk_from_parking(game)
        if not from_parking and not align_endpoint:
            if not _has_npc_interact(await game.texts(INTERACT_ROI, fresh=True)):
                await safe_abort(game, "overworld_v2_npc_interact_missing", "未确认自由起点的飞鸟交互")
        token = time.time_ns()
        npc = await game.capture_evidence(f"police_{token}_feiniao", fresh=True)
        active, stars, pixels = await _read_wanted_frame(game)
        if active:
            await safe_abort(game, "overworld_v2_already_wanted", "开始跳攻前已有通缉星")
        corrections = []
        name = pickup_member(game)[1]
        direct = not uses_pickup_stealth(game)
        near_prompt = not from_parking and not align_endpoint
        approach = {"flag_at_walk_end": melee_flag_offset(pixels)}
        if from_parking or align_endpoint:
            if direct:
                pixels, corrections, near_prompt = await close_to_feiniao(game, pixels)
            else:
                near_prompt = align_endpoint and _has_npc_interact(await game.texts(INTERACT_ROI, fresh=True))
                offset = approach["flag_at_walk_end"]
                if not near_prompt and offset is not None and max(map(abs, offset)) > 14:
                    key = jump_direction(offset, "s")
                    seconds = min(1.6, (max(map(abs, offset)) - 10) / 6.)
                    await ctl.hold(key, seconds)
                    corrections.append((key, round(seconds, 2)))
                    pixels = reference(await game.frame(fresh=True))
        approach.update(steps=list(corrections), named_interaction=near_prompt,
                        flag_at_attack=melee_flag_offset(pixels))
        if direct:
            approach["scene"] = await game.capture_evidence(f"police_{token}_attack_position", fresh=False)
        try:
            reward_closed = await game.dismiss_reward(fresh=True)
        except TaskError as error:
            await safe_abort(
                game,
                "overworld_v2_reward_overlay_unclosed",
                "攻击前奖励弹窗未确认关闭，已停止攻击",
                state={"reward_error": error.code, "reward_details": error.details},
            )
        if reward_closed:
            frame = await game.frame(fresh=True)
            pixels = reference(frame)
            party = read_party_vitality(pixels)
            if not field_hud(pixels) or party.active_slot != pickup_member(game)[0]:
                await safe_abort(
                    game,
                    "overworld_v2_reward_overlay_state_unconfirmed",
                    "奖励弹窗关闭后未确认大世界 HUD 和角色状态，已停止攻击",
                    state={"reward_closed": True, "active_slot": party.active_slot},
                )
            refreshed_offset = melee_flag_offset(pixels, attack_side=direct)
            if refreshed_offset is None:
                await safe_abort(
                    game,
                    "overworld_v2_reward_overlay_flag_unconfirmed",
                    "奖励弹窗关闭后未重新确认飞鸟旗标，已停止攻击",
                    state={"reward_closed": True, "active_slot": party.active_slot},
                )
            approach["flag_at_attack"] = refreshed_offset
            await _log(game, "已确认奖励弹窗关闭并刷新大世界 HUD，允许开始攻击")
        await _log(game, f"近旗补步 {len(corrections)} 次，" + ("已看到飞鸟交互" if near_prompt else "按小地图旗标就位"))
        from cloud_nte.game.combat.basic_attack import basic_attack
        from cloud_nte.game.combat.combat_capture import VideoTileSource

        source = VideoTileSource(game, capture_key="__ntePoliceJump")
        source.set_extra_regions({"corner": WANTED_CORNER}, include_combat=False)
        origin = melee_minimap(pixels)
        start_offset = melee_flag_offset(pixels, attack_side=direct) or (0, 0)
        if direct:
            approach["attack_side_offset"] = start_offset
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
                    offset = melee_flag_offset(corner, attack_side=direct)
                    if offset is None:
                        drift = melee_offset(origin, corner)
                        offset = tuple(a+b for a,b in zip(start_offset, drift)) if drift is not None else None
                await asyncio.sleep(.06)

        await _log(game, f"已到攻击位置，{name}开始连续跳 A")
        monitor = asyncio.create_task(watch_star())
        direction = "s"
        count = 0
        attack_started = time.monotonic()
        attack_limit_seconds = 50.0 if direct else JUMP_ATTACK_MAX_SECONDS
        try:
            next_progress = time.monotonic() + 5
            last_correction_at = -3
            while (
                not monitor.done()
                and count < JUMP_ATTACK_MAX_COUNT
                and time.monotonic() - attack_started < attack_limit_seconds
            ):
                if time.monotonic() >= next_progress:
                    await _log(game, f"{name}已跳攻 {count} 次，尚未确认一星，继续攻击")
                    next_progress = time.monotonic() + 5
                if count - last_correction_at >= 3 and offset is not None and max(map(abs, offset)) > (8 if direct else 17):
                    key = jump_direction(offset, direction)
                    distance = max(map(abs, offset))
                    seconds = min(.65, (distance - 3) / 6.) if direct else min(.45, (distance - 12) * .045)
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
                direction = "w" if direct and offset is not None and max(map(abs, offset)) <= 2.5 else jump_direction(offset, direction)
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
            limit_reached = (
                not monitor.done()
                and (
                    count >= JUMP_ATTACK_MAX_COUNT
                    or time.monotonic() - attack_started >= attack_limit_seconds
                )
            )
            if limit_reached:
                await _log(
                    game,
                    f"飞鸟跳攻达到安全上限 {count} 次/{time.monotonic() - attack_started:.1f} 秒，已停止攻击",
                )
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
            await safe_abort(game, "overworld_v2_wanted_unconfirmed", "飞鸟跳攻后未确认一星，已停止攻击",
                             state={
                                 "npc": npc,
                                 "jump_attacks": count,
                                 "approach": approach,
                                 "last_offset": offset,
                                 "attack_limit": {
                                     "max_count": JUMP_ATTACK_MAX_COUNT,
                                     "max_seconds": attack_limit_seconds,
                                     "reached": limit_reached,
                                 },
                             })
        attack_seconds = round(time.monotonic() - attack_started, 2)
        result = await _return_from_feiniao(game, token, method, npc, count, stars)
        result["endpoint_corrections"] = corrections
        result["approach"] = approach
        result["attack_seconds"] = attack_seconds
        return result
    finally:
        await ctl.release()



async def _return_from_feiniao(game, token, method, npc, count, stars):
    ctl = game.browser.input
    star_frame = await game.frame(fresh=True)
    reason = f"{pickup_member(game)[1]}第 {count} 次跳攻拿到一星" if count else "恢复现场已通缉"
    await _log(game, f"{reason}，按 A 2.95 秒返回路肩")
    await ctl.hold("a", 2.95)
    await _log(game, "回路肩 A 已松开，核对公路位置")
    road_at = time.monotonic()
    star = await game.capture_evidence(f"police_{token}_one_star", frame=star_frame, required=True)
    await asyncio.sleep(.72)
    previous_video = None
    candidate = None
    corrections = 0
    road = None
    aligned = False
    for observation in range(8):
        frame = await game.frame(fresh=True)
        pixels = reference(frame)
        number = getattr(frame, "video_frames", None)
        fresh = number is None or number != previous_video
        previous_video = number
        road = road_geometry(pixels) if fresh else None
        if road is not None:
            ground = cv2.cvtColor(pixels[772:874, 760:1160], cv2.COLOR_BGR2HSV)
            grass = cv2.inRange(ground, (30, 50, 35), (90, 255, 255)).mean() > 110
            error = road[1] - PICKUP_ROAD_OFFSET
            if abs(error) <= PICKUP_ROAD_TOLERANCE and not grass:
                # The foot can still be moving when the arrow rounds to its
                # final pixel. Require a second, settled view before waiting.
                if candidate is not None and abs(road[1] - candidate) <= .25:
                    aligned = True
                    break
                candidate = road[1]
                await asyncio.sleep(.32)
                continue
        candidate = None
        if observation == 7 or time.monotonic() - getattr(game, "police_star_at", road_at) >= 12.5:
            break
        if road is not None:
            key = "a" if error > 0 else "d"
            # On the fixed approach .45 s moved the minimap offset by 2.7 px.
            seconds = .45 if grass else min(.55, max(.14, abs(error)*.14))
            await _log(game, f"白线站位偏移 {road[1]:+.1f}，按 {key.upper()} {seconds:.2f} 秒微调")
            await ctl.key_down(key)
            try:
                if grass:
                    await ctl.hold("Space", .08)
                await asyncio.sleep(seconds)
            finally:
                await ctl.key_up(key)
            corrections += 1
            road_at = time.monotonic()
        await asyncio.sleep(.72)
    scene = await game.capture_evidence(f"police_{token}_road_position", frame=frame, required=not aligned)
    if not aligned:
        await ctl.release()
        await _log(game, "未确认护栏侧实白线站位，已松键并保存现场，进入试用消星")
        recovery = await stage_clear_wanted_via_tutorial(game, from_wanted_road=True)
        raise TaskError("overworld_v2_return_road_missing", "未确认护栏侧实白线站位",
                        details={"road": road, "scene": scene, "star": star, "recovery": recovery})
    await _log(game, f"护栏侧实白线站位已确认，小地图距中心线 {road[1]:+.1f} 像素")
    game.police_road_at = road_at
    return {"method": method, "endpoint_corrections": [], "npc": npc, "star": star, "jump_attacks": count, "stars": stars,
            "at_road": True, "road_axis": road[0], "road_offset": road[1], "road_scene": scene,
            "road_corrections": corrections}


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


async def _scan_road_sector(game, before, side, degrees=45, *, cruiser=None, return_view=None, check_health=None):
    from .motion import cone_change

    last_video_frame = getattr(getattr(game, "current", None), "video_frames", None)
    degrees = min(45, max(6, abs(degrees)))
    await _turn_camera_deg(game, side * degrees)
    await _log(game, f"镜头输入已发送，目标向{'右' if side > 0 else '左'} {degrees:.0f}°")
    # A guardrail or sign can hide the original landmarks halfway through a turn.
    previous = None
    local_motion = 0.
    direct = getattr(game, "police_allow_stealth", None) is False
    recent = deque(maxlen=5 if direct else 3)
    tracked = None
    road = road_cross_section(before)
    last_cone_turn = None
    shift = None
    samples = 0
    # Keep the six-image budget for distinct observations. A slow stream can
    # return the last pre-turn frame several times after the mouse input.
    for attempt in range(12):
        if attempt:
            await asyncio.sleep(.15 if attempt >= 4 else .10)
        frame = await game.frame(fresh=True)
        if getattr(frame, "stale", False):
            await game.browser.input.release()
            await asyncio.sleep(STALE_FRAME_BACKOFF_SECONDS)
            continue
        number = getattr(frame, "video_frames", None)
        if number is not None and number == last_video_frame:
            continue
        last_video_frame = number
        samples += 1
        after = frame
        pixels = reference(after)
        if check_health is not None:
            await check_health(read_party_vitality(pixels), frame)
        if selected_drive_row(pixels):
            return after
        if return_view is not None:
            shift = scenery_shift(return_view, pixels)
            if shift is not None and abs(shift) <= .025:
                await _log(game, f"已对回找车前的路景，横向误差 {shift:+.1%} 屏宽")
                return after
            if samples >= 6:
                break
            continue
        shift = scenery_shift(before, pixels)
        if shift is None and previous is not None:
            step = scenery_shift(previous, pixels)
            local_motion = 0. if step is None else local_motion + step
            shift = local_motion if step is not None else None
        else:
            local_motion = shift or 0.
        if (cruiser is not None or direct) and previous is not None:
            recent.append(previous)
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
        if road:
            current = road_cross_section(pixels)
            turn = cone_change(before, pixels) if current and abs(current[1] - road[1]) <= 2.5 else None
            if turn is None or not degrees * .4 <= side * turn <= min(115., degrees * 2.6):
                last_cone_turn = None
            elif last_cone_turn is not None and abs(turn - last_cone_turn) <= 15.:
                await _log(game, "路景受遮挡，小地图视锥已连续确认扫视方向，继续找车门")
                return after
            else:
                last_cone_turn = turn
        if samples >= 6:
            break
    if not samples:
        await safe_abort(game, "overworld_v2_camera_stalled", "扫视后未收到新的视频帧",
                         state={"requested_degrees": side * degrees, "video_frame": last_video_frame})
    visible = (find_cruiser(pixels, None, reversed(recent)) if recent else find_cruiser(pixels)) or tracked
    if visible is not None:
        game.police_car_after_scan = visible
        await _log(game, "新画面仍见警车，按车身位置直接靠近前门")
        return after
    if return_view is not None:
        await safe_abort(game, "overworld_v2_camera_stalled", "回正后未能与找车前的路景对齐",
                         state={"requested_degrees": side * degrees, "front_shift": shift})
    if cruiser is not None:
        opposite = -1 if cruiser.center[0] >= .5 else 1
        shift = scenery_shift(before, pixels, opposite)
        if shift is not None and -side * shift >= min(.025, degrees*.001):
            await _log(game, f"车身对侧路景横移 {shift:+.1%}，已确认镜头转动")
            return after
    await safe_abort(game, "overworld_v2_camera_stalled", f"{degrees:.0f}° 扫视后未确认路景朝预期方向移动",
                     state={"requested_degrees": side * degrees, "scenery_shift": shift, "fresh_samples": samples})


async def stage_observe_stealth(game):
    """Scout during the remaining delay following the first star."""
    started = getattr(game, "police_star_at", None) or time.monotonic()
    road_at = getattr(game, "police_road_at", None) or started
    game.police_star_at = game.police_road_at = None
    game.police_search_side = None
    game.police_scout_lock = None
    frame = await game.frame(fresh=True)
    pixels = reference(frame)
    party = read_party_vitality(pixels)
    slot, name = pickup_member(game)
    direct = not uses_pickup_stealth(game)
    if not (detect_wanted_state(pixels).active or (await _wanted_banner(game, pixels)).active) or party.active_slot != slot:
        await safe_abort(game, "overworld_v2_stealth_precondition", f"路肩未确认{name}和通缉星")
    seen = None

    async def scout():
        nonlocal seen
        current = pixels
        captured_at = getattr(frame, "captured_at", time.monotonic())
        recent = deque(maxlen=3)
        while True:
            car = await asyncio.to_thread(find_cruiser, current, None, tuple(reversed(recent)))
            if car is not None:
                seen = car
                game.police_scout_lock = (car, current, captured_at)
                game.police_search_side = -1 if car.center[0] < .5 else 1
                if direct:
                    return
            elif seen is None:
                game.police_search_side = patrol_indicator_side(current) or game.police_search_side
            recent.append(current)
            await asyncio.sleep(.12)
            sample = await game.frame(fresh=True)
            captured_at = getattr(sample, "captured_at", time.monotonic())
            current = reference(sample)

    observer = asyncio.create_task(scout())
    try:
        while (remaining := started + STAR_TO_STEALTH_SECONDS - time.monotonic()) > 0:
            done, _ = await asyncio.wait({observer}, timeout=remaining)
            if done:
                observer.result()
                if direct:
                    break
        if direct:
            game.police_g_at = None
        else:
            game.police_g_at = time.monotonic()
            await game.browser.input.hold("g", .08)
        game.police_approach_hp = party.hp_fraction
    finally:
        observer.cancel()
        await asyncio.gather(observer, return_exceptions=True)
    if direct:
        await _log(game, f"{name}从路肩直接靠车，{'已看到警车' if seen else '开始沿路找车'}")
        return {"pickup_method": "direct", "g_count": 0, "search_camera": "third_person",
                "field_member": {"slot": slot, "name": name}, "direct_approach_box": seen.bbox if seen else None}
    elapsed = round(game.police_g_at - started, 3)
    await _log(game, f"确认一星后 {elapsed:.2f} 秒按 G，{'按 G 前见过警车，先复核原方向' if seen else '开始找车'}")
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
    if getattr(game, "manual_phone_on_seat", False):
        from importlib import import_module, reload

        from cloud_nte.game.inspection.pause import InspectionPause

        await ctl.release()
        await game.press("Escape", settle=.15)
        pause = InspectionPause(game)
        for _ in range(6):
            if await pause.phone_visible() and await pause.phone_visible():
                break
            await asyncio.sleep(.2)
        else:
            raise TaskError("overworld_v2_manual_phone", "上车后未确认游戏手机，已释放键鼠")
        evidence = await game.capture_evidence(f"police_{token}_boarded", frame=frame, required=True)
        folder = getattr(game, "police_manual_reference", None)
        if not folder:
            recorder = reload(import_module("record_game_video"))
            folder = await recorder.start_manual_reference(game)
        return {"boarded": True, "evidence": evidence, "paused_in_menu": True, "manual_reference": folder,
                "f_to_driver_seconds": round(confirmed-pressed_at, 3), "f_to_throttle": None}
    departure = None
    mode = None
    rolling = None
    if to_camp:
        game.police_first_gas_at = None
        doorstep_run = getattr(game, "police_doorstep_run", False)
        for _ in range(5):
            launch_pixels = reference(await game.frame(fresh=True))
            pose = _roadside_pose(launch_pixels)
            if pose is not None and (not doorstep_run or westbound_pickup(*pose)):
                break
            await asyncio.sleep(.12)
        else:
            await _log(game, "已确认驾驶位，小地图未确认起点，停稳用地图核对")
            await _brake_to_rest(game, "Space")
            previous_phase = getattr(game, "gate_map_phase", None)
            game.gate_map_phase, game.gate_map_reads = "road", {}
            try:
                pose = await vehicle_map_fix(game)
            finally:
                game.gate_map_phase = previous_phase
            launch_pixels = reference(await game.frame(fresh=True))
        point, heading = pose
        mode = "west_road" if doorstep_run else departure_mode(*pose)
        game.gate_launch_anchor = launch_reference(launch_pixels, pose)
        await _log(game, f"公路小地图定位完成，车位 {point}，车头 {heading:.1f}°，南门方位 {bearing_deg(point, GATE):.1f}°，起步选择 {mode}")
        if mode == "west_road":
            departure = await launch_toward_west(game, pose)
        elif mode != "gate":
            departure = await start_toward_camp(game, launch_pixels, initial_pose=pose)
            moved = reference(await game.frame(fresh=True))
            moved_pose = _roadside_pose(moved)
            if moved_pose is not None and distance(point, moved_pose[0]) <= .085:
                game.gate_launch_anchor = launch_reference(moved, moved_pose)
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
        if gas_at is not None:
            latency = round(gas_at - pressed_at, 3)
            await _log(game, f"驾驶 HUD 已确认，F 到首次给油 {latency:.3f} 秒")
            until = time.monotonic() + (.40 if to_camp else 1.6)
            while rolling is None and time.monotonic() < until:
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
                "reverse_seconds": (departure or {}).get("reverse_seconds", 0.),
                "reverse": "s+a" if mode == "reverse_to_opening" else None,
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
            if sample is not None and (red_health_bar(sample.tile("health")) or selected_drive_tile(sample.tile("door"))):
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
    game.police_vehicle_damage = None
    game.gate_large_impacts = []
    game.police_last_vehicle_hit = None
    game.police_seated_frame = None
    try:
        return await _approach_police_car(game, to_camp=to_camp)
    except TaskError as exc:
        if exc.code in {"account_in_use", "no_video"}:
            raise
        if exc.code == "overworld_v2_detention":
            from .detention import stop_if_fines_disabled
            await stop_if_fines_disabled(game)
        if exc.code == "overworld_v2_driver_danger":
            await _clear_driver_danger(game, exc)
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
            if recovery_error.code in {"account_in_use", "no_video"}:
                raise
            from .detention import detention_entry, leave_detention
            exc.details["recovery_error"] = recovery_error.message
            if await detention_entry(game):
                await _log(game, "已进入拘留所")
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
    body_reference = scout_lock
    game.police_scout_lock = None
    game.police_car_after_scan = None
    if scout_lock and time.monotonic() - scout_lock[2] <= 2.:
        last_car, previous = scout_lock[:2]
    lost = unconfirmed_f = misses = tracked_frames = 0
    started = time.monotonic()
    last_car_seen_at = started
    last_detection_at = float("-inf")
    single_candidate = False
    last_slow_log = float("-inf")
    decisions = []
    milestones = {}
    game.police_boarding_times = milestones
    last_box = None
    next_frame = None
    near_lock = None
    near_since = float("-inf")
    last_scroll = 0
    skip_next_ocr = False
    near_steps = 0
    patrol_side = getattr(game, "police_search_side", None)
    game.police_search_side = None
    g_at = getattr(game, "police_g_at", None)
    game.police_g_at = None
    last_g_at = g_at or float("-inf")
    g_recasts = 0
    flank_key = None
    rear_flank = None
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
    # G can hide a car behind a character effect. Keep the last sightline as a
    # search direction even when its box is too old for visual tracking.
    front_view = None
    front_step = 0
    front_side = last_side
    front_watch_until = 0.
    can_back_along_road = g_at is not None
    first_walk = True
    close_steps = 0
    last_at_front = False
    low_cpu = getattr(game.ctx, "ocr_profile", "balanced") == "low_cpu"
    initial_hp = getattr(game, "police_approach_hp", None)
    pickup_slot = pickup_member(game)[0]
    stealth = uses_pickup_stealth(game)
    game.police_approach_hp = None
    minimum_hp = last_hp = initial_hp
    hp_samples = int(initial_hp is not None)
    low_after_damage = False
    health_frame = None
    choice_text = ()
    clipped_side = None
    source = None
    if callable(getattr(getattr(game.browser, "page", None), "evaluate", None)):
        from cloud_nte.game.combat.combat_capture import VideoTileSource
        source = VideoTileSource(game, capture_key="__ntePoliceApproach")
        source.set_extra_regions({"door": DOOR_TILE, "health": TILES["health"][:4]}, include_combat=False)

    async def check_health(party, frame):
        nonlocal last_hp, initial_hp, minimum_hp, hp_samples, low_after_damage, health_frame
        number = getattr(frame, "video_frames", None)
        if number is not None and number == health_frame:
            return
        health_frame = number
        if party.active_slot != pickup_slot:
            low_after_damage = False
            return
        if party.hp_fraction is not None:
            last_hp = party.hp_fraction
            hp_samples += 1
            initial_hp = last_hp if initial_hp is None else initial_hp
            minimum_hp = min(last_hp if minimum_hp is None else minimum_hp, last_hp)
        if getattr(party, "red_hp", False):
            await safe_abort(game, "overworld_v2_boarding_damage", "当前操控角色血条已变红",
                             state={"slot": pickup_slot, "initial_hp": initial_hp, "hp": party.hp_fraction, "red_hp": True})
        low = (party.hp_fraction is not None and party.hp_fraction <= .30
               and initial_hp is not None and initial_hp - party.hp_fraction >= .15)
        if low and low_after_damage:
            await safe_abort(game, "overworld_v2_boarding_damage", "取车角色掉血后连续处于低血量，停止靠车",
                             state={"slot": pickup_slot, "initial_hp": initial_hp, "hp": party.hp_fraction})
        low_after_damage = low

    async def enter(decision, frame, seen_at):
        nonlocal unconfirmed_f
        if hasattr(frame, "tile") and red_health_bar(frame.tile("health")):
            # The short walking pulse has already released its keys. Confirm whose
            # bar it is before abandoning the attempt or acting on the door prompt.
            frame = await game.frame(fresh=True)
            pixels = reference(frame)
            await check_health(read_party_vitality(pixels), frame)
            if not selected_drive_row(pixels):
                return None
            seen_at = time.monotonic()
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
                    "unconfirmed_f_presses": unconfirmed_f, "knockbacks": unconfirmed_f,
                    "lost_count": lost, "minimum_hp": minimum_hp, "g_recasts": g_recasts,
                    "boarding_hp": {"slot": pickup_slot, "initial": initial_hp, "last": last_hp, "samples": hp_samples},
                    "door_seconds": round(pressed_at-started + (result["f_to_throttle"] or result.get("f_to_driver_seconds", 0)), 2),
                    "decisions": decisions}
        unconfirmed_f += 1  # Legacy receipts call this count "knockbacks".
        await _log(game, "已发 F，仍未确认驾驶 HUD，继续沿同一辆警车找门")
        return None

    try:
        for attempt in (count(1) if attempts is None else attempts):
            scanned_car = game.police_car_after_scan if next_frame is not None else None
            game.police_car_after_scan = None
            read_started = time.monotonic()
            frame = next_frame if next_frame is not None else await game.frame(fresh=True)
            next_frame = None
            if getattr(frame, "stale", False):
                await ctl.release()
                await asyncio.sleep(STALE_FRAME_BACKOFF_SECONDS)
                continue
            pixels = reference(frame)
            observed_at = time.monotonic()
            elapsed = observed_at - started
            if elapsed >= POLICE_BOARDING_LIMIT_SECONDS:
                stop_reason = f"取车用时超过 {POLICE_BOARDING_LIMIT_SECONDS:.0f} 秒，仍未确认驾驶位"
                break
            video = getattr(frame, "video_frames", None)
            if video is not None and video == previous_video:
                await asyncio.sleep(.05)
                continue
            previous_video = video
            party = read_party_vitality(pixels)
            await check_health(party, frame)
            driver_ready = selected_drive_row(pixels)
            if driver_ready:
                decision = {"seconds": round(elapsed, 2), "selected_drive": True, "box": last_box}
                decisions.append(decision)
                result = await enter(decision, frame, started + elapsed)
                if result:
                    return result
                continue
            detection_started = time.monotonic()
            car = scanned_car
            local_track = False
            if car is None and source is not None and last_car is not None and previous is not None and tracked_frames < 2:
                car = track_cruiser(previous, pixels, last_car)
                local_track = car is not None
            # Reuse only an unambiguous lock between full detections. Any local
            # change in the road (including a car entering in front) forces YOLO now.
            if (low_cpu and local_track and single_candidate and observed_at - last_detection_at < 1.
                    and not interaction_bar_visible(pixels) and not road_view_changed(previous, pixels)):
                candidates = [car]
            else:
                candidates = vehicle_candidates(pixels)
                single_candidate = len(candidates) == 1
                last_detection_at = observed_at
                if low_cpu and local_track and candidates:
                    car = None
                    local_track = False
            recent_body = body_reference is not None and observed_at - body_reference[2] <= POLICE_BODY_REFERENCE_SECONDS
            body_match = None
            if car is None and recent_body and last_box is None and front_step == 0 and candidates:
                car = match_scouted_body(body_reference[1], body_reference[0], pixels, candidates)
                if car is not None:
                    body_match = "scout"
                    await _log(game, "已在当前画面对上刚才警车的两侧车身，直接靠车")
            if car is None:
                car = find_cruiser(pixels, candidates)
            sector_done = False
            if car is None and sector_samples:
                for old in reversed(sector_samples):
                    car = flashing_roof_vehicle(old, pixels, candidates)
                    if car is not None:
                        break
                front_search = scout_lock is not None or last_box is not None
                sector_done = len(sector_samples) >= 3 or (not candidates and not front_search)
            if car is None and recent_body and last_box is not None:
                anchor, anchor_pixels, _ = body_reference
                if candidates:
                    car = match_scouted_body(anchor_pixels, anchor, pixels, candidates)
                else:
                    car = recover_unboxed_body(anchor_pixels, anchor, pixels)
                if car is not None:
                    body_match = "candidate_flanks" if candidates else "visible_flanks"
                    if misses:
                        await _log(game, "已用最近确认的两侧车身找回当前车位，继续靠门")
            if car is not None and not local_track and body_match is None:
                # Keep this independently identified frame across short tracking losses.
                # A template match must not prolong the lifetime of its own reference.
                body_reference = (car, pixels, getattr(frame, "captured_at", observed_at))
            detection_seconds = time.monotonic() - detection_started
            frame_seconds = observed_at - read_started
            if max(detection_seconds, frame_seconds) >= .5 and observed_at - last_slow_log >= 10:
                await _log(game, f"找车采样较慢，本轮取帧及画面准备 {frame_seconds:.2f} 秒，"
                                 f"车辆识别 {detection_seconds:.2f} 秒，车辆候选 {len(candidates)} 个")
                last_slow_log = observed_at
            if car is not None:
                last_car_seen_at = observed_at
            elif observed_at - last_car_seen_at >= POLICE_NO_CAR_SECONDS:
                stop_reason = f"连续 {POLICE_NO_CAR_SECONDS:.0f} 秒未确认可接近的警车"
                break
            if party.is_wiped:
                await safe_abort(game, "overworld_v2_party_wiped", "取车时已确认全队倒下",
                                 state={"hp": minimum_hp, "slot": party.active_slot, "decisions": decisions, "knockbacks": unconfirmed_f})
            if car is None and party.active_slot not in (None, pickup_slot) and not field_hud(pixels):
                await ctl.release()
                from .detention import detention_entry
                if await detention_entry(game):
                    await safe_abort(game, "overworld_v2_detention", "取车时已确认拘留画面")
                continue
            fresh_identity = car is not None and not local_track
            if local_track:
                tracked_frames += 1
            elif car is not None:
                tracked_frames = 0
            elif last_car is not None and previous is not None and tracked_frames < 3:
                if source is None or tracked_frames >= 2:
                    car = track_cruiser(previous, pixels, last_car)
                if car is None and last_box is not None:
                    car = nearby_vehicle(pixels, last_car, candidates)
                tracked_frames += 1
            if car is not None:
                if fresh_identity and g_at is not None:
                    milestones.setdefault("g_to_lock_seconds", round(started+elapsed-g_at, 3))
                last_box = car.bbox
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
            if low_cpu:
                if read_options and attempt - last_scroll >= 2:
                    direction = drive_scroll_direction(pixels)
                    if direction is not None:
                        await game.browser.page.mouse.wheel(0, direction)
                        last_scroll = attempt
                        continue
                if skip_next_ocr or (car is not None and car.area_fraction < .065 and near_steps < 3):
                    read_options = False
                skip_next_ocr = False
            hits = await game.texts(INTERACT_ROI) if read_options else []
            choice = filter_drive_interaction(hits)
            drive_ready = not at_bike and _drive_choice_ready(hits, choice, car=identity)
            if low_cpu and read_options and time.monotonic() - observed_at >= .5 and not drive_ready:
                # An officer or a new vehicle may have arrived during OCR. Recheck
                # the live scene and allow one visual-only decision before trying it again.
                skip_next_ocr = True
                continue
            choice_text = choice.texts
            decision = {"seconds": round(elapsed, 2), "box": car.bbox if car else None, "interactions": choice_text,
                        "selected_drive": False, "near_own_vehicle": at_bike}
            decisions.append(decision)
            if body_match:
                decision["body_match"] = body_match
            if drive_ready:
                # OCR can finish after the officer has taken the F slot.
                frame = await game.frame(fresh=True)
                fresh_pixels = reference(frame)
                await check_health(read_party_vitality(fresh_pixels), frame)
                decision["selected_drive"] = selected_drive_row(fresh_pixels)
                if not decision["selected_drive"]:
                    last_hits = await game.texts(INTERACT_ROI)
                    if not _drive_choice_ready(last_hits, filter_drive_interaction(last_hits), car=identity):
                        continue
                    if low_cpu:
                        # The OCR fallback must still describe the current menu. A changed
                        # menu after a slow second read goes back through vehicle detection.
                        latest = await game.frame(fresh=True)
                        latest_pixels = reference(latest)
                        await check_health(read_party_vitality(latest_pixels), latest)
                        x, y, w, h = DOOR_TILE
                        if not np.array_equal(fresh_pixels[y:y+h, x:x+w], latest_pixels[y:y+h, x:x+w]):
                            if not selected_drive_row(latest_pixels):
                                skip_next_ocr = True
                                continue
                        frame = latest
                result = await enter(decision, frame, started + elapsed)
                if result:
                    return result
                continue
            if stealth and party.active_slot == pickup_slot and time.monotonic()-last_g_at >= 2 and stealth_ready(pixels):
                await ctl.hold("g", .08)
                last_g_at = time.monotonic()
                g_recasts += 1
                decision["g_recast"] = True
                await _log(game, "G 隐身图标已就绪，已补按 G")
            wheel_car = car if car is not None else (body_reference[0] if recent_body and last_box else None)
            door = front_door_landmark(pixels, car) if car is not None else None
            move = None
            if (wheel_car is not None and close_steps < 3 and not at_bike
                    and not (door and door.get("feature") == "front_window_and_door")
                    and sum(c.area_fraction >= .025 for c in candidates) <= 1
                    and (not candidates or car is not None or nearby_vehicle(pixels, wheel_car, candidates) is not None)):
                side = close_front_fender_side(pixels, wheel_car)
                if side:
                    move = (side, .20)
                    decision["front_fender"] = side
                    await _log(game, f"已贴近车头，按 {side.upper()} 0.20 秒靠向前门")
                elif beside_rear_wheel(pixels, wheel_car):
                    move = ("w", .24)
                    decision["rear_wheel_step"] = close_steps + 1
                    await _log(game, "已在后轮旁，沿车身按 W 0.24 秒靠近前门")
            if move is not None:
                close_steps += 1
                last_at_front = move[0] != "w"
                if car is not None:
                    last_car, previous = car, pixels
                pending_motion = previous_door = None
                sector_samples.clear()
                misses = stalled = 0
                front_step = 0
                front_view = road_step = None
                decision["moves"] = [move]
                since_lock_walk += move[1]
                first_walk = False
                sample = await _walk_to_locked_door(ctl, [move], source)
                if sample is not None:
                    decision.update(selected_drive=True, during_approach=True)
                    result = await enter(decision, sample, sample.captured_at)
                    if result:
                        return result
                continue
            if car is None:
                pending_motion = None
                rear_flank = None
                stalled = 0
                if last_car is not None and misses == 0:
                    lost += 1
                misses += 1
                near_steps = 0
                if misses <= 2 and not last_at_front and last_car is not None and elapsed-near_since < 4 and identity is not None and not at_bike:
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
                # Only the original, west-facing view makes S parallel to the
                # road. A close cruiser can be behind the camera even after G.
                if can_back_along_road and (front_step == 4 or (scout_lock is None and last_box is None)):
                    can_back_along_road = False
                    if not at_bike and not any("turn" in d and "return_to_front" not in d for d in decisions):
                        section = road_cross_section(pixels)
                        if section and 0. < section[1] < section[2]:
                            decision["moves"] = [("s", .55)]
                            await _log(game, "正面仍未见警车，沿路肩按 S 0.55 秒拉开视角再找车")
                            await ctl.hold("s", .55)
                            await asyncio.sleep(.28)
                            sector_samples.clear()
                            continue
                if scout_lock is not None or last_box is not None:
                    if front_step == 4:
                        if observed_at < front_watch_until:
                            sector_samples = (sector_samples + [pixels])[-3:]
                            await asyncio.sleep(.15)
                            continue
                        stop_reason = "已回正并复核前方和两侧，仍未重新确认刚才的警车"
                        break
                    if front_step == 0:
                        front_view = pixels
                        front_side = last_side if last_box else (-1 if scout_lock[0].center[0] < .5 else 1)
                    side = (front_side, -front_side, -front_side, front_side)[front_step]
                    returning = front_step in (1, 3)
                    front_step += 1
                    # A clipped hood at the screen edge can be entirely
                    # behind the camera. Scan farther on its side and retrace.
                    degrees = 45 if clipped_side and front_step <= 2 else 15
                    decision.update(turn=side * degrees, return_to_front=returning)
                    await _log(game, "向原先正面回看" if returning else f"原地扫视 {degrees}°，复核刚才的警车")
                    next_frame = await _scan_road_sector(game, pixels, side, degrees, check_health=check_health,
                                                         return_view=front_view if returning else None)
                    if front_step == 4 and last_box is not None:
                        front_watch_until = time.monotonic() + 2.
                        await _log(game, "已回到正面，原地复核新车框和车门交互")
                    sector_samples.clear()
                    continue
                if last_box is None:
                    last_side = patrol_indicator_side(pixels) or last_side
                if scan_count >= 10:
                    last_side *= -1
                    scan_count = 0
                    await _log(game, "当前方向未见警车，换方向沿路查找")
                decision.update(turn=last_side * 45, lost=misses)
                # A camera-only turn clears the visual tracker but preserves proximity.
                last_car = previous = None
                after_turn = await _scan_road_sector(game, pixels, last_side, 45, check_health=check_health)
                turned = reference(after_turn)
                section = road_cross_section(turned)
                key = _along_road_key(pixels, turned, section, (scan_count//3) % 2)
                road_step = (key, section[1]) if key else None
                sector_samples = [turned]
                if selected_drive_row(turned):
                    next_frame = after_turn
                    continue
                if game.police_car_after_scan is not None:
                    next_frame = after_turn
                    continue
                await asyncio.sleep(.12)
                scan_count += 1
                continue
            misses = 0
            front_step = 0
            front_view = None
            road_step = None
            sector_samples.clear()
            scan_count = 0
            last_car, previous = car, pixels
            offset = car.center[0] - .5
            walk_after_scan = scanned_car is not None
            if door is not None:
                last_at_front = False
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
                    # Direct pickup needs room past the bumper before W can reach the front door.
                    inset = .14 if stealth else .025
                    if left + inset < .5 < right - inset:
                        rear_move = ("a" if .5-left < right-.5 else "d", .24)
                    elif min(abs(.5-left), abs(.5-right)) <= .14:
                        rear_move = ("w", .62 if not stealth and source is not None else .24)
            if not stealth:
                if rear_move and rear_move[0] == "w":
                    rear_flank = ("d" if car.center[0] > .5 else "a", elapsed)
                elif (clipped_side and rear_flank and clipped_side == rear_flank[0]
                      and elapsed - rear_flank[1] <= 2.2 and rear_move is None):
                    # The near rear wheel can fill the frame and hide the plate.
                    # Continue alongside the same side until the front door appears.
                    rear_move = ("w", .44)
                    decision["following_rear_wheel"] = True
                else:
                    rear_flank = None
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
                        next_frame = await _scan_road_sector(game, pixels, last_side, abs(decision["turn"]), cruiser=car, check_health=check_health)
                        continue
            if abs(offset) > .05:
                last_side = 1 if offset > 0 else -1
            if not walk_after_scan and not clipped_side and rear_move is None and passed_car and abs(offset) > .26:
                decision["turn"] = last_side * min(30, abs(offset)*76)
                next_frame = await _scan_road_sector(game, pixels, last_side, abs(decision["turn"]), cruiser=car, check_health=check_health)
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
            # With the front flank still visible, step towards its door. A pan
            # here lost the cruiser when its rear crossed the right screen edge.
            near_screen_edge = (side_visible and car.area_fraction >= .075 and y+height >= .69
                                and (x <= .035 or x+width >= .965))
            if (not walk_after_scan and body_match != "scout" and not clipped_side
                    and not near_screen_edge and rear_move is None
                    and abs(offset) > (.29 if car.area_fraction >= .04 else .16)):
                decision["turn"] = last_side * min(30, abs(offset)*76)
                next_frame = await _scan_road_sector(game, pixels, last_side, abs(decision["turn"]), cruiser=car, check_health=check_health)
                continue
            if stalled >= 2:
                # Back clear of the body before changing the approach angle.
                stalled = 0
                rear_flank = None
                if rear_move is None and (clipped_side or last_at_front):
                    side = clipped_side or ("a" if offset < 0 else "d")
                    moves = [("s", .40), (side, .48)]
                    last_at_front = True
                    decision["around_blocked_bumper"] = side
                elif rear_move and not stealth:
                    side = "d" if car.center[0] < .5 else "a"
                    moves = [("s", .25), (side, .40), ("w", .62)]
                    decision["rear_escape"] = side
                else:
                    side = "d" if offset > 0 else "a"
                    moves = [("s", .32), (side, .20), ("w", .24)]
                await _log(game, f"车框连续变化小，退开后向{'右' if side == 'd' else '左'}绕一步，再靠近车门")
            elif rear_move:
                moves = [rear_move]
                decision["rear_corner"] = True
            elif clipped_side:
                moves = [(clipped_side, .16)]
                decision["clipped_side"] = clipped_side
            elif (door is None and identity is not None and car.area_fraction >= .085 and y+height >= .76
                  and width*pixels.shape[1] <= 1.9*height*pixels.shape[0] and x+.15*width < .5 < x+.85*width):
                # A close end-on body blocks the player. Go around its nearest edge.
                side = "a" if car.center[0] >= .5 else "d"
                moves = [(side, .22)]
                last_at_front = True
                decision["around_vehicle_end"] = side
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
            else:
                pending_motion = car
                pending_key = moves[-1][0]
                previous_door = door
                motion_start = pixels
                executed = "、".join(f"{key.upper()} {duration:.2f} 秒" for key, duration in moves)
                action = "从后轮沿车侧走向前门" if decision.get("rear_corner") else ("沿车身找门" if "flank" in decision else "靠车")
                prefix = "首次靠车，" if first_walk else ""
                await _log(game, f"{prefix}{action}已执行 {executed} 并松键，正在核对新画面")
                first_walk = False
            await asyncio.sleep(.10)
        heading = _minimap_heading_deg(pixels)
        await safe_abort(game, "overworld_v2_boarding_failed", stop_reason,
                         state={"heading": heading, "last_box": last_box,
                                "interactions": choice_text, "minimum_hp": minimum_hp, "lost_count": lost,
                                "police_lock": lock_evidence, "knockbacks": unconfirmed_f, "g_recasts": g_recasts, "decisions": decisions})
    finally:
        await ctl.release()
        if source is not None:
            await source.close()


async def stealth_and_board(game, *, to_camp=False):
    stealth = await stage_observe_stealth(game)
    boarded = await stage_board_police_car(game, to_camp=to_camp)
    return {**stealth, **boarded}


async def pickup_with_retries(game, attempt, limit, save_failure):
    for number in range(1, limit + 2):
        try:
            return await attempt()
        except TaskError as error:
            if error.code not in {"overworld_v2_boarding_failed", "overworld_v2_boarding_damage",
                                  "overworld_v2_camera_stalled", "overworld_v2_detention",
                                  "overworld_v2_return_road_missing"} or error.details.get("driver_evidence"):
                raise
            recovery = error.details.get("recovery") or {}
            detention = error.details.get("detention") or {}
            cleared = recovery.get("wanted_cleared") is True or (
                detention.get("released") is True and detention.get("phone") == "active")
            await save_failure({"attempt": number, "code": error.code, "message": error.message,
                                "scene": error.details.get("scene") or error.details.get("evidence"),
                                "zero_star_evidence": recovery.get("zero_star_evidence"), "detention": detention or None,
                                "cleared": cleared})
            if number > limit or not cleared:
                raise
            await game.browser.input.release()
            await _log(game, f"取车失败，重新从南侧电话亭取车，第 {number}/{limit} 次重试")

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
    doorstep_launch=None, demonstrated=False, on_checkpoint=None,
) -> dict:
    """Stage 6: drive from road to South Gate (`南门`), then execute slow patrol route."""
    build = build_demo_route if demonstrated else build_route
    legs = build(cruise_throttle_sec=settings.cruise_throttle_sec, cruise_coast_sec=settings.cruise_coast_sec)
    patrol_count = len(legs)
    first_leg_index = resume_leg[0] if resume_leg else 1
    if end_leg_index is not None and (exit_after_patrol or not first_leg_index <= end_leg_index <= patrol_count):
        raise ValueError("分段停车点必须在起始路段之后或同一段，且不能同时选择驶出南门")
    from .recording import account_recording, replay, route_path

    full_patrol = resume_leg is None and end_leg_index is None and not exit_after_patrol
    if demonstrated and full_patrol and current_round is not None:
        current_round.update(total_legs=patrol_count, visited_legs=[], patrol_photos=[], stuck_recoveries=0)
    route = account_recording(game) if full_patrol and not demonstrated else None
    if parked_gate is None:
        await _log(game, "v2 驶向南门，准备进入营内路线")
        start_mode = {"crossing_only": True} if route and route["version"] == 2 else {}
        if demonstrated or (route and route["version"] == 3):
            start_mode["stop_at_doorstep"] = True
        if doorstep_launch is not None:
            start_mode["doorstep_launch"] = doorstep_launch
        gate = await drive_gate_with_recovery(game, just_boarded=just_boarded, **start_mode)
    else:
        gate = parked_gate
    if route is not None:
        recorded = await replay(game, route_path(game.browser), route=route, align_start=True)
        if current_round is not None:
            current_round["position"] = recorded["final_position"]
        return {"gate": gate, **recorded}
    if resume_leg is None:
        await _log(game, "已确认警车抵达南门，开始沿营内路线连续驾驶" if demonstrated else "已确认警车抵达南门，切换营内低速巡线")
    else:
        await _log(game, f"从第 {resume_leg[0]} 段折点 {resume_leg[1]} 接续营内巡线")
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
    pending_save = None

    async def on_leg_done(result: CruiseResult) -> None:
        nonlocal leg_started, maps_at_leg_start, pending_save
        reached = time.monotonic()
        leg_seconds = round(reached - leg_started, 1)
        map_checks = game.patrol_map_relocalizations - maps_at_leg_start
        if result.leg_index <= patrol_count:
            photo = await game.capture_evidence(f"police_patrol_{result.leg_index:02d}_{time.time_ns()}", fresh=True)
            photos.append({"leg": result.to_name, "file": photo, "position": list(result.position),
                           "reached_utc_epoch": time.time() - (time.monotonic() - reached),
                           "elapsed_seconds": round(reached - patrol_started, 1), "leg_seconds": leg_seconds,
                           "map_relocalizations": map_checks, "stuck_recoveries": result.stuck_recoveries})
            if current_round is not None:
                current_round["patrol_photos"] = list(photos)
        label = f"{result.from_name}->{result.to_name}"
        if current_round is not None:
            if label not in current_round["visited_legs"]:
                current_round["visited_legs"].append(label)
            current_round["stuck_recoveries"] = (
                current_round.get("stuck_recoveries", 0) + result.stuck_recoveries
            )
            current_round["position"] = list(result.position)
        if journal is not None:
            # The queue acknowledges writes on its next tick. Keep driving
            # during that wait, with only one ordered checkpoint in flight.
            if pending_save is not None:
                await pending_save
            pending_save = asyncio.create_task(journal.commit())
        if on_checkpoint is not None:
            on_checkpoint(label)
        await _log(game, f"巡场 {result.leg_index}/{route_size} 已到{result.to_name}，用时 {leg_seconds:.1f} 秒，"
                         f"驾驶操作 {result.pulses} 次，途中大地图复核 {map_checks} 次")
        leg_started = time.monotonic()
        maps_at_leg_start = game.patrol_map_relocalizations

    # The gate drive has already completed the uphill gate-to-fork segment.
    first_waypoint = 1
    if resume_leg is not None:
        leg_index, first_waypoint = resume_leg
        if not 1 <= leg_index <= len(legs) or not 1 <= first_waypoint < len(legs[leg_index-1].points):
            raise ValueError("巡场续跑路段或折点越界")
        legs = legs[leg_index-1:]
    elif demonstrated:
        legs[0] = replace(legs[0], points=(tuple(gate["gate"]), *legs[0].points[1:]))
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
    drive = cruise_circuit if demonstrated else cruise_route
    try:
        results = await drive(
            game,
            legs,
            max_stuck_retries=settings.max_stuck_retries,
            on_leg_done=on_leg_done,
            initial_heading=gate.get("heading"),
            first_waypoint=first_waypoint, start_position=tuple(gate["gate"]),
        )
    finally:
        if pending_save is not None:
            await pending_save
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
        if results[-1].stopped_map_verified:
            final_position, final_heading = results[-1].position, results[-1].heading
        else:
            final_position, final_heading = await vehicle_map_fix(game)
        allowed_error = CENTRAL_PARKING_RADIUS if demonstrated and end_leg_index is None else .035
        if distance(final_position, legs[-1].end) > allowed_error:
            await safe_abort(game, "overworld_v2_patrol_end_unconfirmed", "大地图未确认警车停在指定巡点",
                             leg=legs[-1], position=final_position, state={"speed": "zero"}, capture_map=True)
        if not demonstrated and end_leg_index is not None and end_leg_index < patrol_count:
            await record_segment_stop(game, end_leg_index + 1, final_position, final_heading)
    final_pose = {}
    if demonstrated and results and not exited:
        final_pose = {"final_heading": final_heading, "peak_speed_kmh": getattr(game, "camp_peak_speed", None),
                      "waits": getattr(game, "camp_waits", []),
                      "ramp_detour": getattr(game, "camp_ramp_detour", None),
                      "map_evidence": await game.capture_evidence(
            f"police_patrol_end_map_{time.time_ns()}", frame=game.last_parked_world_map[2], required=True)}
    elapsed = time.monotonic() - patrol_started
    if results and not exited:
        if end_leg_index is not None and end_leg_index < patrol_count:
            await _log(game, f"第 {end_leg_index} 段结束并停稳，本次分段用时 {elapsed:.1f} 秒")
        else:
            await _log(game, f"最后一个巡点已停车，营内驾驶用时 {elapsed:.1f} 秒")
        if demonstrated and last_leg_index == patrol_count:
            final_pose["final_hold"] = await wait_at_central_parking(game, legs[-1], final_position)
            final_pose["waits"].append(final_pose["final_hold"])
    speed_samples: dict[str, int] = {}
    for leg in results:
        for band, samples in leg.speed_samples:
            speed_samples[band] = speed_samples.get(band, 0) + samples
    return {
        "gate": gate,
        "route_revision": DEMO_CIRCUIT_REVISION if demonstrated else ROUTE_REVISION,
        **final_pose,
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


@dataclass
class _TutorialExit:
    """Observe one confirmed 前往 through the trial, its exit dialog and the return to the world."""

    intro_seen: bool = False
    intro_title: str | None = None
    intro_captured_at: float | None = None
    intro_video_frame: int | None = None
    intro_retried: bool = False
    solo_hud_frames: int = 0
    solo_hud_video_frame: int | None = None
    solo_hud_captured_at: float | None = None
    requested: bool = False
    confirmed: bool = False
    go_position: tuple[float, float] | None = None
    list_frame: tuple[float, int] | None = None

    async def recheck_list(self, game, frame, hits):
        # The cloud cursor can highlight 前往 without entering the trial.
        # Require the same row on two separate video frames, never retry a
        # transition, an intro card, the exit confirmation or a stale frame.
        captured = getattr(frame, "captured_at", None)
        video = getattr(frame, "video_frames", None)
        if self.go_position is None or self.intro_seen or captured is None or video is None:
            return False
        rows = [h for h in hits if h.score >= .90 and normalized_text(h.text) == "前往"
                and .76 <= h.x <= .89 and .23 <= h.y <= .90]
        match = [h for h in rows if math.dist((h.x, h.y), self.go_position) < .012]
        if len(match) != 1 or len(rows) < 3 or max(h.y for h in rows) - min(h.y for h in rows) < .20:
            self.list_frame = None
            return False
        if self.list_frame is None:
            self.list_frame = captured, video
        elif captured - self.list_frame[0] >= 4. and video > self.list_frame[1]:
            tabs = await game.texts(F1_TUTORIAL_TAB_ROI, fresh=False)
            if {"角色教学", "基础教学"} <= {normalized_text(h.text) for h in tabs if h.score >= .90}:
                self.go_position = None
                await _log(game, "新画面仍为同一角色教学列表，补点一次原行「前往」")
                await game.tap(match[0].x, match[0].y, hover_settle=.5, press_ms=220, settle=1.5)
        return True

    def timeout_reason(self):
        if self.requested:
            return "未确认角色教学的退出弹窗"
        if not self.intro_seen:
            return "已点击前往，未确认进入角色教学"
        if self.intro_title:
            return "已点击角色教学说明卡的「确定」，未确认进入单人教学画面"
        return "角色教学说明卡未识别到唯一的「确定」按钮"

    async def observe(self, game):
        frame = await game.frame(fresh=True)
        # Include the guide's lower-right button without widening the exit dialog's controls.
        hits = await game.texts((.20, .22, .70, .73))
        try:
            await stop_if_account_in_use(game, hits)
            if any(h.score >= .85 and normalized_text(h.text) == "进入游戏" for h in hits):
                raise TaskError("tutorial_title_screen", "角色教学期间返回标题画面，已停止输入")
        except TaskError as error:
            error.details["scene"] = await game.capture_evidence(
                f"police_tutorial_{time.time_ns()}", frame=frame, required=True)
            raise

        if getattr(frame, "stale", False):
            return True
        recognized, button = exit_controls(hits)
        if self.confirmed:
            return recognized
        if recognized:
            self.requested = True
            if button is not None:
                await _log(game, "已核对教学退出弹窗，点击右侧确认")
                await game.tap(button.x, button.y, settle=.6)
                self.confirmed = True
        elif not self.requested:
            titles = [normalized_text(h.text) for h in hits if h.score >= .8 and .20 < h.x < .50
                      and .58 < h.y < .72 and "角色教学" in normalized_text(h.text)]
            if titles:
                self.intro_seen = True
                self.solo_hud_frames = 0
                buttons = [h for h in hits if h.score >= .8 and .72 < h.x < .90 and .66 < h.y < .81
                           and normalized_text(h.text) == "确定"]
                if len(titles) != 1 or len(buttons) != 1:
                    return True
                captured = getattr(frame, "captured_at", None)
                video = getattr(frame, "video_frames", None)
                if self.intro_title is not None:
                    # The card can appear before it accepts input. Retry only
                    # this guide, once, on a later frame with the same title.
                    if (self.intro_retried or self.intro_title != titles[0]
                            or captured is None or self.intro_captured_at is None
                            or captured - self.intro_captured_at < 4.
                            or (self.intro_video_frame is not None
                                and (video is None or video <= self.intro_video_frame))):
                        return True
                    self.intro_retried = True
                    await _log(game, "新画面仍为同一角色教学说明卡，补点一次「确定」")
                else:
                    self.intro_title = titles[0]
                    self.intro_captured_at = captured
                    self.intro_video_frame = video
                    await _log(game, "已识别角色教学说明卡，点击右下角「确定」")
                await game.tap(buttons[0].x, buttons[0].y, settle=.6)
                return True
            if await self.recheck_list(game, frame, hits):
                self.solo_hud_frames = 0
                return True
            # Slot 1 also lights up on the guide list. Only the loaded trial has live, solo HP.
            party = read_party_vitality(frame.pixels)
            solo_hud = (
                not getattr(frame, "stale", False)
                and party.active_slot == 1
                and party.alive_count == 1
                and (party.hp_fraction or 0) > 0
            )
            if solo_hud:
                self.go_position = None
                video_frame = getattr(frame, "video_frames", None)
                captured_at = getattr(frame, "captured_at", None)
                if self.solo_hud_frames:
                    if (
                        video_frame is not None
                        and self.solo_hud_video_frame is not None
                        and video_frame <= self.solo_hud_video_frame
                    ) or (
                        video_frame is None
                        and captured_at is not None
                        and self.solo_hud_captured_at is not None
                        and captured_at <= self.solo_hud_captured_at
                    ):
                        return True
                self.solo_hud_frames += 1
                self.solo_hud_video_frame = video_frame
                self.solo_hud_captured_at = captured_at
            else:
                self.solo_hud_frames = 0
                self.solo_hud_video_frame = None
                self.solo_hud_captured_at = None
            # The first solo-health-bar frame can still be the game's transition
            # overlay. Require two fresh confirmations before the one allowed
            # Escape, so a loading frame cannot consume the exit request.
            if self.solo_hud_frames >= 2:
                await _log(game, "已连续确认角色教学单人血条，按 Escape 请求退出")
                await game.press("Escape", settle=.9)
                self.requested = True
        return True  # Suppress world controls until the trial exit is confirmed.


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

    # Confirm the first row before scanning all cards on a different layout.
    first_row = await game.texts((.745, .205, .18, .125), fresh=True)
    go_button = detect_tutorial_screen(first_row)["go_button"]
    if go_button is None:
        list_hits = await game.texts(F1_TUTORIAL_LIST_ROI, fresh=True)
        go_button = detect_tutorial_screen(list_hits)["go_button"]
    if go_button is None:
        go_button = await game.wait_text("前往", F1_TUTORIAL_LIST_ROI, timeout=8)
    await game.tap(go_button.x, go_button.y, hover_settle=.5, press_ms=220, settle=1.5)

    dialog = _TutorialExit(go_position=(go_button.x, go_button.y))
    try:
        await game.wait_map(timeout=90, exit_dialog=dialog)
    except TaskError as error:
        if error.code == "map_not_ready" and not dialog.confirmed:
            raise TaskError("tutorial_exit_missing", dialog.timeout_reason()) from error
        raise
    frame = await game.frame(fresh=True)
    if getattr(frame, "stale", False):
        raise TaskError("overworld_drive_unconfirmed", "退出角色教学后未取得新画面，无法确认零星")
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
    party = read_party_vitality(pixels)
    return {
        "stars": wanted.stars,
        "hud_restored": True,
        "wanted_cleared": True,
        "active_slot": party.active_slot,
        "hp_fraction": party.hp_fraction,
        "zero_star_evidence": await game.capture_evidence(f"police_zero_star_{time.time_ns()}", frame=frame, required=True),
        "camp_position": list(camp_pos) if camp_pos is not None else None,
    }


async def _driver_pixels(game):
    frame = await game.frame(fresh=True)
    if getattr(frame, "stale", False):
        return None
    pixels = reference(frame)
    if stopped_police_meter(pixels) or police_driver_meter(pixels) or police_driver_hud(
            await game.texts(DRIVE_HELP, fresh=False)):
        return pixels
    return None


async def _wanted_driver(game):
    pixels = await _driver_pixels(game)
    if pixels is None:
        return False
    if detect_wanted_state(pixels).active or (await _wanted_banner(game, pixels)).active:
        return True
    return bool(await game.find("通缉状态", WANTED_BANNER_ROI, contains=True, fresh=True))


async def _wanted_after_drive_failure(game, error):
    if await _wanted_driver(game):
        return True
    # The stopped map can still be fading when the failure screenshot is saved.
    if (error.code in {"overworld_v2_vehicle_map_unknown", "overworld_v2_camp_map_unknown"}
            or (error.details.get("map_pose") and error.details.get("map_evidence"))):
        await asyncio.sleep(.5)
        return await _wanted_driver(game)
    return False


async def _clear_driver_danger(game, exc):
    if exc.details.get("recovery_attempted"):
        return
    exc.details["recovery_attempted"] = True
    try:
        exc.details["recovery"] = await stage_clear_wanted_via_tutorial(game, from_driver=True, from_wanted_road=True)
    except TaskError as recovery_error:
        exc.details["recovery_error"] = recovery_error.message


async def drive_gate_with_recovery(game, *, doorstep_launch=None, stop_at_doorstep=False, **kwargs):
    try:
        if stop_at_doorstep and doorstep_launch is None:
            from .recording import parked_pose

            pose = _roadside_pose(reference(await game.frame(fresh=True)))
            if pose is not None and westbound_pickup(*pose):
                doorstep_launch = await launch_toward_west(game, pose)
            else:
                x, y, heading = await parked_pose(game, camp_start=True)
                if parking.DOORSTEP.accepts((x, y), heading):
                    return {"gate": (x, y), "heading": heading, "stopped": True}
                raise TaskError("overworld_v2_camp_stop", "当前车位不能接续示范门口路线", details={"position": (x, y), "heading": heading})
        if doorstep_launch is None:
            return await drive_to_camp_gate(game, **kwargs)
        doorstep = await drive_to_doorstep(game, doorstep_launch)
        if stop_at_doorstep:
            return doorstep
        gate = await drive_to_camp_gate(game, parked_entry=doorstep, **kwargs)
        return {**gate, "doorstep": doorstep}
    except TaskError as exc:
        await game.browser.input.release()
        if exc.code in {"account_in_use", "no_video", "video_stalled"}:
            raise
        await preserve_drive_failure(game, exc)
        if exc.code == "overworld_v2_driver_danger":
            await _clear_driver_danger(game, exc)
            raise
        try:
            if await _wanted_driver(game):
                exc.details["recovery"] = await stage_clear_wanted_via_tutorial(game, from_driver=True)
        except TaskError as recovery_error:
            exc.details["recovery_error"] = recovery_error.message
        raise


async def _finish_timed_patrol(game, details, deadline):
    """Recover only a freshly confirmed wanted driver, within the reserved time."""
    await game.browser.input.release()
    cancelled = getattr(game.ctx, "cancel_requested", None)
    if cancelled and cancelled():
        raise asyncio.CancelledError
    if stopped := game_session_failure(game.browser):
        raise stopped
    error = TaskError("time_limit", "警车巡线达到时限", details=details)
    try:
        async with asyncio.timeout_at(deadline):
            await preserve_drive_failure(game, error)
            if not await _wanted_after_drive_failure(game, error):
                return
            await stop_if_account_in_use(game, await game.texts(NOTICE_REGION, fresh=False))
            if cancelled and cancelled():
                raise asyncio.CancelledError
            details["recovery"] = await stage_clear_wanted_via_tutorial(game, from_driver=True)
    except TimeoutError:
        details["recovery_error"] = "消星返场超时"
    except TaskError as exc:
        if exc.status == "waiting_login" or exc.code in {
            "account_in_use", "no_video", "video_stalled", "provider_network_error",
            "network_offline", "browser_disconnected", "browser_page_crashed",
        }:
            raise
        details["recovery_error"] = exc.message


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

    async def acquire():
        current["stage"] = "prepare"
        game.police_party_selection = None
        try:
            prep = await stage_prepare(game, settings=settings)
        finally:
            journal.party_selection = game.police_party_selection
        if prep.get("phone") == "locked":
            return None
        if prep.get("party"):
            current["party"] = prep["party"]
            await journal.commit()
        current["stage"] = "flag"
        flag = await stage_flag_and_camp(game)
        current["stage"] = "time_10am"
        clock = await stage_set_camp_time(game, daylight=True)
        current["stage"] = "wanted"
        wanted = await stage_trigger_wanted(game, method=settings.wanted_method)
        current["stage"] = "boarding"
        game.police_doorstep_run = True
        try:
            boarding = await stealth_and_board(game, to_camp=True)
        finally:
            game.police_doorstep_run = False
        return {"prepare": prep, "flag": flag, "time": clock, "wanted": wanted, "boarding": boarding}

    async def save_pickup_failure(failure):
        current.setdefault("pickup_failures", []).append(failure)
        await journal.commit()

    loop = asyncio.get_running_loop()
    deadline = loop.time() + max_minutes * 60
    if getattr(game, "session_deadline", None):
        deadline = min(deadline, game.session_deadline - 5)
    # Keep up to two minutes for the F1 tutorial, including its 90 s return wait.
    reserve = min(120, max(0, deadline - loop.time()) / 3)
    try:
        async with asyncio.timeout_at(deadline - reserve) as patrol:
            acquired = await pickup_with_retries(game, acquire, settings.max_pickup_retries, save_pickup_failure)
            if acquired is None:
                return skip(
                    "请先激活废弃演训场南侧的电话亭",
                    verified=True,
                    **report(journal, settings, "phone_locked"),
                )

            current["stage"] = "driving"
            current["telemetry"] = acquired
            await journal.commit()
            try:
                async with collect_patrol_pickups(game, current):
                    driving_info = await stage_drive_to_gate_and_patrol(
                        game, settings, journal=journal, current_round=current, just_boarded=True,
                        doorstep_launch=acquired["boarding"].get("camp_departure"), demonstrated=True,
                        on_checkpoint=journal.run_visited_legs.append,
                    )
                patrol.reschedule(deadline)
                current["stage"] = "tutorial"
                current["telemetry"]["driving"] = driving_info
            finally:
                if patrol.expired():
                    await game.browser.input.release()
                await journal.commit()

            tutorial_info = await stage_clear_wanted_via_tutorial(game, from_driver=True)

            current["stage"] = "returned"
            current["finished"] = "route"
            current["telemetry"]["tutorial"] = tutorial_info
            round_elapsed = time.monotonic() - started
            current["telemetry"]["round_seconds"] = round(round_elapsed, 1)
            current["telemetry"]["round_within_fifteen_minutes"] = round_elapsed <= POLICE_FULL_ROUND_GOAL_SECONDS
            current["telemetry"]["round_within_twenty_minutes"] = round_elapsed <= POLICE_ROUND_TARGET_SECONDS
            current["telemetry"]["vehicle_world_map_opens"] = getattr(game, "vehicle_map_opens", 0) - vehicle_maps_at_start
            await journal.commit()
            result = complete(
                "已完成警车版废弃演训场巡线并消星返回",
                **report(journal, settings, "route"),
            )
    except TimeoutError:
        details = report(journal, settings, "time_limit")
        if current.get("stage") in {"driving", "boarding"}:
            await _finish_timed_patrol(game, details, deadline)
        returned = (details.get("recovery") or {}).get("wanted_cleared") is True
        details["world_verified"] = returned
        outcome = "已消星返回" if returned else "未确认返场，已停止后续模块"
        result = StepResult("partial", f"达到锄地 v2 时限，已保存当前巡线进度，{outcome}", False, details)
    except asyncio.CancelledError:
        raise
    except Exception as problem:
        if exc := game_session_failure(getattr(game, "browser", None), problem):
            current["failure"] = {"stage": current.get("stage"), "code": exc.code, "message": exc.message}
            await journal.commit()
            exc.details.update(report(journal, settings, exc.code))
            if exc is problem:
                raise
            raise exc from problem
        if not isinstance(problem, TaskError):
            raise
        exc = problem
        if (current.get("stage") == "driving" and exc.code not in {"account_in_use", "no_video", "video_stalled"}
                and not any(key in exc.details for key in ("recovery", "recovery_error", "recovery_attempted"))):
            await game.browser.input.release()
            await preserve_drive_failure(game, exc)
            try:
                if await _wanted_after_drive_failure(game, exc):
                    if exc.code == "overworld_v2_route_blocked" and all(
                        exc.details.get(key) is not None for key in ("leg_name", "leg_index", "waypoint_index")
                    ):
                        leg = exc.details["leg_name"].split("->")[-1]
                        await _log(game, f"巡场停在 {exc.details['leg_index']}.{exc.details['waypoint_index']} {leg}，{exc.message}")
                    exc.details["recovery"] = await stage_clear_wanted_via_tutorial(game, from_driver=True)
            except TaskError as recovery_error:
                exc.details["recovery_error"] = recovery_error.message
        exc.details.update(report(journal, settings, exc.code))
        exc.details["elapsed_seconds"] = round(time.monotonic() - started, 1)
        result = partial_patrol_result(exc.details, exc.message) if current.get("stage") == "driving" else None
        if result is None:
            raise
    finally:
        input_ctl = getattr(getattr(game, "browser", None), "input", None)
        if input_ctl is not None:
            await input_ctl.release()

    result.details["elapsed_seconds"] = round(time.monotonic() - started, 1)
    return result



async def _save_failed_round_map(game, failure):
    scene_map = failure.get("map_evidence") or (failure.get("state") or {}).get("map_evidence")
    if scene_map:
        failure.update(map_evidence=scene_map, map_context="failure_scene")
        return
    failure["map_context"] = "after_wanted_cleared"
    previous_phase = getattr(game, "gate_map_phase", None)
    previous_reads = getattr(game, "gate_map_reads", None)
    previous_map = getattr(game, "last_parked_world_map", None)
    game.gate_map_phase, game.gate_map_reads = "alignment", {}
    try:
        position, heading = await vehicle_map_fix(game)
        parked = getattr(game, "last_parked_world_map", None)
        if parked is None or parked is previous_map or parked[1] != position:
            raise TaskError("overworld_v2_recovery_map_frame", "消星后未取得与本次位置匹配的放大地图帧")
        failure["post_recovery_map"] = await game.capture_evidence(
            f"police_round_recovery_map_{time.time_ns()}", frame=parked[2], required=True)
        failure["post_recovery_pose"] = {"position": list(position), "heading": heading}
    except TaskError as error:
        failure["post_recovery_map_error"] = {"code": error.code, "message": error.message, **error.details}
        if error.code == "overworld_v2_camp_map_unknown" and error.details.get("evidence"):
            failure["post_recovery_map"] = error.details["evidence"]
        if error.code in {"account_in_use", "no_video"}:
            raise
    finally:
        game.gate_map_phase, game.gate_map_reads = previous_phase, previous_reads


async def acceptance_round(game, cmd):
    import json

    trial_slot = cmd.get("trial_member_slot")
    if trial_slot is not None and (type(trial_slot) is not int or trial_slot not in (1, 2, 3, 4)):
        raise TaskError("invalid_config", "队内其他角色实测位置须为 1 至 4")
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
    demonstrated = cmd.get("patrol") is True and cmd.get("camp_route", "demonstration") == "demonstration"
    doorstep = cmd.get("gate_only") is True and cmd.get("gate_target") == "doorstep"
    measure_patrol_gate = demonstrated and cmd.get("gate_target") == "doorstep"
    if demonstrated:
        result["route_revision"] = DEMO_CIRCUIT_REVISION
    if cmd.get("measure_gate") is True and "gate_batch" in cmd:
        result["gate_batch"] = cmd["gate_batch"]
        result["gate_batch_round"] = cmd["gate_batch_round"]
        result["gate_route"] = DOORSTEP_ROUTE if doorstep else "south-gate-obstacle-corridor-5"
    if measure_patrol_gate or (doorstep and "gate_batch" in result):
        result["gate_route"] = DOORSTEP_ROUTE
        target = parking.DOORSTEP
        result["parking_goal"] = {"point": target.point, "radius": target.radius, "heading": target.heading,
                                  "heading_tolerance": target.angle_tolerance}
    if cmd.get("review_round") is not None:
        result["review_round"] = cmd["review_round"]
        result["recording"] = cmd["recording"]
        if cmd.get("review_batch"):
            result["review_batch"] = cmd["review_batch"]
        if cmd.get("batch_slot") is not None:
            result["batch_slot"] = int(cmd["batch_slot"])
    game.police_f_pressed_at = None
    result["milestones_utc_epoch"] = {}
    game.police_vehicle_damage = None
    epoch_offset = time.time() - time.monotonic()
    phone_at = g_at = None

    def save(stage):
        result["stage"] = stage
        failure = result.get("failure") or {}
        vehicle_hit = game.police_vehicle_damage or {}
        hp = result.get("boarding_hp") or {}
        role_damage = True if failure.get("code") == "overworld_v2_boarding_damage" else None
        if role_damage is None and hp.get("slot") == pickup_member(game)[0] and hp.get("samples", 0) >= 2 and hp["initial"] - hp["last"] <= .06:
            role_damage = False
        result["safety"] = {"vehicle_damage_observed": bool(vehicle_hit), "vehicle_damage_evidence": vehicle_hit.get("scene"),
                            "character_damage_confirmed": role_damage,
                            "detention_confirmed": bool(result.get("detention") or failure.get("detention"))}
        elapsed = time.monotonic() - round_started
        result["round_seconds"] = round(elapsed, 1)
        result["vehicle_world_map_opens"] = getattr(game, "vehicle_map_opens", 0) - vehicle_maps_at_start
        if (stage == "complete" and result.get("patrol_route", {}).get("within_twenty_minutes") is not None
                and result["tutorial"].get("wanted_cleared")):
            result["round_within_fifteen_minutes"] = elapsed <= POLICE_FULL_ROUND_GOAL_SECONDS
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

    gate_only = cmd.get("gate_only") is True

    async def save_pickup_failure(failure):
        result.setdefault("pickup_failures", []).append({**failure, "milestones_utc_epoch": dict(result["milestones_utc_epoch"])})
        save("boarding")

    async def acquire():
        nonlocal phone_at, g_at
        game.police_f_pressed_at = game.police_seated_at = None
        save("prepare")
        previous_limit = getattr(game, "detention_fine_limit", None)
        if "max_fine" in cmd:
            game.detention_fine_limit = cmd["max_fine"]
        try:
            result["prepare"] = await stage_prepare(game, trial_slot=trial_slot) if trial_slot else await stage_prepare(game)
        finally:
            game.detention_fine_limit = previous_limit
        if result["prepare"].get("phone") != "active":
            raise TaskError("overworld_v2_phone_locked", "请先激活演训场南侧电话亭")
        if phone_at is None:
            phone_at = time.monotonic()
        result["milestones_utc_epoch"]["phone_ready"] = epoch_offset + phone_at
        save("parking")
        result["parking"] = await stage_flag_and_camp(game)
        save("time")
        result["time"] = await stage_set_camp_time(game, daylight=True)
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
        game.police_doorstep_run = doorstep or cmd.get("patrol") is True
        game.manual_phone_on_seat = cmd.get("manual_phone_on_seat") is True
        try:
            if game.manual_phone_on_seat:
                from importlib import import_module, reload
                recorder = reload(import_module("record_game_video"))
                game.police_manual_reference = await recorder.start_manual_reference(game)
                result["manual_reference"] = game.police_manual_reference
                save("boarding")
            boarding = await stage_board_police_car(game, to_camp=gate_only or cmd.get("patrol") is True)
        except TaskError:
            if game.manual_phone_on_seat and (capture_task := getattr(game, "manual_reference_task", None)):
                capture_task.cancel()
                await asyncio.gather(capture_task, return_exceptions=True)
            raise
        finally:
            game.police_doorstep_run = False
            game.manual_phone_on_seat = False
            game.police_manual_reference = None
        return boarding

    try:
        # Standalone gate measurements are independent samples. Full patrols
        # use the same phone-to-seat retry policy as the scheduled module.
        limit = cmd.get("max_pickup_retries", OverworldV2Defaults().max_pickup_retries if demonstrated else 0)
        if type(limit) is not int or not 0 <= limit <= 2:
            raise TaskError("invalid_config", "取车重试次数须为 0 到 2 的整数")
        boarding = await pickup_with_retries(game, acquire, limit, save_pickup_failure)
        if boarding.get("boarded") is not True or not boarding.get("evidence"):
            await safe_abort(game, "overworld_v2_unconfirmed_seat", "未取得警车驾驶位确认截图，本轮在取车阶段停止")
        result.update(boarding)
        for name, attr in (("f", "police_f_pressed_at"), ("seat", "police_seated_at")):
            stamp = getattr(game, attr, None)
            if stamp:
                result["milestones_utc_epoch"][name] = epoch_offset + stamp
        if g_at is not None and "g_to_driver_seconds" in result:
            result["phone_to_driver_seconds"] = round(g_at-phone_at + result["g_to_driver_seconds"], 3)
        elif getattr(game, "police_seated_at", None) is not None:
            result["phone_to_driver_seconds"] = round(game.police_seated_at-phone_at, 3)
        result["consecutive"] = 1 + int(preceding.get("consecutive", 0))
        save("boarded")
        if boarding.get("paused_in_menu"):
            save("manual_phone_handoff")
            game.ctx.log("已在警车驾驶位打开手机，示范录像已就绪，可接管键鼠")
            return {**result, "report": path.name}
        if gate_only or cmd.get("patrol") is True:
            save("gate")
            from .recording import account_recording

            route = None if gate_only or demonstrated else account_recording(game)
            stop_at_entrance = gate_only or (route is not None and route["version"] == 2)
            if doorstep:
                result["gate"] = await drive_to_doorstep(game, boarding["camp_departure"])
            elif cmd.get("patrol") is True and (demonstrated or boarding.get("camp_departure") is not None):
                result["gate"] = await drive_gate_with_recovery(game, just_boarded=True, on_crossing=save_crossing,
                                                               crossing_only=stop_at_entrance,
                                                               stop_at_doorstep=demonstrated or bool(route and route["version"] == 3),
                                                               doorstep_launch=boarding.get("camp_departure"))
            else:
                result["gate"] = await drive_to_camp_gate(game, just_boarded=True, on_crossing=save_crossing,
                                                         crossing_only=stop_at_entrance)
            if stopped_at := result["gate"].get("stopped_at"):
                result["milestones_utc_epoch"]["gate_stop" if gate_only or demonstrated else "fork_stop"] = epoch_offset + stopped_at
            save("gate_stopped")
            if (gate_only and cmd.get("measure_gate") is True) or measure_patrol_gate:
                crossing = result["gate"].get("crossing") or {}
                heading = crossing.get("whole_car_heading")
                heading_source = "clearance_frame" if heading is not None else None
                if heading is None and crossing.get("map_span"):
                    heading, heading_source = crossing["map_span"]["course"], "straight_map_span"
                error = abs(angle_diff_deg(heading, 0.)) if heading is not None else None
                gate = result["gate"]
                stop_error = abs(angle_diff_deg(gate["heading"], 0.))
                position_error = gate.get("position_error")
                tolerance = gate.get("position_tolerance")
                within_target = position_error is not None and tolerance is not None and position_error <= tolerance
                if doorstep or measure_patrol_gate:
                    heading, heading_source, error = gate["heading"], "stopped_world_map", stop_error
                angle_limit = parking.DOORSTEP.angle_tolerance if doorstep or measure_patrol_gate else 5.
                result["gate_measurement"] = {
                    "heading": heading, "heading_source": heading_source, "heading_error": error, "heading_tolerance": angle_limit,
                    "stop_heading": gate["heading"], "stop_heading_error": stop_error,
                    "position": gate["gate"], "position_error": position_error,
                    "target": gate.get("target"), "position_tolerance": tolerance, "arrival_verified": True,
                    "boarding_hp_verified": result["safety"]["character_damage_confirmed"] is False,
                    "passed": bool(error is not None and error <= angle_limit and stop_error <= angle_limit
                                   and within_target and gate.get("stopped")
                                   and gate.get("evidence") and gate.get("map_evidence")),
                    "crossing_evidence": crossing.get("evidence"), "parking_evidence": gate.get("evidence"),
                    "map_evidence": gate.get("map_evidence"),
                }
                save("gate_measured")
                if not result["gate_measurement"]["passed"]:
                    raise TaskError("overworld_v2_gate_measurement", "本轮过门方向或门内停车复核未通过")
            if gate_only and cmd.get("hold_at_gate") is True:
                if doorstep and result.get("gate_measurement", {}).get("passed"):
                    await record_segment_stop(game, "camp_doorstep", tuple(result["gate"]["gate"]), result["gate"]["heading"])
                    game.browser.camp_gate_handoff = (time.monotonic(), result["gate"]["map_evidence"])
                if cmd.get("brake_gate_probe") is True:
                    from .road_survey import sample_brake_gate

                    result["brake_gate_probe"] = await sample_brake_gate(game, "w")
                    save("gate_stopped")
                await _log(game, "本轮已在示范门口停稳，保留驾驶现场" if doorstep else "本轮已在南门内停稳，保留驾驶现场")
                return {**result, "report": path.name}
        if not gate_only and cmd.get("patrol") is True:
            save("patrol")
            v2 = (getattr(game.ctx, "routine_config", None) or {}).get("overworld_v2", {})
            from cloud_nte.core.models import OverworldV2Settings
            settings = OverworldV2Settings.model_validate(v2)
            result["visited_legs"] = []
            recording = result.get("recording")
            if demonstrated and recording:
                game.camp_drive_trace = []
                game.camp_waits = []
                game.camp_peak_speed = 0
                game.camp_ramp_detour = None
            patrol_test_started = time.monotonic()
            result["milestones_utc_epoch"]["patrol_start"] = epoch_offset + patrol_test_started
            try:
                result["patrol_route"] = await stage_drive_to_gate_and_patrol(
                    game, settings, current_round=result, parked_gate=result["gate"], demonstrated=demonstrated,
                    on_checkpoint=lambda _leg: save("patrol"),
                )
            finally:
                result["patrol_attempt_seconds"] = round(time.monotonic() - patrol_test_started, 1)
                result["milestones_utc_epoch"]["patrol_stop"] = epoch_offset + time.monotonic()
                if demonstrated and recording:
                    trace_path = (directory / recording).with_name("driving.json")
                    trace_path.write_text(json.dumps(game.camp_drive_trace, ensure_ascii=False), encoding="utf-8")
                    result.update(camp_waits=game.camp_waits, camp_peak_kmh=game.camp_peak_speed,
                                  camp_ramp_detour=getattr(game, "camp_ramp_detour", None),
                                  camp_trace=trace_path.relative_to(directory).as_posix())
                    game.camp_drive_trace = None
        save("tutorial")
        result["tutorial"] = await stage_clear_wanted_via_tutorial(game, from_driver=True)
        result["zero_star_evidence"] = result["tutorial"].get("zero_star_evidence")
        save("complete")
        return {**result, "report": path.name}
    except asyncio.CancelledError:
        result["interrupted_stage"] = result["stage"]
        save("interrupted")
        await _log(game, f"本轮编排中断，已记录阶段 {result['interrupted_stage']}，释放按键")
        raise
    except Exception as problem:
        if exc := game_session_failure(game.browser, problem):
            result["failure"] = {"code": exc.code, "message": exc.message, **exc.details}
            save(f"{result['stage']}_failed")
            exc.details["report"] = path.name
            if exc is problem:
                raise
            raise exc from problem
        if not isinstance(problem, TaskError):
            raise
        exc = problem
        result["failure"] = {"code": exc.code, **exc.details}
        if exc.details.get("recovery"):
            result["recovery"] = exc.details["recovery"]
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
        driver_danger = exc.code == "overworld_v2_driver_danger"
        if not result["failure"].get("scene") and exc.code != "no_video":
            frame = await game.frame(fresh=True) if doorstep or exc.code == "overworld_v2_obstacle_clearance" else None
            result["failure"]["scene"] = await game.capture_evidence(f"police_failure_{time.time_ns()}", frame=frame, required=True)
            if frame is not None and exc.code == "overworld_v2_obstacle_clearance":
                await stop_if_driver_in_danger(game, frame, exc.details.get("position"))
        save(result["stage"])
        if driver_danger or exc.code == "overworld_v2_reference_spawn" or result["stage"] in {"gate", "gate_stopped", "gate_measured", "patrol"}:
            failed_stage = result["stage"]
            await game.browser.input.release()
            stage_message = {
                "patrol": "已在南门完成交接，营内巡场未完成",
                "gate_stopped": "门内停车复核中断",
                "gate_measured": "门内停车复核未通过",
            }.get(failed_stage, f"{exc.details.get('drive_stage', '前往南门')}中断")
            await _log(game, f"{stage_message}，{exc.message}")
            try:
                from .detention import detention_entry

                if driver_danger:
                    await _clear_driver_danger(game, exc)
                    result["failure"].update(exc.details)
                    result["recovery"] = exc.details.get("recovery") or {}
                elif (failed_stage == "patrol" and cmd.get("hold_on_patrol_failure") is True
                      and stopped_police_meter(reference(await game.frame(fresh=True)))):
                    result["retained_patrol_scene"] = True
                    await _log(game, "巡场已停车，保留驾驶现场供同一会话接续")
                elif exc.code != "no_video" and await _wanted_after_drive_failure(game, exc):
                    result["recovery"] = await stage_clear_wanted_via_tutorial(game, from_driver=True)
                elif exc.code != "no_video" and await detention_entry(game):
                    result["detention"] = {"released": False}
                elif exc.code in {"overworld_v2_driver_hud_lost", "overworld_v2_reverse_stop"}:
                    # Arrest can first show a load screen. Keep the recording and
                    # receipt open until the next scene identifies the outcome.
                    for _ in range(12):
                        await asyncio.sleep(1.)
                        frame = await game.frame(fresh=True)
                        if await detention_entry(game):
                            scene = await game.capture_evidence(f"police_detention_{time.time_ns()}", fresh=True, required=True)
                            result["detention"] = {"released": False, "evidence": scene}
                            break
                        if field_hud(reference(frame)):
                            break
            except TaskError as recovery_error:
                result["recovery_error"] = recovery_error.message
            finally:
                save(f"{failed_stage}_failed")
        recovery = result.get("recovery", {})
        if recovery.get("wanted_cleared"):
            result["zero_star_evidence"] = recovery.get("zero_star_evidence")
            if cmd.get("gate_only") or result["stage"] in {"boarding", "boarding_failed", "departure_failed"}:
                try:
                    await _save_failed_round_map(game, result["failure"])
                except TaskError as map_error:
                    map_error.details["report"] = path.name
                    raise
                finally:
                    save(result["stage"])
        exc.details["report"] = path.name
        raise
    finally:
        game.police_pickup_member = None
        await game.browser.input.release()


def _save_gate_batch(directory, batch, requested, results, *, stopped=False):
    import json

    measured = [round_["gate_measurement"] for round_ in results if round_.get("gate_measurement")]
    passed = 0
    consecutive = longest = 0
    rows = []
    for index, round_ in enumerate(results, 1):
        gate = round_.get("gate") or {}
        crossing = (gate.get("crossing") or {}).get("evidence")
        measurement = round_.get("gate_measurement") or {}
        failure = round_.get("failure") or {}
        did_pass = bool(measurement.get("passed")) and not failure
        passed += did_pass
        consecutive = consecutive + 1 if did_pass else 0
        longest = max(longest, consecutive)
        rows.append({
            "round": round_.get("gate_batch_round", index),
            "report": round_.get("report"),
            "arrived": bool(measurement.get("arrival_verified") or crossing),
            "passed": did_pass,
            "position": measurement.get("position"),
            "position_error": measurement.get("position_error"),
            "heading_error": measurement.get("heading_error"),
            "stop_heading_error": measurement.get("stop_heading_error"),
            "crossing_evidence": crossing,
            "parking_evidence": measurement.get("parking_evidence"),
            "map_evidence": measurement.get("map_evidence"),
            "failure_stage": (failure.get("drive_stage") or round_.get("stage")) if failure else None,
            "failure_code": failure.get("code"),
            "safety": round_.get("safety"),
            "release_fine": ((round_.get("prepare") or {}).get("detention") or {}).get("fine") or 0,
            "peak_speed_kmh": gate.get("peak_speed_kmh", failure.get("peak_speed_kmh")),
            "recording": round_.get("recording"),
            "failure_evidence": failure.get("scene") or failure.get("evidence"),
        })
    precision = {
        "requested": requested, "measured": len(measured), "passed": passed,
        "max_position_error": max((p["position_error"] for p in measured if p.get("position_error") is not None), default=None),
        "max_heading_error": max((p["heading_error"] for p in measured if p.get("heading_error") is not None), default=None),
        "max_pair_distance": max((distance(p["position"], q["position"])
                                  for i, p in enumerate(measured) for q in measured[:i] if p.get("position") and q.get("position")), default=None),
    }
    status = "complete" if passed == requested else "failed" if stopped or len(results) == requested else "running"
    path = directory / f"police-gate-batch-{batch}.json"
    payload = {
        "gate_batch": batch, "status": status, "gate_precision": precision,
        "detentions": sum(bool((r["safety"] or {}).get("detention_confirmed")) for r in rows),
        "release_fines": sum(r["release_fine"] for r in rows),
        "longest_streak": longest, "rounds": rows,
    }
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(path)
    return {**payload, "gate_batch_report": path.name}


async def survey(game, command: dict | None) -> dict:
    """Diagnostic entrypoint supporting plan/prepare/flag/time_10am/wanted/boarding/driving/tutorial/returned."""
    cmd = command or {}
    stage = cmd.get("stage")
    if stage not in SURVEY_STAGES:
        raise ValueError(f"未知的 overworld_v2 诊断阶段: {stage!r}")

    if stage == "plan":
        throttle = float(cmd.get("cruise_throttle_sec", 0.28))
        coast = float(cmd.get("cruise_coast_sec", 0.22))
        demonstrated = cmd.get("camp_route", "demonstration") == "demonstration"
        build = build_demo_route if demonstrated else build_route
        legs = build(
            cruise_throttle_sec=throttle,
            cruise_coast_sec=coast,
        )
        return {
            "stage": "plan",
            "include_northwest": demonstrated,
            "route_revision": DEMO_CIRCUIT_REVISION if demonstrated else ROUTE_REVISION,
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
            game.detention_fine_limit = cmd.get("max_fine")
            try:
                return {"stage": stage, **await leave_detention(game, teleport=cmd.get("teleport") is True)}
            finally:
                game.detention_fine_limit = None
        return {"stage": stage, **await inspect_detention(game)}

    if cmd.get("execute") is True:
        if stage == "camp_circuit":
            from .camp_survey import record_circuit
            return await record_circuit(game, settings)
        if stage == "camp_reference":
            import json
            from importlib import import_module, reload

            from cloud_nte.game.inspection.pause import InspectionPause

            from .recording import confirm_zero, finish_camp_reference, parked_pose

            if cmd.get("finish") is True:
                return {"stage": stage, **await finish_camp_reference(game, cmd.get("reference"))}
            await game.browser.input.release()
            await confirm_zero(game)
            directory = game.ctx.artifact_dir
            uid = game.ctx.expected_uid or "unknown"
            receipt_path = max(directory.glob(f"police-acceptance-{uid}-*.json"), default=None)
            receipt = json.loads(receipt_path.read_text(encoding="utf-8")) if receipt_path else {}
            measurement = receipt.get("gate_measurement") or {}
            stop_time = (receipt.get("milestones_utc_epoch") or {}).get("gate_stop", 0.)
            if (receipt.get("stage") == "gate_measured" and measurement.get("passed")
                    and measurement.get("target") == list(parking.DOORSTEP.point) and 0. <= time.time() - stop_time <= 20.):
                pose = [*measurement["position"], measurement["stop_heading"]]
                evidence = {"report": receipt_path.name, "map_evidence": measurement.get("map_evidence"),
                            "parking_evidence": measurement.get("parking_evidence")}
            else:
                pose = await parked_pose(game, camp_start=True)
                evidence = {"map_evidence": await game.capture_evidence(f"camp_demo_start_{time.time_ns()}", frame=game.last_parked_world_map[2], required=True)}
            if not parking.DOORSTEP.accepts(pose[:2], pose[2]):
                raise TaskError("overworld_v2_camp_stop", "示范起点未停在约定的营地门口", details={"pose": pose, **evidence})
            await game.press("Escape", settle=.15)
            pause = InspectionPause(game)
            for _ in range(6):
                if await pause.phone_visible() and await pause.phone_visible():
                    break
                await asyncio.sleep(.2)
            else:
                raise TaskError("overworld_v2_manual_phone", "门口驾驶位未确认手机菜单")
            recorder = reload(import_module("record_game_video"))
            folder = await recorder.start_manual_reference(game, camp_start={"start": pose, **evidence})
            game.ctx.log(f"营内示范录像与操作时间线已就绪，等待接管 · {folder}")
            return {"stage": stage, "paused_in_menu": True, "manual_reference": folder, "start": pose, **evidence}
        if stage in ("manual_handoff", "survey_lane"):
            from .road_survey import supervised_lane
            return await supervised_lane(game, cmd)
        if stage == "gate_map_check":
            pixels = reference(await game.frame(fresh=True))
            manual_stop = cmd.get("manual_stop") is True
            if manual_stop:
                zero = stopped_police_meter(pixels)
                if not zero and not police_driver_hud(await game.texts(DRIVE_HELP)):
                    raise TaskError("overworld_v2_gate_stop_unconfirmed", "人工交还时未读到驾驶仪表或驾驶提示")
                scene = await game.capture_evidence(f"police_manual_stop_{time.time_ns()}", fresh=True, required=True)
            elif detect_wanted_state(pixels).active:
                raise TaskError("overworld_v2_map_check_wanted", "通缉中，跳过静态地图检查")
            game.gate_map_phase, game.gate_map_reads = "alignment", {}
            point, heading = await vehicle_map_fix(game)
            label = f"police_manual_stop_map_{time.time_ns()}" if manual_stop else "police_gate_zoom_check"
            evidence = await game.capture_evidence(label, frame=game.last_parked_world_map[2])
            if manual_stop:
                game.ctx.log(f"人工示范停车实测，车位 {point[0]:.4f},{point[1]:.4f}，车头 {heading:.1f}°")
                return {"position": point, "heading": heading, "zero_speed_confirmed": zero,
                        "evidence": scene, "map_evidence": evidence}
            return {"position": point, "heading": heading, "map_evidence": evidence}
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
            await select_pickup_member(game)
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
            if not measuring and cmd.get("patrol") is True and cmd.get("record_rounds") is True:
                limit = 5
            if not 1 <= rounds <= limit:
                raise ValueError(f"电话亭验收轮数范围为 1–{limit}")
            results = []
            gate_batch = uuid4().hex if measuring else None
            gate_report = {}
            for index in range(rounds):
                try:
                    round_cmd = dict(cmd)
                    if measuring:
                        round_cmd.update(gate_batch=gate_batch, gate_batch_round=index + 1)
                    if handoff:
                        round_cmd["hold_at_gate"] = index + 1 == rounds
                    if cmd.get("record_rounds") is True:
                        from importlib import import_module, reload
                        recorder = reload(import_module("record_game_video"))
                        number = int(cmd.get("first_review_round", 1)) + index
                        if number < 1:
                            raise ValueError("录像轮次必须从正整数开始")
                        folder = f"south-gate-review-{time.time_ns()}-round-{number:02d}"
                        round_cmd.update(review_round=number, recording=f"{folder}/drive.webm")
                        async with recorder.record_game_round(game, folder, "drive", viewer=getattr(game.browser, "inspection_viewer", None)):
                            results.append(await acceptance_round(game, round_cmd))
                    else:
                        results.append(await acceptance_round(game, round_cmd))
                except TaskError as exc:
                    continue_batch = exc.code not in {"account_in_use", "no_video", "browser_page_crashed", "browser_disconnected"} and cmd.get("continue_on_failure")
                    receipt_name = exc.details.get("report")
                    if not receipt_name or not (measuring or continue_batch):
                        raise
                    import json

                    receipt = game.ctx.artifact_dir / receipt_name
                    failed = json.loads(receipt.read_text(encoding="utf-8"))
                    results.append({**failed, "report": receipt.name})
                    continue_batch = continue_batch and failed.get("recovery", {}).get("wanted_cleared")
                    if measuring and not continue_batch:
                        gate_report = _save_gate_batch(game.ctx.artifact_dir, gate_batch, rounds, results, stopped=True)
                        exc.details["gate_batch_report"] = gate_report["gate_batch_report"]
                    if exc.code in {"account_in_use", "no_video", "browser_page_crashed", "browser_disconnected"} or not cmd.get("continue_on_failure"):
                        raise
                    if not continue_batch:
                        break
                if measuring:
                    gate_report = _save_gate_batch(game.ctx.artifact_dir, gate_batch, rounds, results)
            timings = [{key: r.get(key) for key in ("attempt", "report", "boarded", "g_to_f_seconds",
                        "f_to_driver_seconds", "g_to_driver_seconds", "phone_to_driver_seconds",
                        "g_to_stop_seconds", "star_to_g_seconds", "g_to_side_visible_seconds", "g_to_beside_seconds",
                        "g_to_drive_row_seconds", "g_to_moving_seconds")} for r in results]
            return {**results[-1], "stage": stage, "reports": [r["report"] for r in results],
                    **gate_report,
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
                    "full_round_within_fifteen_minutes_count": sum(
                        result.get("round_within_fifteen_minutes") is True for result in results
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
                result["gate"] = await drive_gate_with_recovery(game, just_boarded=True, crossing_only=True)
                if cmd.get("hold_at_gate") is not True:
                    result["tutorial"] = await stage_clear_wanted_via_tutorial(game, from_driver=True)
            elif cmd.get("patrol") is True:
                result["patrol_route"] = await stage_drive_to_gate_and_patrol(
                    game, settings, just_boarded=True, doorstep_launch=boarded.get("camp_departure"), demonstrated=True)
                result["tutorial"] = await stage_clear_wanted_via_tutorial(game, from_driver=True)
            return result
        if stage == "observe_feiniao":
            if cmd.get("start") == "parking":
                await walk_from_parking(game)
            for _ in range(3):
                if _has_npc_interact(await game.texts(INTERACT_ROI, fresh=True)):
                    break
                await asyncio.sleep(.25)
            else:
                return {"observation": "not_confirmed", "evidence": await game.capture_evidence(
                    f"feiniao_unconfirmed_{time.time_ns()}", fresh=True, required=True)}
            return {"observation": "present", "evidence": await game.capture_evidence(
                f"feiniao_present_{time.time_ns()}", fresh=True, required=True)}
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
            return {"stage": "time_10am", **(await stage_set_camp_time(
                game, target_hour=hour, weather=weather, daylight=cmd.get("daylight") is True))}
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
                                            reposition_gate=cmd.get("reposition_gate") is True,
                                            crossing_only=cmd.get("crossing_only") is True)
            parked_map = getattr(game, "last_parked_world_map", None)
            if gate.get("stopped") and parked_map is not None and distance(parked_map[1], gate["gate"]) <= .003:
                await record_segment_stop(game, 1, gate["gate"], gate["heading"])
            return {"stage": stage, **gate}
        if stage == "driving":
            vehicle_maps_at_start = getattr(game, "vehicle_map_opens", 0)
            settings = OverworldV2Defaults(
                cruise_throttle_sec=float(cmd.get("cruise_throttle_sec", 0.28)),
                cruise_coast_sec=float(cmd.get("cruise_coast_sec", 0.22)),
                max_stuck_retries=int(cmd.get("max_stuck_retries", OverworldV2Defaults.max_stuck_retries)),
            )
            parked_gate = None
            resume_leg = None
            end_leg_index = cmd.get("end_leg_index")
            legacy = (cmd.get("camp_route") in {"recording", "legacy"} or cmd.get("start") == "fork"
                      or cmd.get("route_revision") == ROUTE_REVISION)
            build = build_route if legacy else build_demo_route
            revision = ROUTE_REVISION if legacy else DEMO_CIRCUIT_REVISION
            if end_leg_index is not None:
                start_index = int(cmd.get("leg_index", 1)) if cmd.get("start") == "patrol_checkpoint" else 1
                total_legs = len(build())
                if (type(end_leg_index) is not int or not start_index <= end_leg_index <= total_legs
                        or cmd.get("exit_after_patrol") is True):
                    raise ValueError("分段结束段号超出当前路线，或与驶出南门冲突")
                if end_leg_index < total_legs and cmd.get("clear_after_patrol") is True:
                    raise ValueError("请保留分段停车现场，消星可在最后一段或单独执行")
            if cmd.get("start") == "patrol_checkpoint":
                if cmd.get("route_revision") != revision:
                    raise ValueError("请先读取新路线预览，再选择当前版本的续跑路段和折点")
                plan = build()
                leg_index, waypoint_index = int(cmd["leg_index"]), int(cmd["waypoint_index"])
                if not 1 <= leg_index <= len(plan) or not 1 <= waypoint_index < len(plan[leg_index-1].points):
                    raise ValueError("巡场续跑路段或折点越界")
                leg = plan[leg_index-1]
                prior, target = leg.points[waypoint_index-1:waypoint_index+1]
                prior_stop = None
                if legacy and cmd.get("back_out") is not True:
                    prior_stop = await resume_segment_stop(game, leg_index, target=target, leg_start=waypoint_index == 1)
                position, heading = prior_stop if prior_stop is not None else await vehicle_map_fix(game)
                if (segment_progress(position, prior, target)["deviation"] > .05
                        and not (target == SHALLOW_WATER_EXIT and shallow_bank_recovery(position))):
                    raise TaskError("overworld_v2_checkpoint_offset", "当前车辆不在所选续跑路段",
                                    details={"position": position, "leg_index": leg_index,
                                             "waypoint_index": waypoint_index, "route_revision": revision})
                if cmd.get("back_out") is True:
                    from .driving import recover_from_stuck

                    await recover_from_stuck(game, 1, at_entry=(leg_index, waypoint_index) == (1, 1),
                                             turn_error=angle_diff_deg(bearing_deg(position, target), heading))
                    previous = position
                    position, heading = await vehicle_map_fix(game)
                    await _log(game, f"倒车前后地图位移 {distance(position, previous):.3f}")
                parked_gate = {"gate": position, "heading": heading}
                resume_leg = leg_index, waypoint_index
            if cmd.get("start") == "camp_stop":
                from .parking import entrance_parked
                from .recording import account_recording, parked_pose
                from .south_gate import _at_fork

                x, y, heading = await parked_pose(game, camp_start=True)
                position = x, y
                route = account_recording(game) if legacy else None
                if not legacy or route and route["version"] == 3:
                    at_start = parking.DOORSTEP.accepts(position, heading)
                elif route and route["version"] == 2:
                    at_start = entrance_parked(position, heading)
                else:
                    at_start = entrance_parked(position, heading) or _at_fork(position)
                if not at_start:
                    await safe_abort(game, "overworld_v2_camp_stop", "车辆不在营内驾驶起点范围", position=position,
                                     state={"heading": heading, "speed": "zero"})
                parked_gate = {"gate": position, "heading": heading, "stopped": True}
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
                end_leg_index=end_leg_index, **({} if legacy else {"demonstrated": True}),
            )
            if cmd.get("clear_after_patrol") is True:
                driven["tutorial"] = await stage_clear_wanted_via_tutorial(game, from_driver=True)
            return {"stage": "driving", **driven,
                    "vehicle_world_map_opens": getattr(game, "vehicle_map_opens", 0) - vehicle_maps_at_start}
        if stage in {"tutorial", "returned"}:
            driver = cmd.get("confirmed_driver") is True or await _driver_pixels(game) is not None
            return {"stage": stage, **(await stage_clear_wanted_via_tutorial(game, from_driver=driver))}

    evidence = await game.capture_evidence(f"overworld_v2_{stage}_{time.time_ns()}", fresh=True, required=True)
    observations = await sample_frame_diagnostics(game)
    return {"stage": stage, "evidence": evidence, **observations}
