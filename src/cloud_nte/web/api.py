import asyncio
import hashlib
import importlib.metadata
import json
import platform
import re
import time
import uuid
from contextlib import asynccontextmanager, suppress
from datetime import datetime, timezone
from typing import Annotated
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Query, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from filelock import FileLock
from pydantic import Field, ValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from cloud_nte import __version__
from cloud_nte.core.auth import COOKIE, Auth
from cloud_nte.core.config import Settings
from cloud_nte.core.db import make_database
from cloud_nte.core.models import Account, Run, RunEvent, Schedule
from cloud_nte.core.remote_catalog import load_cached_catalog
from cloud_nte.core.schemas import (
    AccountActivity,
    AccountInput,
    AccountView,
    AuthStatus,
    CloudQueueStats,
    ControlInput,
    EventView,
    LoginInput,
    RunInput,
    RunView,
    ScheduleInput,
    ScheduleView,
    StrictModel,
)
from cloud_nte.game.modules.trackless_realm.party import Strategy
from cloud_nte.game.modules.trackless_realm.preview import (
    RealmPreview,
    RealmPreviewRequest,
)
from cloud_nte.game.modules.trackless_realm.preview import (
    preview as preview_trackless_realm,
)
from cloud_nte.game.modules.trackless_realm.receipts import latest_snapshot
from cloud_nte.orchestration.controller import ACTIVE, BusyError, Controller, next_occurrence
from cloud_nte.orchestration.preferences import read_preferences, result_expiration
from cloud_nte.orchestration.tasks import TASKS, task_catalog, validate_task
from cloud_nte.planning.auto_rotation import (
    AutoTeamScheduler,
    TeamPlan,
    merged_profiles,
    team_aliases,
)
from cloud_nte.planning.combat_profiles import ProfilePack, builtin_profiles
from cloud_nte.planning.routine import (
    CATEGORY_LABELS,
    PRESETS,
    STEP_LABELS,
    PlanResolution,
    RoutineConfig,
    apply_preset,
    resolve_plan,
)
from cloud_nte.web.account_activity import activity_summary
from cloud_nte.web.account_deletion import AccountDeletion, remove_account
from cloud_nte.web.cloud_queue import queue_statistics
from cloud_nte.web.notifications import install_notification_routes
from cloud_nte.web.redeem import install_redeem_routes, redeem_counts
from cloud_nte.web.run_files import install_run_file_routes
from cloud_nte.web.run_history import (
    Channel,
    Level,
    detail_run_view,
    full_run_view,
    install_history_routes,
    matching_events,
    visible_history,
)
from cloud_nte.web.sharing import SHARED_TASKS, account_scope, authorized, install_sharing
from cloud_nte.web.system_settings import install_system_routes, read_execution
from cloud_nte.web.taygedo import router as taygedo_router


class PlanPreview(StrictModel):
    names: list[Annotated[str, Field(max_length=40)]] = Field(min_length=1, max_length=4)
    account_id: str | None = None
    preferred_main_dps: str | None = Field(default=None, max_length=40)
    protagonist_name: str | None = Field(default=None, max_length=40)
    custom_overrides: ProfilePack | None = None


