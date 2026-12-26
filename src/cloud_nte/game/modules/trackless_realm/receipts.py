"""Best-effort station history. Only the current game screen drives new runs."""

import contextlib
import hashlib
import logging
import tempfile
import time
from pathlib import Path
from typing import Literal

from pydantic import Field, ValidationError, model_validator

from cloud_nte.runtime.browser import TaskError

from .config import Lane, RealmModel, Route, Season, SupplyId, TracklessRealmConfig
from .snapshot import RealmSnapshot

log = logging.getLogger(__name__)


def journal_path(profile: Path, uid: str, route: Route) -> Path:
    if not uid:
        raise TaskError("account_mismatch", "轨外之境未核对账号")
    identity = hashlib.sha256(str(uid).encode()).hexdigest()[:24]
    return Path(profile) / f"trackless-{identity}-{route}.json"


def team_hash(members) -> str:
    return hashlib.sha256("\0".join(members).encode()).hexdigest()[:24]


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
    evidence_frame: int | None = None
    stop_reason: str | None = None
    at: float = Field(default_factory=time.time)

    @model_validator(mode="before")
    @classmethod
    def remove_legacy_flag(cls, values):
        if isinstance(values, dict) and "pending_action" in values:
            return {key: value for key, value in values.items() if key != "pending_action"}
        return values


class Period(RealmModel):
    snapshot: RealmSnapshot
    observed_at: float
    history: list[Receipt] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def remove_old_intents(cls, values):
        # A v1 journal could contain an interrupted operation. Never replay it or
        # treat it as a lock. The next visit starts with fresh station readings.
        if isinstance(values, dict):
            return {key: value for key, value in values.items() if key != "pending"}
        return values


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
    except (OSError, ValidationError, ValueError):
        log.warning("无法读取轨外之境历史，按当前站票运行")
        return Ledger(route=route)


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
    """Keep a bounded per-season history for WebUI previews and diagnostics."""

    def __init__(self, path: Path, config: TracklessRealmConfig, view: RealmSnapshot):
        # A diagnostic hot reload can leave the in-flight reader on the
        # previous Pydantic class. Rebind its data without repeating a UI action.
        if not isinstance(view, RealmSnapshot):
            view = RealmSnapshot.model_validate(view.model_dump())
        # The selected route, not an OCR deadline, defines the cache key.
        if not view.season:
            view = view.model_copy(update={"season": config.route})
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
            **details,
        )
        self.period.history = [*self.period.history[-95:], receipt]
        temp = None
        try:
            with tempfile.NamedTemporaryFile("wb", dir=self.path.parent, delete=False) as file:
                temp = Path(file.name)
                file.write(self.ledger.model_dump_json().encode("utf-8"))
            temp.replace(self.path)
        except OSError:
            log.warning("本次轨外之境回执未保存，继续当前任务")
        finally:
            if temp:
                with contextlib.suppress(OSError):
                    temp.unlink(missing_ok=True)

    def observed(self, view: RealmSnapshot, stage: str, **details):
        previous = self.period.snapshot.stars
        self.period.snapshot = view
        self.period.observed_at = time.time()
        self.record(stage, record_before=previous, record_after=view.stars, **details)
