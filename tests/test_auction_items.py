"""Individual details belong to the warehouse, never a won settlement."""

import time

import pytest

from cloud_nte.game.modules.auction import items, sale, session, task
from cloud_nte.game.modules.auction.analytics import analysis, settled
from cloud_nte.game.modules.auction.session import run_session
from tests.test_auction_live import final_card, hit, sea_game
from tests.test_auction_modes import coral, coral_steps, paid


def board():
    np = pytest.importorskip("numpy")
    grid = np.random.default_rng(18).integers(5, 52, size=(281, 282, 3), dtype=np.uint8)
    for row in (1, 3):
        start = round(28.2 * row)
        grid[start + 2 : start + 26, 30:54] = (37, 25, 143)
    return grid


def test_target_price_fallback_never_raises_the_user_threshold():
    assert not items.low_price(1_300_000, 2_000_000, (1, 1))
    assert not items.low_price(11_000_000, 12_000_000, (2, 2))
    assert items.low_price(399_999, 400_000, (2, 2))
    assert not items.low_price(400_000, 400_000, (2, 2))


def test_pair_matching_and_scroll_position():
    np = pytest.importorskip("numpy")
    top = board()
    whole = np.vstack(
        [top, np.random.default_rng(2).integers(0, 80, (100, 282, 3), dtype=np.uint8)]
    )
    assert items.candidate_tiles((top, top)) == (((1, 1), (1, 3)), set())
    assert items.candidate_tiles((top, top[2:])) is None
    assert items.candidate_tiles((top, np.zeros_like(top))) is None
    assert items.viewport(whole, (whole[53:334],) * 2) == 53
    assert items.viewport(whole, (whole[53:334], whole[54:335])) is None
    assert items.viewport(whole, (np.zeros_like(top),) * 2) is None
    assert items.tile_size(top, (1, 1)) == (1, 1)
    wide = top.copy()
    wide[30:82, 30:110] = (37, 25, 143)
    assert items.tile_size(wide, (1, 1)) == (3, 2)


@pytest.mark.parametrize("enlarged, expected", [("366,112", 366_112), ("366,117", None)])
def test_low_confidence_card_rechecks_both_crops_without_replacing_digits(enlarged, expected):
    from types import SimpleNamespace

    import numpy as np

    # Two reads of 未知门禁卡 on the 960px-wide client agreed, but the wider
    # ROI scored only .806. Both enlarged reads still need to confirm the price.
    pixels = np.zeros((540, 960, 3), dtype=np.uint8)
    pixels[195:284, 353:608] = (25, 15, 155)
    pixels[341:382, 360:600] = 210
    frame = SimpleNamespace(width=960, height=540, pixels=pixels)
    lines = iter(
        [
            ("展览收益", 0.998),
            ("价值", 0.998),
            ("未知门禁卡", 0.996),
            ("366,112", 0.806),
            ("366,112", 0.942),
            ("366,112", 0.953),
            (enlarged, 0.959),
        ]
    )
    sizes = []

    def text_line(crop):
        sizes.append(crop.shape[:2])
        return next(lines)

    assert items.item_detail(frame, SimpleNamespace(text_line=text_line)) == (
        "未知门禁卡",
        expected,
    )
    assert sizes[2] == (21, 93)  # Include the top stroke of 一簇幽火.
    assert sizes[-4:] == [(19, 91), (16, 78), (38, 182), (32, 156)]


def test_item_detail_exact_clipping_and_duplicate_price_reads(monkeypatch):
    from types import SimpleNamespace

    import numpy as np

    frame = SimpleNamespace(width=960, height=540, pixels=np.zeros((540, 960, 3), dtype=np.uint8))
    frame.pixels[195:284, 353:608] = (25, 15, 155)
    frame.pixels[341:382, 360:600] = 210
    for other, expected in (("100,000", 100_000), ("100,001", None), ("10万", None)):
        reads = iter(
            [("展览收益", 0.99), ("价值", 0.99), ("吨吨锤", 0.91), ("100,000", 0.95), (other, 0.94)]
        )
        monkeypatch.setattr(items, "read_crop", lambda *args, **kwargs: next(reads))
        assert items.item_detail(frame, None) == ("吨吨锤", expected)
    frame.pixels[:] = 0
    assert items.item_detail(frame, None) is None


