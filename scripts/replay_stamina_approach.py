"""Replay one timestamped approach in both controllers without opening a browser."""

import argparse
import asyncio
import json
import subprocess
import sys
import time
from pathlib import Path
from types import ModuleType, SimpleNamespace

from cloud_nte.core.config import Settings
from cloud_nte.game.common.visual import GameFrame, VisualGame
from cloud_nte.game.modules.stamina import treasure
from cloud_nte.game.modules.stamina.reward_navigation import approach_treasure
from cloud_nte.runtime.browser import TaskError
from cloud_nte.runtime.vision import Vision


class ReplayExhausted(Exception):
    pass


class Replay:
    texts = VisualGame.texts
    find = VisualGame.find

    def __init__(self, frames, vision):
        self.frames = frames
        self.vision = vision
        self.current = None
        self.index = -1
        self.events = []
        self.ocr = 0
        self.last_video = None
        self.browser = SimpleNamespace(input=self, frames=SimpleNamespace(last_latency_ms=0))
        self.ctx = SimpleNamespace(emit=self.metric)
        self.started = time.monotonic()

    def metric(self, event):
        self.ocr += int("ocr_ms" in event.get("details", {}))

    async def frame(self, fresh=False):
        if fresh or self.current is None:
            if self.index + 1 == len(self.frames):
                raise ReplayExhausted("录制帧耗尽")
            self.index += 1
            offset, source = self.frames[self.index]
            await asyncio.sleep(max(0, self.started + offset - time.monotonic()))
            source.captured_at = time.monotonic()
            self.current = source
            self.last_video = (offset, self.index)
        return self.current

    async def checkpoint(self):
        pass

    def record(self, kind, value=None):
        self.events.append((kind, self.index, time.monotonic() - self.started, value))

    async def key_down(self, key):
        self.record("down", key)

    async def key_up(self, key):
        self.record("up", key)

    async def move_relative(self, dx, dy):
        self.record("turn", dx)

    async def capture_evidence(self, name):
        self.record(name)


async def compare(folder):
    vision = Vision(Settings().runtime_dir)
    trace = json.loads((folder / "trace.json").read_text())
    relocated = {
        "cloud_nte.browser": "cloud_nte.runtime.browser",
        "cloud_nte.game.latency": "cloud_nte.game.common.latency",
        "cloud_nte.game.movement": "cloud_nte.game.common.movement",
        "cloud_nte.game.treasure": "replay_baseline_treasure",
        "cloud_nte.game.visual": "cloud_nte.game.common.visual",
    }
    def baseline_source(file):
        source = subprocess.check_output(
            ["git", "show", f"d32e85e:src/cloud_nte/game/{file}.py"], encoding="utf-8",
        )
        for before, after in relocated.items():
            source = source.replace(f"from {before} import", f"from {after} import")
        return compile(source, f"baseline_{file}.py", "exec")

    legacy_treasure = ModuleType("replay_baseline_treasure")
    legacy_treasure.__file__ = treasure.__file__
    sys.modules[legacy_treasure.__name__] = legacy_treasure
    try:
        exec(baseline_source("treasure"), vars(legacy_treasure))
        namespace = {}
        exec(baseline_source("targets"), namespace)
    finally:
        sys.modules.pop(legacy_treasure.__name__, None)
    results = {}
    for name, controller in [("baseline", namespace["approach_treasure"]), ("current", approach_treasure)]:
        frames = []
        first = trace["frames"][0]["at"]
        for record in trace["frames"]:
            data = (folder / record["file"]).read_bytes()
            pixels = vision.decode(data)
            height, width = pixels.shape[:2]
            frames.append((record["at"]-first, GameFrame(pixels, data, width, height, record["at"])))
        game = Replay(frames, vision)
        try:
            interaction = await controller(game)
            outcome = interaction.text
        except (ReplayExhausted, TaskError) as error:
            outcome = getattr(error, "code", str(error))
        events = game.events
        released = [e for e in events if e[0] == "up" and e[3] == "w"]
        pressed = [e for e in events if e[0] == "down" and e[3] == "w"]
        results[name] = {
            "last_frame": game.index, "outcome": outcome, "w_down": len(pressed),
            "w_up": len(released), "w_interrupted_seconds": round(sum(
                on[2]-off[2] for off, on in zip(released, pressed[1:])
            ), 3), "ocr_calls": game.ocr, "events": events,
            "turns": sum(e[0] == "turn" for e in events),
            "performance": getattr(game, "treasure_navigation_performance", None),
        }
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    args = parser.parse_args()
    print(json.dumps(asyncio.run(compare(args.folder)), ensure_ascii=False, indent=2))
