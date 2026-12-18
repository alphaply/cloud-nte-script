"""Compact run lists and account-scoped pages of execution logs."""

import math
import re
import time
from typing import Literal

from fastapi import HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict
from sqlalchemy import and_, func, or_, select

from cloud_nte.core.models import Run, RunEvent
from cloud_nte.core.schemas import EventView, RunView
from cloud_nte.orchestration.preferences import (
    ACTIVE,
    DAY,
    ENDED_AT,
    read_preferences,
    result_expiration,
)

Channel = Literal["execution", "diagnostic"]
Level = Literal["debug", "info", "warning", "error"]


class RunSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    account_id: str
    task_id: str
    plan_name: str | None = None
    status: str
    source: str
    created_at: float
    started_at: float | None
    finished_at: float | None
    result_expires_at: float | None = None


class RunPage(BaseModel):
    items: list[RunSummary]
    next_before: str | None
    daily_total: int | None = None
    daily_completed: int | None = None


class EventPage(BaseModel):
    items: list[EventView]
    next_before: int | None
    head_id: int
    expired: bool = False


def visible_history(preferences, now):
    return or_(Run.status.in_(ACTIVE), and_(
        Run.result_purged_at.is_(None), ENDED_AT > now - preferences.result_retention_days * DAY
    ))


def full_run_view(run, preferences, now):
    expires, expired = result_expiration(run, preferences, now)
    view = RunView.model_validate(run)
    values = {"result_expires_at": expires, "result_expired": expired}
    if expired:
        values.update(result=None, params={})
    return view.model_copy(update=values)


def detail_run_view(db, run, preferences, now):
    view = full_run_view(run, preferences, now)
    if run.status in ACTIVE or view.result_expired or view.result is None:
        return view
    result = dict(view.result)
    from cloud_nte.orchestration.run_report import report_snapshot
    stamina = report_snapshot(None, run)["stamina"]
    if stamina.get("spent") or stamina.get("value") is not None:
        result["stamina_summary"] = stamina
    if "combat_reports" not in result:
        combat = db.execute(select(RunEvent.id, RunEvent.details["combat_summary"].label("combat"))
                            .where(RunEvent.run_id == run.id,
                                   RunEvent.details["combat_summary"].as_string().is_not(None))
                            .order_by(RunEvent.id))
        reports = [{"event_id": row.id, "combat": row.combat} for row in combat]
        if reports:
            result["combat_reports"] = reports
    ended = run.finished_at if run.finished_at is not None else run.created_at
    if ("runtime_metrics" not in result and run.diagnostics_purged_at is None
        and ended + preferences.retention_days * DAY > now):
        recent_metrics = db.scalars(select(RunEvent.details)
            .where(RunEvent.run_id == run.id, RunEvent.details["runtime_metrics"].as_string().is_not(None))
            .order_by(RunEvent.id.desc()).limit(1)).first()
        if recent_metrics:
            result["runtime_metrics"] = recent_metrics["runtime_metrics"]
        else:
            # Older builds reported individual samples instead of a summary.
            legacy = list(db.scalars(select(RunEvent.details)
                .where(RunEvent.run_id == run.id, RunEvent.message == "运行指标")
                .order_by(RunEvent.id.desc()).limit(32)))
            if legacy:
                latest = {key: value for row in reversed(legacy) for key, value in row.items()}
                result["runtime_metrics"] = {"latest": latest, "legacy": True}
    return view.model_copy(update={"result": result})


def summary_query():
    return select(
        Run.id, Run.account_id, Run.task_id, Run.config_snapshot["plan"]["name"].as_string().label("plan_name"),
        Run.status, Run.source, Run.created_at, Run.started_at, Run.finished_at, Run.result_purged_at,
    )


def summary(row, preferences, now):
    expires, _ = result_expiration(row, preferences, now)
    return RunSummary.model_validate(row).model_copy(update={"result_expires_at": expires})


def history_cursor(value):
    timestamp, sep, identity = value.partition(":")
    try:
        created = float(timestamp)
    except ValueError:
        created = math.nan
    if not sep or not math.isfinite(created) or not re.fullmatch(r"[0-9a-f]{32}", identity):
        raise HTTPException(422, "无效的执行记录游标")
    return created, identity


