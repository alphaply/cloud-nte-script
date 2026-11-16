"""Explicit developer actions, reloadable without replacing the browser owner."""

import hashlib
import os
import time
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


async def capture_stability(game, command):
    """Measure every animation frame around captures without changing the page."""
    count = int(command.get("samples", 8))
    if not 1 <= count <= 20:
        raise ValueError("Capture stability samples must be between 1 and 20")
    page = game.browser.page
    await page.evaluate("""() => {
        const v=document.querySelector('#gameVideo video,#gameVideo canvas');
        if(!v) throw Error('No game surface');
        const read=()=>{const r=v.getBoundingClientRect();return {
            width:innerWidth,height:innerHeight,dpr:devicePixelRatio,
            scale:visualViewport.scale,x:scrollX,y:scrollY,
            video:{x:r.x,y:r.y,width:r.width,height:r.height}};};
        const first=read(), s=window.__cloudNteGeometryProbe={
            first,last:first,changes:[],frames:0,callback:0};
        const tick=()=>{const next=read();s.frames++;
            if(JSON.stringify(next)!==JSON.stringify(s.last)){
                if(s.changes.length<100)s.changes.push(next);s.last=next;}
            s.callback=requestAnimationFrame(tick);};
        tick();
    }""")
    timings, sizes = [], []
    try:
        for _ in range(count):
            for game_only in (True, False):
                started = time.perf_counter()
                data = await game.browser.frames.capture(game_only=game_only)
                pixels = game.vision.decode(data)
                sizes.append([pixels.shape[1], pixels.shape[0]])
                timings.append(round((time.perf_counter() - started) * 1000, 2))
        observed = await page.evaluate("""() => {
            const s=window.__cloudNteGeometryProbe;
            return {before:s.first,after:s.last,changes:s.changes,observed_frames:s.frames};
        }""")
        return {
            "headless": game.browser.headless,
            "geometry_stable": not observed["changes"],
            "capture_count": len(timings),
            "capture_ms": timings,
            "image_sizes": sizes,
            **observed,
        }
    finally:
        await page.evaluate("""() => {
            const s=window.__cloudNteGeometryProbe;
            if(s)cancelAnimationFrame(s.callback);delete window.__cloudNteGeometryProbe;
        }""")


async def courier(game, command):
    from dataclasses import asdict
    from importlib import import_module, reload

    reload(import_module("cloud_nte.game.leisure"))
    module = reload(import_module("cloud_nte.game.courier"))
    if command.get("open_only"):
        await module.open_leisure(game, "同城派送")
        await module.require_orders(game)
        return {"courier_panel": True}
    return asdict(await module.courier(game))


async def pearl_entry(game, command):
    from importlib import import_module, reload

    module = reload(import_module("cloud_nte.game.leisure"))
    await module.open_leisure(game, "即刻落槌")
    return {"entry_opened": True}


async def pearls(game, command):
    from dataclasses import asdict
    from importlib import import_module, reload

    reload(import_module("cloud_nte.game.leisure"))
    module = reload(import_module("cloud_nte.game.pearls"))
    return asdict(await module.pearls(game))


async def hunter_claim(game, command):
    from importlib import import_module, reload

    from cloud_nte.game.budget import StaminaLedger

    if command.get("target") != "音霸魔王":
        raise ValueError("This measured claim currently requires 音霸魔王")
    module = reload(import_module("cloud_nte.game.hunter_rewards"))
    return await module.claim_reward(
        game,
        {"target_name": command["target"], "reward_cost": 60},
        StaminaLedger(60, 0),
        dialog_open=command.get("dialog_open") is True,
    )


async def hunter_round(game, command):
    """Run a prepared fight and submit its drop immediately, without a dev pause."""
    import asyncio
    from importlib import import_module, reload

    from cloud_nte.browser import TaskError
    from cloud_nte.game.budget import StaminaLedger
    from cloud_nte.game.recovery import teleport_nearby_tower
    from cloud_nte.routine import CombatConfig, FarmTarget

    rewards = reload(import_module("cloud_nte.game.hunter_rewards"))
    combat = reload(import_module("cloud_nte.game.hunter_combat"))
    ledger = StaminaLedger(60, 0)
    result = None
    try:
        result = await combat.combat_probe(
            game,
            FarmTarget.model_validate(command["target"]),
            CombatConfig.model_validate(command.get("config", {})),
            open_reward=True,
            ledger=ledger,
        )
        receipt = await rewards.claim_reward(game, result["entry"], ledger, dialog_open=True)
        return {**result, **receipt}
    except TaskError as error:
        # The diagnostic must not leave a character beside an expired drop.
        # This is retreat only; it never replays combat or the claim.
        await game.browser.input.release()
        try:
            async with asyncio.timeout(60):
                await teleport_nearby_tower(game)
        except (TaskError, TimeoutError) as retreat_error:
            raise TaskError(
                "inspection_retreat_unconfirmed",
                "未确认安全撤离，结束诊断",
                details={"original_code": error.code, "retreat": str(retreat_error)},
            ) from error
        raise


HANDLERS = {
    "hunter_round": hunter_round,
    "hunter_claim": hunter_claim,
    "session_status": session_status,
    "capture_stability": capture_stability,
    "courier": courier,
    "pearl_entry": pearl_entry,
    "pearls": pearls,
}


async def dispatch(game, command):
    handler = HANDLERS.get(command.get("name"))
    if handler is None:
        raise ValueError("Unknown inspection action")
    return await handler(game, command)
