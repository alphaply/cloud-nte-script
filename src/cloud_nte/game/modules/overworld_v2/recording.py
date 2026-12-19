"""Account-local police driving recordings, timed at the game browser input adapter."""

import asyncio
import json
import math
import re
import time

from cloud_nte.game.modules.overworld.overworld_navigation import reference
from cloud_nte.runtime.browser import TaskError

from .parking import DOORSTEP, ParkingTarget, align_parking, entrance_parked
from .routes import angle_diff_deg, distance
from .south_gate import _at_fork
from .vehicle_control import safe_abort, vehicle_map_fix
from .vision import stopped_police_meter

DRIVE_KEYS = {"KeyW", "KeyA", "KeyS", "KeyD", "Space", "ShiftLeft", "ShiftRight"}
MAX_EVENTS = 100_000
MAX_MS = 20 * 60 * 1000
MAX_LAG = .15


def route_path(browser):
    return browser.profile.parent.parent / "camp-recordings" / browser.profile.name / "route.json"


def driving_event(event):
    kind = event.get("type")
    if kind in {"key_down", "key_up"} and event.get("key") in DRIVE_KEYS:
        return {"type": kind, "key": event["key"]}
    if kind == "move" and all(type(event.get(k)) in (float, int) and math.isfinite(event[k])
                              for k in ("dx", "dy")):
        return {"type": kind, "dx": event["dx"], "dy": event["dy"]}
    return None


def validate(route):
    def number(value):
        return type(value) in (int, float) and math.isfinite(value)

    if not isinstance(route, dict) or type(route.get("version")) is not int or route["version"] not in (1, 2, 3):
        raise ValueError("营地录制版本无效")
    for name in ("start", "end"):
        pose = route.get(name)
        if not isinstance(pose, (list, tuple)) or len(pose) != 3 or not all(map(number, pose)):
            raise ValueError("录制缺少有效的车位和朝向")
    if route["version"] == 2 and not entrance_parked(route["start"][:2], route["start"][2]):
        raise ValueError("录制起点须在南门内固定点，车头须朝正北 ±5°")
    if route["version"] == 3 and not DOORSTEP.accepts(route["start"][:2], route["start"][2]):
        raise ValueError("录制起点须在两次示范的门口，车头朝北")
    if route["version"] == 1 and not _at_fork(route["start"][:2]):
        raise ValueError("录制起点不在门内第一岔口")
    events = route.get("events")
    duration = route.get("duration_ms")
    if not number(duration) or not 0 < duration <= MAX_MS:
        raise ValueError("录制时长须在 20 分钟以内")
    if not isinstance(events, list) or not 1 <= len(events) <= MAX_EVENTS:
        raise ValueError("录制事件数量无效")
    held = set()
    last = 0
    moved = False
    for event in events:
        if not isinstance(event, dict) or driving_event(event) is None:
            raise ValueError("未知驾驶输入")
        stamp = event.get("ms")
        if not number(stamp) or not last <= stamp <= duration:
            raise ValueError("录制时间顺序无效")
        last = stamp
        key = event.get("key")
        if event["type"] == "key_down":
            if key in held:
                raise ValueError("录制包含重复按下")
            held.add(key)
            moved |= key in {"KeyW", "KeyS"}
        elif event["type"] == "key_up":
            if key not in held:
                raise ValueError("录制包含未配对的松键")
            held.remove(key)
    if held or not moved:
        raise ValueError("请完成驾驶、停车并松开全部驾驶键后保存")


def account_recording(game):
    if getattr(getattr(game, "browser", None), "profile", None) is None:
        return None
    path = route_path(game.browser)
    if not path.is_file():
        return None
    try:
        route = json.loads(path.read_text(encoding="utf-8"))
        validate(route)
    except (OSError, ValueError) as exc:
        raise TaskError("overworld_v2_recording_failed", f"读取账号营地录制失败：{exc}") from exc
    return route


