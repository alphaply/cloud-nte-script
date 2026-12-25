"""Record delivered human inputs on a monotonic timeline, with optional frame-synced bundles."""

import asyncio
import json
import math
import time
from dataclasses import dataclass, field
from pathlib import Path

from .studio_tools import encode_png, safe_name, sanitize_frame

MAX_EVENTS = 4096
DEFAULT_AFTER_DELAY_MS = 300
MIN_AFTER_DELAY_MS = 50
MAX_AFTER_DELAY_MS = 5000
DEFAULT_KEY_THROTTLE_MS = 150
DEFAULT_MAX_FRAMES = 300
DEFAULT_MAX_BYTES = 250 * 1024 * 1024
WRITE_QUEUE_MAXSIZE = 128

DEMO_TYPES = {
    "key_down",
    "key_up",
    "hold",
    "down",
    "up",
    "point",
    "click",
    "drag",
    "relative",
    "wheel",
    "checkpoint",
}


@dataclass
class _FrameRef:
    rel_path: str
    attachments: list[tuple[dict, str]] = field(default_factory=list)
    failed: bool = False

    def attach(self, entry: dict, field_name: str):
        if self.failed:
            entry[field_name] = None
            entry["frame_dropped"] = True
        else:
            entry[field_name] = self.rel_path
            self.attachments.append((entry, field_name))

    def mark_failed(self):
        self.failed = True
        for entry, field_name in self.attachments:
            if entry.get(field_name) == self.rel_path:
                entry[field_name] = None
                entry["frame_dropped"] = True


@dataclass
class _PendingAfter:
    entry: dict
    filename: str
    kind: str
    task: asyncio.Task


def _decode_pixels(raw):
    import cv2
    import numpy as np

    if raw is None:
        return None
    if hasattr(raw, "pixels"):
        raw = raw.pixels
    if isinstance(raw, np.ndarray):
        return raw
    if isinstance(raw, (bytes, bytearray, memoryview)):
        arr = np.frombuffer(raw, np.uint8)
        if not arr.size:
            return None
        return cv2.imdecode(arr, cv2.IMREAD_COLOR)
    return None


def _encode_frame(raw, *, sanitize: bool):
    pixels = _decode_pixels(raw)
    if pixels is None or getattr(pixels, "size", 0) == 0:
        return None
    h, w = pixels.shape[:2]
    target = sanitize_frame(pixels) if sanitize else pixels
    return encode_png(target), int(w), int(h)


