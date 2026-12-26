"""Versioned preferences. Observations and authorization never come from the same object."""

import unicodedata
from typing import Annotated, Literal, get_args

from pydantic import AfterValidator, Field, StringConstraints, field_validator, model_validator

from cloud_nte.core.schemas import StrictModel
from cloud_nte.planning.combat_profiles import LEGACY_ALIASES

Lane = Literal["up", "middle", "down"]
Route = Literal["permanent", "limited"]
LANE_LABELS: dict[Lane, str] = {"up": "上行", "middle": "中行", "down": "下行"}
LAYOUTS: tuple[tuple[Lane, ...], ...] = (("up",), ("up", "down"), ("up", "middle", "down"))
STATIONS: dict[Route, int] = {"permanent": 10, "limited": 12}
PresetSlot = Annotated[int, Field(ge=1, le=6)]
Season = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
# Stable catalogue keys. Unknown OCR text must never become a selectable supply.
SupplyId = Literal[
    "核心锚定",
    "顷刻裁决",
    "零点重启",
    "原质盈涌",
    "同调重启",
    "万向涡流",
    "异能协奏-伤害增加",
    "异能协奏-暴击率",
    "异能协奏-暴击伤害",
    "异能协奏-攻击力",
    "异能协奏-生命值",
    "异能协奏-防御力",
    "异能协奏-倾陷强度",
    "异能协奏-环合强度",
    "乘虚而入",
    "孤胆英雄",
    "轨外谐音-光",
    "轨外谐音-灵",
    "轨外谐音-咒",
    "轨外谐音-暗",
    "轨外谐音-魂",
    "轨外谐音-相",
    "轨外谐音-暴击率",
    "轨外谐音-暴击伤害",
    "轨外谐音-攻击力",
    "轨外谐音-生命值",
    "轨外谐音-防御力",
    "轨外谐音-倾陷强度",
    "轨外谐音-环合强度",
]
SUPPLY_IDS: tuple[SupplyId, ...] = get_args(SupplyId)


def _character(value: str) -> str:
    normalized = "".join(unicodedata.normalize("NFKC", value).split())
    if (
        not normalized
        or len(normalized) > 40
        or normalized.startswith("未知槽位")
        or any(c in value for c in "\n\r\t")
    ):
        raise ValueError("请填写真实角色名，空槽请留空")
    return LEGACY_ALIASES.get(normalized, normalized)


Character = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=40),
    AfterValidator(_character),
]


def unique(values, message="请勿重复选择"):
    if len(values) != len(set(values)):
        raise ValueError(message)
    return values


def unique_names(names):
    unique([n.casefold() for n in names if n], "队伍或角色列表中有重复角色")
    return names


class RealmModel(StrictModel, strict=True, allow_inf_nan=False):
    pass


class RealmStart(RealmModel):
    mode: Literal["first_incomplete", "station"] = "first_incomplete"
    station: int | None = Field(None, ge=1, le=12)

    @model_validator(mode="after")
    def check_station(self):
        if (self.mode == "station") != (self.station is not None):
            raise ValueError("仅指定站模式需要填写站号")
        return self


class RosterMember(RealmModel):
    name: Character
    owned: bool = True
    available: bool = True
    level: int | None = Field(None, ge=1, le=100)
    element: Literal["光", "灵", "咒", "暗", "魂", "相"] | None = None
    role: Literal["sustain", "buffer", "support", "sub_dps", "main_dps", "balanced"] | None = None


class RealmPool(RealmModel):
    presets: list[PresetSlot] = Field(default_factory=lambda: list(range(1, 7)), max_length=6)
    exclude: list[Character] = Field(default_factory=list, max_length=100)
    # Player-confirmed pool. A profile in the strategy catalogue does not imply ownership.
    roster: list[RosterMember] = Field(default_factory=list, max_length=40)

    @model_validator(mode="after")
    def check_pool(self):
        unique(self.presets)
        unique_names(self.exclude)
        unique_names([c.name for c in self.roster])
        return self


class RealmTeam(RealmModel):
    mode: Literal["auto", "preset", "manual", "keep"] = "auto"
    pool: Literal["presets", "roster"] = "presets"
    preset: PresetSlot | None = None
    members: list[Character | None] = Field(
        default_factory=lambda: [None] * 4, min_length=4, max_length=4
    )
    preferred_main_dps: Character | None = None
    prefer: list[Character] = Field(default_factory=list, max_length=12)
    require_sustain: bool = False

    @model_validator(mode="after")
    def check_slots(self):
        unique_names(self.members)
        unique_names(self.prefer)
        if (self.mode == "preset") != (self.preset is not None):
            raise ValueError("套用预设时请选择 1–6 队，其他模式不指定预设")
        if self.mode in {"preset", "keep"} and any(self.members):
            raise ValueError("使用预设或保留原队时不能同时锁定槽位")
        if self.mode == "manual" and not all(self.members):
            raise ValueError("手动配置需选满四人，锁定部分槽位请改用自动配队")
        if (
            all(self.members)
            and self.preferred_main_dps
            and self.preferred_main_dps not in self.members
        ):
            raise ValueError("主输出必须属于本队")
        return self

    def locks(self) -> set[str]:
        return {name for name in [*self.members, self.preferred_main_dps] if name}


