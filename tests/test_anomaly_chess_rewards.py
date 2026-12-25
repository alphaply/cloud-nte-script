"""Sanitized text and box centres from the 1920×1080 live event and store pages.

Quantity dialogs, card balances and sold-out transitions below are simulated.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import numpy as np
import pytest
from pydantic import ValidationError

from cloud_nte.game.common import event_store
from cloud_nte.game.common.visual import TextHit
from cloud_nte.game.modules.anomaly_chess import rewards, task
from cloud_nte.game.modules.anomaly_chess.config import AnomalyChessConfig
from cloud_nte.game.modules.anomaly_chess.vision import BoardObservation, GameState, earned_cards


def hit(value, x, y):
    return TextHit(str(value), 0.99, x / 960, y / 540, 0.05, 0.03)


def page(progress):
    return [
        hit("异象竞逐", 831, 93),
        hit("竞逐商店", 240, 453),
        hit("已获得", 766, 459),
        hit(progress, 866, 459),
        hit("前往竞技", 852, 509),
    ]


STOCK = [
    ("环石x30", 20, 35, 97, 202),
    ("捏造般子", 2, 200, 251, 202),
    ("方斯×10000", 14, 25, 406, 202),
    ("浮冰影券", 3, 100, 560, 202),
    ("特级猎人攻略", 60, 10, 714, 202),
    ("混沌染剂", 60, 10, 869, 202),
    ("扩容核心×2", 70, 8, 97, 379),
    ("异构单元×3", 30, 8, 252, 379),
    ("甲硬币×5000", 90, 5, 406, 379),
]


class Store:
    def __init__(self, remaining=None, *, stale=False, mismatch=False):
        self.remaining = [s[1] for s in STOCK] if remaining is None else remaining
        self.view = "event"
        self.selected = None
        self.purchases = []
        self.navigation = []
        self.stale = stale
        self.mismatch = mismatch
        self.dismiss_reward = AsyncMock()
        self.ensure_map = AsyncMock()
        self.ctx = SimpleNamespace(log=lambda _: None)
        pixels = np.full((540, 960, 3), 35, dtype=np.uint8)
        for x, y in ((811, 31), (480, 398)):
            pixels[y - 10 : y + 10, x - 8 : x + 8] = event_store.currency_icon(rewards.STORE.icon)
        self.current = SimpleNamespace(pixels=pixels)

    @property
    def balance(self):
        return sum(s[2] * n for s, n in zip(STOCK, self.remaining, strict=True))

    def inventory(self):
        result = [hit("竞逐商店", 90, 31), hit(f"{self.balance:,}", 858, 31)]
        for (name, limit, price, x, y), remaining in zip(STOCK, self.remaining, strict=True):
            result.extend(
                [
                    hit(name, x, y),
                    hit(f"库存：{remaining}/{limit}", x, y - 17),
                    hit(price if remaining else "已售罄", x + 12, y + 24),
                ]
            )
        return result

    async def texts(self, _region, *, fresh):
        assert fresh
        if self.view == "event":
            return page("4,200/4,200")
        if self.view == "store":
            return self.inventory()
        assert self.view == "max"
        name, limit, price, _, _ = STOCK[self.selected]
        count = self.remaining[self.selected]
        return [
            hit("购买", 480, 142),
            hit(f"{self.balance:,}", 858, 31),
            hit(name, 220, 196),
            hit(f"库存：{count}/{limit}", 398, 185),
            hit("购买数量", 405, 346),
            hit(count, 471, 346),
            hit("取消", 328, 398),
            hit(count * price + int(self.mismatch), 508, 397),
            hit("购买", 633, 398),
        ]

    async def tap(self, x, y, **_):
        point = round(x * 960), round(y * 540)
        self.navigation.append(point)
        if self.view == "event":
            assert point == (240, 431)
            self.view = "store"
        elif self.view == "store":
            self.selected = next(
                i for i, (_, _, _, x, y) in enumerate(STOCK) if point == (x, y + 24)
            )
            assert self.remaining[self.selected] > 0
            self.view = "quantity"
        elif self.view == "quantity":
            assert point == (789, 345)
            self.view = "max"
        else:
            assert self.view == "max" and point == (633, 398)
            self.purchases.append(self.selected)
            if not self.stale:
                self.remaining[self.selected] = 0
            self.view = "store"

    async def find(self, label, *_args, **_kwargs):
        return self.view == "quantity" and label == "购买数量"

    async def press(self, key, **_):
        assert key == "Escape"
        self.view = "event"


def test_confirmed_activity_totals_and_limits():
    assert earned_cards(page("2,600/4,200")) == 2600
    assert earned_cards(page("4，200/4，200")) == 4200
    assert earned_cards(page("4,200/4,300")) is None
    assert earned_cards(page("4,201/4,200")) is None
    assert earned_cards([hit("4200/4200", 130, 30)]) is None
    assert Store().balance == 4200
    assert AnomalyChessConfig().clear_shop
    assert not AnomalyChessConfig(run_mode="fixed_runs", max_matches=20).clear_shop
    assert not AnomalyChessConfig(claim_rewards=False).clear_shop
    with pytest.raises(ValidationError):
        AnomalyChessConfig(max_matches=21)


@pytest.mark.asyncio
async def test_store_full_redemption_then_idempotent_stop(monkeypatch):
    shop = Store()
    entry = AsyncMock(return_value=BoardObservation(state=GameState.EVENT_HUB, cards_earned=4200))
    monkeypatch.setattr(task, "find_and_enter_activity", entry)
    first = await task.anomaly_chess(shop)
    assert first.details["matches"] == 0 and first.details["rewards_claimed"] == 9
    assert shop.purchases == list(range(9))
    assert shop.balance == 0
    second = await task.anomaly_chess(shop)
    assert second.details["matches"] == 0 and second.details["rewards_claimed"] == 0
    assert len(shop.purchases) == 9


@pytest.mark.asyncio
async def test_partial_inventory_redemption():
    shop = Store([7, 0, 0, 0, 0, 0, 0, 0, 31])
    assert await rewards.redeem_completed_store(shop) == event_store.StoreResult(2)
    assert shop.purchases == [0, 8] and shop.balance == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("stale", [True, False])
async def test_wrong_total_and_unverified_payment_cannot_be_replayed(monkeypatch, stale):
    monkeypatch.setattr(event_store.asyncio, "sleep", AsyncMock())
    shop = Store(stale=stale, mismatch=not stale)
    result = await rewards.redeem_completed_store(shop)
    assert result.pending and result.redeemed == 0
    assert shop.purchases == ([0] if stale else [])


@pytest.mark.asyncio
async def test_fixed_runs_never_spend_cards_and_ignore_cap(monkeypatch):
    shop = Store()
    shop.wait_map = AsyncMock()
    entry = AsyncMock(
        return_value=BoardObservation(
            state=GameState.MATCH_END, raw_texts=["结算奖励", "离开", "胜利"], cards_earned=4200
        )
    )
    monkeypatch.setattr(task, "find_and_enter_activity", entry)
    monkeypatch.setattr(task, "handle_match_end", AsyncMock())
    result = await task.anomaly_chess(shop, {"run_mode": "fixed_runs", "max_matches": 3})
    assert result.details["matches"] == 3
    assert result.details["wins"] == 3 and entry.await_count == 3
    assert not shop.navigation and not shop.purchases


@pytest.mark.asyncio
async def test_correct_total_but_different_currency_is_blocked(monkeypatch):
    monkeypatch.setattr(event_store.asyncio, "sleep", AsyncMock())
    shop = Store()
    shop.current.pixels[380:422, 449:512] = 120
    result = await rewards.redeem_completed_store(shop)
    assert "币种" in result.pending and not result.redeemed
    assert shop.purchases == []


@pytest.mark.asyncio
async def test_clear_shop_plays_until_earned_cap_not_fixed_count(monkeypatch):
    shop = Store()
    shop.wait_map = AsyncMock()
    entry = AsyncMock(
        side_effect=[
            BoardObservation(state=GameState.MATCH_END, raw_texts=["结算奖励", "胜利"]),
            BoardObservation(state=GameState.MATCH_END, raw_texts=["结算奖励", "失败"]),
            BoardObservation(state=GameState.EVENT_HUB, cards_earned=4200),
        ]
    )
    monkeypatch.setattr(task, "find_and_enter_activity", entry)
    monkeypatch.setattr(task, "handle_match_end", AsyncMock())
    result = await task.anomaly_chess(shop)
    assert result.details["matches"] == 2 and result.details["wins"] == 1
    assert result.details["rewards_claimed"] == 9
    assert shop.balance == 0 and entry.await_count == 3


@pytest.mark.asyncio
async def test_missing_inventory_preserves_confirmed_purchases_and_returns_partial(monkeypatch):
    monkeypatch.setattr(event_store.asyncio, "sleep", AsyncMock())
    shop = Store()
    original = shop.inventory
    shop.inventory = lambda: original()[:2] if shop.purchases else original()
    entry = AsyncMock(return_value=BoardObservation(state=GameState.EVENT_HUB, cards_earned=4200))
    monkeypatch.setattr(task, "find_and_enter_activity", entry)
    result = await task.anomaly_chess(shop)
    assert result.status == "partial"
    assert result.details["rewards_claimed"] == 1 and shop.purchases == [0]
    assert "已清空" not in result.message and "库存" in result.message
    assert result.details["state_history"][-1] == "OVERWORLD"


def test_secondary_prompt_with_actual_bundle_size():
    order = [
        hit("提示", 480, 186), hit("是否花费560炫光卡牌购买70个【扩容核心×2】？", 477, 271),
        hit("取消", 380, 356), hit("确认", 580, 356),
    ]
    offer = rewards.STORE.offers[6]
    assert rewards.STORE.confirmed_prompt(order, offer, 70)
    order[1] = hit("是否花费560炫光卡牌购买70个【扩容核心×3】？", 477, 271)
    assert not rewards.STORE.confirmed_prompt(order, offer, 70)
