"""Save the inspection viewer's game-only JPEG stream as seekable local MP4 segments."""

import argparse
import json
import time
from datetime import datetime
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import urlopen

import cv2
import numpy as np


def record(url, directory, fps=12, *, stages=False, seconds=None):
    directory.mkdir(parents=True, exist_ok=True)
    sequence = 0
    writer = None
    previous = None
    last_contact = time.monotonic()
    deadline = None if seconds is None else last_contact + seconds
    phase = segment_phase = "取车"
    pending = path = None
    cursor = None
    poll_at = 0.
    try:
        while deadline is None or time.monotonic() < deadline:
            if stages and time.monotonic() >= poll_at:
                poll_at = time.monotonic() + .4
                try:
                    with urlopen(f"{url.rstrip('/')}/events.json", timeout=2) as events:
                        entries = json.load(events)
                except (OSError, ValueError):
                    entries = []
                for event in entries:
                    if cursor is None or event["id"] <= cursor:
                        continue
                    message = event["message"]
                    if "v2 准备阶段" in message:
                        phase = "取车"
                    elif "驾驶位已确认，起步选择" in message:
                        phase = "入座到岔口"
                    elif "切换营内低速巡线" in message:
                        phase = "营内巡场"
                    if "巡场 " in message or phase != (segment_phase if writer else phase):
                        with (directory / "阶段时间.jsonl").open("a", encoding="utf-8") as out:
                            print(json.dumps(event, ensure_ascii=False), file=out)
                    if deadline is None and any(mark in message for mark in (
                        "保留驾驶现场", "进营失败", "南门进场未完成", "营内巡场未完成", "进营起步失败",
                        "取车未完成", "巡场结束，已停车", "最后一个巡点已停车",
                    )):
                        return
                if entries:
                    cursor = max(event["id"] for event in entries)
                if writer and phase != segment_phase:
                    writer.release()
                    pending.replace(path)
                    writer = None
            try:
                with urlopen(f"{url.rstrip('/')}/frame.jpg?after={sequence}", timeout=5) as response:
                    last_contact = time.monotonic()
                    if response.status == 204:
                        continue
                    sequence = int(response.headers["X-Frame-Id"])
                    frame = cv2.imdecode(np.frombuffer(response.read(), np.uint8), cv2.IMREAD_COLOR)
            except OSError as error:
                if isinstance(error, HTTPError) and error.code in (403, 404):
                    break
                if time.monotonic() - last_contact > 30:
                    break
                time.sleep(.5)
                continue
            if frame is None:
                continue
            now = time.monotonic()
            if writer is None:
                segment_phase = phase
                path = directory / (datetime.now().strftime("%Y%m%d-%H%M%S-%f") + (f"-{phase}" if stages else "") + ".mp4")
                pending = path.with_suffix(".partial.mp4")
                writer = cv2.VideoWriter(str(pending), cv2.VideoWriter_fourcc(*"mp4v"), fps,
                                         (frame.shape[1], frame.shape[0]))
                if not writer.isOpened():
                    raise RuntimeError("无法打开 MP4 编码器")
                start, count = now, 0
            due = int((now - start) * fps) + 1
            while count < due - 1:
                writer.write(previous)
                count += 1
            if count < due:
                writer.write(frame)
                count += 1
            previous = frame
            if not stages and count >= fps * 60:
                writer.release()
                writer = None
                pending.replace(path)
    finally:
        if writer is not None and writer.isOpened():
            writer.release()
            pending.replace(path)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url")
    parser.add_argument("directory", type=Path)
    parser.add_argument("--stages", action="store_true")
    parser.add_argument("--seconds", type=int, help="最长录制秒数")
    args = parser.parse_args()
    if args.seconds is not None and args.seconds <= 0:
        parser.error("--seconds 需要大于 0")
    record(args.url, args.directory, stages=args.stages, seconds=args.seconds)