class RealmBuff(RealmModel):
    mode: Literal["keep", "specific", "priority", "smart"] = "keep"
    selected: SupplyId | None = None
    order: list[SupplyId] = Field(default_factory=list, max_length=len(SUPPLY_IDS))
    prefer: list[SupplyId] = Field(default_factory=list, max_length=len(SUPPLY_IDS))
    exclude: list[SupplyId] = Field(default_factory=list, max_length=len(SUPPLY_IDS))
    on_miss: Literal["keep", "next", "pause"] = "keep"
    activate: bool = False

    @model_validator(mode="after")
    def check_preferences(self):
        if (self.mode == "specific") != bool(self.selected):
            raise ValueError("指定模式需要且只能选择一个补给")
        if (self.mode == "priority") != bool(self.order):
            raise ValueError("优先级模式需要选择并排序补给")
        if self.prefer and self.mode != "smart":
            raise ValueError("只有智能推荐可以指定偏好")
        unique(self.order)
        unique(self.prefer)
        unique(self.exclude)
        if set(self.exclude).intersection([self.selected, *self.order, *self.prefer]):
            raise ValueError("偏好与禁用的补给不能相同")
        return self


class RealmLane(RealmModel):
    team: RealmTeam = Field(default_factory=RealmTeam)
    buff: RealmBuff = Field(default_factory=RealmBuff)


class RealmLanes(RealmModel):
    up: RealmLane = Field(default_factory=RealmLane)
    middle: RealmLane = Field(default_factory=RealmLane)
    down: RealmLane = Field(default_factory=RealmLane)

    def __getitem__(self, lane: Lane) -> RealmLane:
        return getattr(self, lane)


class RealmPolicy(RealmModel):
    feather_budget: int = Field(0, ge=0, le=600)
    exchange: bool = False
    allow_replace: bool = False
    claim: bool = False
    extra_retries_per_lane: int = Field(0, ge=0, le=3)

    @model_validator(mode="before")
    @classmethod
    def migrate_record_policy(cls, value):
        # Earlier plans gated all repeat attempts. No setting can authorize
        # saving an equal or worse result under the current comparison rule.
        if isinstance(value, dict):
            value = value.copy()
            if type(value.get("allow_record_overwrite")) is bool:
                value.pop("allow_record_overwrite")
            # One confirmation covers equipping and capped exchange. Respect
            # an explicit exchange=false in legacy saved plans.
            limit = value.get("feather_budget")
            if value.get("allow_replace") is True and type(limit) is int and limit > 0:
                value.setdefault("exchange", True)
        return value


class TracklessRealmConfig(RealmModel):
    version: Literal[1] = 1
    route: Route = "limited"
    season: Season | None = None
    start: RealmStart = Field(default_factory=RealmStart)
    max_stations: int = Field(12, ge=1, le=12)
    max_attempts: int = Field(1, ge=1, le=2)
    max_minutes: int = Field(60, ge=1, le=240)
    stop_after: Literal["preview", "station", "route"] = "route"
    team_mode: Literal["game", "custom"] = "game"
    buff_mode: Literal["skip", "preferences"] = "skip"
    prefer_owned: bool = True
    team_pool: RealmPool = Field(default_factory=RealmPool)
    lanes: RealmLanes = Field(default_factory=RealmLanes)
    policy: RealmPolicy = Field(default_factory=RealmPolicy)

    @model_validator(mode="before")
    @classmethod
    def preserve_lane_settings(cls, value):
        """Legacy v1 requests put their explicit choices only on each lane."""
        if not isinstance(value, dict):
            return value
        data = dict(value)
        if data.get("route") == "permanent":
            data.setdefault("max_stations", STATIONS["permanent"])
        policy = data.get("policy")
        # Old plans exposed a per-lane retry counter. Retrying half a station
        # is unsafe, so only one complete, re-verified repeat is ever allowed.
        if isinstance(policy, dict) and policy.get("extra_retries_per_lane"):
            data.setdefault("max_attempts", 2)
        lanes = data.get("lanes")
        rows = lanes.values() if isinstance(lanes, dict) else ()
        if "team_pool" in data or any(isinstance(r, dict) and "team" in r for r in rows):
            data.setdefault("team_mode", "custom")
        if any(
            isinstance(r, dict)
            and isinstance(r.get("buff"), dict)
            and r["buff"].get("mode", "keep") != "keep"
            for r in rows
        ):
            data.setdefault("buff_mode", "preferences")
        return data

    def use_supplies(self, lanes: list[Lane]) -> bool:
        return (
            self.buff_mode == "preferences"
            and self.policy.allow_replace
            and any(self.lanes[lane].buff.mode != "keep" for lane in lanes)
        )

    def team(self, lane: Lane) -> RealmTeam:
        return RealmTeam(mode="keep") if self.team_mode == "game" else self.lanes[lane].team

    @field_validator("version", mode="before")
    @classmethod
    def schema_version(cls, value):
        if type(value) is not int:
            raise ValueError("请使用整数版本号")
        return value

    @model_validator(mode="after")
    def validate_route(self):
        if max(self.start.station or 1, self.max_stations) > STATIONS[self.route]:
            raise ValueError(f"当前路线最多 {STATIONS[self.route]} 站")
        locks: dict[str, str] = {}
        banned = {n.casefold() for n in self.team_pool.exclude}
        for lane, label in LANE_LABELS.items():
            for name in sorted(self.team(lane).locks()):
                key = name.casefold()
                if key in banned:
                    raise ValueError(f"{label}锁定的{name}已被排除")
                if key in locks and locks[key] != label:
                    raise ValueError(f"{label}与{locks[key]}角色冲突，{name}已被锁定")
                locks[key] = label
        return self
