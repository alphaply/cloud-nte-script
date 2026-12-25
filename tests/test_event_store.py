"""Synthetic shop with its own inventory, HUD positions and currency."""

from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import numpy as np
import pytest

from cloud_nte.game.common import event_store
from cloud_nte.game.common.event_store import EventStore, Offer, StoreLayout
from cloud_nte.game.common.visual import TextHit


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
    store = EventStore("春日商店", "花瓣", tmp_path / "flower.png", (Offer("种子", 8, 5, bundle=5),), layout)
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
    assert await store.redeem_all(game) == event_store.StoreResult(1)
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
        side_effect=[inventory] * 3 if where == "balance" else [inventory] + [dialog] * 3 + [inventory] * 3
    )
    result = await store.redeem_all(game)
    assert result.pending and not result.redeemed
    assert game.tap.await_count == {"balance": 0, "payment": 2, "debit": 3}[where]


def prompt(store, question):
    p = store.layout
    return [
        hit("提示", p.prompt_title), hit(question, p.prompt_message),
        hit("取消", p.prompt_cancel), hit("确认", p.prompt_confirm),
    ]


@pytest.mark.asyncio
async def test_extra_confirmation_requires_exact_verified_order_and_debit(shop):
    store, game, inventory, dialog = shop
    game.dismiss_reward.side_effect = [False, True]
    order = prompt(store, "是否花费 15 花瓣购买 3 个【种子×5】？")
    game.texts = AsyncMock(side_effect=[
        inventory, dialog, order, [inventory[0], hit(0, store.layout.balance)],
    ])
    assert await store.redeem_all(game) == event_store.StoreResult(1)
    assert game.tap.await_count == 4
    assert game.tap.await_args.args == (580 / 960, 356 / 540)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("change", "value"),
    [("花瓣", "环石"), ("花瓣", "方斯"), ("15", "150"), ("3个", "8个"),
     ("种子", "种子礼包"), ("确认", "继续"), ("取消", "购买"), ("置信度", 0.6)],
)
async def test_extra_confirmation_does_not_accept_another_order(shop, change, value):
    store, game, inventory, dialog = shop
    game.dismiss_reward.return_value = False
    order = prompt(store, "是否花费15花瓣购买3个【种子×5】？")
    if change == "置信度":
        order[1] = replace(order[1], score=value)
    else:
        order = [replace(h, text=h.text.replace(change, value)) for h in order]
    game.texts = AsyncMock(side_effect=[inventory, dialog, order, order, order])
    result = await store.redeem_all(game)
    assert "二次确认" in result.pending and not result.redeemed
    game.press.assert_awaited_once()
    assert game.tap.await_count == 3


@pytest.mark.asyncio
async def test_refreshes_obscured_inventory_price_quantity_prompt_and_receipt(shop):
    store, game, inventory, dialog = shop
    order = prompt(store, "是否花费15花瓣购买3个【种子x5】？")
    game.find.side_effect = [None, True]
    game.dismiss_reward.return_value = False
    game.texts = AsyncMock(side_effect=[
        [], inventory[:2], inventory, [], dialog, [], order, inventory, [],
        [inventory[0], hit(0, store.layout.balance)],
    ])
    assert await store.redeem_all(game) == event_store.StoreResult(1)
    assert game.tap.await_count == 4


def test_conflicting_currency_catalog_rejected(shop):
    store, _, inventory, _ = shop
    assert store.balance(inventory) == 15
    assert replace(store, title="另一家商店").balance(inventory) is None
    assert store.next_offer(inventory, 14) is None
    with pytest.raises(ValueError):
        replace(store, offers=(*store.offers, Offer("花籽", 3, 5, aliases=("种子",))))
    with pytest.raises(ValueError):
        Offer("种子", 1, -1)


@pytest.mark.asyncio
async def test_all_sold_out_overlays_identify_a_missing_zero(shop):
    store, game, inventory, dialog = shop
    sold_out = [inventory[0], hit("售罄", (180, 168))]
    game.texts = AsyncMock(side_effect=[inventory, dialog, sold_out])
    assert await store.redeem_all(game) == event_store.StoreResult(1)
    assert not store.sold_out([inventory[0]])
