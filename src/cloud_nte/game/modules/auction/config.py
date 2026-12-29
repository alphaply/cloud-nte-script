"""Public hall rules and the small set of user-facing limits."""

from dataclasses import dataclass
from typing import Literal

from pydantic import Field, field_validator, model_validator

from cloud_nte.core.schemas import StrictModel

Venue = Literal["海贝场", "珊瑚场", "真珠场"]
VERSION = "cn-1.5"
FIELDS = (
    "标准对局",
    "天黑了",
    "一手情报",
    "紫色加倍",
    "金色加倍",
    "闪耀之心",
    "福利多多",
    "紧迫危机",
)
ASSISTANTS = (
    "小吱",
    "九原",
    "达芙蒂尔",
    "哈尼娅",
    "埃德嘉",
    "阿德勒",
    "浔",
    "哈索尔",
    "黑羽",
    "曳尔沐",
    "绘莉",
)
DEFAULT_RED_SELL_BELOW = 400_000
RED_THRESHOLD = 500_000  # Cheapest protected keepsake (烟云盏). Never bulk-sell at this value.
DIVIDEND_BID = 10_000
MAX_AMOUNT = 999_999_999  # Local parsing guard, not a claimed in-game limit.


@dataclass(frozen=True)
class Hall:
    minimum_assets: int
    entry_fee: int


HALLS: dict[Venue, Hall] = {
    "海贝场": Hall(0, 0),
    "珊瑚场": Hall(1_000_000, 5_000),
    "真珠场": Hall(5_000_000, 20_000),
}


LIVE_MODES = ("profit", "red")
LEGACY_MODES = ("bargain", "progressive")


STRATEGY_FIELDS = {
    "red_scout",
    "defense_bid",
    "heart_bonus",
    "wave_bonus",
    "protect_red_min",
    "bid_aggressiveness",
    "auto_sell_low_red",
}


def _unset(value):
    return value is None


