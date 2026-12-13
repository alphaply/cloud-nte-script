"""Public hall rules and the small set of user-facing limits."""

from dataclasses import dataclass
from typing import Literal

from pydantic import Field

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
)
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


class AuctionConfig(StrictModel):
    # A limit alone never authorizes live inputs.
    spend_limit: int | None = Field(default=0, strict=True, ge=0, le=MAX_AMOUNT)
