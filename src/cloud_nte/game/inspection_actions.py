"""Explicit developer actions, reloadable without replacing the browser owner."""

import asyncio
import hashlib
import json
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


async def leisure_entry(game, command):
    from cloud_nte.game.leisure import open_leisure

    name = command.get("entry")
    if name not in {"魔女之家", "粉爪大劫案", "店长特供"}:
        raise ValueError("Unsupported leisure entry")
    await open_leisure(game, name)
    return {"entry": name, "opened": True}


async def owner_benchmark(game, command):
    from importlib import import_module, reload

    for name in ("movement", "fountain", "city_party", "city_staff_ui", "city_performance"):
        reload(import_module("cloud_nte.game." + name))
    city = reload(import_module("cloud_nte.game.city"))
    game.owner_prefer_fast_team = not command.get("keep_verified_team", False)
    await city.open_owner_selection(game)
    before = await city.read_vitality(game)
    if before != 0:
        return {"probe_skipped": True, "reason": "只允许零活力营业测试"}
    # Configure staff once, as production reuses its verified selection. Include
    # stage selection and per-round checks in the repeated-cycle measurement.
    await city.select_owner_stage(game)
    await city.require_afk_staff(game)
    cycle_started = time.monotonic()
    await city.select_owner_stage(game)
    result = await city.owner_round(game, 0, minimum_stars=3, cycle_started=cycle_started)
    from cloud_nte.game.city_performance import estimate_700

    return {"round": result, "estimate_700": estimate_700([result])}


async def witch(game, command):
    from dataclasses import asdict
    from importlib import import_module, reload

    from cloud_nte.routine import RoutineConfig

    module = reload(import_module("cloud_nte.game.witch"))
    if command.get("open_only"):
        await module.open_witch(game, force_route=command.get("force_route", False))
        counts = await module.read_counts(game)
        await game.press("Escape")
        await game.wait_map()
        return {"route_verified": True, "counts": counts, "claim_submitted": False}
    return asdict(await module.witch(game, RoutineConfig()))


async def party_probe(game, command):
    from importlib import import_module, reload
    from time import monotonic

    module = reload(import_module("cloud_nte.game.party"))
    await game.ensure_map()
    started = monotonic()
    if command.get("prepare_daily"):
        from cloud_nte.game.automatic_combat import prepare
        from cloud_nte.routine import RoutineConfig

        config = RoutineConfig(combat_team_slot=command.get("slot"))
        await prepare(game, config.combat, team_slot=config.combat_team_slot)
        prepared = monotonic()
        await prepare(game, config.combat, team_slot=config.combat_team_slot)
        return {"active_slot": game.ctx.combat_party_slot, "members": game.ctx.combat_party,
                "prepare_seconds": round(prepared-started, 2),
                "reuse_seconds": round(monotonic()-prepared, 3)}
    await module.open_party(game)
    try:
        original = await module.read_party(game, require_active=True)
        target = await module.inspect_preset(game, int(command.get("slot", 1)))
    finally:
        if await module.wait_panel(game, reuse=True, timeout=.3):
            await module.close_party(game)
    return {"original": original, "target": target, "activated": False,
            "preview_seconds": round(monotonic()-started, 2)}


async def heist_probe(game, command):
    """Allow a bounded developer action to be cancelled while preserving cleanup."""
    from cloud_nte.browser import TaskError

    stop_file = game.ctx.artifact_dir / "stop-action"
    stop_file.unlink(missing_ok=True)
    operation = asyncio.create_task(_heist_probe(game, command))
    try:
        while not operation.done():
            if stop_file.exists():
                stop_file.unlink()
                operation.cancel()
                try:
                    await operation
                except asyncio.CancelledError:
                    raise TaskError("heist_inspection_stopped", "已停止粉爪诊断并完成退出恢复") from None
            await asyncio.sleep(.2)
        return await operation
    finally:
        if not operation.done():
            operation.cancel()
            await asyncio.gather(operation, return_exceptions=True)