class AuctionConfig(StrictModel):
    red_scout: bool | None = Field(default=None, strict=True, exclude_if=_unset)
    defense_bid: int | None = Field(
        default=None, exclude_if=_unset, strict=True, ge=1, le=MAX_AMOUNT
    )
    heart_bonus: int | None = Field(
        default=None, exclude_if=_unset, strict=True, ge=0, le=MAX_AMOUNT
    )
    wave_bonus: int | None = Field(
        default=None, exclude_if=_unset, strict=True, ge=0, le=MAX_AMOUNT
    )
    protect_red_min: int | None = Field(
        default=None, exclude_if=_unset, strict=True, ge=0, le=MAX_AMOUNT
    )
    auto_sell_low_red: bool | None = Field(default=None, strict=True, exclude_if=_unset)
    bid_aggressiveness: Literal["standard", "aggressive"] | None = Field(
        default=None, exclude_if=_unset
    )
    # A limit alone never authorizes live inputs.
    mode: Literal["observe", "dividend", "profit", "red", "bargain", "progressive"] = "observe"
    # Existing zero-spend plans must never start buying lots on upgrade.
    dividend_bid: int | None = Field(
        default=None, strict=True, ge=DIVIDEND_BID, le=DIVIDEND_BID, exclude_if=_unset
    )
    collect_showcase: bool | None = Field(default=None, strict=True, exclude_if=_unset)
    run_by: Literal["matches", "time", "goal"] = "matches"
    max_matches: int = Field(default=1, strict=True, ge=1, le=999)
    minutes: int = Field(default=30, strict=True, ge=1, le=420)
    venue: Venue | None = None
    assistant: Literal["auto", "小吱", "哈尼娅"] = "auto"
    instruments: Literal["off", "stock", "refill"] = "off"
    red_policy: Literal["protect", "keep_all", "sell_loss", "sell_all"] = "protect"
    red_sell_below: int = Field(default=DEFAULT_RED_SELL_BELOW, strict=True, ge=1, le=MAX_AMOUNT)
    clean_full_warehouse: bool = Field(default=False, strict=True)
    warehouse_clean_at_start: bool | None = Field(default=None, strict=True, exclude_if=_unset)
    warehouse_on_demand: bool | None = Field(default=None, strict=True, exclude_if=_unset)
    warehouse_nonred_first: bool | None = Field(default=None, strict=True, exclude_if=_unset)
    warehouse_clean_every: int | None = Field(
        default=None, strict=True, ge=1, le=999, exclude_if=_unset
    )
    warehouse_clean_at_end: bool | None = Field(default=None, strict=True, exclude_if=_unset)
    warehouse_min_free: int = Field(default=1, strict=True, ge=1, le=100)
    red_target: int | None = Field(default=None, strict=True, ge=1, le=9999)
    balance_floor: int | None = Field(default=None, strict=True, ge=0, le=MAX_AMOUNT)
    balance_goal: int | None = Field(default=None, strict=True, ge=1, le=MAX_AMOUNT)
    spend_limit: int | None = Field(default=0, strict=True, ge=0, le=MAX_AMOUNT)

    @field_validator("red_policy", mode="before")
    @classmethod
    def normalize_red_policy(cls, value):
        # The trial option used the settlement grid. Only the warehouse
        # supports selling one item. Preserve the separate opt-in below.
        return "keep_all" if value == "by_item" else value

    @property
    def hall(self) -> str:
        return self.venue or ("真珠场" if self.mode in LIVE_MODES else "海贝场")

    @property
    def helper(self) -> str:
        if self.assistant == "auto":
            return "哈尼娅" if self.mode == "red" else "小吱"
        return self.assistant

    @property
    def xiaozhi_red(self) -> bool:
        return self.mode == "red" and self.hall == "真珠场" and self.helper == "小吱"

    @property
    def allows_warehouse(self) -> bool:
        return (self.mode == "dividend" and self.dividend_bid == DIVIDEND_BID) or (
            self.mode in LIVE_MODES and self.red_policy in ("keep_all", "sell_loss")
        )

    @property
    def direct_sale_limit(self) -> int | None:
        if not self.auto_sell_low_red or self.red_policy not in ("keep_all", "sell_loss"):
            return None
        limit = min(self.red_sell_below, RED_THRESHOLD)
        return limit if self.protect_red_min is None else min(limit, self.protect_red_min)

    def warehouse_cash_goal(self, assets: int) -> int:
        """Keep a buffer above the trigger without selling more stock than needed."""
        minimum = HALLS[self.hall].minimum_assets
        if self.warehouse_on_demand and assets < minimum * 6 // 5:
            return minimum * 13 // 10 if self.hall == "真珠场" else minimum * 3 // 2
        return 0

    @model_validator(mode="after")
    def validate_budget(self):
        if self.dividend_bid is not None:
            if self.mode != "dividend":
                raise ValueError("只有无本分红可设置固定出价")
            if "spend_limit" not in self.model_fields_set:
                self.spend_limit = None
            if self.spend_limit is not None and self.spend_limit < DIVIDEND_BID:
                raise ValueError("固定出价需允许至少 10,000 金贝铢成交支出")
        elif self.mode == "dividend" and self.spend_limit:
            raise ValueError("免费分红不允许设置正数预算")
        if self.collect_showcase and self.mode not in (*LIVE_MODES, "dividend"):
            raise ValueError("只有分红或付费场可在开局前领取展柜收益")
        if self.mode in LEGACY_MODES and (self.spend_limit or 0) < 1000:
            raise ValueError("本次竞价的累计支出上限至少为 1000 金贝铢")
        if self.warehouse_on_demand and (
            not self.clean_full_warehouse or self.warehouse_clean_every is not None
        ):
            raise ValueError("按需清理需启用仓库清理，并关闭定期清理")
        if self.warehouse_clean_every is not None and not self.clean_full_warehouse:
            raise ValueError("定期清理需启用仓库清理")
        if (self.warehouse_clean_at_start or self.warehouse_clean_at_end) and (
            not self.clean_full_warehouse or self.warehouse_on_demand
        ):
            raise ValueError("开局或收尾清理需启用仓库清理，并关闭按需清理")
        if self.warehouse_nonred_first and not self.clean_full_warehouse:
            raise ValueError("先清理非红品需启用仓库清理")
        if self.warehouse_min_free > 1 and not self.clean_full_warehouse:
            raise ValueError("只有启用仓库清理才能预留仓位")
        if self.clean_full_warehouse and not self.allows_warehouse:
            raise ValueError("仓位清理仅适用于固定出价分红或付费场留红模式")
        if self.mode in LIVE_MODES:
            if self.red_policy == "sell_all" and self.red_target:
                raise ValueError("出售普通藏品时不能同时设置红品入库目标")
            if self.mode == "red" and "instruments" not in self.model_fields_set:
                # The explicit 小吱 red strategy is item-first. Keep the
                # equipped kit usable across a long batch by refilling the
                # verified missing units before the first match. Haniya keeps
                # the historical stock-only default.
                self.instruments = "refill" if self.helper == "小吱" else "stock"
            if self.red_scout and (
                self.mode != "red"
                or self.hall != "真珠场"
                or self.instruments == "off"
            ):
                raise ValueError("二轮品鉴仅适用于真珠场红品优先且已启用仪器")
            if self.hall == "海贝场":
                raise ValueError("盈利和红品模式请选择珊瑚场或真珠场")
            if "spend_limit" not in self.model_fields_set:
                self.spend_limit = None
            if self.spend_limit is not None and self.spend_limit <= HALLS[self.hall].entry_fee:
                raise ValueError("累计支出上限需高于门票，或关闭上限")
        else:
            if any(getattr(self, key) is not None for key in STRATEGY_FIELDS):
                raise ValueError("仅付费模式可设置竞拍策略")
            if self.red_policy != "protect":
                raise ValueError("仅付费模式可以选择留红方式")
            if self.hall != "海贝场" or self.instruments != "off" or self.red_target:
                raise ValueError("当前模式不允许付费场、消耗仪器或红品目标")
            if self.mode != "dividend" and (self.max_matches > 10 or self.run_by != "matches"):
                raise ValueError("观察与旧版模式仅支持 1–10 局")
        if self.balance_goal and (self.balance_floor or 0) >= self.balance_goal:
            raise ValueError("余额上限需高于下限")
        if self.run_by == "goal" and all(
            item is None for item in (self.red_target, self.balance_floor, self.balance_goal)
        ):
            raise ValueError("仅按目标运行时至少设置一个停止条件")
        return self
