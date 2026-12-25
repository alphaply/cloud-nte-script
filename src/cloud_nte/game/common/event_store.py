"""Exchange limited event currency at a verified shop, one offer at a time.

The caller verifies the activity and opens the shop. Layout coordinates use
the game's 960×540 design canvas, independent of the stream's resolution.
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from cloud_nte.game.common.visual import FULL, TextHit, normalized_text
from cloud_nte.runtime.browser import TaskError

Point = tuple[int, int]


@dataclass(frozen=True)
class Offer:
    name: str
    limit: int
    price: int
    aliases: tuple[str, ...] = ()

    def __post_init__(self):
        if not self.name or self.limit <= 0 or self.price <= 0:
            raise ValueError("商品名称不能为空，限购数量与单价必须为正数")

    def matches(self, text: str) -> bool:
        # The displayed bundle size is separate from the number of purchases.
        return re.sub(r"[xX×]\d+$", "", normalized_text(text)) in (self.name, *self.aliases)


@dataclass(frozen=True)
class StoreLayout:
    title: Point = (90, 31)
    balance: Point = (858, 31)
    rows: tuple[int, ...] = (202, 379)
    stock_offset: int = -17
    price_offset: Point = (12, 24)
    dialog_title: Point = (480, 142)
    item: Point = (220, 196)
    remaining: Point = (398, 185)
    quantity_region: tuple[float, float, float, float] = (0.34, 0.59, 0.128, 0.092)
    quantity: Point = (471, 346)
    maximum: Point = (789, 345)
    total: Point = (508, 397)
    confirm: Point = (633, 398)
    balance_icon: Point = (811, 31)
    payment_icon: Point = (480, 398)
    prompt_title: Point = (480, 186)
    prompt_message: Point = (480, 271)
    prompt_cancel: Point = (380, 356)
    prompt_confirm: Point = (580, 356)


def near(hits: list[TextHit], point: Point, dx=64, dy=11) -> str:
    x, y = point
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


@lru_cache(maxsize=8)
def currency_icon(path: Path):
    import cv2
    import numpy as np

    return cv2.imdecode(np.frombuffer(path.read_bytes(), np.uint8), cv2.IMREAD_COLOR)


async def _tap(game, point: Point, settle: float):
    await game.tap(point[0] / 960, point[1] / 540, settle=settle)


@dataclass(frozen=True)
class EventStore:
    title: str
    currency: str
    icon: Path
    offers: tuple[Offer, ...]
    layout: StoreLayout = StoreLayout()

    def __post_init__(self):
        if not self.title or not self.currency or not self.offers:
            raise ValueError("请配置活动商店名称、币种与商品")
        names = [name for offer in self.offers for name in (offer.name, *offer.aliases)]
        if len(set(names)) != len(names):
            raise ValueError("活动商店商品名称或别名重复")

    @property
    def total_cost(self) -> int:
        return sum(o.limit * o.price for o in self.offers)

    def balance(self, hits: list[TextHit]) -> int | None:
        value = near(hits, self.layout.balance, 35)
        if (
            near(hits, self.layout.title) == self.title
            and value.isdecimal()
            and int(value) <= self.total_cost
        ):
            return int(value)
        return None

    def next_offer(self, hits: list[TextHit], balance: int) -> tuple[Offer, int, Point] | None:
        dx, dy = self.layout.price_offset
        for offer in self.offers:
            for hit in hits:
                x, y = round(hit.x * 960), round(hit.y * 540)
                if hit.score < 0.65 or not offer.matches(hit.text):
                    continue
                if not any(abs(y - row) <= 8 for row in self.layout.rows):
                    continue
                count = _stock(near(hits, (x, y + self.layout.stock_offset), dy=8), offer.limit)
                if (
                    count
                    and count * offer.price <= balance
                    and near(hits, (x + dx, y + dy)) == str(offer.price)
                ):
                    return offer, count, (x, y + dy)
        return None

    def currency_matches(self, frame, *, dialog: bool) -> bool:
        import cv2

        if getattr(frame, "pixels", None) is None:
            return False
        pixels = cv2.resize(frame.pixels, (960, 540), interpolation=cv2.INTER_AREA)
        template = currency_icon(self.icon)
        if template is None or template.std(axis=(0, 1)).max() < 1:
            return False
        points = [self.layout.balance_icon]
        if dialog:
            points.append(self.layout.payment_icon)
        for x, y in points:
            roi = pixels[max(y - 16, 0) : y + 16, max(x - 25, 0) : x + 25]
            if any(a < b for a, b in zip(roi.shape, template.shape, strict=True)):
                return False
            if cv2.matchTemplate(roi, template, cv2.TM_CCOEFF_NORMED).max() < 0.70:
                return False
        return True

    def confirmed_dialog(self, hits: list[TextHit], offer: Offer, count: int, balance: int) -> bool:
        p = self.layout
        return (
            offer in self.offers
            and 0 < count <= offer.limit
            and count * offer.price <= balance
            and near(hits, p.dialog_title) == "购买"
            and near(hits, p.balance, 35) == str(balance)
            and offer.matches(near(hits, p.item, 108, 19))
            and _stock(near(hits, p.remaining), offer.limit) == count
            and near(hits, p.quantity, 25) == str(count)
            and near(hits, p.total, 36) == str(count * offer.price)
            and near(hits, p.confirm) == "购买"
        )

    async def _finish_purchase(self, game, offer: Offer, count: int):
        if await game.dismiss_reward(fresh=True):
            return
        # Some orders require an additional text-only confirmation. The two
        # currency icons were verified on the immediately preceding order.
        # Never repeat the first payment or approve a generic confirmation.
        hits = await game.texts(FULL, fresh=True)
        p = self.layout
        if near(hits, p.prompt_title) != "提示":
            return  # A direct return to the store still requires a verified debit.
        expected = f"是否花费{offer.price * count}{self.currency}购买{count}个【{offer.name}】?"
        x, y = p.prompt_message
        message = [
            h for h in hits if abs(h.x * 960 - x) < 260 and abs(h.y * 540 - y) < 16
        ]
        if not (
            len(message) == 1
            and message[0].score >= 0.85
            and normalized_text(message[0].text) == expected
            and near(hits, p.prompt_cancel) == "取消"
            and near(hits, p.prompt_confirm) == "确认"
        ):
            raise TaskError("event_order_unverified", f"未核实{offer.name}二次确认内容，停止兑换")
        await _tap(game, p.prompt_confirm, 1.6)
        await game.dismiss_reward(fresh=True)

    async def _read(self, game, expected: int | None = None):
        for _ in range(3):
            hits = await game.texts(FULL, fresh=True)
            balance = self.balance(hits)
            if (
                balance is not None
                and (expected is None or expected == balance)
                and self.currency_matches(game.current, dialog=False)
            ):
                return hits, balance
            await asyncio.sleep(0.75)
        raise TaskError(
            "event_store_unverified", f"未能核实{self.title}的{self.currency}余额，停止兑换"
        )

    async def redeem_all(self, game) -> int:
        """Verify the post-purchase debit without replaying an unconfirmed payment."""
        hits, balance = await self._read(game)
        redeemed = set()
        while balance:
            candidate = self.next_offer(hits, balance)
            if candidate is None or candidate[0] in redeemed:
                raise TaskError(
                    "event_offer_unverified", f"无法核对剩余库存，保留 {balance} {self.currency}"
                )
            offer, count, point = candidate
            await _tap(game, point, 1)
            if not await game.find("购买数量", self.layout.quantity_region, fresh=True, score=0.65):
                raise TaskError("event_quantity_missing", "未识别到购买数量")
            await _tap(game, self.layout.maximum, 0.85)
            dialog = await game.texts(FULL, fresh=True)
            if not self.confirmed_dialog(
                dialog, offer, count, balance
            ) or not self.currency_matches(game.current, dialog=True):
                raise TaskError(
                    "event_price_unverified",
                    f"无法核对{offer.name}数量或{self.currency}总价，未确认购买",
                )
            await _tap(game, self.layout.confirm, 1.6)
            await self._finish_purchase(game, offer, count)
            hits, balance = await self._read(game, balance - count * offer.price)
            redeemed.add(offer)
            game.ctx.log(
                f"{self.title}已兑换{offer.name} {count} 份，{self.currency}余额 {balance}"
            )
        await game.press("Escape", settle=1)
        return len(redeemed)