def _write_bytes(path: Path, data: bytes):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _append_jsonl(path: Path, line: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as stream:
        stream.write(line)


def _write_json_atomic(path: Path, payload: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


class DemoRecorder:
    def __init__(
        self,
        data_dir,
        *,
        clock=time.monotonic,
        name="demo",
        capture_frames=False,
        sanitize=True,
        after_delay_ms=DEFAULT_AFTER_DELAY_MS,
        key_throttle_ms=DEFAULT_KEY_THROTTLE_MS,
        capture_frame=None,
        max_frames=DEFAULT_MAX_FRAMES,
        max_bytes=DEFAULT_MAX_BYTES,
        on_update=None,
    ):
        self.data_dir = Path(data_dir)
        self.clock = clock
        self.capture_frames = bool(capture_frames)
        self.sanitize = bool(sanitize)
        if self.capture_frames:
            self.name = safe_name(name or "demo")
        else:
            self.name = str(name or "demo")
        try:
            delay = int(after_delay_ms)
        except (TypeError, ValueError) as exc:
            raise ValueError("after_delay_ms 须为有效整数") from exc
        if not MIN_AFTER_DELAY_MS <= delay <= MAX_AFTER_DELAY_MS:
            raise ValueError(f"after_delay_ms 须在 {MIN_AFTER_DELAY_MS}–{MAX_AFTER_DELAY_MS} 毫秒之间")
        self.after_delay_ms = delay
        self.key_throttle_ms = max(0, int(key_throttle_ms))
        self.capture_frame = capture_frame
        self.max_frames = max(1, int(max_frames))
        self.max_bytes = max(1024, int(max_bytes))
        self.on_update = on_update

        self.events = []
        self.pressed = set()
        self.pointer = (0.5, 0.5)
        self.started = self.clock()
        self.started_wall = time.time()

        # Frame-synced recording state (only active when capture_frames=True).
        self.bundle_dir: Path | None = None
        self.frames_dir: Path | None = None
        self.events_path: Path | None = None
        self.manifest_path: Path | None = None
        self.status = "recording"
        self.video_size: dict | None = None
        self.trace_count = 0
        self.frames_saved = 0
        self.dropped_frames = 0
        self.bytes_saved = 0
        self.frame_limit_reached = False
        self._queued_frames = 0
        self._seq = 0
        self._held_keys: set[str] = set()
        self._active_mouse: dict | None = None
        self._active_mid: dict[str, dict] = {}
        self._active_key: dict | None = None
        self._active_wheel: dict | None = None
        self._pending_after: _PendingAfter | None = None
        self._last_key_capture_at: float | None = None
        self._write_queue: asyncio.Queue | None = None
        self._writer_task: asyncio.Task | None = None
        self._closed = False
        self._started_bundle = False

    def start(self):
        """Initialize the bundle directory and background disk-writer task."""
        if not self.capture_frames or self._started_bundle:
            return self
        self._started_bundle = True
        stamp_ns = time.time_ns()
        self.bundle_dir = (
            self.data_dir / "game-inspection" / "recordings" / f"{self.name}_{stamp_ns}"
        )
        self.frames_dir = self.bundle_dir / "frames"
        self.events_path = self.bundle_dir / "events.jsonl"
        self.manifest_path = self.bundle_dir / "manifest.json"
        self.frames_dir.mkdir(parents=True, exist_ok=True)
        self.events_path.touch()
        _write_json_atomic(self.manifest_path, self._manifest_dict(status="recording"))
        self._write_queue = asyncio.Queue(maxsize=WRITE_QUEUE_MAXSIZE)
        self._writer_task = asyncio.create_task(self._writer_loop(), name="demo-frame-writer")
        return self

    def summary(self):
        return {
            "name": self.name,
            "status": self.status,
            "capture_frames": self.capture_frames,
            "sanitize": self.sanitize,
            "after_delay_ms": self.after_delay_ms,
            "event_count": len(self.events),
            "trace_count": self.trace_count,
            "frames_saved": self.frames_saved,
            "dropped_frames": self.dropped_frames,
            "bytes_saved": self.bytes_saved,
            "limit_reached": self.frame_limit_reached,
            "video_size": self.video_size,
            "bundle_dir": str(self.bundle_dir) if self.bundle_dir else None,
            "manifest": str(self.manifest_path) if self.manifest_path else None,
            "events_file": str(self.events_path) if self.events_path else None,
        }

    def _manifest_dict(self, *, status: str, macro_file: str | None = None, agent_macro: str | None = None):
        ended_wall = time.time() if status != "recording" else None
        duration_ms = round((self.clock() - self.started) * 1000)
        return {
            "version": 1,
            "name": self.name,
            "status": status,
            "started_at": self.started_wall,
            "ended_at": ended_wall,
            "duration_ms": max(0, duration_ms),
            "capture_frames": self.capture_frames,
            "sanitize": self.sanitize,
            "masked": ["bottom_uid", "chat"] if self.sanitize else [],
            "after_delay_ms": self.after_delay_ms,
            "video_size": self.video_size,
            "event_count": len(self.events),
            "trace_count": self.trace_count,
            "frames_saved": self.frames_saved,
            "dropped_frames": self.dropped_frames,
            "bytes_saved": self.bytes_saved,
            "limit_reached": self.frame_limit_reached,
            "events_file": "events.jsonl",
            "frames_dir": "frames",
            "macro_file": macro_file,
            "agent_macro_path": agent_macro,
        }

    def _notify(self):
        if callable(self.on_update):
            try:
                self.on_update()
            except Exception:
                pass

    def _next_seq(self) -> int:
        self._seq += 1
        return self._seq

    def _can_reserve_frame(self) -> bool:
        if not self.capture_frames or self._closed or self._write_queue is None:
            return False
        if self.frame_limit_reached:
            self.dropped_frames += 1
            return False
        if self._queued_frames >= self.max_frames or self.bytes_saved >= self.max_bytes:
            self.frame_limit_reached = True
            self.dropped_frames += 1
            self._notify()
            return False
        if self._write_queue.full():
            self.dropped_frames += 1
            self._notify()
            return False
        return True

    async def _grab_frame(self):
        if not self.capture_frames or self._closed or self.capture_frame is None:
            return None
        try:
            async with asyncio.timeout(2.0):
                return await self.capture_frame()
        except Exception:
            return None

    def _enqueue_frame(self, rel_path: str, raw) -> _FrameRef | None:
        if raw is None:
            return None
        if not self._can_reserve_frame():
            return None
        ref = _FrameRef(rel_path)
        self._queued_frames += 1
        try:
            self._write_queue.put_nowait(("frame", rel_path, raw, ref))
        except asyncio.QueueFull:
            self._queued_frames -= 1
            self.dropped_frames += 1
            ref.mark_failed()
            return None
        return ref

    def _enqueue_event(self, entry: dict):
        if not self.capture_frames or self._write_queue is None:
            return
        self.trace_count += 1
        try:
            self._write_queue.put_nowait(("event", entry))
        except asyncio.QueueFull:
            # Never drop metadata if queue is momentarily full: fall back to direct append.
            if self.events_path is not None:
                _append_jsonl(
                    self.events_path, json.dumps(entry, ensure_ascii=False) + "\n"
                )
        self._notify()

    async def _writer_loop(self):
        assert self._write_queue is not None
        while True:
            job = await self._write_queue.get()
            try:
                if job is None:
                    return
                kind = job[0]
                if kind == "frame":
                    _, rel_path, raw, ref = job
                    await self._process_frame_job(rel_path, raw, ref)
                elif kind == "event":
                    _, entry = job
                    if self.events_path is not None:
                        line = json.dumps(entry, ensure_ascii=False) + "\n"
                        await asyncio.to_thread(_append_jsonl, self.events_path, line)
            except Exception:
                if job and job[0] == "frame":
                    job[3].mark_failed()
            finally:
                self._write_queue.task_done()

    async def _process_frame_job(self, rel_path: str, raw, ref: _FrameRef):
        if self.bundle_dir is None:
            ref.mark_failed()
            return
        encoded = await asyncio.to_thread(_encode_frame, raw, sanitize=self.sanitize)
        if encoded is None:
            self.dropped_frames += 1
            ref.mark_failed()
            return
        png_bytes, width, height = encoded
        if self.bytes_saved + len(png_bytes) > self.max_bytes:
            self.frame_limit_reached = True
            self.dropped_frames += 1
            ref.mark_failed()
            self._notify()
            return
        await asyncio.to_thread(_write_bytes, self.bundle_dir / rel_path, png_bytes)
        self.frames_saved += 1
        self.bytes_saved += len(png_bytes)
        self.video_size = {"width": width, "height": height}
        self._notify()

    async def _cancel_pending_after(self) -> _PendingAfter | None:
        pending, self._pending_after = self._pending_after, None
        if pending is None:
            return None
        if not pending.task.done():
            pending.task.cancel()
            await asyncio.gather(pending.task, return_exceptions=True)
        if pending.kind == "wheel" and self._active_wheel is pending.entry:
            self._active_wheel = None
        return pending

    def _schedule_after(self, entry: dict, filename: str, *, kind: str):
        if not self.capture_frames or self._closed:
            return
        delay = self.after_delay_ms / 1000.0

        async def _capture_after():
            try:
                await asyncio.sleep(delay)
                if self._pending_after is None or self._pending_after.entry is not entry:
                    return
                self._pending_after = None
                if kind == "wheel" and self._active_wheel is entry:
                    self._active_wheel = None
                raw = await self._grab_frame()
                ref = self._enqueue_frame(filename, raw)
                if ref is not None:
                    ref.attach(entry, "after_frame")
                self._enqueue_event(entry)
            except asyncio.CancelledError:
                return

        task = asyncio.create_task(_capture_after(), name=f"demo-after-{entry['seq']}")
        self._pending_after = _PendingAfter(entry=entry, filename=filename, kind=kind, task=task)

    async def before_input(self, event, stamp=None):
        """Capture a pre-action frame at semantic boundaries before delivering input.

        Never captures on high-frequency ``point`` or ``move`` (relative) events.
        Preempts any pending delayed ``after_frame`` and reuses this captured frame
        as the previous action's ``after_frame`` so back-to-back actions only capture once.
        """
        if not self.capture_frames or self._closed:
            return None
        if not self._started_bundle:
            self.start()
        kind = event.get("type")
        if kind in ("point", "move"):
            return None
        stamp = self.clock() if stamp is None else stamp

        # Mid-drag secondary button press or outermost drag release: if a previous
        # mid-drag button has a pending delayed frame, capture it right now before
        # the next button edge alters the dragged item state.
        if kind == "down" and self.pressed:
            if self._pending_after is not None and self._pending_after.kind == "mid_button":
                pending = await self._cancel_pending_after()
                raw = await self._grab_frame()
                ref = self._enqueue_frame(pending.filename, raw)
                if ref is not None:
                    ref.attach(pending.entry, "after_frame")
                self._enqueue_event(pending.entry)
            return None

        if kind == "up":
            if (
                len(self.pressed) == 1
                and event.get("button") in self.pressed
                and self._pending_after is not None
                and self._pending_after.kind == "mid_button"
            ):
                pending = await self._cancel_pending_after()
                raw = await self._grab_frame()
                ref = self._enqueue_frame(pending.filename, raw)
                if ref is not None:
                    ref.attach(pending.entry, "after_frame")
                self._enqueue_event(pending.entry)
            return None

        if kind == "down" and not self.pressed:
            seq = self._next_seq()
            pending = await self._cancel_pending_after()
            raw = await self._grab_frame()
            rel_path = f"frames/{seq:04d}_before.png"
            ref = self._enqueue_frame(rel_path, raw)
            if pending is not None:
                if ref is not None:
                    ref.attach(pending.entry, "after_frame")
                    pending.entry["after_reused"] = True
                self._enqueue_event(pending.entry)
            return {"seq": seq, "ref": ref}

        if kind == "wheel":
            if self._active_wheel is not None:
                return None
            seq = self._next_seq()
            pending = await self._cancel_pending_after()
            raw = await self._grab_frame()
            rel_path = f"frames/{seq:04d}_before.png"
            ref = self._enqueue_frame(rel_path, raw)
            if pending is not None:
                if ref is not None:
                    ref.attach(pending.entry, "after_frame")
                    pending.entry["after_reused"] = True
                self._enqueue_event(pending.entry)
            return {"seq": seq, "ref": ref}

        if kind == "key_down":
            key = event.get("key")
            if key in self._held_keys or self._held_keys:
                return None
            throttled = (
                self._last_key_capture_at is not None
                and self.key_throttle_ms > 0
                and (stamp - self._last_key_capture_at) * 1000 < self.key_throttle_ms
            )
            seq = self._next_seq()
            pending = await self._cancel_pending_after()
            if throttled:
                if pending is not None:
                    pending.entry["after_throttled"] = True
                    self._enqueue_event(pending.entry)
                return {"seq": seq, "ref": None}
            self._last_key_capture_at = stamp
            raw = await self._grab_frame()
            rel_path = f"frames/{seq:04d}_before.png"
            ref = self._enqueue_frame(rel_path, raw)
            if pending is not None:
                if ref is not None:
                    ref.attach(pending.entry, "after_frame")
                    pending.entry["after_reused"] = True
                self._enqueue_event(pending.entry)
            return {"seq": seq, "ref": ref}

        return None

    def append(self, event, stamp=None, *, before_state=None):
        kind = event["type"]
        stamp = self.clock() if stamp is None else stamp
        at = round((stamp - self.started) * 1000)
        previous = self.events[-1] if self.events else None
        was_pressed = bool(self.pressed)
        if kind in ("key_down", "key_up"):
            item = {"type": kind, "key": event["key"]}
        elif kind in ("down", "point", "up"):
            if "x" in event:
                self.pointer = (round(event["x"], 6), round(event["y"], 6))
            if kind == "point" and not self.pressed:
                return
            item = {"type": kind, "x": self.pointer[0], "y": self.pointer[1]}
            if kind != "point":
                button = item["button"] = event["button"]
                if kind == "down":
                    self.pressed.add(button)
                else:
                    self.pressed.discard(button)
            elif previous and previous["type"] == "point" and at - previous["at_ms"] < 40:
                previous.update(item)
                if self._active_mouse is not None:
                    self._active_mouse["point_count"] += 1
                return
        elif kind in ("move", "wheel"):
            item = {
                "type": "relative" if kind == "move" else kind,
                "dx": event["dx"],
                "dy": event["dy"],
            }
            if kind == "wheel":
                item.update(x=self.pointer[0], y=self.pointer[1])
            elif previous and previous["type"] == "relative" and at - previous["at_ms"] < 50:
                previous["dx"] += item["dx"]
                previous["dy"] += item["dy"]
                return
        elif kind == "checkpoint":
            item = {"type": kind, "label": str(event.get("label") or "核对画面")[:80]}
        else:
            return
        if len(self.events) >= MAX_EVENTS:
            raise ValueError("示范过长，请分段录制")
        self.events.append({"at_ms": at, **item})

        if self.capture_frames and not self._closed:
            self._track_trace(kind, item, at, was_pressed=was_pressed, before_state=before_state)

    def _track_trace(self, kind, item, at, *, was_pressed: bool, before_state):
        if kind == "point":
            if self._active_mouse is not None:
                self._active_mouse["point_count"] += 1
            return
        if kind == "move":
            return

        if kind == "down":
            button = item["button"]
            if not was_pressed:
                seq = before_state["seq"] if before_state else self._next_seq()
                entry = {
                    "seq": seq,
                    "type": "mouse",
                    "at_ms": at,
                    "button": button,
                    "start": [item["x"], item["y"]],
                    "point_count": 0,
                    "mid_actions": [],
                    "before_frame": None,
                    "after_frame": None,
                }
                if before_state and before_state.get("ref") is not None:
                    before_state["ref"].attach(entry, "before_frame")
                self._active_mouse = entry
            else:
                # Secondary button pressed while primary drag is held (e.g., right-click rotate).
                self._active_mid[button] = {
                    "at_ms": at,
                    "x": item["x"],
                    "y": item["y"],
                    "button": button,
                }
            return

        if kind == "up":
            button = item["button"]
            if self.pressed:
                # Mid-drag secondary button released while another button stays held.
                started_mid = self._active_mid.pop(button, None)
                mid_seq = self._next_seq()
                parent_seq = self._active_mouse["seq"] if self._active_mouse else None
                mid_at = started_mid["at_ms"] if started_mid else at
                mid_entry = {
                    "seq": mid_seq,
                    "type": "mid_button",
                    "parent_seq": parent_seq,
                    "at_ms": mid_at,
                    "duration_ms": max(0, at - mid_at),
                    "button": button,
                    "x": item["x"],
                    "y": item["y"],
                    "before_frame": None,
                    "after_frame": None,
                }
                if self._active_mouse is not None:
                    self._active_mouse["mid_actions"].append(mid_seq)
                self._schedule_after(
                    mid_entry,
                    f"frames/{mid_seq:04d}_mid_{button}.png",
                    kind="mid_button",
                )
            elif self._active_mouse is not None:
                entry = self._active_mouse
                self._active_mouse = None
                self._active_mid.clear()
                start_pt = tuple(entry["start"])
                end_pt = (item["x"], item["y"])
                duration_ms = max(0, at - entry["at_ms"])
                if (
                    math.dist(start_pt, end_pt) < 0.003
                    and entry["point_count"] == 0
                    and not entry["mid_actions"]
                ):
                    entry.update(
                        type="click",
                        x=start_pt[0],
                        y=start_pt[1],
                        duration_ms=duration_ms,
                    )
                    entry.pop("start", None)
                else:
                    entry.update(
                        type="drag",
                        end=[end_pt[0], end_pt[1]],
                        duration_ms=duration_ms,
                    )
                entry.pop("point_count", None)
                if not entry["mid_actions"]:
                    entry.pop("mid_actions", None)
                self._schedule_after(
                    entry, f"frames/{entry['seq']:04d}_after.png", kind="mouse"
                )
            return

        if kind == "wheel":
            if self._active_wheel is None:
                seq = before_state["seq"] if before_state else self._next_seq()
                entry = {
                    "seq": seq,
                    "type": "wheel",
                    "at_ms": at,
                    "x": item["x"],
                    "y": item["y"],
                    "dx": item["dx"],
                    "dy": item["dy"],
                    "count": 1,
                    "before_frame": None,
                    "after_frame": None,
                }
                if before_state and before_state.get("ref") is not None:
                    before_state["ref"].attach(entry, "before_frame")
                self._active_wheel = entry
            else:
                entry = self._active_wheel
                entry["dx"] += item["dx"]
                entry["dy"] += item["dy"]
                entry["count"] += 1
                if self._pending_after is not None and self._pending_after.entry is entry:
                    self._pending_after.task.cancel()
                    self._pending_after = None
            self._schedule_after(
                self._active_wheel,
                f"frames/{self._active_wheel['seq']:04d}_after.png",
                kind="wheel",
            )
            return

        if kind == "key_down":
            key = item["key"]
            if key in self._held_keys:
                return
            if not self._held_keys:
                seq = before_state["seq"] if before_state else self._next_seq()
                entry = {
                    "seq": seq,
                    "type": "hold",
                    "at_ms": at,
                    "keys": [key],
                    "before_frame": None,
                    "after_frame": None,
                }
                if before_state and before_state.get("ref") is not None:
                    before_state["ref"].attach(entry, "before_frame")
                self._active_key = entry
            elif self._active_key is not None and key not in self._active_key["keys"]:
                self._active_key["keys"].append(key)
            self._held_keys.add(key)
            return

        if kind == "key_up":
            key = item["key"]
            self._held_keys.discard(key)
            if not self._held_keys and self._active_key is not None:
                entry = self._active_key
                self._active_key = None
                entry["duration_ms"] = max(0, at - entry["at_ms"])
                if len(entry["keys"]) == 1:
                    entry["type"] = "hold"
                    entry["key"] = entry["keys"][0]
                else:
                    entry["type"] = "chord"
                self._schedule_after(
                    entry, f"frames/{entry['seq']:04d}_after.png", kind="key"
                )
            return

    def checkpoint(self, label=""):
        self.append({"type": "checkpoint", "label": label})
        return len(self.events)

    async def record_checkpoint(self, label=""):
        """Record a checkpoint and immediately capture a full-resolution frame when enabled."""
        label_text = str(label or "核对画面")[:80]
        if not self.capture_frames or self._closed:
            return self.checkpoint(label_text)
        if not self._started_bundle:
            self.start()
        stamp = self.clock()
        at = round((stamp - self.started) * 1000)
        count = self.checkpoint(label_text)
        seq = self._next_seq()
        pending = await self._cancel_pending_after()
        raw = await self._grab_frame()
        rel_path = f"frames/{seq:04d}_checkpoint.png"
        ref = self._enqueue_frame(rel_path, raw)
        if pending is not None:
            if ref is not None:
                ref.attach(pending.entry, "after_frame")
                pending.entry["after_reused"] = True
            self._enqueue_event(pending.entry)
        entry = {
            "seq": seq,
            "type": "checkpoint",
            "at_ms": at,
            "label": label_text,
            "frame": None,
            "before_frame": None,
            "after_frame": None,
        }
        if ref is not None:
            ref.attach(entry, "frame")
            ref.attach(entry, "after_frame")
        self._enqueue_event(entry)
        return {"count": count, "seq": seq, "label": label_text, "frame": entry["frame"]}

    def sequence(self):
        # Fold only contiguous pairs. Chords (e.g. Shift+W) retain precise edges.
        steps = []
        i = 0
        while i < len(self.events):
            start = self.events[i]
            j = i + 1
            if start["type"] == "down":
                while j < len(self.events) and self.events[j]["type"] == "point":
                    j += 1
            end = self.events[j] if j < len(self.events) else {}
            at = start["at_ms"]
            duration = (end.get("at_ms", at) - at) / 1000
            if (
                start["type"] == "key_down"
                and end.get("type") == "key_up"
                and start["key"] == end["key"]
            ):
                step = dict(start, type="hold", seconds=duration)
            elif (
                start["type"] == "down"
                and end.get("type") == "up"
                and start["button"] == end["button"]
            ):
                a, b = (start["x"], start["y"]), (end["x"], end["y"])
                if math.dist(a, b) < 0.003 and j == i + 1:
                    step = dict(start, type="click", seconds=duration)
                else:
                    step = dict(
                        type="drag",
                        start=a,
                        end=b,
                        button=start["button"],
                        seconds=duration,
                        at_ms=at,
                    )
            else:
                step = start.copy()
                j = i
            steps.append(step)
            i = j + 1
        if not steps:
            raise ValueError("请先录制输入或标记检查点")
        return {"type": "sequence", "demo": True, "steps": steps}

    def python(self):
        lines = [
            "import asyncio",
            "from cloud_nte.game.inspection.demo_recorder import play_demo_step",
            "",
            "async def run(game):",
            "    io = game.browser.input",
            "    try:",
        ]
        elapsed = 0
        for step in self.sequence()["steps"]:
            start = step["at_ms"] / 1000
            if start > elapsed + 0.001:
                lines.append(f"        await asyncio.sleep({start - elapsed:.3f})")
            elapsed = start + step.get("seconds", 0)
            if step["type"] == "hold":
                lines.append(f"        await io.hold({step['key']!r}, {step['seconds']!r})")
            elif step["type"] in ("key_down", "key_up"):
                lines.append(f"        await io.{step['type']}({step['key']!r})")
            elif step["type"] == "relative":
                lines.append(f"        await io.move_relative({step['dx']!r}, {step['dy']!r})")
            else:
                lines.append(f"        await play_demo_step(game, {step!r})")
        return "\n".join([*lines, "    finally:", "        await io.release()", ""])

    def export(self, name):
        path = self.data_dir / "agent-skills" / "macros" / f"{safe_name(name)}.json"
        sequence = self.sequence()
        macro = {"version": 1, "name": name, **sequence}
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(macro, ensure_ascii=False, indent=2), "utf-8")
        return {"sequence": sequence, "python": self.python(), "macro": str(path)}

    async def finish(self, name=None, *, status="saved"):
        """Flush all pending frames and trace events, writing macro.json and manifest.json."""
        if status not in ("saved", "draft"):
            raise ValueError("录制状态无效")
        target_name = safe_name(name or self.name)
        if status == "saved":
            # Validate before closing so a user with 0 events can continue recording.
            sequence = self.sequence()
        else:
            sequence = self.sequence() if self.events else None

        if not self.capture_frames:
            if status == "saved":
                return self.export(target_name)
            return {"status": "draft"}

        if not self._started_bundle:
            self.start()

        self.name = target_name
        pending = await self._cancel_pending_after()
        if pending is not None:
            raw = await self._grab_frame()
            ref = self._enqueue_frame(pending.filename, raw)
            if ref is not None:
                ref.attach(pending.entry, "after_frame")
            self._enqueue_event(pending.entry)

        # Flush any unfinished gesture when interrupted mid-hold (e.g. F8 / blur / disconnect).
        for active in (self._active_mouse, self._active_key, self._active_wheel):
            if active is not None:
                active.pop("point_count", None)
                active["interrupted"] = True
                self._enqueue_event(active)
        self._active_mouse = self._active_key = self._active_wheel = None
        self._active_mid.clear()
        self._held_keys.clear()

        self._closed = True
        await self._drain_writer()

        exported = None
        macro_file = None
        agent_macro = None
        if sequence is not None and self.bundle_dir is not None:
            macro_payload = {"version": 1, "name": target_name, **sequence}
            _write_json_atomic(self.bundle_dir / "macro.json", macro_payload)
            macro_file = "macro.json"
            if status == "saved":
                exported = self.export(target_name)
                agent_macro = exported["macro"]

        self.status = status
        manifest = self._manifest_dict(
            status=status, macro_file=macro_file, agent_macro=agent_macro
        )
        if self.manifest_path is not None:
            _write_json_atomic(self.manifest_path, manifest)

        bundle_info = {
            **self.summary(),
            "status": status,
            "macro_file": str(self.bundle_dir / macro_file) if (self.bundle_dir and macro_file) else None,
        }
        if exported is not None:
            return {**exported, "bundle": bundle_info}
        return {"bundle": bundle_info}

    async def _drain_writer(self):
        if self._write_queue is None or self._writer_task is None:
            return
        try:
            await asyncio.wait_for(self._write_queue.join(), timeout=10.0)
        except TimeoutError:
            pass
        if not self._writer_task.done():
            try:
                self._write_queue.put_nowait(None)
            except asyncio.QueueFull:
                self._writer_task.cancel()
            try:
                await asyncio.wait_for(self._writer_task, timeout=5.0)
            except (TimeoutError, asyncio.CancelledError):
                self._writer_task.cancel()
                await asyncio.gather(self._writer_task, return_exceptions=True)

    async def close(self):
        self._closed = True
        await self._cancel_pending_after()
        await self._drain_writer()


async def play_demo_step(game, step):
    kind = step["type"]
    io = game.browser.input
    if kind not in DEMO_TYPES:
        raise ValueError("示范中有未知动作")
    if kind == "checkpoint":
        game.ctx.log(f"示范检查点 · {step['label']}")
        await game.capture_evidence(f"demo_{time.time_ns()}", fresh=True)
        return
    duration = float(step.get("seconds", 0))
    if not 0 <= duration <= 3600:
        raise ValueError("示范时长越界")
    if kind == "hold":
        return await io.hold(step["key"], duration)
    if kind == "key_down":
        return await io.key_down(step["key"])
    if kind == "key_up":
        return await io.key_up(step["key"])
    if kind == "relative":
        return await io.move_relative(step["dx"], step["dy"])
    page = game.browser.page
    bounds = await page.locator("#gameVideo video").first.bounding_box(timeout=1500)
    if not bounds:
        raise ValueError("游戏画面不可用")

    async def move(x, y):
        if not 0 <= x <= 1 or not 0 <= y <= 1:
            raise ValueError("鼠标位置超出游戏画面")
        await page.mouse.move(
            bounds["x"] + x * (bounds["width"] - 1), bounds["y"] + y * (bounds["height"] - 1)
        )

    if kind == "drag":
        await move(*step["start"])
    else:
        await move(step["x"], step["y"])
    if kind == "wheel":
        return await page.mouse.wheel(step["dx"], step["dy"])
    if kind == "point":
        return
    button = step["button"]
    if kind == "up":
        return await page.mouse.up(button=button)
    await page.mouse.down(button=button)
    if kind == "down":
        return
    try:
        if kind == "drag":
            ticks = max(1, min(120, round(duration * 30)))
            for i in range(1, ticks + 1):
                await asyncio.sleep(duration / ticks)
                await move(*(a + (b - a) * i / ticks for a, b in zip(step["start"], step["end"])))
        else:
            await asyncio.sleep(duration)
    finally:
        await page.mouse.up(button=button)


async def replay_demo(game, steps):
    if not 1 <= len(steps) <= MAX_EVENTS:
        raise ValueError("示范步骤数量越界")
    origin = time.monotonic()
    try:
        for step in steps:
            at = step["at_ms"] / 1000
            if not 0 <= at <= 3600:
                raise ValueError("示范时间戳越界")
            await asyncio.sleep(max(0, origin + at - time.monotonic()))
            await play_demo_step(game, step)
    finally:
        await game.browser.input.release()
