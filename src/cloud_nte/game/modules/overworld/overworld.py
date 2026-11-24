"""Daily patrol of the abandoned training ground."""

import asyncio
import math
import time

from cloud_nte.game.combat.automatic_combat import prepare
from cloud_nte.game.common.results import StepResult, complete, skip
from cloud_nte.game.modules.overworld.overworld_combat import calm_field, fight_field, watch_walk
from cloud_nte.game.modules.overworld.overworld_landmarks import GATE, STOPS
from cloud_nte.game.modules.overworld.overworld_navigation import (
    autodrive,
    clear_quest,
    mount,
    phone_gate,
    resume_parking,
    track_ground,
    walk_to_gate,
)
from cloud_nte.game.modules.overworld.overworld_patrol import (
    approach_gate,
    nearest_road,
    next_stop,
    on_south_approach,
    position,
    prefer_west_first,
    walk_to_stop,
)
from cloud_nte.game.modules.overworld.overworld_progress import (
    LootFeed,
    PatrolJournal,
    target_met,
    total_drops,
)
from cloud_nte.runtime.browser import TaskError


def report(journal, settings, reason):
    rounds = journal.daily["rounds"]
    before = journal.before_run["rounds"]
    old_materials = total_drops(journal.before_run)
    materials = total_drops(journal.daily)
    battles = sum(r["battles"] for r in rounds)
    visits = []
    for index, round_data in enumerate(rounds):
        old = before[index]["visited"] if index < len(before) else ()
        visits.extend(n for n in round_data["visited"] if n not in old)
    summaries = []
    for run in rounds:
        points = run.get("route_points")
        count = len(points) if points else (7 if "返回南门" in run["visited"] else len(STOPS))
        summaries.append({**{k:v for k,v in run.items() if k not in {"feed","fixes"}}, "total_points": count,
                          "minimap_fixes": sum(f.get("source") == "minimap" for f in run.get("fixes", [])),
                          "world_map_fixes": sum(f.get("source") == "map" for f in run.get("fixes", []))})
    return {
        "route": "废弃演训场", "game_day": journal.day[4:], "stop_reason": reason,
        "total_points": summaries[-1]["total_points"] if summaries else len(STOPS), "materials": materials,
        "run_materials": {n: v-old_materials.get(n, 0) for n, v in materials.items()
                          if v > old_materials.get(n, 0)},
        "run_battles": battles - sum(r["battles"] for r in before), "run_visited": visits,
        "material_targets": settings.material_targets, "material_filter": settings.materials,
        "battles": battles,
        "rounds": summaries,
    }


async def enter(game, on_arrival):
    game.ctx.log("已确认南侧电话亭，设置演训场导航并召唤当前已装备载具")
    await clear_quest(game)
    await track_ground(game)
    await mount(game)
    game.ctx.log("已上车，开始核对智能驾驶与公路停车点")
    await autodrive(game, on_arrival=on_arrival)
    return await finish_approach(game)


async def finish_approach(game):
    game.ctx.log("已抵达公路停车点，步行前往南门")
    await walk_to_gate(game)
    at = await approach_gate(game, await position(game))
    game.overworld_at_gate = math.dist(at, GATE) <= .045
    return at


