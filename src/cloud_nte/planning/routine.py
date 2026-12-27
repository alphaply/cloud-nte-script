"""Account routine configuration and deterministic cultivation/weekday precedence."""

from datetime import datetime, timedelta
from typing import Annotated, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, field_validator, model_validator

from cloud_nte.core.models import OverworldV2Settings
from cloud_nte.core.schemas import CloudParams, StrictModel
from cloud_nte.game.modules.anomaly_chess.config import AnomalyChessConfig
from cloud_nte.game.modules.auction.config import AuctionConfig
from cloud_nte.game.modules.heist.config import HeistConfig
from cloud_nte.game.modules.stamina.config import CATEGORY_LABELS as CATEGORY_LABELS
from cloud_nte.game.modules.stamina.config import FarmCategory as FarmCategory
from cloud_nte.game.modules.stamina.config import FarmTarget, StaminaConfig
from cloud_nte.game.modules.stamina.config import WeeklyConfig as WeeklyConfig
from cloud_nte.game.modules.trackless_realm.config import TracklessRealmConfig
from cloud_nte.planning.combat_profiles import ProfilePack

StepId = Literal[
    "mail",
    "redeem",
    "stamina",
    "coffee",
    "furniture",
    "courier",
    "pearls",
    "fountain",
    "gifts",
    "activity_rewards",
    "weekly",
]
STEP_LABELS = {
    "mail": "领取邮件",
    "redeem": "自动领兑换码",
    "stamina": "体力与周本安排",
    "coffee": "一咖舍收菜",
    "furniture": "异象家具收菜",
    "courier": "物流派遣",
    "pearls": "即刻落槌收益",
    "fountain": "喷泉签到",
    "gifts": "羁遇赠礼",
    "activity_rewards": "活跃度奖励",
    "weekly": "异象巡礼周本",
}
DEFAULT_STEPS: list[StepId] = [
    "mail",
    "stamina",
    "coffee",
    "furniture",
    "courier",
    "pearls",
    "fountain",
    "gifts",
    "activity_rewards",
]


class GiftTarget(StrictModel):
    character: str = Field(min_length=1, max_length=40)
    gift: str = Field(default="喜爱的普通礼物", min_length=1, max_length=60)
    selection: Literal["manual", "liked_normal"] = "liked_normal"
    count: int = Field(default=1, ge=1, le=3)
    inventory_reserve: int = Field(default=0, ge=0, le=99999)
    skip_max_affection: bool = True
    prefer_batch: bool = True
    template_png: str = Field(default="", max_length=40000)

    @field_validator("template_png")
    @classmethod
    def valid_template(cls, value):
        if not value:
            return value
        import base64
        from io import BytesIO

        from PIL import Image

        try:
            data = base64.b64decode(value, validate=True)
            with Image.open(BytesIO(data)) as image:
                if image.format != "PNG" or image.size != (96, 96):
                    raise ValueError("礼物图片必须为读取任务生成的 96×96 PNG")
                image.verify()
        except Exception as exc:
            raise ValueError("礼物图片无效，请重新读取并选择") from exc
        return value

    @field_validator("character", "gift")
    @classmethod
    def nonblank(cls, value):
        if not value.strip():
            raise ValueError("角色和礼物名称不能为空")
        return value.strip()

    @field_validator("character")
    @classmethod
    def canonical_character(cls, value):
        # Explicit known shorthand only; never fuzzy-match an unknown name.
        return {"明音": "明音凛"}.get(value, value)


class CombatAction(StrictModel):
    key: Literal["attack", "e", "q", "r", "Shift", "1", "2", "3", "4"]
    hold_seconds: float = Field(default=0.1, ge=0.05, le=2)
    wait_seconds: float = Field(default=0.3, ge=0.1, le=5)