def reference_route(directory, end):
    """Compile only the driving inputs actually delivered during the human demonstration."""
    start = json.loads((directory / "start.json").read_text(encoding="utf-8"))["start"]
    events = []
    held = set()
    origin = None
    ended_at = None
    with (directory / "timeline.jsonl").open(encoding="utf-8") as stream:
        for line in stream:
            sample = json.loads(line)
            kind, key = sample["type"], sample.get("key")
            if kind == "recording_interrupted":
                raise ValueError("本次手动示范录像中断，不能保存为完整路线")
            if origin is None:
                if kind != "keydown" or key not in DRIVE_KEYS:
                    continue
                origin = sample["at"]
            if kind == "recording_end":
                ended_at = sample["at"]
                continue
            if kind == "keydown" and key in DRIVE_KEYS and key not in held:
                held.add(key)
                event = {"type": "key_down", "key": key}
            elif kind == "keyup" and key in held:
                held.remove(key)
                event = {"type": "key_up", "key": key}
            elif kind == "mousemove" and sample.get("relative") and (sample["dx"] or sample["dy"]):
                event = {"type": "move", "dx": sample["dx"], "dy": sample["dy"]}
            else:
                continue
            events.append({**event, "ms": round(sample["at"] - origin, 2)})
    duration = round(ended_at - origin, 2) if ended_at is not None else events[-1]["ms"] if events else 0
    route = {"version": 3, "start": start, "end": end, "events": events, "duration_ms": duration}
    validate(route)
    return route


async def finish_camp_reference(game, name):
    if not isinstance(name, str) or not re.fullmatch(r"manual-camp-reference-[0-9]+", name):
        raise ValueError("需要本次营内示范的录像目录")
    directory = game.ctx.artifact_dir / name
    if not (directory / "finished.json").is_file():
        raise ValueError("请先结束示范并交还控制")
    result_path = directory / "end.json"
    if result_path.is_file():
        result = json.loads(result_path.read_text(encoding="utf-8"))
    else:
        await confirm_zero(game)
        scene = await game.capture_evidence(f"camp_demo_end_{time.time_ns()}", fresh=True, required=True)
        end = await parked_pose(game, camp_start=True)
        map_scene = await game.capture_evidence(f"camp_demo_end_map_{time.time_ns()}", frame=game.last_parked_world_map[2], required=True)
        result = {"end": end, "scene": scene, "map_evidence": map_scene}
        result_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    route = reference_route(directory, result["end"])
    path = directory / "route.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(route, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)
    return {**result, "manual_reference": name, "events": len(route["events"]), "seconds": route["duration_ms"] / 1000.}


async def confirm_zero(game, *, after_map=False):
    # After closing the map the car comes back before the speed digits.
    for _ in range(8 if after_map else 4):
        if stopped_police_meter(reference(await game.frame(fresh=True))):
            return
        await asyncio.sleep(.12)
    raise ValueError("请在警车驾驶位停稳，等待零速后再操作")


async def parked_pose(game, *, camp_start=False):
    await confirm_zero(game)
    phase = getattr(game, "gate_map_phase", None)
    reads = getattr(game, "gate_map_reads", None)
    if camp_start:
        game.gate_map_phase, game.gate_map_reads = "alignment", {}
    try:
        position, heading = await vehicle_map_fix(game)
    finally:
        if camp_start:
            game.gate_map_phase, game.gate_map_reads = phase, reads
    await confirm_zero(game, after_map=True)
    return [*position, heading]