async def patrol(game, config, journal, current, at):
    settings = config.overworld
    feed = LootFeed(current)

    async def checkpoint(point):
        journal.check_period()
        current["position"] = list(point)
        current.setdefault("fixes", []).append({"toward": stop.name, "position": list(point),
            "source": getattr(game, "overworld_fix_source", "map"),
            "expected": getattr(game, "overworld_walk_target", None), "time": time.time()})
        await journal.commit()

    async def fight():
        pending = current.get("pending_encounter")
        if pending and pending.get("point") != stop.name:
            current.setdefault("unconfirmed_encounters", []).append(current.pop("pending_encounter"))
        if not current.get("pending_encounter"):
            current["pending_encounter"] = {"point": stop.name, "started_at": time.time(),
                                            **getattr(game, "overworld_encounter_leg", {})}
            await journal.commit()
        combat = await fight_field(game, config.combat, feed, journal.commit)
        current["party_rounds"] = current.get("party_rounds", 0) + combat.get("party_rounds", 0)
        encounter = current.pop("pending_encounter")
        encounter["cleared_at"] = time.time()
        current.setdefault("encounters", []).append(encounter)
        current["battles"] += 1
        counts = current.setdefault("point_battles", {})
        counts[stop.name] = counts.get(stop.name, 0) + 1
        if target_met(current["materials"], settings.material_targets):
            current["finished"] = "targets"
        if getattr(game, "overworld_one_encounter", False):
            current["finished"] = "inspection_encounter"
        await journal.commit()
        return not current["finished"]

    route_points = current.setdefault("route_points", [s.name for s in STOPS])
    history = (game.ctx.account_state or {}).get("overworld_rates", {})
    west_first = prefer_west_first(at, current["visited"], history)
    current["route_order"] = "west_first" if west_first else "east_first"
    game.ctx.log("已按当前位置比较剩余陆路距离，本轮优先走" + ("西侧营区" if west_first else "东侧道路"))
    while True:
        stop = next_stop(at, set(current["visited"]), history, west_first=west_first)
        if stop is None:
            break
        journal.check_period()
        if not current.get("pending_encounter") and target_met(current["materials"], settings.material_targets):
            current["finished"] = "targets"
            await journal.commit()
            return
        game.ctx.log(f"锄大地：前往{stop.name}")
        current["active_point"] = stop.name
        game.overworld_at_gate = False
        at = await walk_to_stop(game, stop, at, watch_walk, fight, checkpoint)
        if current["finished"]:
            return
        if stop.name not in current["visited"]:
            current["visited"].append(stop.name)
        current["position"] = list(at)
        current.setdefault("point_battles", {}).setdefault(stop.name, 0)
        source = "小地图" if getattr(game, "overworld_fix_source", None) == "minimap" else "大地图"
        game.ctx.log(f"锄地到点：{stop.name}（{at[0]:.3f}, {at[1]:.3f}，{source}），"
                     f"已巡 {len(current['visited'])}/{len(route_points)}")
        if current.get("pending_encounter", {}).get("point") == stop.name:
            # Revisiting an empty stop cannot prove who finished its previous mob.
            current.setdefault("unconfirmed_encounters", []).append(current.pop("pending_encounter"))
        await journal.commit()
    current["finished"] = "route"
    game.overworld_at_gate = math.dist(at, GATE) <= .045
    await journal.commit()


