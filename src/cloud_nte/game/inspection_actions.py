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

    group = command.get("trial_group")
    if group and (command.get("stop_after") != "extraction" or command.get("resume_floor")
                  or command.get("scene_probe") or command.get("preflight_only")):
        raise ValueError("路线采样需要从大世界开始完整撤离挑战")
    if group:
        revision = preflight_reload()["source_revision"]
        if command.get("expected_revision", revision) != revision:
            raise ValueError("路线版本已改变，请另开一组测试")
        started = time.time()
        record = {"group": group, "attempt": command["trial_number"], "label": command.get("label"),
                  "route": command["config"]["route"], "revision": revision, "started_at": started,
                  "test_team_one": command.get("team_one_test", False), "config": command["config"]}
        ledger = game.ctx.artifact_dir / f"heist-trial-{time.time_ns()}.json"
        ledger.write_text(json.dumps({**record, "status": "running"}, ensure_ascii=False), encoding="utf-8")
    try:
        result = await stoppable_action(game, _heist_probe(game, command),
                                        "heist_inspection_stopped", "已停止粉爪诊断并完成退出恢复")
        if group:
            record.update(status="success" if result.get("round_completed") else "failed", result=result)
        return result
    except (TaskError, TimeoutError, asyncio.CancelledError) as exc:
        if group:
            record.update(status="failed", code=getattr(exc, "code", type(exc).__name__),
                          message=str(exc), details=getattr(exc, "details", {}))
        raise
    finally:
        if group:
            record.setdefault("status", "interrupted")
            record["finished_at"] = time.time()
            record["seconds"] = round(record["finished_at"] - started, 2)
            tmp = ledger.with_suffix(".tmp")
            tmp.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(ledger)