def matching_events(run_id, channel=None, level=None, q=""):
    query = select(RunEvent).where(RunEvent.run_id == run_id)
    if channel:
        message = RunEvent.message
        diagnostic = and_(RunEvent.level.not_in(("warning", "error")), or_(
            RunEvent.level == "debug", message == "运行指标",
            RunEvent.details["runtime_metrics"].as_string().is_not(None),
            RunEvent.details["combat_event"].as_string().is_not(None),
            message.startswith("排轴输入："), message.op("GLOB")("营内 [0-9]*.[0-9]*，车位 *"),
            *(message.startswith(prefix) for prefix in (
                "公路直行，车位 ", "帐篷西侧向北，车位 ", "上坡，车位 ", "门前，车位 ",
                "营内停车地图复核 ", "移动后车框横移 ", "画面已确认镜头移动，路景横移 ",
                "镜头输入已发送，目标向",
            )),
            message == "放大地图视野已稳定，已重新读取车位和车头",
            message.op("GLOB")("靠车已执行 [WASD] *"),
        ))
        query = query.where(diagnostic if channel == "diagnostic" else ~diagnostic)
    if level:
        query = query.where(RunEvent.level == level)
    if q.strip():
        query = query.where(RunEvent.message.contains(q.strip(), autoescape=True))
    return query


def install_history_routes(app):
    @app.get("/api/v1/runs/active", response_model=list[RunSummary])
    def active_runs():
        with app.state.sessions() as db:
            rows = db.execute(summary_query().where(Run.status.in_(ACTIVE))
                              .order_by(Run.created_at.desc(), Run.id.desc()))
            return [RunSummary.model_validate(row) for row in rows]

    @app.get("/api/v1/runs/history", response_model=RunPage)
    def history(
        before: str | None = Query(None, max_length=80), limit: int = Query(25, ge=1, le=100),
        account_id: str | None = Query(None, max_length=32), task_id: str | None = Query(None, max_length=80),
        status: str | None = Query(None, max_length=32), start: float | None = None, end: float | None = None,
        latest_per_account: bool = False, today_from: float | None = None,
    ):
        if ((start is not None and not math.isfinite(start)) or (end is not None and not math.isfinite(end))
            or (start is not None and end is not None and start >= end)
            or (today_from is not None and not math.isfinite(today_from))):
            raise HTTPException(422, "无效的日期范围")
        now = time.time()
        with app.state.sessions() as db:
            preferences = read_preferences(db)
            query = summary_query().where(visible_history(preferences, now))
            if latest_per_account:
                ranked = select(Run.id, func.row_number().over(
                    partition_by=Run.account_id, order_by=(Run.created_at.desc(), Run.id.desc()),
                ).label("position")).where(Run.status.not_in(ACTIVE), visible_history(preferences, now)).subquery()
                query = query.join(ranked, ranked.c.id == Run.id).where(ranked.c.position == 1)
            for value, column in ((account_id, Run.account_id), (task_id, Run.task_id), (status, Run.status)):
                if value is not None:
                    query = query.where(column == value)
            if start is not None:
                query = query.where(Run.created_at >= start)
            if end is not None:
                query = query.where(Run.created_at < end)
            if before is not None:
                created, identity = history_cursor(before)
                query = query.where(or_(Run.created_at < created, and_(Run.created_at == created, Run.id < identity)))
            rows = db.execute(query.order_by(Run.created_at.desc(), Run.id.desc()).limit(limit + 1)).all()
            items = [summary(row, preferences, now) for row in rows[:limit]]
            last = items[-1] if items else None
            daily_total = daily_completed = None
            if today_from is not None:
                daily_total, daily_completed = db.execute(select(
                    func.count(Run.id), func.count(Run.id).filter(Run.status == "succeeded"),
                ).where(Run.created_at >= today_from, Run.created_at <= now,
                        Run.task_id.in_(("daily_routine", "routine_plan")))).one()
            page = RunPage(items=items, next_before=(f"{last.created_at!r}:{last.id}"
                                                     if last and len(rows) > limit else None),
                           daily_total=daily_total, daily_completed=daily_completed)
            return JSONResponse(page.model_dump(mode="json"))

    @app.get("/api/v1/runs/{run_id}/event-page", response_model=EventPage)
    def event_page(
        run_id: str, before: int | None = Query(None, ge=1), limit: int = Query(100, ge=1, le=200),
        channel: Channel | None = None, level: Level | None = None, q: str = Query("", max_length=160),
    ):
        with app.state.sessions() as db:
            run = db.get(Run, run_id)
            if run is None:
                raise HTTPException(404, "运行记录不存在")
            ended = run.finished_at if run.finished_at is not None else run.created_at
            if run.status not in ACTIVE and (run.diagnostics_purged_at is not None
               or ended + read_preferences(db).retention_days * DAY <= time.time()):
                return EventPage(items=[], next_before=None, head_id=0, expired=True)
            head = db.scalar(select(func.max(RunEvent.id)).where(RunEvent.run_id == run_id)) or 0
            query = matching_events(run_id, channel, level, q).where(RunEvent.id <= head)
            if before is not None:
                query = query.where(RunEvent.id < before)
            rows = list(db.scalars(query.order_by(RunEvent.id.desc()).limit(limit + 1)))
            page = EventPage(items=[EventView.model_validate(row) for row in reversed(rows[:limit])],
                             next_before=rows[limit - 1].id if len(rows) > limit else None,
                             head_id=head)
            return JSONResponse(page.model_dump(mode="json"))
