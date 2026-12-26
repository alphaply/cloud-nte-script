"""Account observations used by both the game and the read-only planner."""

from typing import Annotated, Literal

from pydantic import AfterValidator, Field, StringConstraints, model_validator

from cloud_nte.core.catalog_schema import Element

from .config import (
    LAYOUTS,
    STATIONS,
    SUPPLY_IDS,
    Character,
    Lane,
    PresetSlot,
    RealmModel,
    RosterMember,
    Route,
    Season,
    SupplyId,
    unique,
    unique_names,
)

Members = Annotated[
    list[Character], Field(min_length=4, max_length=4), AfterValidator(unique_names)
]

# Saved station lineups may intentionally use fewer slots than a world preset.
GenericSlot = Annotated[str, StringConstraints(pattern=r"^未知槽位[1-4]·(up|middle|down)$")]
Lineup = Annotated[
    list[Character | GenericSlot], Field(min_length=1, max_length=4), AfterValidator(unique_names)
]


class Preset(RealmModel):
    slot: PresetSlot
    members: Members


class LaneInfo(RealmModel):
    current: Lineup | None = None
    # Individual occupied slots may be visible even without four known identities.
    occupied_slots: list[Literal[1, 2, 3, 4]] = Field(default_factory=list, max_length=4)
    weaknesses: list[Element] = Field(default_factory=list, max_length=6)
    resonance: list[Annotated[str, Field(min_length=1, max_length=48)]] = Field(
        default_factory=list, max_length=8
    )
    boss: bool = False
    enemy_types: int = Field(0, ge=0, le=50)
    losses: int = Field(0, ge=0, le=4)
    record_seconds: int | None = Field(None, ge=0, le=3600)
    supply_slot: Literal["empty", "occupied", "unknown"] = "unknown"

    @model_validator(mode="after")
    def validate_slots(self):
        if self.occupied_slots != sorted(set(self.occupied_slots)):
            raise ValueError("已占用的槽位必须有序且不能重复")
        if self.current and (self.occupied_slots or len(self.current) < 4):
            if self.occupied_slots != list(range(1, len(self.current) + 1)):
                raise ValueError("原队人数与已核实的连续槽位不符")
        return self


class SupplyItem(RealmModel):
    name: SupplyId
    owned: bool
    equipped: Lane | None = None
    locked: bool = False
    used_at: str | None = Field(None, max_length=12)
    price: int | None = Field(None, gt=0, le=9999)
    currency: Literal["幽翎羽"] | None = None
    kind: Literal["特异激活", "常态增益", "被动加持"] | None = None

    @model_validator(mode="after")
    def check_equipped(self):
        if self.equipped and not self.owned:
            raise ValueError("未拥有的补给不能标记为装备中")
        return self


class RealmSnapshot(RealmModel):
    route: Route
    season: Season | None = None
    station: int | None = Field(None, ge=1, le=12)
    stars: int | None = Field(None, ge=0, le=3)
    lanes: list[Lane] = Field(min_length=1, max_length=3)
    info: dict[Lane, LaneInfo] = Field(default_factory=dict)
    presets: list[Preset] = Field(default_factory=list, max_length=6)
    confirmed_presets: list[PresetSlot] = Field(default_factory=list, max_length=6)
    roster: list[RosterMember] = Field(default_factory=list, max_length=40)
    supply_station: bool = False
    terminal: bool = False
    supplies: list[SupplyItem] = Field(default_factory=list, max_length=len(SUPPLY_IDS))
    feathers: int | None = Field(None, ge=0, le=99999)
    # An absolute deadline, or the conservative lower bound of a verified countdown.
    expires_at: int | None = Field(None, gt=0)

    @model_validator(mode="after")
    def check_snapshot(self):
        if tuple(self.lanes) not in LAYOUTS:
            raise ValueError("仅支持上行、上下两行或上中下三行")
        if self.station and self.station > STATIONS[self.route]:
            raise ValueError("站号与路线不符")
        unique([p.slot for p in self.presets], "预设号重复")
        unique(self.confirmed_presets, "重复核实的预设号")
        if not set(self.confirmed_presets).issubset(p.slot for p in self.presets):
            raise ValueError("头像核对结果缺少相应的四人预设")
        if not set(self.info).issubset(self.lanes):
            raise ValueError("实测状态中包含未开放的行")
        unique_names([member.name for member in self.roster])
        unique([i.name for i in self.supplies], "补给名称重复")
        unique([i.equipped for i in self.supplies if i.equipped], "同一行有多个已装备补给")
        if self.supplies and not self.supply_station:
            raise ValueError("未核实异境补给站，不能把异境共鸣当作可装备补给")
        return self

    def lane_info(self, lane: Lane) -> LaneInfo:
        return self.info.get(lane) or LaneInfo()
