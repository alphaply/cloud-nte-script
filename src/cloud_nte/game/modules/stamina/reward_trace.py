"""Keep a few already captured reward frames until this claim succeeds or fails."""

from contextlib import asynccontextmanager
from time import time_ns

from cloud_nte.game.common.visual import GameFrame
from cloud_nte.runtime.browser import TaskError


def remember(game, phase, frame=None):
    frames = getattr(game, "reward_trace", None)
    frame = frame or getattr(game, "current", None)
    if frames is None or not getattr(frame, "data", None):
        return
    # One compressed frame per phase; keep the first view and refresh the others.
    if phase != "start" or phase not in frames:
        frames[phase] = GameFrame(None, frame.data, frame.width, frame.height, frame.captured_at)


@asynccontextmanager
async def trace_claim(game):
    frames = {}
    game.reward_trace = frames
    try:
        yield
    except TaskError as error:
        remember(game, "last")
        stamp = time_ns()
        shots = []
        for phase, frame in sorted(frames.items(), key=lambda entry: entry[1].captured_at):
            if shots and frame.captured_at == shots[-1]["at"]:
                continue
            try:
                name = await game.capture_evidence(f"reward_{stamp}_{phase}", frame=frame, required=True)
            except OSError:
                continue
            if name:
                shots.append({"phase": phase, "at": frame.captured_at, "file": name})
        if shots:
            error.details["reward_trace"] = shots
            error.details.update(screenshot=shots[-1]["file"], screenshot_source="before_domain_exit")
        raise
    finally:
        game.reward_trace = None
