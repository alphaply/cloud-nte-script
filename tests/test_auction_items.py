"""Individual details belong to the warehouse, never a won settlement."""

import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from cloud_nte.game.modules.auction import items, sale, session, task
from cloud_nte.game.modules.auction.analytics import analysis, settled
from cloud_nte.game.modules.auction.session import run_session
from cloud_nte.game.modules.auction.templates import (
    keepsake_templates,
    protected_icons,
    target_templates,
)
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


@pytest.mark.parametrize("name", ["烟云盏", "古旧手提箱", "永恒之心", "碧波天垂"])
def test_protected_settlement_template_uses_original_tile_origin(name):
    grid = board()
    icon = (target_templates() | keepsake_templates())[name]
    grid[4 : 4 + len(icon), 4 : 4 + icon.shape[1]] = icon[:, :, None]
    assert (name, 0, 0) in protected_icons(grid)


@pytest.mark.parametrize("case", ["complete", "lost_overlap", "hidden_keepsake", "different_red"])
async def test_direct_sale_needs_matching_complete_red_grids(monkeypatch, case):
    np = pytest.importorskip("numpy")
    full = np.random.default_rng(123).integers(20, 86, size=(431, 282, 3), dtype=np.uint8)
    for row in (1, 3, 11):
        y = round(28.2 * row)
        full[y + 2 : y + 26, 30:54] = (37, 25, 143)
    other = full.copy()
    if case == "lost_overlap":
        other[150:281] = 0
    if case == "hidden_keepsake":
        # The icon is aligned only after stitching, and present in just one frame.
        other[314:334, 32:52] = keepsake_templates()["烟云盏"][:, :, None]
    if case == "different_red":
        other[312:336, 30:54] = 50
    start = (full[:281],) * 2
    last = (full[150:], other[150:])
    pending = SimpleNamespace(settlement_grids=start, report=Mock())
    card = SimpleNamespace(sale_price=175_000, actual_value=300_000)
    hits = [
        *final_card(price=card.sale_price, value=card.actual_value),
        hit("出售价值", 0.721, 0.812),
        hit("120,000", 0.836, 0.812),
        hit("一键出售", 0.896, 0.849),
    ]

    def frames(grids, done):
        return tuple(
            SimpleNamespace(
                hits=hits, filters=sale.NONRED, icons=(), full_grid=done,
                red_origins=sale.red_corners(grid),
            )
            for grid in grids
        )

    async def next_window(current, end):
        current.settlement_grids = last
        return frames(last, True)

    advance = AsyncMock(side_effect=next_window)
    monkeypatch.setattr(sale, "_next_window", advance)
    count, _, blocked = await sale.count_red(pending, card, frames(start, False))
    advance.assert_awaited_once_with(pending, card)
    if case == "complete":
        assert count == 3 and not blocked
    elif case == "hidden_keepsake":
        assert blocked
    else:
        assert count is None


@pytest.mark.parametrize(
    "red,nonred,limit,case,sell",
    [
        (399_999, 700_000, 400_000, "ordinary", True),
        (400_000, 10_000, 400_000, "ordinary", False),
        (700_000, 10_000, 400_000, "ordinary", False),
        (500_000, 10_000, 900_000, "ordinary", False),
        (90_000, 10_000, 90_000, "loss", False),
        (90_000, 10_000, 400_000, "lower_limit", False),
        (90_000, 10_000, 400_000, "loss_missing", False),
        (90_000, 10_000, 400_000, "loss", True),
        (90_000, 10_000, 400_000, "missing", False),
        (90_000, 10_000, 400_000, "unreadable", False),
        (90_000, 10_000, 400_000, "missing_template", False),
        (90_000, 10_000, 400_000, "one_protected_frame", False),
        (90_000, 10_000, 400_000, "disabled", False),
    ],
)
async def test_direct_sale_uses_the_verified_red_sum_without_warehouse_permission(
    tmp_path, monkeypatch, red, nonred, limit, case, sell
):
    price, wallet = 175_000, 1_020_000
    sold = nonred + red if sell else nonred

    def card(assets, quote):
        return [
            *final_card(assets=assets, price=price, value=nonred + red),
            hit("出售价值", 0.721, 0.812),
            hit(f"{quote:,}", 0.836, 0.812),
            hit("一键出售", 0.896, 0.849),
        ]

    game = sea_game(
        tmp_path, monkeypatch, coral(1_200_000), *coral_steps(price),
        card(wallet, nonred), *([card(wallet, sold)] if sell else []),
        [
            hit("获得物品", 0.5, 0.435),
            hit(f"{sold:,}", 0.508, 0.581),
            hit("点击空白区域关闭", 0.5, 0.887),
        ],
        card(wallet + sold, 0), coral(wallet + sold),
    )
    flags = iter([sale.NONRED] * 2 + [sale.ALL] * (2 * sell) + [(False,) * 6] * 2)
    game.current = None  # No bidding scrollbar in this settlement-only fixture.
    grid = board()
    monkeypatch.setattr(
        task, "board_grid", lambda f: None if case in ("missing", "loss_missing") else grid
    )
    monkeypatch.setattr(task, "filters", lambda f: next(flags))
    monkeypatch.setattr(task, "empty_bottom", lambda g: True)
    monkeypatch.setattr(task, "red_corners", lambda g: None if case == "unreadable" else ((1, 1),))
    if case == "missing_template":
        monkeypatch.setattr(sale, "keepsake_templates", lambda: {})
    if case == "one_protected_frame":
        blocked = iter([(), (("烟云盏", 0, 0),)])
        monkeypatch.setattr(sale, "protected_icons", lambda g: next(blocked))
    cfg = paid(
        red_policy="sell_loss" if case.startswith("loss") else "keep_all",
        protect_red_min=90_000 if case == "lower_limit" else None,
        auto_sell_low_red=case != "disabled", red_sell_below=limit,
    )
    result = await run_session(game, cfg)
    row = result.details["receipts"][0]
    assert row["red_value"] == red and row["sold"] == sold
    assert row["sale_policy"] == ("sell_all" if sell else "keep_red")
    assert row["red_acquired"] == (None if case == "unreadable" else int(not sell))
    assert not row["clean_full_warehouse"]
    assert analysis([row])["groups"][0]["direct_sale_limit"] == cfg.direct_sale_limit
    taps = [c.args for c in game.tap.await_args_list]
    assert taps.count((918 / 960, 404 / 540)) == int(sell)
    assert taps.count((860 / 960, 440 / 540)) == 1


