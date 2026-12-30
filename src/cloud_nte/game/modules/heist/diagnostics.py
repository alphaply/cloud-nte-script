"""Live replay and trial records for the heist module."""

import asyncio
import json
import time
from contextlib import nullcontext

from cloud_nte.game.inspection.actions import preflight_reload, stoppable_action

# Reach each test's start by the unchanged recording, keeping the camera and party in place.
SEGMENTS = {
    "lobby_lg1": ("entry", "elevator1"),
    "lg1_lg2": ("elevator1", "elevator2"),
    "lg2_exit": ("elevator2", "extraction"),
}


async def heist_probe(game, command):
    """Allow a bounded developer action to be cancelled while preserving cleanup."""
    from cloud_nte.runtime.browser import TaskError

    group = command.get("trial_group")
    segment = command.get("segment")
    if segment is not None and segment not in SEGMENTS:
        raise ValueError(f"未知粉爪路段 {segment}")
    if command.get("resume_floor") or command.get("scene_probe"):
        raise ValueError("分段测试使用 segment，从实测进本起点建立起始位置")
    if segment:
        start, end = SEGMENTS[segment]
        if command.get("stop_after", end) != end:
            raise ValueError("路段与停止点不一致")
        command = {**command, "stop_after": end}
    target = command.get("stop_after")
    if group and (target not in {"entry", "elevator1", "elevator2", "extraction"}
                  or command.get("preflight_only")):
        raise ValueError("路线采样需要从大世界开始，选择入场、楼层或撤离检查点")
    if group:
        revision = preflight_reload()["source_revision"]
        if command.get("expected_revision", revision) != revision:
            raise ValueError("路线版本已改变，请另开一组测试")
        started = time.time()
        record = {"group": group, "target": target, "attempt": command["trial_number"], "label": command.get("label"),
                  "route": "B", "revision": revision, "started_at": started,
                  "test_team_one": command.get("team_one_test", False), "config_overrides": command.get("config", {})}
        ledger = game.ctx.artifact_dir / f"heist-trial-{time.time_ns()}.json"
        ledger.write_text(json.dumps({**record, "status": "running"}, ensure_ascii=False), encoding="utf-8")
    try:
        result = await stoppable_action(game, _heist_probe(game, command),
                                        "heist_inspection_stopped", "已停止粉爪诊断并完成退出恢复")
        if segment:
            verified = {s["stage"] for s in result.get("stages", []) if s["verified"]}
            result["segment_test"] = {"name": segment, "start_confirmed": start in verified,
                                      "end_confirmed": end in verified}
        if group:
            reached = result.get("round_completed") if target == "extraction" else (
                result.get("stopped_after") == target and
                any(stage.get("stage") == target and stage.get("verified") for stage in result.get("stages", []))
            )
            record.update(status="success" if reached else "failed", result=result)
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


async def _heist_probe(game, command):
    """Run the upstream recording under the same account lock as normal tasks."""
    from importlib import import_module, reload

    from sqlalchemy import select

    from cloud_nte.core.config import sqlite_url
    from cloud_nte.core.db import make_database
    from cloud_nte.core.models import Account, AccountAutomation
    from cloud_nte.runtime.browser import TaskError
    HeistConfig = reload(import_module("cloud_nte.game.modules.heist.config")).HeistConfig

    reload(import_module("cloud_nte.game.common.minimap"))
    routes = "cloud_nte.game.modules.heist.routes"
    for name in ("vision", "base", "browser", "HeistPathA", "HeistPathB", "HeistPathC"):
        reload(import_module(f"{routes}.{name}"))
    module = reload(import_module("cloud_nte.game.modules.heist.task"))
    data_dir = game.ctx.artifact_dir.parent
    engine, sessions = make_database(sqlite_url(data_dir))
    old_persist = game.ctx.persist_state
    trace = []
    try:
        with sessions() as db:
            account = db.scalar(select(Account).where(Account.expected_uid == game.ctx.expected_uid))
            if account is None:
                raise ValueError("Inspection account not found")
            account_id = account.id
            saved = (account.routine_config or {}).get("heist", {})
            row = db.get(AccountAutomation, account_id)
            game.ctx.account_state = {**(game.ctx.account_state or {}),
                                      "party_recovery": row.recovery if row else {}}

        async def persist(kind, _identity, details):
            if kind != "party_recovery":
                raise ValueError("Unsupported inspection state")
            with sessions.begin() as db:
                row = db.get(AccountAutomation, account_id)
                if row is None:
                    row = AccountAutomation(account_id=account_id)
                    db.add(row)
                row.recovery = details

        game.ctx.persist_state = persist
        if command.get("restore_only"):
            await module.party.restore_pending(game)
            return {"restored": True}
        params = command.get("config", saved)
        config = HeistConfig.model_validate(params)
        stop = command.get("stop_after")
        if stop is not None and stop not in module.STOPS and not (config.route == "C" and stop == "exit1"):
            raise ValueError(f"Unknown heist checkpoint: {stop}")
        game.ctx.log(f"粉爪录制回放 · {config.route} · {config.avoid_method} · "
                     f"避战 {config.avoider_slot} · 战斗 {config.fighter_slots} · 跑图 {config.runner_slot}")
        if command.get("camera_only"):
            return {"camera": await module.verify_camera(game, True)}
        if command.get("run_task"):
            from dataclasses import asdict
            from types import SimpleNamespace

            if stop or command.get("preflight_only"):
                raise ValueError("多轮任务需要从入场运行到结算")
            return asdict(await module.heist(game, SimpleNamespace(heist=config)))
        at_npc = command.get("at_npc") is True
        if command.get("entrance_panel_only") and not at_npc:
            await game.ensure_map()
            await module.teleport_to_bank(game)
            teleported = True
        else:
            teleported = False if at_npc else await module.ensure_bank_map(game)
        async with module.configured_party(game, config) as roles:
            camera = await module.verify_camera(game, config.check_camera)
            if command.get("entrance_panel_only"):
                async with module.BrowserHeist(game, roles) as playback:
                    await module.enter_panel(game, playback, at_npc=at_npc, at_bank_front=teleported)
                return {"entrance_panel_verified": True}
            if command.get("preflight_only"):
                return {"camera": camera, "roles": roles}
            try:
                segment = command.get("segment")
                recording = nullcontext()
                if command.get("record_gallery"):
                    recorder = reload(import_module("record_game_video"))
                    recording = recorder.record_heist_gallery(game, trace)
                async with recording:
                    return await module.replay_round(
                        game, roles, stop_after=stop, trace=trace,
                        verify_start=SEGMENTS[segment][0] if segment else None,
                        max_minutes=config.max_minutes, at_npc=at_npc,
                        at_bank_front=teleported,
                    )
            except (TaskError, TimeoutError) as error:
                if isinstance(error, TaskError) and error.status == "waiting_login":
                    raise
                diagnostic = await module.record_failure(game, error)
                code = getattr(error, "code", "heist_timeout")
                game.ctx.log(f"粉爪 · 回放停止 · {code} · {error}")
                return {"code": code, "message": str(error), "details": diagnostic,
                        "stages": diagnostic.get("stages", []), "round_completed": False}
    finally:
        game.ctx.persist_state = old_persist
        engine.dispose()
        if trace:
            file = game.ctx.artifact_dir / f"heist-replay-{time.time_ns()}.jsonl"
            try:
                file.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in trace),
                                encoding="utf-8")
            except (TypeError, ValueError, OSError) as exc:
                game.ctx.log(f"粉爪 · 按键记录保存失败 · {exc}")
