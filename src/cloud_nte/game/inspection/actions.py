"""Explicit developer actions, reloadable without replacing the browser owner."""

import asyncio
import hashlib
import json
import os
import re
import shutil
import time
from contextlib import AsyncExitStack
from pathlib import Path

from cloud_nte.runtime.browser import TaskError


def preflight_reload(root=None):
    """Reject incomplete edits before replacing modules or disarming parking.

    Compile only: never execute partially saved source during this check. The
    digest identifies the checked source, not a promise of atomic Python reload.
    """
    root = Path(root) if root else Path(__file__).resolve().parents[2]
    digest = hashlib.sha256()
    files = sorted(root.rglob("*.py"))
    for path in files:
        source = path.read_bytes()
        compile(source, str(path), "exec")
        digest.update(path.relative_to(root).as_posix().encode())
        digest.update(b"\0")
        digest.update(source)
    return {"source_revision": digest.hexdigest()[:16], "source_files": len(files)}


def acceptance_directory(game, batch):
    if not isinstance(batch, str) or not re.fullmatch(r"[a-z0-9-]{1,60}", batch):
        raise ValueError("验收批次名称无效")
    return game.ctx.artifact_dir.parent / f"acceptance-{batch}"


async def audio_probe(game, command):
    from importlib import reload

    from cloud_nte.game.combat import audio_dodge

    result = await reload(audio_dodge).audio_probe(game, command)
    kinds = [t["kind"] for doc in result["documents"] for el in doc.get("media", [])
             if el["tag"] == "VIDEO" for t in el.get("streamTracks", [])]
    game.ctx.log(f"视频元素关联轨道：{', '.join(kinds) or '未枚举到'}；"
                 f"非静音 PCM：{'已读到' if result['non_silent'] else '未读到'}；"
                 f"浏览器报告 {len(result['audio_contexts'])} 个 Web Audio 上下文")
    return result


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

    reload(import_module("cloud_nte.game.modules.daily.leisure"))
    module = reload(import_module("cloud_nte.game.modules.daily.courier"))
    if command.get("open_only"):
        await module.open_leisure(game, "同城派送")
        await module.require_orders(game)
        return {"courier_panel": True}
    return asdict(await module.courier(game))


async def pearl_entry(game, command):
    from importlib import import_module, reload

    module = reload(import_module("cloud_nte.game.modules.daily.leisure"))
    await module.open_leisure(game, "即刻落槌")
    return {"entry_opened": True}


def reload_auction():
    """Reload dependencies before their consumers in the resident inspector."""
    from importlib import import_module, reload

    # leisure binds open_city at import time, after the inspector reloads daily.
    reload(import_module("cloud_nte.game.modules.daily.leisure"))
    prefix = "cloud_nte.game.modules.auction."
    for name in (
        "config", "vision", "templates", "strategy", "ledger", "controls",
        "evidence", "policy", "loadout", "items", "sale", "scan", "task", "warehouse", "history", "session",
    ):
        reload(import_module(prefix + name))
    return import_module(prefix + "task")


async def auction_observe(game, command):
    task = reload_auction()
    settings = task.AuctionConfig.model_validate(command.get("auction", {}))
    return await task.observe(game, settings, save_trace=command.get("save_trace") is True)


async def auction_diagnostic(game, command):
    from importlib import reload

    from cloud_nte.game.inspection import auction
    reload_auction()
    module = reload(auction)
    handlers = {
        "auction_history": module.history,
        "auction_prefill": module.prefill,
        "auction_kit": module.kit,
    }
    return await handlers[command["name"]](game, command)


async def auction_live(game, command):
    from dataclasses import asdict
    from importlib import reload
    from types import SimpleNamespace

    task = reload_auction()
    settings = task.AuctionConfig.model_validate(command["auction"])
    if command.get("name") == "auction_warehouse":
        from cloud_nte.game.inspection import auction
        return await reload(auction).warehouse(game, command, settings)
    if command.get("name") == "auction_unbid_settlement":
        from cloud_nte.game.inspection import auction
        return await reload(auction).unbid_settlement(game, command, settings)
    if game.ctx.run_id == "inspection":
        raise ValueError("实机竞拍需设置 record_batch 保存独立回执")
    grid_dir = None
    if command.get("save_grids") is True:
        grid_dir = acceptance_directory(game, command["record_batch"]) / game.ctx.run_id / "grids"
    config = SimpleNamespace(
        auction=settings, grid_dir=grid_dir,
        inspect_hidden=grid_dir is not None and command.get("inspect_hidden") is True,
    )
    return asdict(await task.auction(game, config))


async def auction_lobby(game, command):
    from dataclasses import asdict

    from cloud_nte.planning.routine import RoutineConfig

    return asdict(await reload_auction().auction(game, RoutineConfig()))


def reload_trackless_realm():
    from importlib import import_module, reload

    preflight_reload()
    prefix = "cloud_nte.game.modules.trackless_realm."
    for name in (
        "snapshot", "vision", "party", "supplies", "receipts", "picker", "gallery", "encounter", "navigation", "task",
    ):
        reload(import_module(prefix + name))
    return import_module(prefix + "task")


async def trackless_realm_preview(game, command):
    """This console action never accepts challenge or spending authorization."""
    from dataclasses import asdict

    from cloud_nte.game.modules.trackless_realm.config import LANE_LABELS
    from cloud_nte.planning.routine import RoutineConfig

    task = reload_trackless_realm()
    settings = {**command.get("trackless_realm", {}), "stop_after": "preview", "policy": {}}
    routine = RoutineConfig(trackless_realm=settings)
    for lane in LANE_LABELS:
        routine.trackless_realm.lanes[lane].buff.activate = False
    return asdict(await task.trackless_realm(
        game, routine, collect_samples=command.get("collect_samples") is True,
    ))


async def trackless_realm_retest(game, command):
    """Diagnostic-only, explicit opt-in. Never exposed on routine plans."""
    from dataclasses import asdict

    from cloud_nte.planning.routine import RoutineConfig
    from cloud_nte.runtime.browser import TaskError

    if command.get("retest_full_star") is not True or game.ctx.run_id != "inspection":
        raise TaskError("trackless_debug", "仅诊断台显式开启满星重测才可执行")
    routine = RoutineConfig(trackless_realm=command.get("trackless_realm", {}))
    task = reload_trackless_realm()
    return asdict(await task.trackless_realm(
        game, routine, retest_full_star=True,
        collect_samples=command.get("collect_samples") is True,
    ))


def reload_anomaly_chess():
    """Reload 「异象竞逐」 calibration, blueprints, strategy, controls, and FSM."""
    from importlib import import_module, reload

    prefix = "cloud_nte.game.modules.anomaly_chess."
    for name in ("config", "blueprints", "vision", "strategy", "controls", "rewards", "task"):
        reload(import_module(prefix + name))
    return import_module(prefix + "task")


async def reload_anomaly_chess_action(game, command):
    checked = preflight_reload()
    task = reload_anomaly_chess()
    return {
        "reloaded": True,
        "module": "anomaly_chess",
        "calibration_items": len(task.CALIBRATION_CHECKLIST),
        **checked,
    }


async def anomaly_chess_observe(game, command):
    task = reload_anomaly_chess()
    settings = task.AnomalyChessConfig.model_validate(command.get("anomaly_chess", {}))
    return await task.observe(game, settings)


async def anomaly_chess_enter(game, command):
    task = reload_anomaly_chess()
    settings = task.AnomalyChessConfig.model_validate(command.get("anomaly_chess", {}))
    return await task.enter_activity(game, settings)


