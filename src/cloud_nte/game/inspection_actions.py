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


async def latest_frame_preview(game):
    """Copy existing full captures only; this is not a live combat video feed."""
    import asyncio
    import json

    last_frame = None
    while True:
        frame = game.current
        output = game.ctx.artifact_dir
        if frame and output:
            if frame.captured_at != last_frame:
                await asyncio.to_thread((output / "acceptance_live.png").write_bytes, frame.data)
                last_frame = frame.captured_at
            (output / "acceptance_live.json").write_text(
                json.dumps(
                    {
                        "run_id": game.ctx.run_id,
                        "last_full_frame_age_seconds": round(
                            time.monotonic() - frame.captured_at, 2
                        ),
                        "continuous_video": False,
                    }
                ),
                encoding="utf-8",
            )
        await asyncio.sleep(2)


async def acceptance_probe(game, command):
    import asyncio
    import json
    from importlib import import_module, reload

    module = reload(import_module("cloud_nte.game.acceptance_probe"))
    previous_id = game.ctx.run_id
    category = command.get("target", {}).get("category", "unknown")
    run_id = f"acceptance_{category}_{time.time_ns()}"
    game.ctx.run_id = run_id

    watching = asyncio.create_task(latest_frame_preview(game))
    result = None
    try:
        result = await module.run(game, command)
        return result
    except Exception as error:
        result = {
            "code": getattr(error, "code", type(error).__name__),
            "details": getattr(error, "details", {}),
        }
        raise
    finally:
        watching.cancel()
        await asyncio.gather(watching, return_exceptions=True)
        if game.ctx.artifact_dir and result is not None:
            (game.ctx.artifact_dir / f"{run_id}.json").write_text(
                json.dumps(result, ensure_ascii=False, default=str), encoding="utf-8"
            )
        game.ctx.run_id = previous_id


async def owner_staff(game, command):
    from importlib import import_module, reload

    reload(import_module("cloud_nte.game.fountain"))
    reload(import_module("cloud_nte.game.city_party"))
    reload(import_module("cloud_nte.game.city_staff_ui"))
    module = reload(import_module("cloud_nte.game.city"))
    await module.open_owner_selection(game)
    await module.select_owner_stage(game)
    names = await module.require_afk_staff(game)
    await game.capture_evidence("owner_staff_verified")
    return {"staff": names, "business_started": False, "vitality_spent": 0}


async def owner_door_probe(game, command):
    from importlib import import_module, reload

    reload(import_module("cloud_nte.game.fountain"))
    module = reload(import_module("cloud_nte.game.city"))
    await module.navigate_owner_cafe(game, stop_at_door=True)
    return {"door_approach_only": True, "business_started": False, "vitality_spent": 0}


async def reward_probe(game, command):
    """Resume only an already-cleared instance; open, but never submit, its reward."""
    import asyncio

    from cloud_nte.game.targets import approach_treasure

    watching = asyncio.create_task(latest_frame_preview(game))
    try:
        await game.browser.input.release()
        await game.wait_text(
            ["挑战成功", "挑战完成"], (0.2, 0.1, 0.6, 0.55), contains=True, timeout=5
        )
        started = time.monotonic()
        await approach_treasure(game)
        await game.press("f", settle=0.4)
        await game.wait_text("领取奖励", (0.3, 0.28, 0.4, 0.14))
        await game.wait_text("本性像素", (0.2, 0.4, 0.6, 0.2), contains=True)
        evidence = await game.capture_evidence("acceptance_reward_resumed")
        return {
            "diagnostic_only": True,
            "claim_submitted": False,
            "reward_verified": False,
            "reward_dialog_verified": True,
            "reward_dialog_seconds": round(time.monotonic() - started, 2),
            "reward_navigation": getattr(game, "treasure_navigation_performance", None),
            "reward_evidence": evidence,
        }
    finally:
        watching.cancel()
        await asyncio.gather(watching, return_exceptions=True)

        await game.browser.input.release()


async def domain_catalog(game, command):
    from cloud_nte.routine import CATEGORY_LABELS

    category = command["category"]
    if category not in {"arc", "ability", "console"}:
        raise ValueError("Only material guides are supported")
    await game.guide("domains")
    await game.click_text(CATEGORY_LABELS[category], (0.1, 0.11, 0.88, 0.09))
    await game.scroll(-1500, x=0.88, y=0.64, settle=1)
    hits = await game.texts((0.415, 0.25, 0.19, 0.54), fresh=True)
    return {"category": category, "visible_labels": [h.text for h in hits if h.score >= 0.85]}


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
    "owner_door_probe": owner_door_probe,
    "reward_probe": reward_probe,
    "owner_staff": owner_staff,
    "domain_catalog": domain_catalog,
    "acceptance_probe": acceptance_probe,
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