@pytest.mark.parametrize("mode", ["profit", "red"])
@pytest.mark.parametrize(
    "policy,clean,threshold,values",
    [
        ("keep_all", False, 400_000, (260_423, 366_112, 119_211)),
        ("keep_all", True, 400_000, (260_423, 366_112, 119_211)),
        ("by_item", True, 400_000, (260_423, 366_112, 119_211)),
        ("by_item", False, 150_000, (120_000,)),
        ("keep_all", True, 300_000, (299_999, 300_000)),
        ("keep_all", True, 15_000_000, (1_300_000, 11_000_000)),
    ],
)
async def test_keep_all_sells_only_nonred_without_inspecting_tiles(
    tmp_path, monkeypatch, mode, policy, clean, threshold, values
):
    # Game 100 had a 1,419,517 lot, with three reds below 400,000 each.
    # Regardless of warehouse settings, the settlement quote stays 673,771.
    name, price = ("哈尼娅", 405_400) if mode == "red" else ("小吱", 175_000)
    opening = 1_195_000 - price
    nonred = 673_771
    total = nonred + sum(values)
    flags = []

    def card(assets, quote, filters=sale.NONRED):
        flags.extend([filters] * 2)
        hits = final_card(assets=assets, price=price, value=total)
        return [
            *hits,
            hit("出售价值", 0.721, 0.812),
            hit(f"{quote:,}", 0.836, 0.812),
            hit("一键出售", 0.896, 0.849),
        ]

    def popup(amount):
        return [
            hit("获得物品", 0.5, 0.435),
            hit(f"{amount:,}", 0.508, 0.581),
            hit("点击空白区域关闭", 0.5, 0.887),
        ]

    game = sea_game(
        tmp_path,
        monkeypatch,
        coral(1_200_000, name),
        *coral_steps(price),
        card(opening, nonred),
        popup(nonred),
        card(opening + nonred, 0, filters=(False,) * 6),
        coral(opening + nonred, name),
    )
    checks = []

    async def check_storage(_session, index, hall, pair):
        assert hall.phase == "lobby"
        checks.append(index)
        return hall, pair

    def forbidden(*args):
        pytest.fail("a settlement must never open item details")

    monkeypatch.setattr(session, "ensure_space", check_storage)
    monkeypatch.setattr(items, "item_detail", forbidden)
    original = game.texts
    on_card = False

    async def read_screen():
        nonlocal on_card
        hits = await original()
        on_card = any(h.text == "出售价值" for h in hits)
        return hits

    game.texts = read_screen
    monkeypatch.setattr(
        task,
        "red_corners",
        lambda grid: tuple((i, 1) for i in range(len(values) if on_card else 2)),
    )
    monkeypatch.setattr(task, "filters", lambda frame: flags.pop(0))
    monkeypatch.setattr(task, "empty_bottom", lambda grid: True)
    settings = paid(
        mode=mode,
        red_policy=policy,
        red_sell_below=threshold,
        red_target=len(values),
        clean_full_warehouse=clean,
    )
    await run_session(game, settings)
    assert checks == ([1] if clean else [])
    taps = [a.args for a in game.tap.await_args_list]
    assert taps.count((860 / 960, 440 / 540)) == 1
    assert (sale.SELECTORS[-1] / 960, 404 / 540) not in taps
    assert not any(657 <= x * 960 <= 939 and 106 <= y * 540 <= 387 for x, y in taps)
    rows = settled(tmp_path / "auction.sqlite3", "account", 0, time.time() + 5)
    stats = analysis(rows)
    row = stats["recent"][0]
    assert row["red_policy"] == "keep_all"
    assert row["clean_full_warehouse"] is clean
    assert row["sale_policy"] == "keep_red"
    assert row["red_acquired"] == len(values)
    assert row["red_value"] == row["inventory_value"] == sum(values)
    assert row["sold"] == nonred
    assert stats["summary"]["individual_red_count"] == 0
    assert stats["summary"]["cash"] == nonred - price - 5000
    assert stats["groups"][0]["red_sell_below"] == (threshold if clean else None)

    # Historical trial receipts must still describe the original sale. Do not
    # apply config migration to the data read by the analysis page.
    if policy == "by_item":
        archived = dict(
            rows[0],
            red_policy="by_item",
            sale_policy="sell_all",
            red_check="low",
            red_sell_below=threshold,
            red_acquired=0,
            inventory_value=0,
            sold=total,
            red_sold_values=list(values),
            red_checked_values=list(values),
            cash_change=total - price - 5000,
            assets=opening + total,
        )
        history = analysis([archived])
        assert history["recent"][0]["red_policy"] == "by_item"
        assert history["recent"][0]["red_sold_values"] == list(values)
        assert history["summary"]["individual_red_count"] == len(values)
        assert history["summary"]["individual_red_amount"] == sum(values)
        assert history["summary"]["sold_with_red"] == 1
        assert history["summary"]["reds"] == 0