async def anomaly_chess_step(game, command):
    task = reload_anomaly_chess()
    settings = task.AnomalyChessConfig.model_validate(command.get("anomaly_chess", {}))
    return await task.step_prep(game, settings)


async def pearls(game, command):
    from dataclasses import asdict
    from importlib import import_module, reload

    reload(import_module("cloud_nte.game.modules.daily.leisure"))
    module = reload(import_module("cloud_nte.game.modules.daily.pearls"))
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

    # A batch reuses its browser. Refresh camera code and its importers
    # together between targets, before any movement or frame reader starts.
    for name in ("common.movement", "common.navigation", "modules.overworld.overworld_field", "modules.stamina.reward_navigation",
                 "modules.stamina.reward_panel", "modules.stamina.hunter_rewards", "modules.stamina.weekly_reward",
                 "modules.stamina.hunter_combat", "modules.stamina.weekly"):
        reload(import_module("cloud_nte.game." + name))
    module = reload(import_module("cloud_nte.game.modules.stamina.diagnostics"))
    previous_id = game.ctx.run_id
    category = command.get("target", {}).get("category", "unknown")
    # The viewer marker belongs to the current reward panel, not the next run.
    module.clear_reward_preview(game)
    run_id = f"acceptance_{category}_{time.time_ns()}"
    archive = None
    if batch := command.get("record_batch"):
        archive = acceptance_directory(game, batch) / run_id
    game.ctx.run_id = run_id

    watching = asyncio.create_task(latest_frame_preview(game))
    previous_diagnostics = getattr(game.ctx, "diagnostics", None)
    if command.get("dodge_receipt") is True:
        game.ctx.diagnostics = {
            **(previous_diagnostics if previous_diagnostics is not None else {"screenshots": True}),
            "dodge_receipt": True,
        }
    result = None
    try:
        async with AsyncExitStack() as recording:
            if archive is not None:
                from record_game_video import record_game_round

                await recording.enter_async_context(record_game_round(
                    game, run_id, "game", output_root=archive.parent,
                    viewer=getattr(game.browser, "inspection_viewer", None), required=False,
                ))
            result = await module.run(game, command)
            if command.get("exit_after") is True and (
                result.get("reward_dialog_verified")
                or result.get("last_safe_phase") in {
                    "combat_complete", "weekly_entry", "hunter_entry_choice",
                }
            ):
                from cloud_nte.planning.routine import FarmTarget

                exit_started = time.monotonic()
                try:
                    await module.exit_rehearsal(game, FarmTarget.model_validate(command["target"]), result)
                except TaskError as error:
                    error.details["acceptance"] = result
                    raise
                result["returned_to_map"] = True
                result["exit_seconds"] = round(time.monotonic() - exit_started, 2)
                result["exit_evidence"] = await game.capture_evidence("acceptance_returned_to_world")
        return result
    except Exception as error:
        result = {
            "code": getattr(error, "code", type(error).__name__),
            "details": getattr(error, "details", {}),
        }
        raise
    finally:
        if command.get("dodge_receipt") is True:
            game.ctx.diagnostics = previous_diagnostics
        watching.cancel()
        await asyncio.gather(watching, return_exceptions=True)
        game.ctx.run_id = previous_id
        if game.ctx.artifact_dir and result is not None:
            result["target"] = command["target"]
            body = json.dumps(result, ensure_ascii=False, default=str)
            (game.ctx.artifact_dir / f"{run_id}.json").write_text(body, encoding="utf-8")
            if archive is not None and archive.is_dir():
                (archive / "receipt.json").write_text(body, encoding="utf-8")
                for path in game.ctx.artifact_dir.glob(f"{run_id}_*.png"):
                    shutil.copy2(path, archive / path.name)


async def stamina_rehearsals(game, command):
    """Run named probes in one controlled session and preserve each result."""
    from importlib import reload

    from cloud_nte.game.common.map_icons import cancel_pin_editor
    from cloud_nte.game.modules.overworld.overworld_field import release_wall
    from cloud_nte.game.modules.stamina import diagnostics, farming
    from cloud_nte.game.modules.stamina.catalog import TARGET_INFO

    reload(diagnostics)

    entries = {entry["name"]: entry for group in TARGET_INFO.values() for entry in group.values()}
    selected = list(dict.fromkeys(command.get("targets") or entries))
    if set(selected) - entries.keys():
        raise ValueError("逐关演练包含目录外目标")
    targets = [entries[name] for name in selected]
    output = game.ctx.artifact_dir / f"stamina-rehearsals-{time.time_ns()}.jsonl"
    rows = []
    if command.get("leave_verified_hunter"):
        from cloud_nte.game.modules.stamina.hunter_combat import (
            hunter_arena_visible,
            leave_hunter_arena,
        )

        receipt = json.loads((game.ctx.artifact_dir / "stamina_rehearsals_result.json").read_text(encoding="utf8"))
        last = receipt["results"][-1]
        if (last["target"] != {"category": "hunter", "target_name": command["leave_verified_hunter"]}
                or not last["reward_dialog_verified"] or last["claim_submitted"]):
            raise TaskError("hunter_exit_unconfirmed", "未找到上一关收容面板演练回执")
        if hunter_arena_visible(await game.frame(fresh=True)):
            await leave_hunter_arena(game)
    await cancel_pin_editor(game)
    if await diagnostics.close_unclaimed_panel(game, hunter=True) and not await game.map_ready():
        await farming.abandon_domain(game)
    await game.ensure_map()
    await release_wall(game)
    for entry in targets:
        target = {"category": entry["category"], "target_name": entry["name"]}
        game.ctx.log(f"清体力演练 {len(rows)+1}/{len(targets)} · {entry['name']}")
        halted = False
        try:
            result = await acceptance_probe(game, {
                "target": target, "config": command.get("config", {}), "exit_after": True,
                "full_hunter_entry": command.get("full_hunter_entry") is True,
                "inspect_weekly_reward": command.get("inspect_weekly_reward") is True,
                "show_panel_seconds": command.get("show_panel_seconds", 0),
                "record_batch": command.get("record_batch"),
            })
        except TaskError as error:
            result = error.details.get("acceptance", {})
            result.update(status="failed", failure_code=error.code, failure_message=error.message)
            halted = (
                error.status == "waiting_login" or error.code in diagnostics.TRANSPORT_ERRORS
                or error.code == "rehearsal_input_detected"
                or result.get("cleanup_error") is not None
                or result.get("failed_phase") == "panel_read_only"
                or result.get("reward_dialog_verified") and not result.get("returned_to_map")
            )
        result["target"] = target
        if result.get("failure_code"):
            game.ctx.log(f"{entry['name']} · {result.get('failed_phase') or '退场'}失败："
                         f"{result.get('failure_message') or result['failure_code']}")
        with output.open("a", encoding="utf-8") as log:
            log.write(json.dumps(result, ensure_ascii=False, default=str) + "\n")
        rows.append({"target": target, "last_safe_phase": result.get("last_safe_phase"),
                     "failure_code": result.get("failure_code"), "reason": result.get("reason"),
                     "reward_dialog_verified": result.get("reward_dialog_verified", False),
                     "claim_submitted": False})
        if result.get("combat_instance_retained"):
            game.ctx.log(f"{entry['name']} 战斗画面尚未确认，保留副本现场并暂停批次")
            break
        if result.get("cleared_instance_retained") or (
            entry["category"] != "weekly"
            and ((result.get("combat") or {}).get("cleared")
                 or (result.get("combat") or {}).get("reason") == "existing_drop")
            and not result.get("reward_dialog_verified")
        ):
            game.ctx.log(f"{entry['name']} 已清场，领奖弹窗尚未确认，保留现场并暂停批次")
            break
        verified_zero_weekly = (
            entry["category"] == "weekly"
            and result.get("reason") in {"weekly_rewards_exhausted", "weekly_reward_not_found_at_zero"}
            and result.get("entry_allowance") == 0 and result.get("returned_to_map") is True
            and (result.get("combat") or {}).get("cleared") is True and result.get("claim_submitted") is False
        )
        if halted or (command.get("halt_on_unverified")
                      and not (result.get("reward_dialog_verified") or verified_zero_weekly)):
            break
        if not result.get("returned_to_map"):
            await game.ensure_map()
    partial = len(rows) < len(targets) or any(row["failure_code"] for row in rows)
    return {"results": rows, "requested": len(targets), "evidence": output.name,
            "claim_submitted": False, "status": "partial" if partial else "completed"}


