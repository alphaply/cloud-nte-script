"""Exchange a completed collection using only the 4,200 event cards."""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from cloud_nte.game.common.visual import FULL, TextHit, normalized_text
from cloud_nte.game.modules.anomaly_chess.vision import CARD_LIMIT, earned_cards
from cloud_nte.runtime.browser import TaskError


@dataclass(frozen=True)
class Offer:
    name: str
    limit: int
    price: int


OFFERS = (
    Offer("环石", 20, 35),
    Offer("捏造骰子", 2, 200),
    Offer("方斯", 14, 25),
    Offer("浮冰影券", 3, 100),
    Offer("特级猎人攻略", 60, 10),
    Offer("混沌染剂", 60, 10),
    Offer("扩容核心", 70, 8),
    Offer("异构单元", 30, 8),
    Offer("甲硬币", 90, 5),
)


def _near(hits: list[TextHit], x: int, y: int, dx=64, dy=11) -> str:
    return "".join(
        normalized_text(h.text).replace(",", "")
        for h in hits
        if h.score >= 0.65 and abs(h.x * 960 - x) < dx and abs(h.y * 540 - y) < dy
    )


def _stock(text: str, limit: int) -> int | None:
    m = re.search(r"(\d+)/(\d+)$", text)
    if m and int(m[2]) == limit and 0 < int(m[1]) <= limit:
        return int(m[1])
    return None


def _name_matches(text: str, offer: Offer) -> bool:
    return text.startswith(offer.name) or (offer.name == "捏造骰子" and text == "捏造般子")


def store_balance(hits: list[TextHit]) -> int | None:
    value = _near(hits, 858, 31, 35)
    if _near(hits, 90, 31) == "竞逐商店" and value.isdecimal() and int(value) <= CARD_LIMIT:
        return int(value)
    return None


def next_offer(hits: list[TextHit], balance: int):
    for offer in OFFERS:
        for hit in hits:
            x, y = round(hit.x * 960), round(hit.y * 540)
            if hit.score < 0.65 or not _name_matches(normalized_text(hit.text), offer):
                continue
            if min(abs(y - 202), abs(y - 379)) > 8:
                continue
            count = _stock(_near(hits, x, y - 17, dy=8), offer.limit)
            if (
                count
                and count * offer.price <= balance
                and _near(hits, x + 12, y + 24) == str(offer.price)
            ):
                return offer, count, x, y + 24
    return None


@lru_cache(maxsize=1)
def card_icon():
    import cv2
    import numpy as np

    data = Path(__file__).with_name("card.png").read_bytes()
    return cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)


def uses_event_cards(frame) -> bool:
    """Reject other currencies even if the amount and dialog text happen to match."""
    import cv2

    if frame is None or getattr(frame, "pixels", None) is None:
        return False
    pixels = cv2.resize(frame.pixels, (960, 540), interpolation=cv2.INTER_AREA)
    for x, y in ((811, 31), (480, 398)):
        region = pixels[y - 16 : y + 16, x - 25 : x + 25]
        if cv2.matchTemplate(region, card_icon(), cv2.TM_CCOEFF_NORMED).max() < 0.70:
            return False
    return True


def confirmed_dialog(hits: list[TextHit], offer: Offer, count: int, balance: int) -> bool:
    """Confirm the item, remaining quantity, maximum, price and card balance together."""
    return (
        _near(hits, 480, 142) == "购买"
        and _near(hits, 858, 31, 35) == str(balance)
        and _name_matches(_near(hits, 220, 196, 108, 19), offer)
        and _stock(_near(hits, 398, 185), offer.limit) == count
        and _near(hits, 471, 346, 25) == str(count)
        and _near(hits, 508, 397, 36) == str(count * offer.price)
        and _near(hits, 633, 398) == "购买"
    )


async def _read_store(game, expected=None):
    for _ in range(3):
        hits = await game.texts(FULL, fresh=True)
        balance = store_balance(hits)
        if balance is not None and (expected is None or expected == balance):
            return hits, balance
        await asyncio.sleep(0.75)
    raise TaskError("anomaly_chess_store_unverified", "未能核实竞逐商店卡牌余额，停止兑换")


async def redeem_completed_store(game) -> int:
    """Only after reaching the lifetime cap. Never replay an unverified purchase."""
    hits = await game.texts(FULL, fresh=True)
    if (
        earned_cards(hits) != CARD_LIMIT
        or "异象竞逐" not in _near(hits, 831, 93, 95, 25)
        or "竞逐商店" not in _near(hits, 240, 453, 68, 16)
    ):
        raise TaskError("anomaly_chess_reward_unverified", "未确认活动、卡牌上限或竞逐商店入口")
    await game.tap(240 / 960, 431 / 540, settle=1.5)
    hits, balance = await _read_store(game)
    redeemed = set()
    while balance:
        candidate = next_offer(hits, balance)
        if candidate is None or candidate[0] in redeemed:
            raise TaskError(
                "anomaly_chess_offer_unverified", f"无法核对剩余库存，保留 {balance} 张卡牌"
            )
        offer, count, x, y = candidate
        await game.tap(x / 960, y / 540, settle=1)
        if not await game.find("购买数量", (0.34, 0.59, 0.128, 0.092), fresh=True, score=0.65):
            raise TaskError("anomaly_chess_quantity_missing", "未识别到购买数量")
        await game.tap(789 / 960, 345 / 540, settle=0.85)
        dialog = await game.texts(FULL, fresh=True)
        if not confirmed_dialog(dialog, offer, count, balance) or not uses_event_cards(
            game.current
        ):
            raise TaskError(
                "anomaly_chess_price_unverified", f"无法核对{offer.name}数量或卡牌总价，未确认购买"
            )
        await game.tap(633 / 960, 398 / 540, settle=1.6)
        await game.dismiss_reward(fresh=True)
        hits, balance = await _read_store(game, balance - count * offer.price)
        redeemed.add(offer)
        game.ctx.log(f"竞逐商店已兑换{offer.name} {count} 份，余额 {balance} 张炫光卡牌")
    await game.press("Escape", settle=1)
    return len(redeemed)