def create_app(settings: Settings | None = None, worker_target=None) -> FastAPI:
    settings = settings or Settings()
    auth_override = settings.auth_enabled if "auth_enabled" in settings.model_fields_set else None

    @asynccontextmanager
    async def lifespan(app):
        settings.prepare()
        lock = FileLock(str(settings.data_dir / ".controller.lock"), timeout=0)
        lock.acquire()
        engine = None
        try:
            engine, sessions = make_database(settings.database_url)
            from cloud_nte.planning.plans import migrate_plans

            with sessions.begin() as db:
                migrate_plans(db)
            controller = Controller(
                settings, sessions, **({"target": worker_target} if worker_target else {})
            )
            app.state.sessions, app.state.controller = sessions, controller
            app.state.auth = Auth(
                settings.data_dir,
                enabled=auth_override,
                password=settings.auth_password.get_secret_value() if settings.auth_password else None,
                token=settings.auth_token.get_secret_value() if settings.auth_token else None,
            )
            settings.auth_enabled = app.state.auth.enabled
            if settings.scheduler_enabled:
                controller.start()
            else:
                controller.recover()
            try:
                yield
            finally:
                await controller.stop()
        finally:
            if engine:
                engine.dispose()
            lock.release()

    app = FastAPI(
        title="Cloud NTE",
        version=__version__,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.settings = settings
    from cloud_nte.planning.plan_api import install_plan_routes
    from cloud_nte.planning.week_plan import install_week_routes
    from cloud_nte.web.advanced_settings import install_advanced_routes
    from cloud_nte.web.player_catalog import install_player_catalog_routes
    install_advanced_routes(app)
    install_plan_routes(app)
    install_week_routes(app)
    install_player_catalog_routes(app)
    install_system_routes(app)
    from cloud_nte.web.storage import install_storage_routes
    from cloud_nte.web.updater_routes import install_updater_routes

    storage = install_storage_routes(app)
    install_updater_routes(app)
    install_redeem_routes(app)
    install_notification_routes(app)
    install_run_file_routes(app)
    install_history_routes(app)
    from cloud_nte.web.inspection import install_inspection_routes

    install_inspection_routes(app)
    install_sharing(app)
    app.include_router(taygedo_router)
    from cloud_nte.web.cloud_management import install_cloud_routes

    install_cloud_routes(app)

    @app.middleware("http")
    async def guard(request: Request, call_next):
        if request.url.path.startswith("/api/"):
            if request.method not in ("GET", "HEAD", "OPTIONS"):
                origin = request.headers.get("origin")
                if origin and urlparse(origin).netloc != request.headers.get("host"):
                    return JSONResponse({"detail": "请求来源不匹配"}, status_code=403)
            public = {"/api/v1/auth/login", "/api/v1/auth/status", "/api/v1/health"}
            public_share = re.fullmatch(r"/api/v1/shares/[a-f0-9]{32}/session", request.url.path)
            if request.url.path not in public and not public_share and not authorized(app, request):
                return JSONResponse({"detail": "请先登录管理界面"}, status_code=401)
        response = await storage.guard(request, call_next)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(BusyError)
    async def busy_error(request, exc):
        return JSONResponse({"detail": str(exc), "run_id": exc.run_id}, status_code=409)

    @app.exception_handler(ValueError)
    async def value_error(request, exc):
        return JSONResponse({"detail": str(exc)}, status_code=422)

    @app.exception_handler(IntegrityError)
    async def integrity_error(request, exc):
        return JSONResponse({"detail": "请求与已有活动任务冲突，请刷新队列"}, status_code=409)

    @app.get("/api/v1/health")
    def health():
        return {"status": "ok", "version": __version__, "build_sha": settings.build_sha}

    @app.get("/api/v1/auth/status", response_model=AuthStatus, response_model_exclude_none=True)
    def auth_status(request: Request):
        return {
            "authenticated": authorized(app, request),
            "auth_required": settings.auth_enabled and not account_scope.get(),
            "account_id": account_scope.get(),
        }

    @app.post("/api/v1/auth/login", response_model=AuthStatus, response_model_exclude_none=True)
    def login(body: LoginInput, request: Request, response: Response):
        if not settings.auth_enabled:
            return {"authenticated": True, "auth_required": False}
        cookie = app.state.auth.login(
            body.token, request.client.host if request.client else "local"
        )
        if not cookie:
            raise HTTPException(401, "管理口令不正确或尝试过于频繁")
        response.set_cookie(
            COOKIE,
            cookie,
            httponly=True,
            samesite="strict",
            secure=settings.cookie_secure,
            max_age=43200,
        )
        return {"authenticated": True, "auth_required": True}

    @app.post("/api/v1/auth/logout", response_model=AuthStatus, response_model_exclude_none=True)
    def logout(response: Response):
        response.delete_cookie(COOKIE)
        return {"authenticated": not settings.auth_enabled, "auth_required": settings.auth_enabled}

    @app.get("/api/v1/openapi.json")
    def openapi():
        return app.openapi()

    @app.get("/api/v1/accounts", response_model=list[AccountView])
    def accounts():
        with app.state.sessions() as db:
            from cloud_nte.web.account_activity import latest_stamina
            rows = list(db.scalars(select(Account).order_by(Account.created_at)))
            counts = {} if account_scope.get() else redeem_counts(db, [a.id for a in rows])
            result = []
            for account in rows:
                suggestion = None
                if not account.protagonist_name:
                    suggestion = db.scalar(select(Run.result["protagonist_suggestion"].as_string()).where(
                        Run.account_id == account.id, Run.finished_at.is_not(None)
                    ).order_by(Run.finished_at.desc()).limit(1))
                result.append(AccountView.model_validate(account).model_copy(update={
                    "stamina": latest_stamina(db, account), "redeemable_count": counts.get(account.id, 0),
                    "protagonist_suggestion": suggestion,
                }))
            return result

    @app.post("/api/v1/accounts", response_model=AccountView, status_code=201)
    def add_account(body: AccountInput):
        with app.state.sessions.begin() as db:
            account = Account(**body.model_dump())
            db.add(account)
            db.flush()
            from cloud_nte.planning.plans import ensure_default_plan

            ensure_default_plan(db, account)
            return AccountView.model_validate(account)

    @app.put("/api/v1/accounts/{account_id}", response_model=AccountView)
    def update_account(account_id: str, body: AccountInput):
        with app.state.sessions.begin() as db:
            account = db.get(Account, account_id)
            if not account:
                raise HTTPException(404, "账号不存在")
            if app.state.controller.inspection.owns(account):
                raise HTTPException(409, "请先结束该账号的诊断")
            if db.scalar(select(Run).where(Run.account_id == account_id, Run.status.in_(ACTIVE))):
                raise HTTPException(409, "请先取消该账号的活动任务")
            if "expected_uid" in body.model_fields_set and body.expected_uid != account.expected_uid:
                account.auth_status = "unknown"
                account.cloud_balance = None
            for key, value in body.model_dump(exclude_unset=True).items():
                setattr(account, key, value)
            return AccountView.model_validate(account)

    @app.delete("/api/v1/accounts/{account_id}", response_model_exclude_none=True)
    async def delete_account(account_id: str) -> AccountDeletion:
        return await remove_account(app.state.controller, account_id)

    @app.get("/api/v1/tasks")
    def tasks():
        return [t for t in task_catalog() if not account_scope.get() or t["id"] in SHARED_TASKS]

    @app.get("/api/v1/routine/catalog")
    def routine_catalog():
        from cloud_nte.game.modules.stamina.catalog import target_catalog
        from cloud_nte.planning.combat_profiles import RoleTuning

        return {
            **target_catalog(),
            "steps": STEP_LABELS,
            "categories": CATEGORY_LABELS,
            "presets": PRESETS,
            "combat_profiles": builtin_profiles().model_dump(mode="json"),
            "default_combat_profile": RoleTuning().model_dump(mode="json"),
        }

    @app.get("/api/v1/catalog/profiles")
    def catalog_profiles():
        pack, rules = load_cached_catalog(settings.data_dir)
        return {"version": pack.version if pack else builtin_profiles().version,
                "source": "remote" if pack else "builtin", "profiles": merged_profiles(pack),
                "aliases": team_aliases(pack.profiles if pack else []), "synergies": rules}

    @app.post("/api/v1/catalog/plan-preview", response_model=TeamPlan)
    def plan_preview(body: PlanPreview):
        from cloud_nte.planning.advanced import effective_settings, global_defaults

        with app.state.sessions() as db:
            advanced = global_defaults(db)
            nickname = body.protagonist_name
            if body.account_id:
                account = db.get(Account, body.account_id)
                if not account:
                    raise HTTPException(404, "账号不存在")
                advanced = effective_settings(account, advanced)
                nickname = nickname or account.protagonist_name
        pack, rules = load_cached_catalog(settings.data_dir)
        return AutoTeamScheduler.plan_team(
            body.names, v2_profiles=pack, synergies=rules, protagonist_name=nickname,
            custom_overrides=body.custom_overrides or advanced.combat.character_profiles,
            preferred_main_dps=(body.preferred_main_dps if "preferred_main_dps" in body.model_fields_set
                                else advanced.combat.preferred_main_dps),
        )

    @app.post("/api/v1/routine/trackless-realm/preview", response_model=RealmPreview)
    def trackless_preview(body: RealmPreviewRequest):
        from cloud_nte.planning.advanced import effective_settings, global_defaults
        from cloud_nte.runtime.browser import TaskError

        scoped = account_scope.get()
        if scoped and scoped != body.account_id:
            raise HTTPException(403, "仅能预览当前分享账号")
        period, nickname = None, None
        with app.state.sessions() as db:
            advanced = global_defaults(db)
            if body.account_id:
                account = db.get(Account, body.account_id)
                if not account:
                    raise HTTPException(404, "账号不存在")
                advanced = effective_settings(account, advanced)
                nickname = account.protagonist_name
                if body.snapshot is None:
                    try:
                        period = latest_snapshot(settings.data_dir / "profiles" / account.id,
                                                 account.expected_uid, body.config)
                    except TaskError as error:
                        raise HTTPException(409, error.message) from error
        pack, rules = load_cached_catalog(settings.data_dir)
        return preview_trackless_realm(
            body, Strategy(pack, rules, advanced.combat.character_profiles, nickname), period,
        )

    @app.post("/api/v1/routine/combat-profiles/validate", response_model=ProfilePack)
    def validate_combat_profiles(body: ProfilePack):
        return body

    @app.get("/api/v1/accounts/{account_id}/routine", response_model=RoutineConfig)
    def account_routine(account_id: str):
        with app.state.sessions() as db:
            account = db.get(Account, account_id)
            if not account:
                raise HTTPException(404, "账号不存在")
            from cloud_nte.planning.advanced import effective_routine
            return effective_routine(account)

    @app.get("/api/v1/accounts/{account_id}/activity", response_model=AccountActivity)
    def account_activity(account_id: str):
        with app.state.sessions() as db:
            account = db.get(Account, account_id)
            if not account:
                raise HTTPException(404, "账号不存在")
            return activity_summary(db, account)

    def save_routine(
        account_id: str, body: RoutineConfig | None = None, preset_id: str | None = None
    ):
        with app.state.sessions.begin() as db:
            account = db.get(Account, account_id)
            if not account:
                raise HTTPException(404, "账号不存在")
            if db.scalar(select(Run).where(Run.account_id == account_id, Run.status.in_(ACTIVE))):
                raise HTTPException(409, "账号有活动任务，请结束后再修改日常配置")
            config = body or RoutineConfig.model_validate(account.routine_config or {})
            if preset_id:
                config = apply_preset(config, preset_id)
            account.routine_config = config.model_dump(mode="json")
            from cloud_nte.planning.plans import ensure_default_plan, legacy_modules

            plan = ensure_default_plan(db, account)
            plan.content = {**plan.content, "defaults": account.routine_config,
                            "modules": [m.model_dump() for m in legacy_modules(config)]}
            plan.revision += 1
            return config

    @app.put("/api/v1/accounts/{account_id}/routine", response_model=RoutineConfig)
    def update_routine(account_id: str, body: RoutineConfig):
        return save_routine(account_id, body=body)

    @app.post(
        "/api/v1/accounts/{account_id}/routine/presets/{preset_id}", response_model=RoutineConfig
    )
    def set_routine_preset(account_id: str, preset_id: str):
        return save_routine(account_id, preset_id=preset_id)

    @app.get("/api/v1/accounts/{account_id}/routine/preview", response_model=PlanResolution)
    def preview_routine(account_id: str):
        return resolve_plan(account_routine(account_id), datetime.now(timezone.utc), preview=True)

    @app.get("/api/v1/queue/stats", response_model=CloudQueueStats)
    def cloud_queue_stats():
        with app.state.sessions() as db:
            return queue_statistics(db, settings.log_retention_days)

    @app.get("/api/v1/runs", response_model=list[RunView])
    def runs():
        with app.state.sessions() as db:
            preferences, now = read_preferences(db), time.time()
            rows = db.scalars(select(Run).where(visible_history(preferences, now))
                              .order_by(Run.created_at.desc(), Run.id.desc()).limit(200))
            return JSONResponse([full_run_view(run, preferences, now).model_dump(mode="json") for run in rows])

    @app.post("/api/v1/runs", response_model=RunView, status_code=202)
    def add_run(body: RunInput):
        if account_scope.get() and body.task_id not in SHARED_TASKS:
            raise HTTPException(403, "分享链接不能启动诊断任务")
        with app.state.sessions.begin() as db:
            if body.task_id == "routine_plan" and (body.params.get("week_revision") or body.params.get("request_id")):
                db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            run = app.state.controller.enqueue(db, **body.model_dump())
            return RunView.model_validate(run)

    @app.get("/api/v1/runs/{run_id}", response_model=RunView)
    def get_run(run_id: str):
        with app.state.sessions() as db:
            run = db.get(Run, run_id)
            if not run:
                raise HTTPException(404, "运行记录不存在")
            view = detail_run_view(db, run, read_preferences(db), time.time())
            return JSONResponse(view.model_dump(mode="json"))

    @app.post("/api/v1/runs/{run_id}/cancel")
    def cancel_run(run_id: str):
        with app.state.sessions.begin() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            run = db.get(Run, run_id)
            if not run:
                raise HTTPException(404, "运行记录不存在")
            app.state.controller.cancel(db, run)
        return {"ok": True}

    @app.delete("/api/v1/runs/{run_id}")
    def delete_run(run_id: str):
        with app.state.sessions.begin() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            run = db.get(Run, run_id)
            if not run:
                raise HTTPException(404, "运行记录不存在")
            if run.status != "queued":
                raise HTTPException(409, "仅支持删除排队中的任务")
            app.state.controller.delete_queued(db, run)
        return {"ok": True}

    @app.post("/api/v1/runs/{run_id}/retry", response_model=RunView, status_code=202)
    def retry_run(run_id: str):
        with app.state.sessions.begin() as db:
            previous = db.get(Run, run_id)
            if not previous:
                raise HTTPException(404, "运行记录不存在")
            if previous.status in ACTIVE:
                raise HTTPException(409, "任务仍在执行或排队")
            if result_expiration(previous, read_preferences(db), time.time())[1]:
                raise HTTPException(410, "执行结果和重试配置已超过保留期")
            params = dict(previous.params)
            params.pop("request_id", None)
            if previous.task_id == "routine_plan" and params.get("modules") is not None:
                from cloud_nte.planning.plans import current_modules

                params["modules"] = current_modules(params["modules"])
                if not params["modules"]:
                    raise HTTPException(422, "此次编排中的模块均已移除")
            run = app.state.controller.enqueue(db, previous.account_id, previous.task_id, params, source="retry")
            return RunView.model_validate(run)

    @app.get("/api/v1/runs/{run_id}/modules")
    def run_modules(run_id: str):
        from cloud_nte.planning.plans import PlanInput
        from cloud_nte.planning.week_plan import effective_params

        with app.state.sessions() as db:
            run = db.get(Run, run_id)
            if run is not None and result_expiration(run, read_preferences(db), time.time())[1]:
                raise HTTPException(410, "模块编排记录已超过保留期")
            if run is None or not (run.config_snapshot or {}).get("plan"):
                raise HTTPException(404, "此运行没有模块编排记录")
            plan = PlanInput.from_stored(run.config_snapshot["plan"])
            return [{"id": m.id, "kind": m.kind, "enabled": True, "params": effective_params(plan.defaults, m)}
                    for m in sorted(plan.modules, key=lambda m: m.kind != "cloud_check") if m.enabled]

    @app.get("/api/v1/runs/{run_id}/events", response_model=list[EventView])
    def events(run_id: str, after: int = 0):
        with app.state.sessions() as db:
            rows = db.scalars(select(RunEvent).where(RunEvent.run_id == run_id, RunEvent.id > after)
                             .order_by(RunEvent.id).limit(500))
            return JSONResponse([EventView.model_validate(row).model_dump(mode="json") for row in rows])

    @app.get("/api/v1/runs/{run_id}/artifact")
    def artifact(run_id: str, name: str | None = None):
        with app.state.sessions() as db:
            run = db.get(Run, run_id)
            if not run:
                raise HTTPException(404, "没有留存的游戏截图")
            result = run.result or {}
            filename = name or run.id + ".png"
            allowed = {
                result.get("artifact"),
                *result.get("input_evidence", {}).values(),
                *result.get("evidence", {}).values(),
            }
            for step in result.get("steps") or ():
                if isinstance(step, dict) and isinstance(step.get("details"), dict):
                    step_details = step["details"]
                    for key in ("screenshot", "recovery_screenshot", "entry_evidence"):
                        val = step_details.get(key)
                        if isinstance(val, str):
                            allowed.add(val)
            if not filename.startswith(run.id) or "/" in filename or "\\" in filename:
                raise HTTPException(404, "没有留存的游戏截图")
            if filename not in allowed:
                for details in db.scalars(
                    select(RunEvent.details).where(RunEvent.run_id == run_id).execution_options(yield_per=128)
                ):
                    if not isinstance(details, dict):
                        continue
                    for container in (details, details.get("details"), details.get("task_phase")):
                        if isinstance(container, dict):
                            for key in ("screenshot", "recovery_screenshot", "entry_evidence"):
                                val = container.get(key)
                                if isinstance(val, str):
                                    allowed.add(val)
                    if filename in allowed:
                        break
            if filename not in allowed:
                raise HTTPException(404, "没有留存的游戏截图")
            path = (settings.data_dir / "artifacts" / filename).resolve()
            root = (settings.data_dir / "artifacts").resolve()
            if not path.is_relative_to(root) or not path.is_file():
                raise HTTPException(404, "截图已过期或不存在")
            return FileResponse(path, media_type="image/png")

    @app.get("/api/v1/runs/{run_id}/stream")
    async def stream(
        run_id: str, request: Request, after: int = Query(0, ge=0), channel: Channel | None = None,
        level: Level | None = None, q: str = Query("", max_length=160),
    ):
        try:
            cursor = int(request.headers.get("last-event-id", str(after)))
        except ValueError:
            raise HTTPException(400, "无效事件游标")

        async def generate():
            nonlocal cursor
            while not await request.is_disconnected():
                if not authorized(app, request):
                    return
                with app.state.sessions() as db:
                    batch = list(db.scalars(matching_events(run_id, channel, level, q)
                                            .where(RunEvent.id > cursor).order_by(RunEvent.id).limit(500)))
                for event in batch:
                    cursor = event.id
                    data = json.dumps(EventView.model_validate(event).model_dump(mode="json"),
                                      ensure_ascii=False, separators=(",", ":"))
                    yield f"id: {cursor}\nevent: log\ndata: {data}\n\n"
                yield ": heartbeat\n\n"
                await asyncio.sleep(1)

        return StreamingResponse(
            generate(), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"}
        )

    @app.get("/api/v1/schedules", response_model=list[ScheduleView])
    def schedules():
        from cloud_nte.core.models import RoutinePlan

        with app.state.sessions() as db:
            names = {(account, identity): name for account, identity, name in db.execute(
                select(RoutinePlan.account_id, RoutinePlan.id, RoutinePlan.content["name"].as_string()))}
            return [ScheduleView.model_validate(s).model_copy(update={"plan_name": names.get((s.account_id, s.params.get("plan_id")))})
                    for s in db.scalars(select(Schedule).order_by(Schedule.created_at))]

    def save_schedule(body, schedule_id=None):
        if body.task_id not in TASKS or not TASKS[body.task_id]["schedulable"]:
            raise HTTPException(422, "该任务不能定时运行")
        params = validate_task(body.task_id, body.params)
        with app.state.sessions.begin() as db:
            if not db.get(Account, body.account_id):
                raise HTTPException(404, "账号不存在")
            schedule = db.get(Schedule, schedule_id) if schedule_id else Schedule()
            if schedule is None:
                raise HTTPException(404, "计划不存在")
            if schedule_id and schedule.task_id == "routine_plan":
                from cloud_nte.core.models import RoutinePlan
                from cloud_nte.planning.plans import (
                    PlanInput,
                    check_activity_schedule,
                    sync_schedules,
                )

                if (body.task_id != schedule.task_id or body.account_id != schedule.account_id
                        or params != validate_task(schedule.task_id, schedule.params)):
                    raise HTTPException(422, "清单排程请在任务清单中修改")
                plan = db.get(RoutinePlan, schedule.params["plan_id"])
                if plan.content.get("weekday"):
                    raise HTTPException(409, "请在每周计划中修改此时段")
                document = PlanInput.from_stored(plan.content)
                timing = next(t for t in document.timings if t.id == schedule.params["timing_id"])
                timing.cron, timing.timezone, timing.enabled = body.cron, body.timezone, body.enabled
                check_activity_schedule(document, PlanInput.from_stored(plan.content))
                plan.content = PlanInput.model_validate(document.model_dump()).model_dump(mode="json")
                plan.revision += 1
                sync_schedules(db, plan)
                db.flush()
                return ScheduleView.model_validate(schedule)
            if body.task_id not in {"daily_routine", "city_vitality"} and (
                schedule_id is None or body.task_id != schedule.task_id
            ):
                raise HTTPException(
                    422, "请通过每周计划编排任务，已有高级规则可以保留原任务"
                )
            for key, value in body.model_dump().items():
                setattr(schedule, key, value)
            schedule.params = params
            schedule.next_run_at = (
                next_occurrence(body.cron, body.timezone, time.time()) if body.enabled else None
            )
            db.add(schedule)
            db.flush()
            return ScheduleView.model_validate(schedule)

    @app.post("/api/v1/schedules", response_model=ScheduleView, status_code=201)
    def add_schedule(body: ScheduleInput):
        return save_schedule(body)

    @app.put("/api/v1/schedules/{schedule_id}", response_model=ScheduleView)
    def update_schedule(schedule_id: str, body: ScheduleInput):
        return save_schedule(body, schedule_id)

    @app.delete("/api/v1/schedules/{schedule_id}")
    def delete_schedule(schedule_id: str):
        with app.state.sessions.begin() as db:
            schedule = db.get(Schedule, schedule_id)
            if not schedule:
                raise HTTPException(404, "计划不存在")
            if schedule.task_id == "routine_plan":
                from cloud_nte.core.models import RoutinePlan

                plan = db.get(RoutinePlan, schedule.params["plan_id"])
                if plan.content.get("weekday"):
                    raise HTTPException(409, "请在每周计划中移除此时段")
                plan.content = {**plan.content, "timings": [t for t in plan.content["timings"]
                    if t["id"] != schedule.params["timing_id"]]}
                plan.revision += 1
            db.delete(schedule)
        return {"ok": True}

    @app.get("/api/v1/diagnostics")
    def diagnostics():
        if account_scope.get():
            return {"version": __version__, "headless": settings.headless,
                    "browser_installed": settings.chrome_path.is_file(),
                    "account_id": account_scope.get(), "auth_required": False}
        versions = {}
        for package in ("playwright", "rapidocr", "onnxruntime", "opencv-python-headless"):
            try:
                versions[package] = importlib.metadata.version(package)
            except importlib.metadata.PackageNotFoundError:
                versions[package] = None
        manifest_file = settings.runtime_dir / "manifest.json"
        manifest = json.loads(manifest_file.read_text()) if manifest_file.exists() else {}
        controller = app.state.controller
        with app.state.sessions() as db:
            concurrency = read_execution(db).concurrency
        return {
            "version": __version__,
            "build_sha": settings.build_sha,
            "platform": platform.platform(),
            "python": platform.python_version(),
            "browser_installed": settings.chrome_path.is_file(),
            "ocr_installed": (settings.runtime_dir / "ocr-config.yaml").is_file(),
            "ocr_profile": settings.ocr_profile,
            "title_timeout_seconds": settings.title_timeout_seconds,
            "world_load_timeout_seconds": settings.world_load_timeout_seconds,
            "runtime": manifest,
            "dependencies": versions,
            "headless": settings.headless,
            "auth_required": settings.auth_enabled,
            "concurrency": concurrency,
            "scheduler_enabled": settings.scheduler_enabled,
            "scheduler_running": controller.scheduler.running,
            "scheduler_lag_seconds": (
                round(time.monotonic() - controller.last_tick, 1)
                if controller.last_tick is not None else None
            ),
            "timezone": settings.timezone,
            "active_run_id": controller.active["run_id"] if controller.active else None,
            "inspection": controller.inspection.status(include_link=False),
            "control_protocol": 2,
            "active_run_ids": list(controller.workers),
            "workers": [{"run_id": run_id, "account_id": worker.get("account_id"),
                         "metrics": worker.get("metrics", {})}
                        for run_id, worker in controller.workers.items()],
            "metrics": controller.metrics,
        }

    @app.get("/api/v1/runs/{run_id}/preview", response_class=Response)
    async def preview(run_id: str, request: Request):
        from cloud_nte.runtime.preview import preview_frame

        worker = app.state.controller.workers.get(run_id)
        if not worker or (account_scope.get() and worker["account_id"] != account_scope.get()):
            raise HTTPException(404, "此运行没有实时画面")
        if worker.get("task_id") == "login" or not worker.get("preview_channels"):
            raise HTTPException(409, "登录任务请使用接管画面")
        frame = await preview_frame(worker)
        headers = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
        if not frame:
            return Response(status_code=204, headers=headers)
        data = frame.data
        headers["ETag"] = '"' + hashlib.blake2s(data, digest_size=12).hexdigest() + '"'
        if request.headers.get("if-none-match") == headers["ETag"]:
            return Response(status_code=304, headers=headers)
        return Response(data, media_type="image/jpeg", headers=headers)

    @app.websocket("/api/v1/runs/{run_id}/handoff")
    async def handoff(websocket: WebSocket, run_id: str):
        origin = websocket.headers.get("origin")
        if (not origin or urlparse(origin).netloc != websocket.headers.get("host")
                or account_scope.get() or not authorized(app, websocket)):
            await websocket.close(code=1008)
            return
        controller = app.state.controller
        worker = controller.workers.get(run_id)
        if not worker:
            await websocket.close(code=1000)
            return
        owner = uuid.uuid4().hex
        await websocket.accept()

        def enqueue(action, data=None):
            return controller.send_control(run_id, {"type": "heist_handoff", "action": action,
                                                   "owner": owner, "data": data})

        async def publish():
            previous = None
            while controller.workers.get(run_id) is worker and authorized(app, websocket):
                state = worker.get("handoff_state", {})
                view = {"state": state.get("state", "unavailable"), "segment": state.get("segment", ""),
                        "reason": state.get("reason", ""), "mine": state.get("owner") == owner,
                        "occupied": bool(state.get("owner"))}
                if view != previous:
                    await websocket.send_json(view)
                    previous = view
                await asyncio.sleep(.12)
            await websocket.close()

        sender = asyncio.create_task(publish())
        try:
            while controller.workers.get(run_id) is worker and authorized(app, websocket):
                raw = await websocket.receive_text()
                if not authorized(app, websocket) or len(raw) > 1024:
                    break
                try:
                    item = json.loads(raw)
                    if not isinstance(item, dict):
                        continue
                    action = item.get("action")
                    if action in ("take", "resume", "drop", "ping"):
                        if not enqueue(action):
                            break
                    elif action == "input":
                        if worker.get("handoff_state", {}).get("owner") != owner:
                            continue
                        data = ControlInput.model_validate(item.get("data")).model_dump()
                        if data["type"] not in {"key_down", "key_up", "pointer_down", "pointer_up",
                                                "pointer_move", "move", "wheel", "release"}:
                            continue
                        if not enqueue(action, data):
                            break
                except (ValueError, TypeError):
                    continue
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            enqueue("drop")
            sender.cancel()
            await asyncio.gather(sender, return_exceptions=True)
            try:
                await websocket.close()
            except RuntimeError:
                pass

    @app.websocket("/api/v1/runs/{run_id}/control")
    async def control(websocket: WebSocket, run_id: str):
        origin = websocket.headers.get("origin")
        if (
            not origin
            or urlparse(origin).netloc != websocket.headers.get("host")
            or not authorized(app, websocket)
        ):
            await websocket.close(code=1008)
            return
        controller = app.state.controller
        with app.state.sessions() as db:
            current_run = db.get(Run, run_id)
            kind = current_run.task_id if current_run else None
        worker = controller.workers.get(run_id) if kind else None
        if worker is None or worker.get("control_owner") is not None:
            # Pre-accept closes become an opaque HTTP 403 in browsers. Only an
            # authorized, scoped session may learn whether a viewer is attached.
            await websocket.accept()
            await websocket.close(code=4404 if worker is None else 4409)
            return
        interactive = kind in {"login", "manual_play"}
        owner = uuid.uuid4().hex
        focus_login = True
        worker["control_owner"] = owner
        # With no viewers the worker stops capturing. A cached frame can
        # belong to a site visited minutes ago; start with the next capture.
        connected_sequence = worker.get("frame_sequence", 0)

        def warn(message):
            if (controller.workers.get(run_id) is worker and
                    time.monotonic() >= worker.get("control_warning_after", 0)):
                worker["control_warning_after"] = time.monotonic() + 15
                with app.state.sessions.begin() as db:
                    controller.event(db, run_id, message, "warning")

        async def send_frames():
            # The run becomes visible before Windows finishes creating the IPC handles.
            while "startup_deadline" in worker:
                if controller.workers.get(run_id) is not worker:
                    await websocket.close(code=1000)
                    return
                await asyncio.sleep(.1)
            if interactive and worker.get("preview_channels"):
                from cloud_nte.runtime.preview import PREVIEW_TIMEOUT, preview_frame

                last_geometry, next_probe, last_image = None, 0., None
                connected_at = time.monotonic()
                last_capture = last_sent = 0.
                while controller.workers.get(run_id) is worker and authorized(app, websocket):
                    started = time.monotonic()
                    if started >= next_probe:
                        if not controller.send_control(run_id, {
                            "type": "view_geometry", "focus_login": focus_login,
                            "captured_at": last_capture,
                        }):
                            warn("画面请求未送达执行进程，请重新连接")
                            await websocket.close(code=1013)
                            return
                        next_probe = started + .5
                    geometry = worker.get("view_geometry")
                    if geometry and geometry != last_geometry:
                        await websocket.send_json(geometry)
                        last_geometry = geometry
                        last_image = None
                    frame = await preview_frame(worker)
                    if frame and last_geometry and frame.captured_at > (last_capture or connected_at):
                        # Equal pixels can be a successful new capture. Cached pixels
                        # retain the old timestamp and must not extend the control lease.
                        if frame.data != last_image:
                            async with asyncio.timeout(10):
                                await websocket.send_bytes(frame.data)
                            last_image = frame.data
                            last_sent = frame.captured_at
                        elif frame.captured_at - last_sent >= 1:
                            await websocket.send_json({"type": "keepalive", "static": True})
                            last_sent = frame.captured_at
                        last_capture = frame.captured_at
                    if time.monotonic() - (last_capture or connected_at) > PREVIEW_TIMEOUT:
                        warn("浏览器已启动，但未收到实时画面，请重新连接或检查浏览器状态")
                        await websocket.close(code=1011)
                        return
                    await asyncio.sleep(max(.001, 1 / 30 - (time.monotonic() - started)))
                await websocket.close(code=1000)
                return
            from cloud_nte.runtime.preview import preview_capture_interval

            frame_interval = preview_capture_interval(settings.ocr_profile == "low_cpu")
            sequence = connected_sequence
            while controller.workers.get(run_id) is worker:
                if not authorized(app, websocket):
                    break
                controller.send_control(run_id, {"type": "frame", "focus_login": focus_login})
                if worker.get("latest_frame") and sequence != worker.get("frame_sequence", 0):
                    sequence = worker.get("frame_sequence", 0)
                    await websocket.send_json(worker["latest_frame"])
                await asyncio.sleep(frame_interval)
            await websocket.close(code=1000)

        async def receive_commands():
            nonlocal focus_login
            last_command = 0.0
            while True:
                raw = await websocket.receive_text()
                if len(raw) > 2048:
                    await websocket.close(code=1009)
                    break
                if not authorized(app, websocket):
                    await websocket.close(code=1008)
                    break
                try:
                    command = ControlInput.model_validate_json(raw).model_dump()
                except ValidationError:
                    continue
                if command["type"] == "frame":
                    focus_login = command["focus_login"]
                    continue
                # A task's live view is passive. Its blur/close events must not
                # release keys owned by the automation running in that Worker.
                if not interactive:
                    continue
                now = time.monotonic()
                if command["type"] == "pointer_move":
                    if now - last_command < .008:
                        continue
                    last_command = now
                if not controller.send_control(run_id, command):
                    warn("控制指令未送达执行进程，请重新连接")
                    await websocket.close(code=1013)
                    break

        tasks = []
        try:
            async with asyncio.timeout(5):
                await websocket.accept()
            tasks = [asyncio.create_task(send_frames()), asyncio.create_task(receive_commands())]
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        except WebSocketDisconnect as exc:
            if exc.code not in (1000, 1001):
                warn(f"实时画面连接意外断开（{exc.code}），可重新连接")
        except (RuntimeError, OSError):
            warn("实时画面连接异常，已释放控制权，请重新连接")
            with suppress(RuntimeError, OSError, WebSocketDisconnect):
                async with asyncio.timeout(1):
                    await websocket.close(code=1011)
        finally:
            for task in tasks:
                task.cancel()
            if interactive:
                controller.send_control(run_id, {"type": "release"})
            if worker.get("control_owner") == owner:
                worker["control_owner"] = None
            await asyncio.shield(asyncio.gather(*tasks, return_exceptions=True))

    @app.get("/{path:path}")
    def frontend(path: str):
        root = settings.frontend_dir.resolve()
        candidate = (root / path).resolve()
        if candidate.is_relative_to(root) and candidate.is_file():
            return FileResponse(candidate)
        if path.startswith("api/"):
            raise HTTPException(404, "接口不存在")
        if (root / "index.html").exists():
            return FileResponse(root / "index.html")
        return JSONResponse(
            {"message": "WebUI 尚未构建，请运行 npm --prefix frontend run build"}, status_code=503
        )

    # Prefix rewriting and account scope must wrap the owner authentication middleware.
    from cloud_nte.web.sharing import AccountScopeMiddleware

    app.user_middleware.sort(key=lambda m: m.cls is not AccountScopeMiddleware)
    return app
