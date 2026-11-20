"""Live replay and trial records for the heist module."""

import asyncio
import json
import time

from cloud_nte.game.inspection_actions import preflight_reload, stoppable_action


async def heist_probe(game, command):
    """Allow a bounded developer action to be cancelled while preserving cleanup."""
    from cloud_nte.browser import TaskError

    group = command.get("trial_group")
    target = command.get("stop_after")
    if group and (target not in {"extraction", "elevator2"} or command.get("resume_floor")
                  or command.get("scene_probe") or command.get("preflight_only")):
        raise ValueError("路线采样需要从大世界开始，核对抵达藏品层或完整撤离")
    if group:
        revision = preflight_reload()["source_revision"]
        if command.get("expected_revision", revision) != revision:
            raise ValueError("路线版本已改变，请另开一组测试")
        started = time.time()
        record = {"group": group, "target": target, "attempt": command["trial_number"], "label": command.get("label"),
                  "route": command["config"]["route"], "revision": revision, "started_at": started,
                  "test_team_one": command.get("team_one_test", False), "config": command["config"]}
        ledger = game.ctx.artifact_dir / f"heist-trial-{time.time_ns()}.json"
        ledger.write_text(json.dumps({**record, "status": "running"}, ensure_ascii=False), encoding="utf-8")
    try:
        result = await stoppable_action(game, _heist_probe(game, command),
                                        "heist_inspection_stopped", "已停止粉爪诊断并完成退出恢复")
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

    from cloud_nte.browser import TaskError
    from cloud_nte.db import make_database
    from cloud_nte.models import Account, AccountAutomation
    HeistConfig = reload(import_module("cloud_nte.game.modules.old_heist.config")).HeistConfig

    routes = "cloud_nte.game.modules.old_heist.routes"
    for name in ("vision", "vision_lift", "vision_health", "vision_interaction", "vision_gallery", "base"):
        reload(import_module(f"{routes}.{name}"))
    reload(import_module("cloud_nte.game.modules.old_heist.lobby_lift"))
    reload(import_module("cloud_nte.game.modules.old_heist.gallery_entry"))
    for name in ("browser", "HeistEntrancePath", "HeistPathA", "HeistPathB", "HeistPathC"):
        reload(import_module(f"{routes}.{name}"))
    module = reload(import_module("cloud_nte.game.modules.old_heist.task"))
    data_dir = game.ctx.artifact_dir.parent
    engine, sessions = make_database(f"sqlite:///{(data_dir / 'cloud-nte.db').as_posix()}")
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
        if stop is not None and stop not in module.STOPS:
            raise ValueError(f"Unknown heist checkpoint: {stop}")
        game.ctx.log(f"粉爪录制回放 · {config.route} · {config.avoid_method} · "
                     f"避战 {config.avoider_slot} · 战斗 {config.fighter_slots} · 跑图 {config.runner_slot}")
        if command.get("camera_only"):
            return {"camera": await module.verify_camera(game, True)}
        async with module.configured_party(game, config) as roles:
            camera = await module.verify_camera(game, config.check_camera)
            if command.get("preflight_only"):
                return {"camera": camera, "roles": roles}
            try:
                async with asyncio.timeout(config.max_minutes * 60):
                    return await module.replay_round(game, roles, stop_after=stop, trace=trace,
                                                     at_npc=command.get("at_npc") is True,
                                                     first_round=command.get("first_round", True))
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
            file.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in trace),
                            encoding="utf-8")
