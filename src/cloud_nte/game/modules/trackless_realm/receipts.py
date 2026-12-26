"""Single-writer, account-bound station journal. No screenshots or cloud identifiers."""

import hashlib
import os
import tempfile
import time
from pathlib import Path
from typing import Literal

from pydantic import Field, ValidationError

from cloud_nte.runtime.browser import TaskError

from .config import Lane, RealmModel, Route, Season, SupplyId, TracklessRealmConfig
from .snapshot import RealmSnapshot


def journal_path(profile: Path, uid: str, route: Route) -> Path:
    if not uid:
        raise TaskError("account_mismatch", "轨外之境未核对账号")
    identity = hashlib.sha256(str(uid).encode()).hexdigest()[:24]
    return Path(profile) / f"trackless-{identity}-{route}.json"


def team_hash(members) -> str:
    return hashlib.sha256("\0".join(members).encode()).hexdigest()[:24]


class Intent(RealmModel):
    kind: Literal["apply_preset", "supply", "challenge"]
    station: int
    lane: Lane | None
    team_hash: str | None
    stars: int
    buff_id: SupplyId | None = None
    cost: int = Field(0, ge=0)
    balance: int | None = Field(None, ge=0)


class Receipt(RealmModel):
    route: Route
    season: Season
    station: int
    stage: str
    lane: Lane | None = None
    wave: int | None = None
    attempt: int = 0
    team_hash: str | None = None
    buff_id: SupplyId | None = None
    previous_buff: SupplyId | None = None
    buff_reasons: list[str] = Field(default_factory=list)
    planned_cost: int = Field(default=0, ge=0)
    record_before: int | None = None
    record_after: int | None = None
    pending_action: Intent | None = None
    evidence_frame: int | None = None
    stop_reason: str | None = None
    at: float = Field(default_factory=time.time)


class Period(RealmModel):
    snapshot: RealmSnapshot
    observed_at: float
    history: list[Receipt] = Field(default_factory=list)
    pending: Intent | None = None


class Ledger(RealmModel):
    version: Literal[1] = 1
    route: Route
    seasons: dict[Season, Period] = Field(default_factory=dict)


def load_ledger(path: Path, route: Route) -> Ledger:
    try:
        ledger = Ledger.model_validate_json(path.read_bytes())
        if ledger.route != route or any(
            p.snapshot.season != season or p.snapshot.route != route
            for season, p in ledger.seasons.items()
        ):
            raise ValueError("分区不一致")
        return ledger
    except FileNotFoundError:
        return Ledger(route=route)
    except (OSError, ValidationError, ValueError) as exc:
        raise TaskError("state_unconfirmed", "轨外之境回执损坏或无法读取，已保留原文件") from exc


def latest_snapshot(profile: Path, uid: str, config: TracklessRealmConfig) -> Period | None:
    if not uid:
        return None
    ledger = load_ledger(journal_path(profile, uid, config.route), config.route)
    return max(
        (
            period
            for key, period in ledger.seasons.items()
            if (not config.season or key == config.season)
            and (config.route == "permanent" or (period.snapshot.expires_at or 0) > time.time())
        ),
        key=lambda period: period.observed_at,
        default=None,
    )