class CampRecorder:
    def __init__(self, game):
        self.game = game
        self.events = []
        self.start = None
        self.origin = None
        self.version = None

    async def begin(self):
        pose = await parked_pose(self.game, camp_start=True)
        if DOORSTEP.accepts(pose[:2], pose[2]):
            self.version = 3
        elif entrance_parked(pose[:2], pose[2]):
            self.version = 2
        else:
            raise ValueError("请先将警车朝北停稳在示范门口或南门内录制点")
        self.start = pose
        self.origin = None
        self.events = []

    def append(self, event, dispatched):
        if self.origin is None:
            self.origin = dispatched
        ms = round((dispatched - self.origin) * 1000, 2)
        if ms > MAX_MS or len(self.events) >= MAX_EVENTS:
            raise ValueError("营地录制超过时长或事件数上限")
        self.events.append({**event, "ms": ms})

    async def save(self):
        duration = round((time.monotonic() - self.origin) * 1000, 2) if self.origin is not None else 0
        route = dict(version=self.version, start=self.start, end=self.start, events=self.events, duration_ms=duration)
        validate(route)
        route["end"] = await parked_pose(self.game)
        path = route_path(self.game.browser)
        path.parent.mkdir(exist_ok=True, parents=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(route, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        tmp.replace(path)
        return f"已保存营地路线 · {len(self.events)} 个输入 · {duration/1000:.1f} 秒"


async def send_driving_input(io, event):
    if event["type"] == "move":
        await io.move_relative(event["dx"], event["dy"])
    elif event["type"] == "key_down":
        await io.key_down(event["key"])
    else:
        await io.key_up(event["key"])


async def replay(game, path, *, route=None, align_start=False):
    state = {"event_index": 0}
    io = game.browser.input
    try:
        if route is None:
            route = json.loads(path.read_text(encoding="utf-8"))
        validate(route)
        start = await parked_pose(game, camp_start=True)
        expected = route["start"]
        doorstep = route["version"] == 3
        target = ParkingTarget(tuple(expected[:2]), expected[2], .008, 7., north_entrance=route["version"] == 2,
                               maneuver_bounds=DOORSTEP.maneuver_bounds if doorstep else None)
        def matches(pose):
            return (distance(pose[:2], expected[:2]) <= target.radius
                    and abs(angle_diff_deg(pose[2], expected[2])) <= target.angle_tolerance
                    and (route["version"] == 1 or (DOORSTEP.accepts if doorstep else entrance_parked)(pose[:2], pose[2])))

        if align_start and not matches(start):
            phase, reads = getattr(game, "gate_map_phase", None), getattr(game, "gate_map_reads", None)
            game.gate_map_phase, game.gate_map_reads = "driving", {}
            try:
                point, heading, _ = await align_parking(game, tracked_pose=(start[:2], start[2]),
                                                        entrance=True, parking_target=target)
                start = [*point, heading]
            finally:
                game.gate_map_phase, game.gate_map_reads = phase, reads
        state.update(actual=start, expected=route["start"])
        if not matches(start):
            raise ValueError("警车起点或朝向偏离录制现场")
        game.ctx.log("已核对警车起点，开始回放营地驾驶录制")
        clock = asyncio.get_running_loop().time
        origin = clock()
        async def wait_until(ms):
            deadline = origin + ms / 1000
            await asyncio.sleep(max(0., deadline - clock()))
            lag = clock() - deadline
            if lag > MAX_LAG:
                state["lag_ms"] = round(lag * 1000)
                raise ValueError("驾驶回放延迟超过 150 毫秒")
        for index, event in enumerate(route["events"], 1):
            state["event_index"] = index
            await wait_until(event["ms"])
            try:
                async with asyncio.timeout_at(origin + event["ms"] / 1000 + MAX_LAG):
                    await send_driving_input(io, event)
            except TimeoutError as exc:
                raise ValueError("驾驶输入未在 150 毫秒内送达浏览器") from exc
        await wait_until(route["duration_ms"])
        end = await parked_pose(game)
        state.update(actual=end, expected=route["end"])
        if distance(end[:2], route["end"][:2]) > .018:
            raise ValueError("警车未到达录制终点")
        return {"mode": "recording", "final_position": end[:2], "events": len(route["events"]),
                "patrol_seconds": route["duration_ms"]/1000, "within_twenty_minutes": True}
    except Exception as exc:
        await safe_abort(game, "overworld_v2_recording_failed", str(exc), state=state)
    finally:
        await io.release()