async def owner_staff(game, command):
    from importlib import import_module, reload

    reload(import_module("cloud_nte.game.modules.daily.fountain"))
    reload(import_module("cloud_nte.game.modules.city.city_party"))
    reload(import_module("cloud_nte.game.modules.city.city_staff_ui"))
    module = reload(import_module("cloud_nte.game.modules.city.city"))
    await module.open_owner_selection(game)
    await module.select_owner_stage(game)
    names = await module.require_afk_staff(game)
    await game.capture_evidence("owner_staff_verified")
    return {"staff": names, "business_started": False, "vitality_spent": 0}


async def owner_door_probe(game, command):
    from importlib import import_module, reload

    reload(import_module("cloud_nte.game.modules.daily.fountain"))
    module = reload(import_module("cloud_nte.game.modules.city.city"))
    await module.navigate_owner_cafe(game, stop_at_door=True)
    return {"door_approach_only": True, "business_started": False, "vitality_spent": 0}


async def reward_probe(game, command):
    """Resume a named, already-cleared instance at its last safe reward boundary."""
    import asyncio

    from cloud_nte.game.common.visual import normalized_text
    from cloud_nte.game.modules.stamina.catalog import target_info
    from cloud_nte.game.modules.stamina.diagnostics import record_approach, reward_input_audit
    from cloud_nte.game.modules.stamina.reward_navigation import open_reward_panel
    from cloud_nte.planning.routine import FarmTarget

    watching = asyncio.create_task(latest_frame_preview(game))
    before = game.ctx.run_id
    result = {"diagnostic_only": True, "claim_submitted": False, "reward_verified": False,
              "reward_dialog_verified": False}
    try:
        await game.browser.input.release()
        await game.wait_text(
            ["挑战成功", "挑战完成"], (0.2, 0.1, 0.6, 0.55), contains=True, timeout=5
        )
        started = time.monotonic()
        game.ctx.run_id = f"{before}_reward_resume_{time.time_ns()}"
        interaction = await record_approach(game)
        result.update(interaction=normalized_text(interaction.text), last_safe_phase="reward_interaction",
                      reward_navigation=getattr(game, "treasure_navigation_performance", None))
        metadata = target_info(FarmTarget.model_validate(command["target"])) if command.get("target") else None
        if not metadata or result["interaction"] not in metadata["safe_reward_prompts"]:
            result["reason"] = "interaction_not_confirmed_safe"
            result["reward_evidence"] = await game.capture_evidence("acceptance_reward_prompt")
            return result
        async with reward_input_audit(game, result, allow_f=True):
            await open_reward_panel(game, interaction)
            await game.wait_text("领取奖励", (0.3, 0.28, 0.4, 0.14))
            await game.wait_text("本性像素", (0.2, 0.4, 0.6, 0.2), contains=True)
            result.update(reward_dialog_verified=True, last_safe_phase="reward_panel",
                          reward_dialog_seconds=round(time.monotonic() - started, 2),
                          reward_evidence=await game.capture_evidence("acceptance_reward_resumed"))
        return result
    finally:
        watching.cancel()
        await asyncio.gather(watching, return_exceptions=True)

        await game.browser.input.release()
        game.ctx.run_id = before


async def domain_catalog(game, command):
    from cloud_nte.game.common.visual import GUIDE_DOMAIN_TABS
    from cloud_nte.planning.routine import CATEGORY_LABELS

    category = command["category"]
    if category not in {"arc", "ability", "console"}:
        raise ValueError("Only material guides are supported")
    await game.guide("domains")
    await game.click_text(CATEGORY_LABELS[category], GUIDE_DOMAIN_TABS)
    await game.scroll(-1500, x=0.88, y=0.64, settle=1)
    hits = await game.texts((0.415, 0.25, 0.19, 0.54), fresh=True)
    return {"category": category, "visible_labels": [h.text for h in hits if h.score >= 0.85]}


async def hunter_claim(game, command):
    from importlib import import_module, reload

    from cloud_nte.game.modules.stamina.budget import StaminaLedger

    if command.get("target") != "音霸魔王":
        raise ValueError("This measured claim currently requires 音霸魔王")
    module = reload(import_module("cloud_nte.game.modules.stamina.hunter_rewards"))
    return await module.claim_reward(
        game,
        {"target_name": command["target"], "reward_cost": 60},
        StaminaLedger(60, 0),
        dialog_open=command.get("dialog_open") is True,
    )