@pytest.mark.parametrize(
    "color", [(91, 91, 91), (13, 89, 41), (92, 54, 10), (83, 25, 66), (25, 63, 99)]
)
def test_nonred_needs_two_grid_origins_and_its_own_card(monkeypatch, color):
    from types import SimpleNamespace

    import numpy as np

    a = board()
    a[30:54, 30:54] = color
    assert items.candidate_tiles((a, a), nonred=True)[0] == ((1, 1),)
    assert items.candidate_tiles((a, a))[0] == ((1, 3),)
    assert not items.candidate_tiles((a, board()), nonred=True)[0]
    frame = SimpleNamespace(width=960, height=540, pixels=np.zeros((540, 960, 3), np.uint8))
    frame.pixels[195:284, 353:608] = color
    frame.pixels[341:382, 360:600] = 210
    lines = iter(["展览收益", "价值", "普通藏品", "39,970", "39,970"])
    monkeypatch.setattr(items, "read_crop", lambda *args, **kwargs: (next(lines), 0.99))
    assert items.item_detail(frame, None) is None
    assert items.item_detail(frame, None, nonred=True) == ("普通藏品", 39970)
    frame.pixels[195:284, 353:608] = (25, 15, 155)
    assert items.item_detail(frame, None, nonred=True) is None
    frame.pixels[195:284, 353:608] = 10
    assert items.item_detail(frame, None, nonred=True) is None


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
    assert items.viewport(whole, (whole[53:334], whole[54:335])) == 54
    assert items.viewport(whole, (whole[53:334], whole[55:336])) is None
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


@pytest.mark.parametrize("conflict", [False, True])
def test_item_low_confidence_reports_the_actual_price_reads(monkeypatch, conflict):
    from types import SimpleNamespace

    import numpy as np

    frame = SimpleNamespace(width=960, height=540, pixels=np.zeros((540, 960, 3), dtype=np.uint8))
    frame.pixels[195:284, 353:608] = (25, 15, 155)
    frame.pixels[341:382, 360:600] = 210
    reads = iter(
        [
            ("展览收益", 0.99),
            ("价值", 0.99),
            ("「几何」摆件", 0.98),
            ("61,803", 0.86),
            ("61,803", 0.95),
            ("61,803", 0.84),
            ("61,804" if conflict else "61,803", 0.97),
        ]
    )
    monkeypatch.setattr(items, "read_crop", lambda *args, **kwargs: next(reads))
    diag = {}
    assert items.item_detail(frame, None, diagnostic=diag) == ("几何摆件", None)
    assert diag["card_name"] == "几何摆件" and diag["price_reads"][0] == ("61,803", 0.84)
    assert diag["rejected"] == ("单价冲突或格式错误" if conflict else "单价置信度")
    assert diag.get("price") == (None if conflict else 61803)


@pytest.mark.parametrize("value", ["", "61,803", "61,804", "61,8O3"])
def test_empty_crop_keeps_prior_price_and_never_masks_conflict(monkeypatch, value):
    from types import SimpleNamespace

    import numpy as np

    frame = SimpleNamespace(width=960, height=540, pixels=np.zeros((540, 960, 3), dtype=np.uint8))
    frame.pixels[195:284, 353:608] = (25, 15, 155)
    frame.pixels[341:382, 360:600] = 210
    texts = iter(["展览收益", "价值", "「几何」摆件", "61,803", "61,803", "", value])

    def read(*args, **kwargs):
        text = next(texts)
        return text, 0.81 if text == "61,803" else 0.99

    monkeypatch.setattr(items, "read_crop", read)
    diag = {}
    assert items.item_detail(frame, None, diagnostic=diag) == ("几何摆件", None)
    if value in ("", "61,803"):
        assert diag["rejected"] == "单价缺读" and diag["price"] == 61803
    else:
        assert diag["rejected"] == "单价冲突或格式错误"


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