async def _heist_probe(game, command):
    """Use the same durable journal as workers while this helper owns the data lock."""
    from dataclasses import asdict
    from importlib import import_module, reload

    from sqlalchemy import select

    from cloud_nte.db import make_database
    from cloud_nte.models import Account, AccountAutomation
    from cloud_nte.routine import RoutineConfig

    data_dir = game.ctx.artifact_dir.parent
    engine, sessions = make_database(f"sqlite:///{(data_dir / 'cloud-nte.db').as_posix()}")
    with sessions() as db:
        account = db.scalar(select(Account).where(Account.expected_uid == game.ctx.expected_uid))
        if account is None:
            raise ValueError("Inspection account not found")
        account_id = account.id
        saved_heist = (account.routine_config or {}).get("heist", {})
        row = db.get(AccountAutomation, account_id)
        game.ctx.account_state = {**(game.ctx.account_state or {}),
                                  "party_recovery": row.recovery if row else {},
                                  "heist_camera": row.heist_camera if row else {}}

    async def persist(kind, identity, details):
        if kind not in {"party_recovery", "heist_camera"}:
            raise ValueError("Unsupported inspection state")
        with sessions.begin() as db:
            row = db.get(AccountAutomation, account_id)
            if row is None:
                row = AccountAutomation(account_id=account_id)
                db.add(row)
            if kind == "party_recovery":
                row.recovery = details
            else:
                row.heist_camera = details

    old_persist = game.ctx.persist_state
    game.ctx.persist_state = persist
    trace, trace_started = [], time.monotonic()

    def checkpoint(label, adapter):
        frame = game.current
        if len(trace) < 1024:
            # Reuse the already captured video ROI. A second full screenshot
            # here delays the actual key-down past a short laser window.
            gate_tile = (adapter.frames.last_data if label.startswith(("laser_", "patrol_"))
                         and "gate" in adapter.frames.layout else None)
            captured_at = adapter.frames.last_captured_at if gate_tile else (frame.captured_at if frame else None)
            trace.append(({"event": label, "seconds": round(time.monotonic()-trace_started, 3),
                           "frame_age": round(time.monotonic()-captured_at, 3) if captured_at is not None else None,
                           "slot": adapter.active_slot, "held": sorted(adapter.held),
                           "segment": adapter.segment,
                           "image_kind": "gate" if gate_tile else "metadata_only"}, gate_tile))

    async def scene_checkpoint(label, adapter):
        async with asyncio.timeout(2):
            frame = await game.frame(fresh=True)
        trace.append(({"event": label, "seconds": round(time.monotonic()-trace_started, 3),
                       "slot": adapter.active_slot, "held": sorted(adapter.held),
                       "image_kind": "scene"}, frame.data))

    def save_trace():
        if not trace:
            return
        folder = game.ctx.artifact_dir / f"heist-trace-{time.time_ns()}"
        folder.mkdir()
        records = []
        for index, (metadata, data) in enumerate(trace):
            name = f"{index:03}.png" if data else None
            if data:
                (folder / name).write_bytes(data)
            records.append(json.dumps({**metadata, "image": name}, ensure_ascii=False))
        (folder / "events.jsonl").write_text("\n".join(records)+"\n", encoding="utf-8")
    # Live viewing uses inspection_viewer. The old heist_live.png could retain
    # a party-menu frame throughout a route whose HUD reads have no image data.
    try:
        reload(import_module("cloud_nte.game.combat_capture"))
        reload(import_module("cloud_nte.game.heist_combat"))
        reload(import_module("cloud_nte.game.heist_survival"))
        reload(import_module("cloud_nte.game.heist_laser"))
        reload(import_module("cloud_nte.game.heist_adapter"))
        reload(import_module("cloud_nte.game.heist_diagnostics"))
        reload(import_module("cloud_nte.game.fountain"))
        reload(import_module("cloud_nte.game.heist_settings"))
        reload(import_module("cloud_nte.game.heist_routes.base"))
        reload(import_module("cloud_nte.game.heist_routes.HeistPathA"))
        reload(import_module("cloud_nte.game.heist_routes.HeistPathB"))
        reload(import_module("cloud_nte.game.heist_routes.HeistPathC"))
        stages = reload(import_module("cloud_nte.game.heist_stages"))
        session = reload(import_module("cloud_nte.game.heist_session"))
        party = reload(import_module("cloud_nte.game.party"))
        module = reload(import_module("cloud_nte.game.heist"))
        config = RoutineConfig.model_validate({"heist": command.get("config", saved_heist)})
        if command.get("scene_probe"):
            return await session.scene_probe(game, command)
        if command.get("resume_floor"):
            state = getattr(game.ctx, "heist_diagnostic_pause", None)
            floor = command["resume_floor"]
            if not state or state["floor"] != floor or state["anchor"] != f"elevator{floor}":
                raise ValueError("Continuation requires a retained elevator arrival")
            roles = state["roles"]
            adapter = None
            try:
                await session.resume(game)
                async with module.BrowserRoute(game, roles, on_checkpoint=checkpoint,
                        on_scene=scene_checkpoint if command.get("scene_checkpoints") else None) as adapter:
                    adapter.floor = floor
                    async with asyncio.timeout(12*60):
                        result = await stages.run_staged_route(adapter, roles,
                            start_floor=floor, stop_after=command.get("stop_after", "extraction"))
                result["round_completed"] = False
                if result["extraction_panel"]:
                    result["rewards"] = await module.extract(game)
                    result["round_completed"] = True
                elif command.get("retain_scene"):
                    result["paused_heist"] = await session.retain(
                        game, roles, adapter.floor, anchor=result["stopped_after"])
                return result
            except Exception as error:
                await module.record_failure(game, error, label="heist_resumed_failed", phase="route")
                if (command.get("retain_scene") and adapter is not None
                        and await session.retain(game, roles, adapter.floor)):
                    return {"paused_heist": True, "round_completed": False, "code": getattr(error, "code", "route_error")}
                raise
            finally:
                if not getattr(game.ctx, "heist_diagnostic_pause", None):
                    await module.retreat_if_inside(game)
                    await party.finish_restore(game)
        if command.get("entry_route_only") or command.get("entry_route_first"):
            try:
                await module.approach_entry(game, force_teleport=True)
            finally:
                await game.capture_evidence("heist_fixed_entry_endpoint")
            if command.get("entry_route_only"):
                return {"entry_reached": True, "movement": "fixed", "round_started": False}
        if command.get("camera_only"):
            values = await module.verify_camera(game, phase=command.get("phase", "inspection"),
                                                require=False, force=True)
            return {"camera": values, "modified": False}
        if command.get("restore_only"):
            game.ctx.heist_diagnostic_pause = None
            await party.finish_restore(game)
            return {"restored": True}
        if command.get("preflight_only"):
            async with party.temporary_party(game, config.heist, module.validate_roles) as roles:
                await game.capture_evidence("heist_party_active")
            if command.get("save_config"):
                with sessions.begin() as db:
                    account = db.get(Account, account_id)
                    account.routine_config = {**(account.routine_config or {}),
                                              "heist": config.heist.model_dump()}
            return {"roles": roles, "original_party_restored": config.heist.restore_party,
                    "party_kept": not config.heist.restore_party}
        if command.get("open_only"):
            await module.open_entry_panel(game, teleport=not command.get("nearby_only", False))
            await game.capture_evidence("heist_entry_panel")
            return {"entry_opened": True, "round_started": False}
        if command.get("lobby_only") or command.get("stop_after"):
            stop_after = command.get("stop_after", "elevator1")
            if stop_after not in stages.STAGES:
                raise ValueError(f"Unknown heist stage: {stop_after}")
            await module.verify_camera(game, enabled=config.heist.check_camera)
            async with party.temporary_party(game, config.heist, module.validate_roles) as roles:
                if command.get("use_revive_items") is False:
                    roles = {**roles, "use_revive_items": False}
                if command.get("heal_before"):
                    from cloud_nte.game.combat_hud import observe
                    from cloud_nte.game.recovery import teleport_nearby_tower

                    await game.press(str(roles["avoider"]), settle=.5)
                    await teleport_nearby_tower(game)
                    healthy = 0
                    for _ in range(12):
                        hud = await observe(game)
                        healthy = healthy+1 if (hud.active_slot == roles["avoider"] and
                            hud.health_ratio is not None and hud.health_ratio >= .9) else 0
                        if healthy >= 2:
                            break
                        await asyncio.sleep(.5)
                    else:
                        from cloud_nte.browser import TaskError
                        raise TaskError("heist_healing_unconfirmed", "未确认避战角色恢复生命，停止诊断")
                    await game.capture_evidence("heist_healed")
                phase = "entry"
                try:
                    await module.enter_round(game, roles=roles)
                    phase = "route"
                    trace_started = time.monotonic()
                    async with module.BrowserRoute(game, roles, on_checkpoint=checkpoint,
                            on_scene=scene_checkpoint if command.get("scene_checkpoints") else None) as adapter:
                        async with asyncio.timeout(12*60):
                            result = await stages.run_staged_route(adapter, roles, stop_after=stop_after)
                    result["round_completed"] = False
                    if result["extraction_panel"]:
                        phase = "extraction"
                        result["rewards"] = await module.extract(game)
                        result["round_completed"] = True
                        result["stages"].append({"stage": "extraction", "verified": True})
                    await game.capture_evidence(f"heist_stage_{stop_after}")
                    if command.get("interactive_scene") and not result["round_completed"]:
                        result = await session.drive_scene(game, roles, adapter.floor,
                            on_checkpoint=checkpoint, on_scene=scene_checkpoint)
                    elif command.get("retain_scene") and not result["round_completed"]:
                        result["paused_heist"] = await session.retain(
                            game, roles, adapter.floor, anchor=stop_after)
                except Exception as error:
                    await module.record_failure(game, error, label=f"heist_stage_{stop_after}_failed", phase=phase)
                    if (command.get("retain_scene") and phase == "route"
                            and await session.retain(game, roles, adapter.floor)):
                        result = {"paused_heist": True, "code": getattr(error, "code", "route_error"),
                                  "round_completed": False, "floor": adapter.floor}
                    else:
                        raise
                finally:
                    if not getattr(game.ctx, "heist_diagnostic_pause", None):
                        await module.retreat_if_inside(game)
            return {**result,
                    "original_party_restored": config.heist.restore_party,
                    "party_kept": not config.heist.restore_party}
        return asdict(await module.heist(game, config, on_checkpoint=checkpoint,
                       on_scene=scene_checkpoint if command.get("scene_checkpoints") else None))
    finally:
        game.ctx.persist_state = old_persist
        engine.dispose()
        await asyncio.to_thread(save_trace)


HANDLERS = {
    "heist_probe": heist_probe,
    "party_probe": party_probe,
    "witch": witch,
    "leisure_entry": leisure_entry,
    "owner_benchmark": owner_benchmark,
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