async def weekly_recover_panel(game, command):
    """Resume only the post-clear inspection of a retained zero-allowance rehearsal."""
    from functools import partial
    from importlib import import_module, reload

    from cloud_nte.game.common.navigation import entry_phase
    from cloud_nte.game.common.visual import normalized_text
    from cloud_nte.game.modules.stamina.budget import StaminaLedger
    from cloud_nte.game.modules.stamina.catalog import CATEGORY_REWARD_PROMPTS
    from cloud_nte.game.modules.stamina.diagnostics import (
        exit_rehearsal,
        record_approach,
        reward_input_audit,
    )
    from cloud_nte.game.modules.stamina.reward_navigation import open_reward_panel
    from cloud_nte.game.modules.stamina.reward_panel import (
        choose,
        inspect_panel,
        panel_visible,
        simulate,
    )
    from cloud_nte.planning.routine import FarmTarget

    weekly = reload(import_module("cloud_nte.game.modules.stamina.weekly_reward"))
    name = command["target_name"]
    run = command.get("run_id")
    if run is not None and not (isinstance(run, str) and run.isascii() and run.isdigit()):
        raise ValueError("巡礼演练编号须为数字")
    filename = f"acceptance_weekly_{run}.json" if run is not None else "acceptance_probe_result.json"
    receipt = json.loads((game.ctx.artifact_dir / filename).read_text(encoding="utf8"))
    retained = receipt.get("combat_only") or (
        receipt.get("failure_code") == "weekly_reward_unreachable" and receipt.get("cleared_instance_retained")
    )
    if (receipt.get("target", {}).get("target_name") != name or receipt.get("entry_allowance") != 0
            or receipt.get("claim_submitted") is not False
            or not receipt.get("combat", {}).get("cleared")
            or not retained):
        raise TaskError("weekly_recovery_mismatch", "没有对应的已清场零次数演练记录")
    info = receipt["entry"]
    result = {key: receipt[key] for key in ("target", "entry", "entry_confirmation", "entry_allowance",
                                            "combat", "combat_seconds", "claim_submitted") if key in receipt}
    result.update(combat_record=filename.removesuffix(".json"), reward_dialog_verified=False,
                  last_safe_phase="combat_complete")
    started = time.monotonic()
    try:
        if not await panel_visible(game):
            frame = await game.frame(fresh=True)
            if not weekly.in_weekly_arena(frame) or not await game.find("挑战成功", (.17, .07, .67, .32), contains=True):
                raise TaskError("weekly_recovery_mismatch", "当前画面未确认巡礼已清场")
            center_verified = command.get("center_verified") is True
            if center_verified:
                result["center_evidence"] = await game.capture_evidence("weekly_survey_center", frame=frame)
            entry_phase(game, "acceptance_reward_dialog", "正在清场后的巡礼场地搜索领奖交互", name)
            target_name = None if center_verified else name
            approach = partial(weekly.approach_weekly_reward, target_name=target_name)
            interaction = await record_approach(game, weekly_approach=approach)
            result["interaction"] = normalized_text(interaction.text)
            if result["interaction"] not in CATEGORY_REWARD_PROMPTS["weekly"]:
                raise TaskError("reward_interaction_unverified", "未确认周本领奖交互，未发送 F")
            async with reward_input_audit(game, result, allow_f=True):
                await open_reward_panel(game, interaction, read_prompt=weekly.weekly_prompt)
                result["after_f_evidence"] = await game.capture_evidence("weekly_after_f")
        async with reward_input_audit(game, result, allow_f=False):
            panel = await inspect_panel(game, "weekly", info)
            offer = choose(panel, StaminaLedger(60, 0), info["stamina"], prefer_double=False)
            simulation = simulate(panel, offer)
            game.ctx.emit({"type": "reward_simulation", "message": "模拟提交 · 演练不扣体力", "details": simulation})
            result.update(simulation=simulation, reward_dialog_verified=True, last_safe_phase="reward_panel",
                          reward_evidence=await game.capture_evidence("weekly_resumed_panel"))
    except TaskError as error:
        performance = error.details.get("performance") or {}
        result["reward_navigation"] = performance
        result["failure_evidence"] = await game.capture_evidence("weekly_survey_unconfirmed")
        bounded_search = {"full_drop_search_exhausted", "camera_turn_limit_reached"}.intersection(
            performance.get("decisions", ())
        )
        if (result.get("center_evidence") and error.code == "weekly_reward_unreachable"
                and bounded_search and not performance.get("waypoints")):
            result.update(status="skipped", reason="weekly_reward_not_found_at_zero", reward_dialog_available=False)
            entry_phase(game, "acceptance_reward_unavailable", "已在场地中部实查，未确认可领取的巡礼掉落", name)
        else:
            result.update(status="failed", failure_code=error.code, failure_message=error.message)
            error.details["acceptance"] = result
            raise
    finally:
        await game.browser.input.release()
    result["reward_dialog_seconds"] = round(time.monotonic() - started, 2)
    result["total_seconds"] = round(receipt["total_seconds"] + result["reward_dialog_seconds"], 2)
    result.setdefault("reward_navigation", getattr(game, "treasure_navigation_performance", None))
    if result["reward_dialog_verified"]:
        await asyncio.sleep(min(15, max(0, float(command.get("show_panel_seconds", 0)))))
    if command.get("exit_after") is True:
        exit_started = time.monotonic()
        try:
            await exit_rehearsal(game, FarmTarget.model_validate(receipt["target"]), result)
        except TaskError as error:
            result.update(failure_code=error.code, failure_message=error.message, failed_phase="exit")
            error.details["acceptance"] = result
            raise
        result["returned_to_map"] = True
        result["exit_seconds"] = round(time.monotonic() - exit_started, 2)
        result["exit_evidence"] = await game.capture_evidence("acceptance_returned_to_world")
    return result


async def hunter_recover_panel(game, command):
    """Recheck a retained arena using fresh drop and panel evidence without entering again."""
    from cloud_nte.game.modules.stamina.catalog import TARGET_INFO
    from cloud_nte.game.modules.stamina.diagnostics import exit_rehearsal, reward_input_audit
    from cloud_nte.game.modules.stamina.hunter_combat import (
        HunterObserver,
        fight_hunter,
        scan_arena_drop,
    )
    from cloud_nte.game.modules.stamina.hunter_rewards import approach_reward, read_reward_prompt
    from cloud_nte.game.modules.stamina.reward_navigation import open_reward_panel
    from cloud_nte.game.modules.stamina.reward_panel import inspect_panel, panel_visible
    from cloud_nte.planning.routine import CombatConfig, FarmTarget

    name = command["target_name"]
    receipt = json.loads((game.ctx.artifact_dir / "stamina_rehearsals_result.json").read_text(encoding="utf8"))
    last = (receipt.get("results") or [{}])[-1]
    panel_retry = (last.get("last_safe_phase") == "reward_interaction" and
                   last.get("failure_code") in {"reward_cost_changed", "reward_cost_unreadable", "reward_panel_unknown"})
    if (last.get("target") != {"category": "hunter", "target_name": name} or last.get("claim_submitted") is not False
            or not (panel_retry or last.get("failure_code") in {"hunter_result_unconfirmed", "hunter_reward_unreachable"})):
        raise TaskError("hunter_recovery_mismatch", "没有对应目标的现场回执")
    target = FarmTarget(category="hunter", target_name=name)
    info = TARGET_INFO["hunter"][name]
    await game.browser.input.release()
    if panel_retry:
        result = {"target": target.model_dump(), "claim_submitted": False}
        async with reward_input_audit(game, result, allow_f=False):
            if not await panel_visible(game):
                raise TaskError("hunter_recovery_mismatch", "现场未确认上次保留的追猎领奖弹窗")
            panel = await inspect_panel(game, "hunter", {"target_name": name, "reward_cost": info["stamina_cost"]})
            result.update(reward_dialog_verified=True, last_safe_phase="reward_panel", cost=panel.offers[0].cost,
                          reward_evidence=await game.capture_evidence(f"hunter_resumed_{time.time_ns()}"))
        await exit_rehearsal(game, target, result)
        result["returned_to_map"] = True
        return result
    combat = None
    if not await scan_arena_drop(game):
        observer = HunterObserver(game, name)
        try:
            if not command.get("fight_respawn") or not await observer.read_encounter(game):
                raise TaskError("hunter_drop_not_found", "环视后仍未确认掉落或具名 Boss，保留现场")
            game.ctx.log(f"现场重新确认{name}名称与血条，开始新一场演练")
            combat = await fight_hunter(game, name, CombatConfig(), observer=observer)
        finally:
            await observer.close()
    interaction = await approach_reward(game)
    label = interaction.text.strip()
    if label not in {"收容", "领取奖励"} and not label.endswith("的谢礼"):
        raise TaskError("hunter_interaction_unverified", "收容提示未确认")
    result = {"target": target.model_dump(), "interaction": interaction.text, "combat": combat, "claim_submitted": False}
    async with reward_input_audit(game, result, allow_f=True):
        await open_reward_panel(game, interaction, read_prompt=read_reward_prompt, settle=.8)
        await inspect_panel(game, "hunter", {"target_name": name, "reward_cost": info["stamina_cost"]})
        result.update(reward_dialog_verified=True, last_safe_phase="reward_panel",
                      reward_evidence=await game.capture_evidence(f"hunter_resumed_{time.time_ns()}"))
    await exit_rehearsal(game, target, result)
    result["returned_to_map"] = True
    return result