async def stoppable_action(game, action, code, message):
    from cloud_nte.browser import TaskError

    stop_file = game.ctx.artifact_dir / "stop-action"
    stop_file.unlink(missing_ok=True)
    operation = asyncio.create_task(action)
    try:
        while not operation.done():
            if stop_file.exists():
                stop_file.unlink()
                operation.cancel()
                try:
                    await operation
                except asyncio.CancelledError:
                    raise TaskError(code, message) from None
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
    from cloud_nte.browser import TaskError
    from cloud_nte.models import Account, AccountAutomation
    from cloud_nte.routine import HEIST_TEST_TEAM, RoutineConfig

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
            scene_data = frame.data if frame and label.startswith("scene_frame:") else None
            captured_at = adapter.frames.last_captured_at if gate_tile else (frame.captured_at if frame else None)
            trace.append(({"event": label, "seconds": round(time.monotonic()-trace_started, 3),
                           "frame_age": round(time.monotonic()-captured_at, 3) if captured_at is not None else None,
                           "slot": adapter.active_slot, "held": sorted(adapter.held),
                           "segment": adapter.segment,
                           "image_kind": "gate" if gate_tile else "scene" if scene_data else "metadata_only"},
                          gate_tile or scene_data))

    async def scene_checkpoint(label, adapter):
        async with asyncio.timeout(2):
            frame = await game.frame(fresh=True)
        from cloud_nte.game.heist_minimap import locate

        trace.append(({"event": label, "seconds": round(time.monotonic()-trace_started, 3),
                       "minimap": locate(frame.pixels), "slot": adapter.active_slot, "held": sorted(adapter.held),
                       "image_kind": "scene"}, frame.data))
        if label == "lg1_office_desk_wait" and command.get("office_loop_trial") is True:
            await session.probe_office_desk_loop(adapter, frame)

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
        reload(import_module("cloud_nte.game.heist_gallery"))
        reload(import_module("cloud_nte.game.heist_combat"))
        reload(import_module("cloud_nte.game.heist_survival"))
        reload(import_module("cloud_nte.game.heist_laser"))
        reload(import_module("cloud_nte.game.heist_adapter"))
        reload(import_module("cloud_nte.game.heist_playback"))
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
        params = command.get("config", saved_heist)
        if command.get("team_one_test") is True:
            # Keep the verified squad, but let an explicit module setting choose
            # the fighter order (including an empty list or legacy names).
            fighter_slots = HEIST_TEST_TEAM["fighter_slots"]
            if "fighter_slots" in params or "fighters" in params:
                fighter_slots = params.get("fighter_slots")
            params = {**params, **HEIST_TEST_TEAM, "fighter_slots": fighter_slots,
                      "route": params.get("route", HEIST_TEST_TEAM["route"])}
        config = RoutineConfig.model_validate({"heist": params})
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
                async with module.RecordedRoute(game, roles, on_checkpoint=checkpoint,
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
                        raise TaskError("heist_healing_unconfirmed", "未确认避战角色恢复生命，停止诊断")
                    await game.capture_evidence("heist_healed")
                track_health = command.get("track_health") is True
                health = game.ctx.heist_health = {"downs": [], "heal_seconds": 0.}
                phase = "world_health"
                try:
                    if track_health:
                        await module.prepare_health(game, roles, health)
                    phase = "entry"
                    await module.enter_round(game, roles=roles)
                    phase = "route"
                    trace_started = time.monotonic()
                    async with module.RecordedRoute(game, roles, on_checkpoint=checkpoint,
                            on_scene=scene_checkpoint if command.get("scene_checkpoints") else None) as adapter:
                        async with asyncio.timeout(12*60):
                            result = await stages.run_staged_route(adapter, roles, stop_after=stop_after)
                    result["round_completed"] = False
                    if result["extraction_panel"]:
                        phase = "extraction"
                        result["rewards"] = await module.extract(game)
                        result["round_completed"] = True
                        result["stages"].append({"stage": "extraction", "verified": True})
                        if track_health:
                            try:
                                health["after"] = await module.world_health(game, roles)
                            except (TaskError, TimeoutError) as error:
                                health["after_error"] = str(error)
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
            return {**result, **({"health": health} if track_health else {}),
                    "original_party_restored": config.heist.restore_party,
                    "party_kept": not config.heist.restore_party}
        return asdict(await module.heist(game, config, on_checkpoint=checkpoint,
                       on_scene=scene_checkpoint if command.get("scene_checkpoints") else None))
    finally:
        game.ctx.persist_state = old_persist
        engine.dispose()
        await asyncio.to_thread(save_trace)


async def overworld_checklist(game, command):
    """Run the checklist handler on team five against the current account's journal."""
    from importlib import import_module, reload

    from sqlalchemy import select

    from cloud_nte.browser import TaskError
    from cloud_nte.db import make_database
    from cloud_nte.game.runner import execute_steps
    from cloud_nte.models import Account

    # Both come from the same import generation in a retained diagnostic
    # session; other actions may have hot-reloaded the routine module.
    from cloud_nte.plans import ModuleInstance, RoutineConfig

    for name in ("combat_capture", "combat_observer", "overworld_navigation", "overworld_field", "overworld_landmarks", "overworld_progress", "overworld_combat",
                 "overworld_patrol", "overworld", "adventures"):
        reload(import_module("cloud_nte.game." + name))
    from cloud_nte.game.overworld_progress import (
        encounter_rates,
        periods,
        read_periods,
        save_period,
    )

    path = game.ctx.artifact_dir.parent / "cloud-nte.db"
    engine, sessions = make_database(f"sqlite:///{path.as_posix()}")
    old_persist = game.ctx.persist_state
    old_state = game.ctx.account_state
    acceptance = command.get("acceptance") is True
    output = game.ctx.artifact_dir / "overworld_road_acceptance.json"
    try:
        with sessions() as db:
            account = db.scalar(select(Account).where(Account.expected_uid == game.ctx.expected_uid))
            if account is None:
                raise ValueError("未找到当前诊断账号")
            account_id, uid = account.id, account.expected_uid
            defaults = RoutineConfig.model_validate(account.routine_config or {})
            settings = defaults.overworld.model_copy(update={"team_slot": 5, "max_rounds": 1,
                                                             "material_targets": {}})
            module = ModuleInstance(kind="overworld", params={"overworld": settings.model_dump()})
            keys = periods(defaults)
            state = read_periods(db, account_id, uid, keys)
            if acceptance:
                state = {}
                if output.is_file():
                    saved = json.loads(output.read_text(encoding="utf-8"))
                    if saved.get("account") == account_id and saved.get("uid") == uid:
                        state = {k:v for k,v in saved["progress"].items() if k in keys}
                game.ctx.log("第五队实机验收，从正常清单入口运行，验收进度单独保存")
            game.ctx.account_state = {**(game.ctx.account_state or {}), "overworld": state,
                "overworld_rates": encounter_rates(db, account_id, uid, keys[0])}

        async def persist(kind, identity, details):
            if kind != "overworld":
                raise ValueError("未知的锄地进度")
            if acceptance:
                state[identity] = details
                temporary = output.with_suffix(".tmp")
                temporary.write_text(json.dumps({"account": account_id, "uid": uid, "progress": state},
                                                ensure_ascii=False, indent=2), encoding="utf-8")
                temporary.replace(output)
                return
            with sessions.begin() as db:
                save_period(db, account_id, uid, identity, details)

        game.ctx.persist_state = persist
        try:
            return await stoppable_action(game, execute_steps(game, defaults, ["overworld"], modules=[module]),
                                          "overworld_inspection_stopped", "已停止演训场诊断并释放输入")
        except TaskError as error:
            if error.code == "overworld_retreat_unconfirmed":
                raise TaskError("inspection_retreat_unconfirmed", error.message, details=error.details) from error
            raise
    finally:
        game.ctx.persist_state = old_persist
        if acceptance:
            game.ctx.account_state = old_state
        engine.dispose()


async def overworld_scout(game, command):
    """One bounded scouting input in the retained browser, without starting combat."""
    from cloud_nte.browser import TaskError

    phase = command.get("phase")
    if phase == "look":
        from importlib import import_module, reload

        field = reload(import_module("cloud_nte.game.overworld_field"))
        from cloud_nte.game.overworld_navigation import reference

        await game.ensure_map()
        async def view():
            for _ in range(7):
                pixels = reference(await game.frame(fresh=True))
                if field.field_hud(pixels):
                    return field.minimap(pixels)
                await asyncio.sleep(.22)
            await game.capture_evidence("overworld_camera_hud")
            raise TaskError("overworld_camera_unconfirmed", "找敌测试需要大世界角色和血量界面")

        sweep = field.CameraSweep(await view(), 1)
        turns = []
        short = command.get("short") is True
        started = time.monotonic()
        for _ in range(24):
            if short and sweep.short_done(time.monotonic()-started):
                break
            await sweep.step(game, lambda: not short or not sweep.short_done(time.monotonic()-started), short=short)
            yaw = sweep.observe(await view())
            turns.append(round(yaw,1) if yaw is not None else None)
            if len(turns) % 6 == 0:
                game.ctx.log(f"转镜采样 {len(turns)} 段，地标累计约 {sweep.degrees:.0f}°")
            if sweep.complete:
                break
        if short:
            elapsed = round(time.monotonic()-started, 2)
            game.ctx.log(f"限时找敌实测：转镜约 {sweep.degrees:.0f}°，含画面核对 {elapsed:.1f} 秒")
            return {"short_scan": True, "degrees": round(sweep.degrees), "elapsed": elapsed}
        game.ctx.log(f"原地转镜实测：累计约 {sweep.degrees:.0f}°，"
                     + ("已重新看到起始地标" if sweep.complete else "未确认转完一圈"))
        return {"full_turn": sweep.complete, "degrees": round(sweep.degrees),
                "increments": turns, "used_mouse": sweep.trusted}
    if phase == "sample":
        from importlib import import_module, reload
        for name in ("overworld_field", "overworld_landmarks", "overworld_progress", "overworld_patrol", "overworld_combat"):
            reload(import_module("cloud_nte.game." + name))
        from cloud_nte.game.overworld_combat import fight_field, watch_walk
        from cloud_nte.game.overworld_landmarks import (
            CENTRAL_EAST,
            CENTRAL_NORTHWEST,
            CENTRAL_SOUTH,
            CENTRAL_WEST,
            NE_BRIDGE,
            NORTH_TURN,
            SOUTHWEST_CAMP,
            SOUTHWEST_FORK,
            SOUTHWEST_STREET,
            PatrolStop,
            atlas,
        )
        from cloud_nte.game.overworld_patrol import position, walk_to_stop
        from cloud_nte.game.overworld_progress import LootFeed
        from cloud_nte.routine import RoutineConfig

        area = command.get("area")
        # Survey waypoints are measured separately from the account's daily circuit.
        if area == "central":
            goals = [(PatrolStop("中央院区", atlas(320,452)), False),
                     (PatrolStop("中央南街东端", CENTRAL_SOUTH), False),
                     (PatrolStop("中央东街北口", CENTRAL_EAST), False),
                     (PatrolStop("院区西北路口", CENTRAL_NORTHWEST), False),
                     (PatrolStop("院区西街南口", CENTRAL_WEST), False)]
        elif area == "crossing":
            goals = [(PatrolStop("东北桥", NE_BRIDGE), False),
                     (PatrolStop("东北桥西岸试接点", atlas(510,300)), True),
                     (PatrolStop("中央东街北口", CENTRAL_EAST), False)]
        elif area == "fence":
            goals = [(PatrolStop("西岸弯道东端", atlas(510,300)), False),
                     (PatrolStop("中央东街北口", CENTRAL_EAST), False)]
        elif area == "northwest":
            goals = [(PatrolStop("院区西北路口", CENTRAL_NORTHWEST), False),
                     (PatrolStop("北环东弯", NORTH_TURN), False),
                     (PatrolStop("北侧环路", atlas(302,96)), False),
                     (PatrolStop("西侧营道", atlas(80,433)), False),
                     (PatrolStop("西南营房", SOUTHWEST_CAMP), False),
                     (PatrolStop("西南岔口", SOUTHWEST_FORK), False),
                     (PatrolStop("西南营道", SOUTHWEST_STREET), False)]
        else:
            raise ValueError("未知的营区采样路段")
        from cloud_nte.game.overworld_progress import periods
        identity = {"area": area, "uid": game.ctx.expected_uid, "game_day": periods(RoutineConfig())[0]}
        record = {**identity, "checks": [], "encounters": [], "materials": {}, "unread": []}
        output = game.ctx.artifact_dir / f"overworld_sample_{area}.json"
        if output.is_file():
            old = json.loads(output.read_text(encoding="utf-8"))
            if all(old.get(k) == v for k, v in identity.items()) and command.get("restart") is not True:
                record = old
        async def save():
            output.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
        async def survey():
            await game.ensure_map()
            at = await position(game)
            from cloud_nte.game.automatic_combat import prepare
            config = RoutineConfig().combat
            await prepare(game, config, force=True, team_slot=5)
            feed = LootFeed(record)
            for stop, direct in goals:
                if any(check["name"] == stop.name for check in record["checks"]):
                    continue
                game.ctx.log("第五队采样，前往" + stop.name)
                record["active_point"] = stop.name
                async def encounter():
                    game.ctx.log(stop.name + "途中确认敌条，开始原地轮转")
                    contact = {"point": stop.name, "last_position": record.get("position", at),
                               "observed_at": time.time(), **getattr(game, "overworld_encounter_leg", {})}
                    record["encounters"].append(contact)
                    await save()
                    await fight_field(game, config, feed, save)
                    contact["cleared_at"] = time.time()
                    await save()
                    return True
                async def checkpoint(p):
                    record["position"] = p
                    record.setdefault("fixes", []).append({"toward": stop.name, "position": p,
                            "expected": getattr(game, "overworld_walk_target", None), "time": time.time()})
                    await save()
                options = {"make_leg": lambda a,b: [b], "radius": .029} if direct else {}
                at = await walk_to_stop(game, stop, at, watch_walk, encounter, checkpoint, **options)
                record["checks"].append({"name": stop.name, "position": at})
                game.ctx.log(f"采样到点：{stop.name}（{at[0]:.3f}, {at[1]:.3f}）")
                await save()
            return record
        return await stoppable_action(game, survey(), "overworld_survey_stopped", "已停止场内采样")
    if phase == "prepare_team":
        from cloud_nte.game.city import teleport_owner_tower
        from cloud_nte.game.party import prepare_combat_party

        await game.ensure_map()
        if command.get("recover"):
            await teleport_owner_tower(game)
        party = await prepare_combat_party(game, 5)
        game.ctx.combat_party_slot = party["slot"]
        game.ctx.combat_party = tuple(party["members"])
        return party
    if phase == "wheel":
        await game.ensure_map()
        control = game.browser.input
        await control.key_down("t")
        try:
            await asyncio.sleep(1)
            frame = await game.frame(fresh=True)
            (game.ctx.artifact_dir / "overworld_vehicle_wheel.png").write_bytes(frame.data)
        finally:
            await control.key_up("t")
    elif phase == "walk":
        key = command.get("key", "w")
        seconds = float(command.get("seconds", 1))
        if key not in {"w", "a", "s", "d"} or not 0.05 <= seconds <= 16:
            raise ValueError("踩点移动需要方向键及 0.05–16 秒的时长")
        await game.checkpoint()
        await game.browser.input.hold(key, seconds)
    elif phase in {"summon", "autodrive", "dismount", "bag"}:
        await game.press({"summon": "t", "autodrive": "t", "dismount": "f", "bag": "b"}[phase])
    elif phase == "route":
        from importlib import import_module, reload

        navigation = reload(import_module("cloud_nte.game.overworld_navigation"))
        return await navigation.scout(game, command)
    else:
        raise TaskError("overworld_scout_action", "未知的锄地踩点动作")
    return {"phase": phase}


HANDLERS = {
    "overworld_checklist": overworld_checklist,
    "overworld_scout": overworld_scout,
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