class RealmJournal:
    """The browser's exclusive profile lock is held for the entire read/modify/write."""

    def __init__(self, path: Path, config: TracklessRealmConfig, view: RealmSnapshot):
        if (
            not view.season
            or view.route != config.route
            or not view.station
            or view.stars is None
            or (view.route == "limited" and (view.expires_at or 0) <= time.time())
            or (config.season and config.season != view.season)
        ):
            raise TaskError("trackless_identity", "未核对路线、赛期、站号或印鉴")
        self.path = path
        self.config = config
        self.ledger = load_ledger(path, config.route)
        self.period = self.ledger.seasons.setdefault(
            view.season, Period(snapshot=view, observed_at=time.time())
        )
        self.period.snapshot = view
        self.period.observed_at = time.time()
        self.record("prepared")

    def record(self, stage: str, **details):
        view = self.period.snapshot
        receipt = Receipt(
            route=view.route,
            season=view.season,
            station=view.station,
            stage=stage,
            record_before=details.pop("record_before", view.stars),
            pending_action=self.period.pending,
            **details,
        )
        self.period.history = [*self.period.history[-95:], receipt]
        temp = None
        try:
            with tempfile.NamedTemporaryFile("wb", dir=self.path.parent, delete=False) as file:
                temp = Path(file.name)
                file.write(self.ledger.model_dump_json().encode("utf-8"))
                file.flush()
                os.fsync(file.fileno())
            temp.replace(self.path)
        except OSError as exc:
            raise TaskError("state_unconfirmed", "轨外之境进度保存失败，停止操作") from exc
        finally:
            if temp:
                temp.unlink(missing_ok=True)

    def begin(self, kind, *, lane=None, members=None, frame=None, attempt=0, buff_id=None, cost=0):
        if self.config.stop_after == "preview" or self.period.pending:
            raise TaskError("trackless_pending", "处于只读预演或上次操作待核对，未发送输入")
        view = self.period.snapshot
        intent = Intent(
            kind=kind,
            station=view.station,
            lane=lane,
            team_hash=team_hash(members) if members else None,
            stars=view.stars,
            buff_id=buff_id,
            cost=cost,
            balance=view.feathers,
        )
        self.period.pending = intent
        self.record(
            kind,
            lane=lane,
            team_hash=intent.team_hash,
            evidence_frame=frame,
            attempt=attempt,
            buff_id=buff_id,
            planned_cost=cost,
        )

    def confirm(
        self,
        kind,
        *,
        lane=None,
        members=None,
        stars=None,
        frame=None,
        observed=None,
        discarded_result: int | None = None,
        attempt=0,
    ):
        pending = self.period.pending
        # A known cancelled comparison and a fresh, unchanged route ticket
        # together settle an unsuccessful repeat. Restart reconciliation has
        # no such evidence and still requires strictly better marks.
        discarded = (
            pending is not None
            and kind == "challenge"
            and self.config.policy.allow_record_overwrite
            and discarded_result is not None
            and 0 <= discarded_result <= pending.stars
            and 0 < pending.stars < 3
            and stars == pending.stars
        )
        if (
            not pending
            or pending.kind != kind
            or pending.lane != lane
            or pending.station != self.period.snapshot.station
            or (kind == "apply_preset" and (not members or team_hash(members) != pending.team_hash))
            or (
                kind == "supply"
                and (
                    not observed
                    or pending.balance is None
                    or observed.feathers != pending.balance - pending.cost
                    or not any(
                        i.name == pending.buff_id and i.equipped == lane for i in observed.supplies
                    )
                )
            )
            or (
                kind == "challenge"
                and not discarded
                and (stars is None or not pending.stars < stars <= 3)
            )
        ):
            raise TaskError("trackless_pending", "操作后的四槽或新印鉴与本次意图不符")
        view = self.period.snapshot
        if observed is not None:
            if (
                observed.route,
                observed.season,
                observed.station,
                observed.lanes,
                observed.stars,
            ) != (
                view.route,
                view.season,
                view.station,
                view.lanes,
                view.stars,
            ) or observed.lane_info(lane).current != members:
                raise TaskError("trackless_identity", "套队后回执与现场不一致")
            self.period.snapshot = observed
        if kind == "challenge":
            self.period.snapshot = view.model_copy(update={"stars": stars})
        self.period.observed_at = time.time()
        self.period.pending = None
        self.record(
            kind + "_verified",
            lane=lane,
            team_hash=pending.team_hash,
            record_before=pending.stars,
            record_after=stars,
            buff_id=pending.buff_id,
            planned_cost=pending.cost,
            attempt=attempt,
            evidence_frame=frame,
        )

    def defeat(self, lane: Lane, attempt: int):
        """Only a live two-frame defeat can end a run without a new ticket."""
        pending = self.period.pending
        view = self.period.snapshot
        if (
            not pending
            or pending.kind != "challenge"
            or pending.station != view.station
            or lane not in view.lanes
        ):
            raise TaskError("trackless_pending", "未通关结果与本次挑战不符")
        self.period.pending = None
        self.record("challenge_defeated", lane=lane, attempt=attempt)

    def reconcile(self) -> bool:
        """Only a new, matching observation can settle a lost acknowledgement."""
        pending = self.period.pending
        if not pending:
            return True
        view = self.period.snapshot
        if pending.station == view.station:
            if pending.kind == "challenge" and view.stars > pending.stars:
                self.confirm("challenge", stars=view.stars)
                return True
            if (
                pending.kind == "supply"
                and pending.lane in view.lanes
                and pending.balance is not None
            ):
                if view.feathers == pending.balance - pending.cost and any(
                    i.name == pending.buff_id and i.equipped == pending.lane for i in view.supplies
                ):
                    self.confirm(
                        "supply",
                        lane=pending.lane,
                        observed=view,
                        members=view.lane_info(pending.lane).current,
                    )
                    return True
            if pending.kind == "apply_preset" and pending.lane in view.lanes:
                members = view.lane_info(pending.lane).current
                if members and team_hash(members) == pending.team_hash:
                    self.confirm(pending.kind, lane=pending.lane, members=members)
                    return True
        return False