async def hunter_drop_probe(game, command):
    """Revisit a named hunt and observe the drop and boss without engaging either."""
    from cloud_nte.game.common.navigation import goto_domain
    from cloud_nte.game.modules.stamina.hunter import CONNECTION_ERRORS, retreat
    from cloud_nte.game.modules.stamina.hunter_combat import HunterObserver, search_existing_drop
    from cloud_nte.planning.routine import FarmTarget

    target = FarmTarget(category="hunter", target_name=command["target_name"])
    info = await goto_domain(game, target)
    observer = HunterObserver(game, info["target_name"])
    readings = []
    try:
        drop = await search_existing_drop(game, info, open_reward=False)
        boss = await observer.read_encounter(game)
        readings.append({"existing_drop": bool(drop), "named_boss": bool(boss)})
        evidence = await game.capture_evidence("hunter_drop_revisit")
    except TaskError as error:
        if error.code not in CONNECTION_ERRORS and error.status != "waiting_login":
            await retreat(game, {"original_code": error.code})
        raise
    finally:
        await observer.close()
    await retreat(game, {"observations": readings})
    return {"target": info["target_name"], "observations": readings,
            "evidence": evidence, "engaged": False, "claim_submitted": False}


async def hunter_round(game, command):
    """Run a prepared fight and submit its drop immediately, without a dev pause."""
    import asyncio
    from importlib import import_module, reload

    from cloud_nte.game.common.recovery import teleport_nearby_tower
    from cloud_nte.game.modules.stamina.budget import StaminaLedger
    from cloud_nte.planning.routine import CombatConfig, FarmTarget
    from cloud_nte.runtime.browser import TaskError

    rewards = reload(import_module("cloud_nte.game.modules.stamina.hunter_rewards"))
    combat = reload(import_module("cloud_nte.game.modules.stamina.hunter_combat"))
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
    from cloud_nte.game.modules.daily.leisure import open_leisure

    name = command.get("entry")
    if name not in {"魔女之家", "粉爪大劫案", "店长特供"}:
        raise ValueError("Unsupported leisure entry")
    await open_leisure(game, name)
    return {"entry": name, "opened": True}


async def owner_benchmark(game, command):
    from importlib import import_module, reload
    from statistics import fmean

    for name in ("common.movement", "modules.daily.fountain", "modules.city.city_party", "modules.city.city_staff_ui", "modules.city.city_performance"):
        reload(import_module("cloud_nte.game." + name))
    city = reload(import_module("cloud_nte.game.modules.city.city"))
    if command.get("resume_zero_settlement") is True:
        # The settlement helper checks the visible title, three stars and both
        # zero balance and zero displayed cost before it can send a claim.
        result = await city.settle_owner_round(game, {
            "stage_name": "1-1 新品练习 I", "before": 0, "zero_vitality_probe": True,
        }, minimum_stars=3)
        return {"round": result, "resumed_settlement": True}
    game.owner_prefer_fast_team = not command.get("keep_verified_team", False)
    requested_rounds = min(10, max(1, int(command.get("rounds", 1))))
    entry_started = time.monotonic()
    await city.open_owner_selection(game)
    before = await city.read_vitality(game)
    if before != 0:
        return {"probe_skipped": True, "vitality": before, "reason": "只允许零活力营业测试"}
    batch_started = time.monotonic()
    entry_seconds = round(batch_started - entry_started, 2)
    if not command.get("cold_setup"):
        await city.select_owner_stage(game)
        await city.require_afk_staff(game)
    rounds = []
    for number in range(1, requested_rounds + 1):
        cycle_started = time.monotonic()
        try:
            await city.select_owner_stage(game)
            receipt = await city.owner_round(
                game, 0, round_number=number, minimum_stars=3, cycle_started=cycle_started,
            )
        except TaskError as error:
            error.details["acceptance"] = {
                "rounds": rounds, "failed_round": number, "failure_code": error.code,
                "message": error.message, "details": dict(error.details), "rounds_requested": requested_rounds,
                "entry_seconds": entry_seconds, "batch_seconds": round(time.monotonic() - batch_started, 2),
            }
            raise
        rounds.append(receipt)
        game.ctx.log(f"店长特供第 {number} 轮已确认三星，回到选关耗时 {receipt['cycle_seconds']:.2f} 秒")
    finished = time.monotonic()
    from cloud_nte.game.modules.city.city_performance import estimate_700

    averages = {}
    for key in ("three_star_seconds", "settlement_stars_seconds", "cycle_seconds"):
        samples = [receipt[key] for receipt in rounds if key in receipt]
        if samples:
            averages[key] = round(fmean(samples), 2)
    batch_seconds = finished - batch_started
    return {
        "round": rounds[-1], "rounds": rounds, "rounds_requested": requested_rounds,
        "entry_seconds": entry_seconds, "batch_seconds": round(batch_seconds, 2),
        "batch_seconds_per_round": round(batch_seconds / len(rounds), 2),
        "module_seconds": round(finished - entry_started, 2),
        "averages": averages, "estimate_700": estimate_700(rounds),
    }


async def gifts_acceptance(game, command):
    from dataclasses import asdict
    from importlib import import_module, reload

    from cloud_nte.planning.routine import RoutineConfig

    reload(import_module("cloud_nte.game.modules.gifts.gift_batch"))
    module = reload(import_module("cloud_nte.game.modules.gifts.gifts"))
    config = RoutineConfig.model_validate({"gifts": command["gifts"], "execution_style": "checklist"})
    result = asdict(await module.gifts(game, config))
    try:
        await game.ensure_map()
    except TaskError as error:
        result.update(failure_code=error.code, failure_message=error.message, failed_phase="exit")
        error.details["acceptance"] = result
        raise
    result["returned_to_map"] = True
    return result


async def witch(game, command):
    from dataclasses import asdict
    from importlib import import_module, reload

    from cloud_nte.planning.routine import RoutineConfig

    module = reload(import_module("cloud_nte.game.modules.daily.witch"))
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

    module = reload(import_module("cloud_nte.game.common.party"))
    await game.ensure_map()
    started = monotonic()
    if command.get("prepare_daily"):
        from cloud_nte.game.combat.automatic_combat import prepare
        from cloud_nte.planning.routine import RoutineConfig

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
    from importlib import import_module, reload

    diagnostics = reload(import_module("cloud_nte.game.modules.heist.diagnostics"))
    return await diagnostics.heist_probe(game, command)


async def stoppable_action(game, action, code, message):
    from cloud_nte.runtime.browser import TaskError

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


