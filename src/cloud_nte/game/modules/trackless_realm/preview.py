"""A pure preview shared by WebUI and the last preflight before a challenge."""

from typing import Literal

from pydantic import Field, model_validator

from cloud_nte.planning.combat_profiles import builtin_profiles

from .catalog import SUPPLY_CATALOG, SupplyDefinition
from .config import LAYOUTS, RealmModel, SupplyId, TracklessRealmConfig
from .party import PartySolution, Strategy, solve_parties
from .receipts import Period
from .snapshot import RealmSnapshot
from .supplies import SupplySolution, solve_supplies


class RealmPreviewRequest(RealmModel):
    account_id: str | None = Field(None, min_length=1, max_length=64)
    config: TracklessRealmConfig = Field(default_factory=TracklessRealmConfig)
    snapshot: RealmSnapshot | None = None
    lane_count: int | None = Field(None, ge=1, le=3)

    @model_validator(mode="after")
    def check_snapshot(self):
        if self.snapshot:
            if self.lane_count:
                raise ValueError("实测快照与模拟行数只能选一项")
            if self.snapshot.route != self.config.route or (
                self.config.season and self.snapshot.season != self.config.season
            ):
                raise ValueError("快照路线或赛期不符")
            if self.config.start.station and self.snapshot.station != self.config.start.station:
                raise ValueError("快照站号不符")
        return self


class RealmPreview(RealmModel):
    source: Literal["sample", "observed", "simulation"]
    observed_at: float | None = None
    snapshot: RealmSnapshot
    parties: PartySolution
    supplies: SupplySolution
    characters: list[str]
    supply_ids: list[SupplyId]
    supply_catalog: list[SupplyDefinition]
    warnings: list[str]
    conflicts: list[str]


def preview(
    request: RealmPreviewRequest, strategy: Strategy, period: Period | None = None
) -> RealmPreview:
    config = request.config
    view = request.snapshot
    source, observed_at = "sample", None
    warnings = []
    if (
        not view
        and period
        and not request.lane_count
        and (not config.start.station or period.snapshot.station == config.start.station)
    ):
        view = period.snapshot
        source, observed_at = "observed", period.observed_at
        warnings.append("使用上次只读记录，运行时会重新核对开放行、队伍和库存")
    if not view:
        source = "simulation"
        view = RealmSnapshot(
            route=config.route,
            season=config.season,
            station=config.start.station,
            lanes=list(LAYOUTS[(request.lane_count or 2) - 1]),
            presets=period.snapshot.presets if period else [],
            roster=period.snapshot.roster if period else [],
        )
        warnings.append("模拟行数仅用于试排，尚未核对该站增益、队伍与补给")
    result = solve_parties(config, view, strategy)
    if source == "simulation" and config.team_mode == "game":
        # A simulation has no current lineup to compare. Keep missing players
        # as conflicts when reading a real preparation snapshot.
        result = PartySolution()
        warnings.append("沿用游戏内原队。首次只读预演将逐行读取实际阵容，模拟时不替你选预设。")
    supplies = solve_supplies(config, view, result)
    characters = {item.name for item in [*config.team_pool.roster, *view.roster]}
    characters.update(name for p in view.presets for name in p.members)
    # Direct mode reads the preparation screen without paging through the
    # roster. Keep recognized members available when switching to custom.
    characters.update(
        name
        for lane in view.lanes
        for name in view.lane_info(lane).current or ()
        if not name.startswith("未知槽位")
    )
    characters.update(p.character for p in builtin_profiles().profiles)
    if strategy.pack:
        characters.update(p.character for p in strategy.pack.profiles)
    if strategy.custom:
        characters.update(p.character for p in strategy.custom.profiles)
    return RealmPreview(
        source=source,
        observed_at=observed_at,
        snapshot=view,
        parties=result,
        supplies=supplies,
        characters=sorted(characters),
        supply_ids=[item.name for item in SUPPLY_CATALOG],
        supply_catalog=list(SUPPLY_CATALOG),
        warnings=warnings + result.warnings,
        conflicts=result.conflicts + supplies.conflicts,
    )