async def run_route(game, config, journal):
    settings = config.overworld
    current = journal.current_round(settings.max_rounds, settings.material_targets)
    if current is None:
        return skip("本游戏日的巡线已完成", verified=True, **report(journal, settings, "already_done"))
    resuming = bool(current.get("position") or current["visited"] or current.get("approach"))
    parked = current.get("approach") == "parking" and await resume_parking(game)
    session = (game.ctx.expected_uid, journal.day)
    from_booth = False
    if not parked and (not resuming or getattr(game.ctx, "overworld_phone_checked", None) != session):
        game.ctx.log("核对演训场南侧电话亭")
        if await phone_gate(game, teleport=not resuming, depart_if_here=resuming) == "locked":
            return skip("请先激活废弃演训场南侧的电话亭", verified=True,
                        **report(journal, settings, "phone_locked"))
        game.ctx.overworld_phone_checked = session
        from_booth = game.overworld_phone_spawn
    await game.ensure_map()
    await prepare(game, config.combat, force=True, team_slot=settings.team_slot)
    if current is not None:
        at = None
        if parked:
            game.ctx.log("已重新确认上次的公路停车点，接续步行进南门")
            at = await finish_approach(game)
        elif resuming and not from_booth:
            game.ctx.log("读取营区地图，从当前角色位置接续剩余点位")
            try:
                candidate = await position(game)
                road, _ = nearest_road(candidate)
                if candidate[1] <= 1.01 and math.dist(candidate, road) <= .14:
                    at = candidate
                elif on_south_approach(candidate):
                    at = await approach_gate(game, candidate)
            except TaskError as error:
                if error.code != "overworld_position_unknown":
                    raise
        if at is not None:
            await clear_quest(game)
        if at is None:
            if resuming and not from_booth and await phone_gate(game) != "active":
                raise TaskError("overworld_phone_unknown", "电话亭状态已改变")
            try:
                async def remember_parking():
                    current["approach"] = "parking"
                    await journal.commit()
                at = await enter(game, remember_parking)
            except TaskError as error:
                if error.code != "overworld_bike_missing":
                    raise
                return skip(error.message, verified=True, **report(journal, settings, "bike_missing"))
        current["position"] = list(at)
        current.pop("approach", None)
        await journal.commit()
        game.overworld_in_field = True
        while current is not None:
            await patrol(game, config, journal, current, at)
            if current["finished"] == "inspection_encounter":
                return complete("已完成一场锄地战斗", **report(journal, settings, "inspection_encounter"))
            if current["finished"] == "targets":
                break
            at = tuple(current["position"])
            current = journal.current_round(settings.max_rounds, settings.material_targets)
    reason = "targets" if journal.daily["rounds"][-1]["finished"] == "targets" else "route"
    return complete("本轮材料目标已达成" if reason == "targets" else "已巡完废弃演训场",
                    **report(journal, settings, reason))


async def overworld(game, config):
    journal = PatrolJournal(game, config)
    started = time.monotonic()
    game.overworld_in_field = False
    game.overworld_at_gate = False
    stop_code = None
    try:
        async with asyncio.timeout(config.overworld.max_minutes * 60):
            result = await run_route(game, config, journal)
    except TimeoutError:
        stop_code = "time_limit"
        result = StepResult("partial", "达到锄地时限，已保存确认的点位和收益", False,
                            report(journal, config.overworld, "time_limit"))
    except asyncio.CancelledError:
        stop_code = "overworld_interrupted"
        raise
    except TaskError as exc:
        stop_code = exc.code
        exc.details.update(report(journal, config.overworld, exc.code))
        exc.details["elapsed_seconds"] = round(time.monotonic() - started, 1)
        raise
    finally:
        await game.browser.input.release()
        lost_session = stop_code in {"account_mismatch", "account_in_use", "network_offline",
                                     "provider_network_error", "no_video", "video_stalled",
                                     "video_layout_unstable", "time_budget"}
        can_stay = stop_code in {None, "overworld_route_blocked", "overworld_off_route", "overworld_position_unknown",
                                 "map_not_ready", "overworld_camera_unconfirmed", "overworld_climb_unconfirmed",
                                 "combat_surface_changed", "combat_surface_unavailable",
                                 "overworld_interrupted", "time_limit"}
        field_is_quiet = (can_stay and game.overworld_in_field and not lost_session
                          and await calm_field(game))
        if game.overworld_in_field and not game.overworld_at_gate and not lost_session and not field_is_quiet:
            # The menu will not pause overworld enemies. Leave the field before
            # passing control to the next checklist item or the developer viewer.
            try:
                game.ctx.log(f"场内未确认安全停留，正在撤回南侧电话亭（{stop_code or '巡线结束'}）")
                async with asyncio.timeout(60):
                    if await phone_gate(game) != "active":
                        raise TaskError("overworld_phone_unknown", "撤回电话亭时未确认传送")
            except (TaskError, TimeoutError) as retreat_error:
                raise TaskError("overworld_retreat_unconfirmed", "未确认安全返回电话亭，结束云游戏会话",
                                details={**report(journal, config.overworld, "retreat_unconfirmed"),
                                         "previous_stop": stop_code,
                                         "retreat_error": getattr(retreat_error, "code", "time_limit")}) from retreat_error
    result.details["elapsed_seconds"] = round(time.monotonic() - started, 1)
    return result
