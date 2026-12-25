"""Checklist editor API, account forecasts and optional diagnostics."""

from copy import deepcopy
from typing import Literal

from fastapi import Body, HTTPException, Query
from sqlalchemy import select, update

from cloud_nte.core.models import (
    Account,
    AppPreference,
    OverworldPeriod,
    RoutinePlan,
    Run,
    RunEvent,
)
from cloud_nte.orchestration.preferences import DiagnosticPreferences, read_preferences
from cloud_nte.planning.advanced import effective_plan, effective_settings, merge_fields
from cloud_nte.planning.plans import (
    MODULE_EXPIRY,
    MODULE_FIELDS,
    MODULE_LABELS,
    ModuleCatalog,
    ModuleInstance,
    PlanInput,
    account_defaults,
    check_activity_schedule,
    module_notice,
    plan_view,
    preset,
    sync_schedules,
)
from cloud_nte.planning.routine import RoutineConfig


def install_plan_routes(app):
    def account_or_404(db, account_id):
        account = db.get(Account, account_id)
        if not account:
            raise HTTPException(404, "账号不存在")
        return account

    def owned_plan(db, account_id, plan_id):
        account_or_404(db, account_id)
        plan = db.get(RoutinePlan, plan_id)
        if plan is None or plan.account_id != account_id:
            raise HTTPException(404, "清单不存在")
        return plan

    def prepare_plan(account, body):
        # Absence of a defaults document means this plan follows the account.
        # Older clients sending their own document keep its explicit values.
        if "defaults" not in body.model_fields_set and "inherit_advanced" not in body.model_fields_set:
            body.inherit_advanced = True
            body.defaults = account_defaults(account)[0]
        if "timeout_seconds" not in body.model_fields_set and "inherit_timeout" not in body.model_fields_set:
            body.inherit_timeout = True
        if body.inherit_timeout:
            body.timeout_seconds = effective_settings(account).execution.default_timeout_minutes * 60
        return body

    @app.get("/api/v1/modules", response_model=ModuleCatalog)
    def modules():
        from cloud_nte.planning.module_help import HELP, REQUIREMENTS

        return {
            "modules": [
                {
                    "kind": kind,
                    "name": MODULE_LABELS[kind],
                    "fields": sorted(MODULE_FIELDS.get(kind, [])),
                    "available": (notice := module_notice(kind)) is None,
                    "notice": notice,
                    "expires_at": MODULE_EXPIRY.get(kind),
                    "requirement": REQUIREMENTS[kind],
                    "help": {"summary": HELP[kind][0], "description": HELP[kind][1]},
                }
                for kind in ModuleInstance.model_fields["kind"].annotation.__args__
            ],
            "defaults": RoutineConfig().model_dump(mode="json"),
        }

    @app.get("/api/v1/accounts/{account_id}/volleyball-players")
    def volleyball_players(account_id: str):
        from cloud_nte.game.modules.volleyball.roster import read_roster, roster_path

        with app.state.sessions() as db:
            account = account_or_404(db, account_id)
            profile = app.state.settings.data_dir / "profiles" / account.id
            return read_roster(roster_path(profile, account.expected_uid))

    @app.get("/api/v1/accounts/{account_id}/auction-analysis")
    def auction_analysis(
        account_id: str,
        start: int = Query(ge=0),
        end: int = Query(ge=1),
        mode: Literal["dividend", "profit", "red"] | None = None,
    ):
        from cloud_nte.game.modules.auction.analytics import account_analysis

        if not 0 < end - start <= 8 * 86400:
            raise HTTPException(422, "请选择一个统计周")
        with app.state.sessions() as db:
            uid = account_or_404(db, account_id).expected_uid
        path = app.state.settings.data_dir / "auction.sqlite3"
        return account_analysis(path, uid, start, end, mode)

    @app.post("/api/v1/accounts/{account_id}/auction-analysis/storage-cleared")
    def auction_storage_cleared(
        account_id: str, version: str = Body(embed=True, pattern=r"^[0-9a-f]{64}$")
    ):
        from cloud_nte.game.modules.auction.ledger import confirm_storage
        from cloud_nte.runtime.browser import TaskError

        with app.state.sessions() as db:
            uid = account_or_404(db, account_id).expected_uid
        try:
            confirm_storage(app.state.settings.data_dir / "auction.sqlite3", uid, version)
        except TaskError as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"confirmed": True}

    @app.get("/api/v1/accounts/{account_id}/police-teams")
    def police_teams(account_id: str) -> dict[int, list[str]]:
        with app.state.sessions() as db:
            account = account_or_404(db, account_id)
            periods = db.scalars(select(OverworldPeriod.progress).where(
                OverworldPeriod.account_id == account.id, OverworldPeriod.game_uid == account.expected_uid,
                OverworldPeriod.period.like("v2:%")).order_by(OverworldPeriod.period.desc()).limit(7))
            teams = {}
            for period in periods:
                for run in reversed(period.get("rounds", [])):
                    party = run.get("party") or run.get("telemetry", {}).get("prepare", {}).get("party") or {}
                    slot, members = party.get("slot"), party.get("members")
                    if slot in range(1, 7) and slot not in teams and members:
                        teams[slot] = members
            return teams

    @app.get("/api/v1/accounts/{account_id}/plans")
    def plans(account_id: str):
        with app.state.sessions() as db:
            account = account_or_404(db, account_id)
            return [
                plan_view(p, account)
                for p in db.scalars(
                    select(RoutinePlan)
                    .where(RoutinePlan.account_id == account_id)
                    .order_by(RoutinePlan.created_at)
                )
            ]

    @app.get("/api/v1/accounts/{account_id}/plans/presets/{name}")
    def plan_preset(account_id: str, name: str):
        if name not in {"daily", "evening", "saturday"}:
            raise HTTPException(404, "方案不存在")
        with app.state.sessions() as db:
            account = account_or_404(db, account_id)
            return preset(name, account_defaults(account)[0]).model_dump(mode="json")

    @app.post("/api/v1/accounts/{account_id}/plans", status_code=201)
    def add_plan(account_id: str, body: PlanInput):
        if body.weekday is not None:
            raise HTTPException(422, "请在每周计划中创建时段")
        with app.state.sessions.begin() as db:
            account = account_or_404(db, account_id)
            body = prepare_plan(account, body)
            check_activity_schedule(body)
            plan = RoutinePlan(account_id=account_id, content=body.model_dump(mode="json"))
            db.add(plan)
            db.flush()
            sync_schedules(db, plan)
            return plan_view(plan)

    @app.put("/api/v1/accounts/{account_id}/plans/{plan_id}")
    def update_plan(account_id: str, plan_id: str, body: PlanInput):
        with app.state.sessions.begin() as db:
            plan = owned_plan(db, account_id, plan_id)
            if plan.content.get("weekday") or body.weekday is not None:
                raise HTTPException(409, "请在每周计划中修改此时段")
            if body.expected_revision is not None and body.expected_revision != plan.revision:
                raise HTTPException(409, "清单已在其他页面修改，请刷新后编辑")
            body = prepare_plan(account_or_404(db, account_id), body)
            check_activity_schedule(body, PlanInput.from_stored(plan.content))
            revision = plan.revision
            updated = db.execute(
                update(RoutinePlan)
                .where(
                    RoutinePlan.id == plan.id,
                    RoutinePlan.revision == revision,
                )
                .values(content=body.model_dump(mode="json"), revision=revision + 1)
                .execution_options(synchronize_session=False)
            )
            if updated.rowcount != 1:
                raise HTTPException(409, "清单已在其他页面修改，请刷新后编辑")
            db.refresh(plan)
            sync_schedules(db, plan)
            return plan_view(plan)

    @app.delete("/api/v1/accounts/{account_id}/plans/{plan_id}")
    def delete_plan(account_id: str, plan_id: str):
        with app.state.sessions.begin() as db:
            plan = owned_plan(db, account_id, plan_id)
            if plan.content.get("weekday"):
                raise HTTPException(409, "请在每周计划中移除此时段")
            if plan.is_default:
                raise HTTPException(409, "默认清单可以停用或编辑，不能删除")
            plan.content = {**plan.content, "timings": []}
            sync_schedules(db, plan)
            db.delete(plan)
        return {"ok": True}

    @app.post("/api/v1/accounts/{account_id}/plans/preview")
    def preview(account_id: str, body: PlanInput):
        from cloud_nte.planning.plan_reporting import forecast

        with app.state.sessions() as db:
            account = account_or_404(db, account_id)
            return forecast(db, account, effective_plan(account, prepare_plan(account, body)))

    @app.post("/api/v1/accounts/{account_id}/stamina-preview")
    def stamina_preview(
        account_id: str, body: RoutineConfig, weekday: int | None = Query(None, ge=1, le=7)
    ):
        from cloud_nte.game.modules.stamina.planning import preview
        from cloud_nte.web.account_activity import activity_summary

        with app.state.sessions() as db:
            account = account_or_404(db, account_id)
            defaults, _, common = account_defaults(account)
            fields = merge_fields(defaults.model_dump(), common.get("stamina", {}))
            body = RoutineConfig.model_validate(merge_fields(fields, body.model_dump(exclude_unset=True)))
            latest = db.scalar(select(RunEvent).join(Run).where(
                Run.account_id == account_id,
                RunEvent.details["account_uid"].as_string() == account.expected_uid,
                RunEvent.details["cultivation_snapshot"].as_string().is_not(None),
            ).order_by(RunEvent.id.desc()).limit(1))
            snapshot = latest.details["cultivation_snapshot"] if latest else None
            activity = activity_summary(db, account, weeks=1)
            resources = {
                row["resource"]: {"value": row["value"], "observed_at": row["observed_at"], "capacity": row["capacity"]}
                for row in activity["resources"] if row["resource"] in {"stamina", "weekly_remaining"}
            }
            return preview(body, snapshot, resources=resources, weekday=weekday,
                           confirmed_weekly=activity["weeks"][0]["totals"]["weekly_claims"])

    @app.get("/api/v1/accounts/{account_id}/statistics")
    def statistics(account_id: str):
        from cloud_nte.planning.plan_reporting import statistics_summary

        with app.state.sessions() as db:
            return statistics_summary(db, account_or_404(db, account_id))

    @app.get("/api/v1/settings/diagnostics", response_model=DiagnosticPreferences)
    def diagnostic_settings():
        with app.state.sessions() as db:
            return read_preferences(db)

    @app.put("/api/v1/settings/diagnostics", response_model=DiagnosticPreferences)
    def update_diagnostic_settings(body: DiagnosticPreferences):
        with app.state.sessions.begin() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            preferences = read_preferences(db).model_copy(update=body.model_dump(exclude_unset=True))
            row = db.get(AppPreference, "diagnostics")
            if row is None:
                row = AppPreference(key="diagnostics")
                db.add(row)
            row.value = preferences.model_dump()
        return preferences

    @app.get("/api/v1/runs/{run_id}/metrics")
    def metrics(run_id: str):
        with app.state.sessions() as db:
            if db.get(Run, run_id) is None:
                raise HTTPException(404, "运行不存在")
            rows = list(
                db.scalars(
                    select(RunEvent)
                    .where(
                        RunEvent.run_id == run_id,
                        RunEvent.details["runtime_metrics"].as_string().is_not(None),
                    )
                    .order_by(RunEvent.id.desc())
                    .limit(360)
                )
            )
            return [
                {"at": row.created_at, **deepcopy(row.details["runtime_metrics"].get("latest", {}))}
                for row in reversed(rows)
            ]