class CombatConfig(StrictModel):
    mode: Literal["automatic", "sequence"] = "automatic"
    timeout_seconds: int = Field(default=300, ge=30, le=1800)
    max_retries: int = Field(default=1, ge=0, le=3)
    auto_dodge: bool = True
    dodge_interval_seconds: float = Field(default=2.5, ge=1, le=10)
    switch_health_ratio: float = Field(default=0.35, ge=0.1, le=0.8)
    revive_by_teleport: bool = True
    preferred_main_dps: str | None = Field(default=None, min_length=1, max_length=40)
    character_profiles: ProfilePack = Field(default_factory=ProfilePack)
    actions: list[CombatAction] = Field(
        default_factory=lambda: [
            CombatAction(key="e"),
            CombatAction(key="attack", hold_seconds=0.8),
            CombatAction(key="q"),
            CombatAction(key="attack", hold_seconds=0.8),
        ],
        min_length=1,
        max_length=32,
    )

    @model_validator(mode="before")
    @classmethod
    def preserve_existing_sequences(cls, value):
        if isinstance(value, dict) and "actions" in value and "mode" not in value:
            return {**value, "mode": "sequence"}
        return value


class CityConfig(StrictModel):
    mode: Literal["owner_selection"] = "owner_selection"
    stage_name: str = Field(default="1-1", max_length=80)
    max_rounds: int = Field(default=10, ge=1, le=500)
    max_minutes: int = Field(default=30, ge=1, le=240)
    # Kept for stored-config compatibility; now enables verified automatic staff selection.
    afk_build_ready: bool = False
    prefer_fast_team: bool = True
    use_hammer: bool = True


class BagelConfig(StrictModel):
    """呗果互动开关，默认只做耗时较低的点赞和收藏。"""

    like: bool = True
    favorite: bool = True
    follow: bool = False
    comment: bool = False


class VolleyballConfig(StrictModel):
    mode: Literal["challenge", "experience", "weekly"] = "weekly"
    limit: Literal["matches", "minutes"] = "matches"
    matches: int = Field(default=3, ge=1, le=500)
    minutes: int = Field(default=15, ge=1, le=240)
    repeat_receive_pass: bool = True
    upgrade_talent: bool = False
    weekly_matches: int | None = Field(default=None, ge=1, le=100)
    override_players: list[Annotated[str, Field(pattern=r"^[a-f0-9]{20}$")]] = Field(
        default_factory=list, max_length=2
    )
    players: list[Annotated[str, Field(pattern=r"^[a-f0-9]{20}$")]] = Field(
        default_factory=list, max_length=2
    )

    @field_validator("players", "override_players")
    @classmethod
    def validate_pair(cls, players):
        if players and len(set(players)) != 2:
            raise ValueError("请选择两名不同的排球球员")
        return players


class WitchConfig(StrictModel):
    choice: Literal["战斗祝福", "失传轶闻", "寻宝线索"] = "战斗祝福"


class OverworldConfig(StrictModel):
    team_slot: int | None = Field(default=None, ge=1, le=10)
    vehicle: str = Field(default="", max_length=80)
    materials: list[str] = Field(default_factory=list, max_length=30)
    material_targets: dict[
        Annotated[str, Field(min_length=1, max_length=60, pattern=r"^\S(?:.*\S)?$")],
        Annotated[int, Field(strict=True, ge=1)],
    ] = Field(default_factory=dict, max_length=30)
    max_rounds: int = Field(default=1, ge=1, le=50)
    max_minutes: int = Field(default=60, ge=1, le=240)

    @model_validator(mode="before")
    @classmethod
    def discard_retired_option(cls, data):
        if isinstance(data, dict) and "weekly_safes" in data:
            return {key: value for key, value in data.items() if key != "weekly_safes"}
        return data


