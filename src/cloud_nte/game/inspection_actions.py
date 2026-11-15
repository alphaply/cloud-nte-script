"""Explicit developer actions, reloadable without replacing the browser owner."""

import hashlib
import os
from pathlib import Path


def preflight_reload(root=None):
    """Reject incomplete edits before replacing modules or disarming parking.

    Compile only: never execute partially saved source during this check. The
    digest identifies the checked source, not a promise of atomic Python reload.
    """
    root = Path(root) if root else Path(__file__).parent.parent
    digest = hashlib.sha256()
    files = sorted(root.rglob("*.py"))
    for path in files:
        source = path.read_bytes()
        compile(source, str(path), "exec")
        digest.update(path.relative_to(root).as_posix().encode())
        digest.update(b"\0")
        digest.update(source)
    return {"source_revision": digest.hexdigest()[:16], "source_files": len(files)}


async def session_status(game, command):
    """Read transport counters without screenshots, OCR, or game input."""
    video = await game.browser.page.evaluate("""() => {
        const v = document.querySelector('#gameVideo video');
        const q = v?.getVideoPlaybackQuality?.();
        return {video_present: !!v, ready_state: v?.readyState ?? null,
          media_time: v?.currentTime ?? null, frames: q?.totalVideoFrames ?? null,
          dropped_frames: q?.droppedVideoFrames ?? null,
          width: v?.videoWidth ?? null, height: v?.videoHeight ?? null};
    }""")
    return {"owner_pid": os.getpid(), "browser_reused": True, "video": video}


HANDLERS = {"session_status": session_status}


async def dispatch(game, command):
    handler = HANDLERS.get(command.get("name"))
    if handler is None:
        raise ValueError("Unknown inspection action")
    return await handler(game, command)
