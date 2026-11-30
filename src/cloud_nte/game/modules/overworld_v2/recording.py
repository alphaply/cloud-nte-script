"""Account-local police driving recordings, timed at the game browser input adapter."""

import asyncio
import json
import math
import time

from cloud_nte.game.modules.overworld.overworld_navigation import reference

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

    if not isinstance(route, dict) or route.get("version") != 1:
        raise ValueError("营地录制版本无效")
    for name in ("start", "end"):
        pose = route.get(name)
        if not isinstance(pose, (list, tuple)) or len(pose) != 3 or not all(map(number, pose)):
            raise ValueError("录制缺少有效的车位和朝向")
    if not _at_fork(route["start"][:2]):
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


async def parked_pose(game):
    async def confirm_zero():
        for _ in range(4):
            if stopped_police_meter(reference(await game.frame(fresh=True))):
                return
            await asyncio.sleep(.12)
        raise ValueError("请在警车驾驶位停稳，等待零速后再操作")

    await confirm_zero()
    position, heading = await vehicle_map_fix(game)
    await confirm_zero()
    return [*position, heading]


class CampRecorder:
    def __init__(self, game):
        self.game = game
        self.events = []
        self.start = None
        self.origin = None

    async def begin(self):
        pose = await parked_pose(self.game)
        if not _at_fork(pose[:2]):
            raise ValueError("请先运行取警车到门内岔口，并在停车点开始录制")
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
        route = dict(version=1, start=self.start, end=self.start, events=self.events, duration_ms=duration)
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


async def replay(game, path):
    state = {"event_index": 0}
    io = game.browser.input
    try:
        route = json.loads(path.read_text(encoding="utf-8"))
        validate(route)
        start = await parked_pose(game)
        state.update(actual=start, expected=route["start"])
        if distance(start[:2], route["start"][:2]) > .008 or abs(angle_diff_deg(start[2], route["start"][2])) > 7:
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