@pytest.mark.parametrize(
    "policy,value,nonred,visible",
    [
        ("keep_all", 1_076_670, 346_019, 4),
        ("keep_all", 1_122_217, 806_417, 1),
        ("keep_all", 1_122_217, 806_417, None),
        ("keep_all", 1_122_217, 806_417, 0),
        ("protect", 1_076_670, 346_019, 2),
        ("protect", 1_122_217, 806_417, 1),
        ("protect", 1_122_217, 806_417, 2),
        ("protect", 1_122_217, 806_417, None),
        ("keep_all", 1_122_217, 1_122_217, 0),
    ],
)
async def test_sell_nonred_first_on_partial_card(
    tmp_path, monkeypatch, policy, value, nonred, visible
):
    # Cases 21 and 23. The timer is live even while scrolling. The five
    # checked qualities and the quote do not depend on an exact red count.
    price = 405400
    wallet = 1_195_000 - price
    if policy == "protect" and visible == 2:
        monkeypatch.setattr(task, "target_icons", lambda grid: (("永恒之心", 1, 2),))

    def card(assets, quote):
        lines = final_card(assets=assets, price=price, value=value)
        if policy == "protect" and visible == 1:
            lines[-1] = hit("退出(35s)", 0.91, 0.93)
        return [
            *lines,
            hit("出售价值", 0.721, 0.812),
            hit(f"{quote:,}", 0.836, 0.812),
            hit("一键出售", 0.896, 0.849),
        ]

    flags = iter([sale.NONRED] * 2 + [(False,) * 6] * 2)
    monkeypatch.setattr(task, "filters", lambda f: next(flags))
    monkeypatch.setattr(task, "empty_bottom", lambda g: False)
    on_card = False
    corners = None if visible is None else tuple((i, 1) for i in range(visible))
    monkeypatch.setattr(task, "red_corners", lambda g: corners if on_card else ((0, 0), (1, 2)))

    def forbidden(*args):
        pytest.fail("no scroll or tile inspection before selling non-red qualities")

    monkeypatch.setattr(sale, "count_red", forbidden)
    game = sea_game(
        tmp_path,
        monkeypatch,
        coral(1_200_000, "哈尼娅"),
        *coral_steps(price),
        card(wallet, nonred),
        [
            hit("获得物品", 0.5, 0.435),
            hit(f"{nonred:,}", 0.508, 0.581),
            hit("点击空白区域关闭", 0.5, 0.887),
        ],
        card(wallet + nonred, 0),
        coral(wallet + nonred, "哈尼娅"),
    )
    game.scroll = forbidden
    original = game.texts

    async def read_screen():
        nonlocal on_card
        hits = await original()
        on_card = any(h.text == "出售价值" for h in hits)
        return hits

    game.texts = read_screen
    settings = paid(
        mode="red", red_policy=policy, red_target=visible or None, max_matches=3 if visible else 1
    )
    result = await run_session(game, settings)
    taps = [c.args for c in game.tap.await_args_list]
    assert taps.count((860 / 960, 440 / 540)) == 1 and (918 / 960, 404 / 540) not in taps
    rows = settled(tmp_path / "auction.sqlite3", "account", 0, time.time() + 3)
    (row,) = rows
    stats = analysis(rows)["summary"]
    assert result.details["matches"] == 1 and stats["sold"] == nonred
    assert stats["red_value"] == row["inventory_value"] == value - nonred
    assert stats["kept_red"] == int(value > nonred)
    if value > nonred:
        assert row["red_acquired"] is row["red_total"] is None
        assert row["red_minimum"] == (visible or 0)
        assert stats["unknown_red_counts"] == 1 and stats["red_hour"] is None
        assert stats["reds"] == result.details["red_acquired"] == (visible or 0)
    else:
        assert row["red_acquired"] == 0 and row["sale_policy"] == "no_red"


@pytest.mark.parametrize("reverse", [False, True])
def test_candidate_intersection_keeps_vetoes_from_either_frame(monkeypatch, reverse):
    a, b = board(), board()
    b[85:112, 30:54] = 10
    b[143:167, 30:54] = (37, 25, 143)
    grids = (b, a) if reverse else (a, b)
    monkeypatch.setattr(
        items, "target_icons", lambda g: [("永恒之心", 1, 1)] if g is a else [("碧波天垂", 3, 4)]
    )
    disputed = set()
    origins, blocked = items.candidate_tiles(grids, disputed)
    assert origins == ((1, 1),)
    assert disputed == {(1, 3), (1, 5)}
    assert blocked == {(1, 1), (3, 4), (4, 4), (3, 5), (4, 5)}
    assert items.candidate_tiles((a, None)) is None
    assert items.candidate_tiles((a[:0], b[:0])) is None