async def overworld_checklist(game, command):
    """Run the checklist handler on team five against the current account's journal."""
    from importlib import import_module, reload

    from sqlalchemy import select

    from cloud_nte.core.config import sqlite_url
    from cloud_nte.core.db import make_database
    from cloud_nte.core.models import Account
    from cloud_nte.game.runner import execute_steps

    # Both come from the same import generation in a retained diagnostic
    # session; other actions may have hot-reloaded the routine module.
    from cloud_nte.planning.plans import ModuleInstance, RoutineConfig
    from cloud_nte.runtime.browser import TaskError

    for name in ("combat.combat_capture", "combat.combat_observer", "modules.overworld.overworld_navigation", "modules.overworld.overworld_field", "modules.overworld.overworld_landmarks", "modules.overworld.overworld_progress", "modules.overworld.overworld_combat",
                 "modules.overworld.overworld_patrol", "modules.overworld.overworld", "modules.daily.adventures"):
        reload(import_module("cloud_nte.game." + name))
    from cloud_nte.game.modules.overworld.overworld_progress import (
        encounter_rates,
        periods,
        read_periods,
        save_period,
    )

    engine, sessions = make_database(sqlite_url(game.ctx.artifact_dir.parent))
    old_persist = game.ctx.persist_state
    old_state = game.ctx.account_state
    acceptance = command.get("acceptance") is True
    output = game.ctx.artifact_dir / "overworld_road_acceptance.json"
    single = acceptance and command.get("one_encounter") is True
    if single:
        output = game.ctx.artifact_dir / f"overworld-encounter-{time.time_ns()}.json"
    try:
        with sessions() as db:
            account = db.scalar(select(Account).where(Account.expected_uid == game.ctx.expected_uid))
            if account is None:
                raise ValueError("未找到当前诊断账号")
            account_id, uid = account.id, account.expected_uid
            defaults = RoutineConfig.model_validate(account.routine_config or {})
            settings = type(defaults.overworld).model_validate({
                **defaults.overworld.model_dump(), "team_slot": command.get("team_slot", 5),
                "max_rounds": 1, "material_targets": {},
            })
            module = ModuleInstance(kind="overworld", params={"overworld": settings.model_dump()})
            keys = periods(defaults)
            state = read_periods(db, account_id, uid, keys)
            if acceptance:
                state = {}
                if output.is_file():
                    saved = json.loads(output.read_text(encoding="utf-8"))
                    if saved.get("account") == account_id and saved.get("uid") == uid:
                        state = {k:v for k,v in saved["progress"].items() if k in keys}
                game.ctx.log(f"第 {settings.team_slot} 队实机验收，从正常清单入口运行，验收进度单独保存")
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

        game.overworld_one_encounter = single
        game.ctx.persist_state = persist
        try:
            return await stoppable_action(game, execute_steps(game, defaults, ["overworld"], modules=[module]),
                                          "overworld_inspection_stopped", "已停止演训场诊断并释放输入")
        except TaskError as error:
            if error.code == "overworld_retreat_unconfirmed":
                raise TaskError("inspection_retreat_unconfirmed", error.message, details=error.details) from error
            raise
    finally:
        game.overworld_one_encounter = False
        game.ctx.persist_state = old_persist
        if acceptance:
            game.ctx.account_state = old_state
        engine.dispose()


async def _survey_overworld_v2(game, command):
    import sys
    from importlib import import_module, reload

    module = import_module("cloud_nte.game.modules.overworld_v2")
    if getattr(module, "__file__", None) and getattr(module, "__path__", None):
        reload(import_module("cloud_nte.game.common.map_icons"))
        reload(import_module("cloud_nte.game.modules.overworld.overworld_navigation"))
        reload(import_module("cloud_nte.game.modules.overworld.overworld_combat"))
        for name in ("routes", "vision", "motion", "speed_control", "vehicle_control", "departure",
                     "parking", "south_gate", "doorstep", "recording", "driving", "detention", "road_survey", "camp_drive", "camp_survey", "workflow"):
            mod_name = f"cloud_nte.game.modules.overworld_v2.{name}"
            existing = sys.modules.get(mod_name)
            if existing is not None and getattr(existing, "__file__", None):
                reload(existing)
        module = reload(module)
    return await module.survey(game, command)


async def overworld_v2_survey(game, command):
    return await _survey_overworld_v2(game, command)