class RoutineConfig(StaminaConfig):
    cloud: CloudParams = Field(default_factory=CloudParams)
    version: Literal[1] = 1
    execution_style: Literal["legacy", "checklist"] = "legacy"
    steps: list[StepId] = Field(default_factory=lambda: list(DEFAULT_STEPS), max_length=10)
    coffee_wait_seconds: int = Field(default=30, ge=8, le=180)
    refresh_hour: int = Field(default=5, ge=0, le=23)
    timezone: str = "Asia/Shanghai"
    auto_gift_recipients: bool = False
    gifts: list[GiftTarget] = Field(default_factory=list, max_length=10)
    combat_team_slot: int | None = Field(default=None, ge=1, le=6)
    combat: CombatConfig = Field(default_factory=CombatConfig)
    auction: AuctionConfig = Field(default_factory=AuctionConfig)
    anomaly_chess: AnomalyChessConfig = Field(default_factory=AnomalyChessConfig)
    trackless_realm: TracklessRealmConfig = Field(default_factory=TracklessRealmConfig)
    volleyball: VolleyballConfig = Field(default_factory=VolleyballConfig)
    city: CityConfig = Field(default_factory=CityConfig)
    bagel: BagelConfig = Field(default_factory=BagelConfig)
    witch: WitchConfig = Field(default_factory=WitchConfig)
    heist: HeistConfig = Field(default_factory=HeistConfig)
    overworld: OverworldConfig = Field(default_factory=OverworldConfig)
    overworld_v2: OverworldV2Settings = Field(default_factory=OverworldV2Settings)
    continue_on_step_failure: bool = True

    @field_validator("steps", mode="before")
    @classmethod
    def discard_retired_steps(cls, values):
        # Old backups and queued run snapshots must not restore the removed F2 step.
        if not isinstance(values, list):
            return values
        values = [step for step in values if step != "battle_pass"]
        # Weekly planning now belongs to the stamina step. Keep the original
        # stamina position when both old entries exist; don't execute it twice.
        if "weekly" in values:
            values = (
                [step for step in values if step != "weekly"]
                if "stamina" in values
                else ["stamina" if step == "weekly" else step for step in values]
            )
        return values

    @field_validator("steps")
    @classmethod
    def unique_steps(cls, values):
        if len(values) != len(set(values)):
            raise ValueError("同一日常步骤不能重复")
        return values

    @field_validator("weekday_targets")
    @classmethod
    def valid_weekdays(cls, values):
        if any(day not in range(1, 8) or len(targets) > 20 for day, targets in values.items()):
            raise ValueError("星期必须为 1–7，每天最多 20 项")
        return values

    @field_validator("timezone")
    @classmethod
    def valid_zone(cls, value):
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError("无效的 IANA 时区") from exc
        return value

    @model_validator(mode="after")
    def gift_limits(self):
        by_character: dict[str, int] = {}
        for item in self.gifts:
            by_character[item.character] = by_character.get(item.character, 0) + item.count
        if sum(by_character.values()) > 10 or any(value > 3 for value in by_character.values()):
            raise ValueError("每个角色最多 3 份，每日配置总计最多 10 份礼物")
        return self


class PlanResolution(StrictModel):
    source: Literal["cultivation", "weekday", "default", "weekly"]
    game_date: str
    weekday: int
    targets: list[FarmTarget]
    explanation: str
    requires_game_read: bool = False
    automatic_runs: bool = False


