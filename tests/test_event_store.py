"""Synthetic shop with its own inventory, HUD positions and currency."""

from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import numpy as np
import pytest

from cloud_nte.game.common import event_store
from cloud_nte.game.common.event_store import EventStore, Offer, StoreLayout
from cloud_nte.game.common.visual import TextHit
from cloud_nte.runtime.browser import TaskError


def hit(value, point):
    return TextHit(str(value), 0.99, point[0] / 960, point[1] / 540, 0.05, 0.03)


@pytest.fixture
def shop(tmp_path, monkeypatch):
    layout = StoreLayout(
        title=(86, 50),
        balance=(812, 43),
        rows=(220,),
        balance_icon=(738, 43),
        payment_icon=(475, 400),
        maximum=(750, 350),
        confirm=(640, 400),
    )
    store = EventStore("春日商店", "花瓣", tmp_path / "flower.png", (Offer("种子", 8, 5),), layout)
    template = np.random.default_rng(2).integers(0, 255, (12, 12, 3), dtype=np.uint8)
    monkeypatch.setattr(event_store, "currency_icon", lambda _: template)
    monkeypatch.setattr(event_store.asyncio, "sleep", AsyncMock())
    pixels = np.zeros((540, 960, 3), dtype=np.uint8)
    for x, y in (layout.balance_icon, layout.payment_icon):
        pixels[y - 6 : y + 6, x - 6 : x + 6] = template
    game = SimpleNamespace(
        current=SimpleNamespace(pixels=pixels),
        tap=AsyncMock(),
        find=AsyncMock(return_value=True),
        dismiss_reward=AsyncMock(),
        press=AsyncMock(),
        ctx=SimpleNamespace(log=Mock()),
    )
    inventory = [
        hit(store.title, layout.title),
        hit(15, layout.balance),
        hit("种子×5", (180, 220)),
        hit("库存：3/8", (180, 203)),
        hit(5, (192, 244)),
    ]
    dialog = [
        hit("购买", layout.dialog_title),
        hit(15, layout.balance),
        hit("种子×5", layout.item),
        hit("库存：3/8", layout.remaining),
        hit(3, layout.quantity),
        hit(15, layout.total),
        hit("购买", layout.confirm),
    ]
    return store, game, inventory, dialog


@pytest.mark.asyncio
async def test_other_event_partial_inventory_max_quantity_and_verified_debit(shop):
    store, game, inventory, dialog = shop
    game.texts = AsyncMock(
        side_effect=[inventory, dialog, [inventory[0], hit(0, store.layout.balance)]]
    )
    assert await store.redeem_all(game) == 1
    assert [(round(c.args[0] * 960), round(c.args[1] * 540)) for c in game.tap.await_args_list] == [
        (180, 244),
        store.layout.maximum,
        store.layout.confirm,
    ]
    game.dismiss_reward.assert_awaited_once()
    game.press.assert_awaited_once()
    assert store.total_cost == 40


@pytest.mark.parametrize(
    "index,value", [(2, "种子礼包"), (3, "3/10"), (3, "9/8"), (3, "0/8"), (4, 50)]
)
def test_unknown_inventory_cannot_be_selected(shop, index, value):
    store, _, inventory, _ = shop
    inventory[index] = replace(inventory[index], text=str(value))
    assert store.next_offer(inventory, 15) is None


@pytest.mark.parametrize(
    "index,value", [(1, 16), (2, "其他种子"), (3, "8/8"), (4, 1), (5, 25), (6, "确定")]
)
def test_unverified_dialog_cannot_be_confirmed(shop, index, value):
    store, _, _, dialog = shop
    dialog[index] = replace(dialog[index], text=str(value))
    assert not store.confirmed_dialog(dialog, store.offers[0], 3, 15)


@pytest.mark.asyncio
@pytest.mark.parametrize("where", ["balance", "payment", "debit"])
async def test_other_currency_or_stale_balance_never_retries_payment(shop, where):
    store, game, inventory, dialog = shop
    if where != "debit":
        x, y = store.layout.balance_icon if where == "balance" else store.layout.payment_icon
        game.current.pixels[y - 8 : y + 8, x - 8 : x + 8] = 0
    game.texts = AsyncMock(
        side_effect=[inventory] * 3 if where == "balance" else [inventory, dialog] + [inventory] * 3
    )
    with pytest.raises(TaskError):
        await store.redeem_all(game)
    assert game.tap.await_count == {"balance": 0, "payment": 2, "debit": 3}[where]


def test_conflicting_currency_catalog_rejected(shop):
    store, _, inventory, _ = shop
    assert store.balance(inventory) == 15
    assert replace(store, title="另一家商店").balance(inventory) is None
    assert store.next_offer(inventory, 14) is None
    with pytest.raises(ValueError):
        replace(store, offers=(*store.offers, Offer("花籽", 3, 5, aliases=("种子",))))
    with pytest.raises(ValueError):
        Offer("种子", 1, -1)