async def overworld_scout(game, command):
    """One bounded scouting input in the retained browser, without starting combat."""
    from cloud_nte.runtime.browser import TaskError

    phase = command.get("phase")
    if phase == "overworld_v2":
        return await _survey_overworld_v2(game, command)
    if phase == "police":
        if command.get("v2") is True:
            return await _survey_overworld_v2(game, command)
        from importlib import import_module, reload

        police = import_module("cloud_nte.game.modules.overworld.police_patrol")
        if getattr(police, "__file__", None):
            police = reload(police)
        return await police.survey(game, command)
    if phase == "look":
        from importlib import import_module, reload

        field = reload(import_module("cloud_nte.game.modules.overworld.overworld_field"))
        from cloud_nte.game.modules.overworld.overworld_navigation import reference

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
        for name in ("modules.overworld.overworld_field", "modules.overworld.overworld_landmarks", "modules.overworld.overworld_progress", "modules.overworld.overworld_patrol", "modules.overworld.overworld_combat"):
            reload(import_module("cloud_nte.game." + name))
        from cloud_nte.game.modules.overworld.overworld_combat import fight_field, watch_walk
        from cloud_nte.game.modules.overworld.overworld_landmarks import (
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
        from cloud_nte.game.modules.overworld.overworld_patrol import position, walk_to_stop
        from cloud_nte.game.modules.overworld.overworld_progress import LootFeed
        from cloud_nte.planning.routine import RoutineConfig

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
        from cloud_nte.game.modules.overworld.overworld_progress import periods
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
            from cloud_nte.game.combat.automatic_combat import prepare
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
        from cloud_nte.game.common.party import prepare_combat_party
        from cloud_nte.game.modules.city.city import teleport_owner_tower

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

        navigation = reload(import_module("cloud_nte.game.modules.overworld.overworld_navigation"))
        return await navigation.scout(game, command)
    else:
        raise TaskError("overworld_scout_action", "未知的锄地踩点动作")
    return {"phase": phase}



async def bagel_feed_probe(game, command):
    from importlib import reload

    from cloud_nte.game.modules.bagel import bagel_social
    from cloud_nte.game.modules.bagel.bagel import SORT, enter_feed

    count = command.get("count", 2)
    if type(count) is not int or not 2 <= count <= 10:
        raise ValueError("只读呗果检查可指定 2 至 10 张卡片")
    social = reload(bagel_social)
    await enter_feed(game)
    await social.open_latest(game)
    posts = []

    async def inspect(item, card):
        number, _, _ = item
        posts.append({"number": number, "title": card.title,
                      "like": social.heart_state((await game.frame()).pixels),
                      "follow": await social.follow_state(game)})
        await game.capture_evidence(f"bagel_feed_detail_{len(posts)}", fresh=False, required=True)
        return len(posts) == count

    reason = await social.walk_posts(game, "最新", SORT, (.165, .28, .827, .69),
                                     pages=count+1, cards_per_page=1, visit=inspect)
    different = len({post["number"] for post in posts}) == count
    return {"verified": different, "posts": posts, "reason": reason, "submitted": False}


async def volleyball_experience_probe(game, command):
    from dataclasses import asdict
    from importlib import reload

    from cloud_nte.game.modules.volleyball import task
    from cloud_nte.planning.routine import RoutineConfig

    reload(task)
    config = RoutineConfig(volleyball={"mode": "experience"})
    rounds = command.get("rounds", 2)
    if type(rounds) is not int or rounds not in (1, 2):
        raise ValueError("排球练级演练可指定 1 或 2 局")
    result = asdict(await task.volleyball(game, config, experience_probe_rounds=rounds))
    if command.get("exit_after") is True:
        result["settlement_evidence"] = await game.capture_evidence("volleyball_experience_settlement", required=True)
        try:
            await task.return_from_match(game, result["details"].get("stop_reason"))
        except TaskError as error:
            result.update(failure_code=error.code, failure_message=error.message, failed_phase="exit")
            error.details["acceptance"] = result
            raise
        result["returned_to_map"] = True
        result["exit_evidence"] = await game.capture_evidence("volleyball_experience_returned", required=True)
    return result


async def volleyball_practice_talents(game, command):
    from importlib import reload

    from cloud_nte.game.modules.volleyball import roster, talent, task

    reload(talent)
    if not await game.find("球员档案", talent.ROSTER_BUTTON_ROI, fresh=True):
        await task.volleyball_open(game)
    return await talent.upgrade_weekly_talents(
        game, roster.DEFAULT_PLAYERS, expected_names=roster.DEFAULT_NAMES, capture_maxed=True,
    )


async def volleyball_weekly_lineup(game, command):
    """Verify the weekly route and lineup without starting a league match."""
    from importlib import reload

    from cloud_nte.game.modules.volleyball import roster, talent, task

    reload(roster)
    reload(talent)
    reload(task)
    upgrades = None
    try:
        frame = (await game.frame(fresh=True)).pixels
        if command.get("inspect_archive") or command.get("upgrade_talent") or not (task.markers(frame, "wc_start") and await game.find(["小组赛排名","冠军赛"], (.20,.02,.60,.12))):
            await task.volleyball_open(game)
            if completion := await task.weekly_card_completion(game):
                return {"finished": True, "completion": completion, "match_started": False}
            if command.get("inspect_archive"):
                await talent.open_archive(game)
                await talent.open_talent_tab(game)
                upgrades = {"archive_confirmed": True, "upgraded": 0,
                            "evidence": await game.capture_evidence("weekly_archive", required=True)}
                await game.press("Escape")
                await game.wait_text("排球之星", talent.PANEL_TITLE_ROI, contains=True, timeout=8)
            elif command.get("upgrade_talent"):
                upgrades = await talent.upgrade_weekly_talents(game, task.lineup_players(game, command.get("players", [])),
                                                              expected_names=command.get("names", []))
                game.ctx.log(f"周常赛前档案检查完成：{upgrades}")
            await task.enter_court(game, True)
            await task.open_week_schedule(game)
        await game.frame(fresh=True)
        if completion := await task.weekly_completion(game):
            return {"finished": True, "completion": completion, "talents": upgrades, "match_started": False}
        await task.prepare_weekly(game, command.get("players", []), command.get("names", []))
    finally:
        try:
            await task.park_pointer(game)
        finally:
            await game.browser.input.release()
    await asyncio.sleep(.7)
    _, names = await task.verify_weekly_lineup(game)
    return {"lineup_confirmed": True, "players": names, "match_started": False, "talents": upgrades}


async def volleyball_weekly_one(game, command):
    """Run one league settlement with a positive nameplate check before submitting."""
    from dataclasses import asdict
    from importlib import reload

    from cloud_nte.game.modules.volleyball import roster, task
    from cloud_nte.planning.routine import RoutineConfig

    names = command.get("names", [])
    players = command.get("players", [])
    if len(set(names)) != 2 or len(names) != 2 or len(players) != 2:
        raise ValueError("周赛单场验证需要两名球员的头像和姓名")
    reload(roster)
    reload(task)
    config = RoutineConfig(volleyball={"mode": "weekly", "weekly_matches": 1,
                           "override_players": players, "repeat_receive_pass": True})
    return asdict(await task.volleyball(game, config, expected_weekly_names=names))


async def volleyball_weekly_group(game, command):
    """Diagnose a weekly league, following Continue through the final settlement."""
    from dataclasses import asdict
    from importlib import reload

    from cloud_nte.game.modules.volleyball import roster, talent, task, vision
    from cloud_nte.planning.routine import RoutineConfig

    names = command.get("names", [])
    config = RoutineConfig(volleyball={
        "mode": "weekly", "override_players": command.get("players", []),
        "repeat_receive_pass": True, "upgrade_talent": command.get("upgrade_talent", False),
    })
    settings = config.volleyball
    if not settings.override_players and not names:
        names = list(roster.DEFAULT_NAMES)
    elif len(settings.override_players) != 2 or len(names) != 2 or len(set(names)) != 2:
        raise ValueError("小组赛验收需要两名球员的头像和姓名")
    for module in (vision, roster, talent, task):
        reload(module)
    diagnostics = {"results": []}
    result = await stoppable_action(
        game,
        task.volleyball(game, config, expected_weekly_names=names, weekly_diagnostics=diagnostics,
                        resume_current_match=command.get("resume_current_match") is True),
        "volleyball_weekly_stopped", "已停止周常比赛诊断",
    )
    return {**asdict(result), **diagnostics}


async def volleyball_direction_sample(game):
    """Measure actual on-court travel without any receive, serve or spike inputs."""
    from cloud_nte.game.modules.volleyball import task

    frame = (await game.frame(fresh=True)).pixels
    await task.ensure_ball_camera(game, frame)
    sampler = task.VolleyballSampler(game)
    deadline = time.monotonic() + 22
    while time.monotonic() < deadline:
        state = await sampler.sample()
        if state and state.in_rally and state.rally_active and not state.pre_spike:
            break
        await asyncio.sleep(0.08)
    else:
        raise TaskError("volleyball_receive_missing", "未等到可测试方向键的接传阶段")
    for label, key, duration in (("short_a", "a", .1), ("long_a", "a", .8), ("long_s", "s", .8)):
        await game.capture_evidence("volleyball_before_" + label, fresh=True, required=True)
        game.ctx.log(f"排球走位验证：仅按 {key.upper()} {duration} 秒")
        await task.hit_key(game, key, duration)
        await asyncio.sleep(.15)
        await game.capture_evidence("volleyball_after_" + label, fresh=True, required=True)


async def volleyball_match_probe(game, command):
    """Run one or more rookie/challenge matches (retrying the same stage) to measure win rate."""
    from importlib import reload

    from cloud_nte.game.modules.volleyball import roster, task, vision

    reload(vision)
    reload(roster)
    reload(task)
    matches = max(1, int(command.get("matches", 1)))
    movement = command.get("movement_schedule", [True] * matches)
    if not isinstance(movement, list) or len(movement) != matches or any(type(v) is not bool for v in movement):
        raise ValueError("移动对照表需要为每局指定一个布尔值")
    players = command.get("players", [])
    reselect = bool(command.get("reselect") or command.get("professional_first") or command.get("stop_at_lineup"))
    results = []
    try:
        for index in range(matches):
            if "movement_schedule" in command:
                game.ctx.log(f"走位对照 {index + 1}/{matches}：{'移动' if movement[index] else '原地'}")
            frame = (await game.frame(fresh=True)).pixels
            if index == 0 and reselect:
                if task.markers(frame, "restart") or task.markers(frame, "wc_next"):
                    await task.leave_settlement(game)
                if command.get("professional_first") or not await game.find("选择参赛球员", task.PICKER, fresh=True):
                    await task.volleyball_open(game)
                    await task.enter_court(game, False)
                    stage = await task.rookie_stage(game, professional_first=bool(command.get("professional_first")))
                    game.ctx.log(f"排球诊断选关：{stage}")
                    await game.wait_text("选择参赛球员", task.PICKER, timeout=15)
                await task.pick_team(game, players)
                selection = await game.capture_evidence("volleyball_picker_selected", fresh=True)
                if command.get("stop_at_lineup"):
                    await task.park_pointer(game)
                    return {"lineup_confirmed": True, "match_started": False, "evidence": selection}
                picker_texts = [
                    h.text.strip()
                    for h in await game.texts((0.05, 0.07, 0.90, 0.80))
                    if h.score >= 0.65 and h.text.strip()
                ]
                game.ctx.log(f"选人界面识别文本：{picker_texts}")
                await game.click_text("开始比赛", (0, 0.83, 0.99, 0.14))
                await task.wait_for_play(game, weekly=False)
                if command.get("stop_at_start"):
                    return {"lineup": players, "playing": True}
            elif restart_hits := task.markers(frame, "restart"):
                rx, ry = restart_hits[0]
                await task.park_pointer(game)
                await game.tap(rx, ry)
                await task.wait_for_play(
                    game, weekly=False, after_result=True, allow_picker=True, override=players
                )
            elif index:
                raise TaskError("volleyball_restart_missing", "上一局已结算，未找到同关重打按钮，保留现场")
            elif not (task.markers(frame, "exit_1") or task.markers(frame, "exit_2")):
                if not await game.find("选择参赛球员", task.PICKER, fresh=True):
                    await task.volleyball_open(game)
                    await task.enter_court(game, False)
                    await task.rookie_stage(game)
                    await task.wait_for_play(game, weekly=False, allow_picker=True, override=players)
                else:
                    await task.pick_team(game, players)
                    await game.click_text("开始比赛", (0.75, 0.85, 0.24, 0.13))
                    await task.wait_for_play(game, weekly=False)
            if index == 0 and command.get("movement_sample"):
                await volleyball_direction_sample(game)
            frame, _, spikes = await task.match_result(game, False, True, move_during_receive=movement[index])
            receipt = f"volleyball_receipt_{time.time_ns()}"
            await game.capture_evidence(receipt, fresh=False, required=True)
            stars, score, won = await task.settlement_outcome(game, frame)
            results.append(
                {
                    "round": index + 1,
                    "score": score,
                    "won": won,
                    "stars": stars,
                    "spikes": spikes,
                    "move_during_receive": movement[index],
                    "receipt": receipt,
                }
            )
            outcome = {True: "胜", False: "负", None: "未知"}[won]
            game.ctx.log(
                f"同关样本 {index + 1}/{matches}：{outcome} {score} {stars}星，扣球输入{spikes}次"
            )
        wins = sum(1 for item in results if item["won"] is True)
        losses = sum(1 for item in results if item["won"] is False)
        three_stars = sum(1 for item in results if item["stars"] == 3)
        return {
            "matches": len(results),
            "wins": wins,
            "losses": losses,
            "win_rate": round(wins / len(results), 3) if results else 0.0,
            "three_stars": three_stars,
            "results": results,
        }
    finally:
        await game.browser.input.release()


async def furniture_panel(game, command):
    from cloud_nte.game.modules.daily.house import open_furniture

    location = await open_furniture(game)
    return {**location, "submitted": False}


async def mammon_probe(game, command):
    from importlib import reload

    from cloud_nte.game.modules.daily import mammon

    reload(mammon)
    if not await game.find("玛门", mammon.TITLE, fresh=True):
        await game.wait_text("异象家具", (0, 0, .22, .1), timeout=5)
        if not await game.find("一键领取", (.74, .88, .25, .11)):
            await game.click_text("赋能总览", (.85, .13, .14, .09))
            await game.wait_text("一键领取", (.74, .88, .25, .11), timeout=6)
        await mammon.overview_entry(game)
    record = await mammon.panel_record(game)
    return {"record": record, "submitted": False}


HANDLERS = {
    "trackless_realm_preview": trackless_realm_preview,
    "trackless_realm_retest": trackless_realm_retest,
    "mammon_probe": mammon_probe,
    "furniture_panel": furniture_panel,
    "volleyball_weekly_one": volleyball_weekly_one,
    "volleyball_weekly_group": volleyball_weekly_group,
    "volleyball_match_probe": volleyball_match_probe,
    "volleyball_weekly_lineup": volleyball_weekly_lineup,
    "volleyball_practice_talents": volleyball_practice_talents,
    "volleyball_experience_probe": volleyball_experience_probe,
    "bagel_feed_probe": bagel_feed_probe,
    "audio_probe": audio_probe,
    "overworld_checklist": overworld_checklist,
    "overworld_scout": overworld_scout,
    "overworld_v2_survey": overworld_v2_survey,
    "heist_probe": heist_probe,
    "party_probe": party_probe,
    "witch": witch,
    "leisure_entry": leisure_entry,
    "owner_benchmark": owner_benchmark,
    "gifts_acceptance": gifts_acceptance,
    "owner_door_probe": owner_door_probe,
    "reward_probe": reward_probe,
    "owner_staff": owner_staff,
    "domain_catalog": domain_catalog,
    "acceptance_probe": acceptance_probe,
    "stamina_rehearsals": stamina_rehearsals,
    "hunter_round": hunter_round,
    "hunter_drop_probe": hunter_drop_probe,
    "hunter_recover_panel": hunter_recover_panel,
    "weekly_recover_panel": weekly_recover_panel,
    "hunter_claim": hunter_claim,
    "session_status": session_status,
    "capture_stability": capture_stability,
    "courier": courier,
    "pearl_entry": pearl_entry,
    "auction_observe": auction_observe,
    "auction_prefill": auction_diagnostic,
    "auction_history": auction_diagnostic,
    "auction_kit": auction_diagnostic,
    "auction_lobby": auction_lobby,
    "auction_live": auction_live,
    "auction_warehouse": auction_live,
    "auction_unbid_settlement": auction_live,
    "reload_anomaly_chess": reload_anomaly_chess_action,
    "anomaly_chess_observe": anomaly_chess_observe,
    "anomaly_chess_enter": anomaly_chess_enter,
    "anomaly_chess_step": anomaly_chess_step,
    "pearls": pearls,
}


async def dispatch(game, command):
    handler = HANDLERS.get(command.get("name"))
    if handler is None:
        raise ValueError("Unknown inspection action")
    recording_prefix = {
        auction_live: "auction_live",
        owner_benchmark: "owner_zero",
        weekly_recover_panel: "acceptance_weekly",
        gifts_acceptance: "gifts_full",
        volleyball_experience_probe: "volleyball_experience",
    }.get(handler)
    if handler is overworld_v2_survey and command.get("stage") == "driving":
        recording_prefix = "camp_segment"
    if recording_prefix and command.get("record_batch"):
        name = f"{recording_prefix}_{time.time_ns()}"
        archive = acceptance_directory(game, command["record_batch"])
        previous_id, game.ctx.run_id = game.ctx.run_id, name
        result = {}
        try:
            if handler is auction_live and command.get("record_video") is False:
                # Keep the unique run ID and per-game JSONL, without encoding
                # hours of diagnostic video during repeated bid measurements.
                game.ctx.log(f"竞拍逐场记录 · {name}")
                result = await handler(game, command)
                return result
            from record_game_video import record_game_round

            if recording_prefix == "camp_segment":
                game.camp_drive_trace = []
            async with record_game_round(game, name, "game", output_root=archive,
                                         viewer=getattr(game.browser, "inspection_viewer", None), required=False):
                result = await handler(game, command)
                return result
        except TaskError as error:
            result = error.details.get("acceptance") or {
                "failure_code": error.code, "message": error.message, "details": error.details,
            }
            raise
        finally:
            game.ctx.run_id = previous_id
            folder = archive / name
            if recording_prefix == "camp_segment":
                trace, game.camp_drive_trace = game.camp_drive_trace, None
                if folder.is_dir():
                    (folder / "driving.json").write_text(json.dumps(trace, ensure_ascii=False), encoding="utf-8")
            if folder.is_dir():
                body = json.dumps(result, ensure_ascii=False, default=str)
                (folder / "receipt.json").write_text(body, encoding="utf-8")
                for path in game.ctx.artifact_dir.glob(f"{name}_*.png"):
                    shutil.copy2(path, folder / path.name)
    return await handler(game, command)