def resolve_plan(
    config: RoutineConfig,
    now: datetime,
    *,
    cultivation_state: Literal["unread", "empty", "configured", "unavailable"] = "unread",
    cultivation_targets: list[FarmTarget] | None = None,
    preview: bool = False,
) -> PlanResolution:
    if now.tzinfo is None:
        raise ValueError("计划时间必须包含时区")
    game_date = (
        now.astimezone(ZoneInfo(config.timezone)) - timedelta(hours=config.refresh_hour)
    ).date()
    weekday = game_date.isoweekday()
    pending = False
    if config.prefer_game_cultivation and not config.use_weekday_plan:
        if cultivation_state == "configured":
            if cultivation_targets is None:
                raise ValueError("已配置培养计划但未取得目标，不允许回退消耗体力")
            return PlanResolution(
                source="cultivation",
                game_date=game_date.isoformat(),
                weekday=weekday,
                targets=cultivation_targets,
                explanation="优先执行游戏内培养计划"
                if cultivation_targets
                else "培养计划当前目标已完成，停止清体力",
            )
        if cultivation_state in ("unread", "unavailable"):
            if not preview:
                raise ValueError("尚未可靠读取游戏内培养计划，停止本次清体力，不自动改刷其他材料")
            pending = True
    if config.use_weekday_plan and weekday in config.weekday_targets:
        targets = config.weekday_targets[weekday]
        source = "weekday"
        explanation = (
            f"按游戏日期的星期 {weekday} 执行体力计划" if targets else "星期计划将今天设为休息日"
        )
    else:
        targets = config.default_targets
        source = "default"
        explanation = "使用默认所选副本" if targets else "没有配置默认体力目标，跳过清体力"
    if pending:
        explanation = "运行时先读取游戏内培养计划；确认未设置时，" + explanation
    return PlanResolution(
        source=source,
        game_date=game_date.isoformat(),
        weekday=weekday,
        targets=targets,
        explanation=explanation,
        requires_game_read=pending,
        automatic_runs=not config.use_weekday_plan,
    )


def regular_weekly_plan(config: RoutineConfig, now: datetime) -> PlanResolution | None:
    """Independent weekly priorities run before ordinary cultivation reads."""
    if config.use_weekday_plan or not config.weekly.targets:
        return None
    if now.tzinfo is None:
        raise ValueError("计划时间必须包含时区")
    date = (now.astimezone(ZoneInfo(config.timezone)) - timedelta(hours=config.refresh_hour)).date()
    return PlanResolution(
        source="weekly",
        game_date=date.isoformat(),
        weekday=date.isoweekday(),
        targets=[
            FarmTarget(category="weekly", target_name=name, runs=config.weekly.max_rewards)
            for name in config.weekly.targets
        ],
        explanation="常规模式先处理配置的周本，再按实际培养需求或默认副本消耗体力",
    )


def fallback_plan(config: RoutineConfig, now: datetime, current: PlanResolution):
    """Called only when remaining targets are explicitly unavailable, never on OCR failure."""
    if config.unavailable_target_policy != "configured_fallback" or not current.targets:
        return None
    if current.source == "cultivation":
        # A configured empty weekday remains a rest day and ends this chain.
        return resolve_plan(config, now, cultivation_state="empty")
    if current.source == "weekday":
        return resolve_plan(
            config.model_copy(update={"prefer_game_cultivation": False, "use_weekday_plan": False}),
            now,
        ).model_copy(update={"automatic_runs": False})
    return None


PRESETS = [
    {
        "id": "daily",
        "name": "基础日活",
        "description": "收菜、签到、赠礼和奖励；体力仍优先培养计划",
    },
    {
        "id": "balanced_week",
        "name": "一周材料轮换",
        "description": "周一经验、周二异能、周三弧盘、周四硬币、周五空幕、周末经验",
    },
    {
        "id": "rewards_only",
        "name": "只领奖与收菜",
        "description": "关闭日常清体力与战斗步骤，保留已有目标设置",
    },
]


def apply_preset(config: RoutineConfig, preset_id: str) -> RoutineConfig:
    data = config.model_dump()
    if preset_id == "daily":
        data["steps"] = list(DEFAULT_STEPS)
    elif preset_id == "rewards_only":
        data["steps"] = ["mail", "coffee", "furniture", "courier", "pearls", "activity_rewards"]
    elif preset_id == "balanced_week":
        data["use_weekday_plan"] = True
        categories = [
            "character_exp",
            "ability",
            "arc",
            "coins",
            "console",
            "arc_exp",
            "character_exp",
        ]
        from cloud_nte.game.modules.stamina.catalog import TARGET_NAMES

        data["weekday_targets"] = {
            day: [FarmTarget(category=category, target_name=TARGET_NAMES[category][0], runs=5).model_dump()]
            for day, category in enumerate(categories, 1)
        }
    else:
        raise ValueError("未知的一键方案")
    return RoutineConfig.model_validate(data)
