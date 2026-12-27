"""Replay warehouse cash relief, scroll jitter and lost close inputs."""

import os
import sqlite3
import time
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

from cloud_nte.game.common.visual import GameFrame
from cloud_nte.game.modules.auction import task, vision
from cloud_nte.game.modules.auction import warehouse as wh
from cloud_nte.game.modules.auction.session import AuctionSession
from cloud_nte.runtime.browser import TaskError
from cloud_nte.runtime.vision import Vision
from tests.test_auction_live import hall, hit, sea_game, wallet
from tests.test_auction_warehouse import (
    book,
    clipped,
    enabled,
    scan_session,
    stock_grid,
    warehouse_pair,
)

BALANCE = 6_759_155
HOME = [
    hit("藏品仓库", 0.094, 0.057),
    hit("我的资产", 0.702, 0.063),
    hit("6,759,155", 0.853, 0.065),
    hit("仓库价值", 0.766, 0.191),
    hit("19,691,720", 0.855, 0.193),
    hit("当前展览柜收益", 0.123, 0.208),
    hit("51,957", 0.338, 0.209),
    hit("831", 0.409, 0.208),
    hit("领取收益", 0.515, 0.206),
    hit("展柜价值", 0.110, 0.882),
    hit("59,571,537", 0.254, 0.884),
    hit("一键整理", 0.873, 0.917),
    hit("出售", 0.938, 0.917),
]


def lobby(assets=BALANCE):
    return [
        replace(h, text="当前：真珠场") if h.text.startswith("当前") else h
        for h in wallet(hall(), assets)
    ]


@pytest.mark.parametrize(
    "detected,wide,tight,accepted",
    [
        ("19,732,51", "19,732,521", ("19,732,521", 0.99), True),
        ("19,732,51", "19,732,521", ("19,732,522", 0.99), False),
        ("19,732,51", "19,732,521", ("19,732,521", 0.83), False),
        ("19,732,51", "19,732,51", None, False),
        ("19,732,50", "19,732,521", None, False),
        ("19,732,511", "19,732,521", None, False),
    ],
)
def test_missing_stock_digit_requires_two_complete_crops(
    monkeypatch, detected, wide, tight, accepted
):
    hits = [replace(h, text=detected) if h.text == "19,691,720" else h for h in HOME]
    reads = {b: (n, 0.99) for (_, b), n in zip(wh.TOTALS, ("6,759,155", wide, "59,571,537"))}
    if tight:
        reads[(778, 94, 877, 114)] = tight
    monkeypatch.setattr(wh, "read_crop", lambda f, v, b: reads[b])
    expected = wh.Stock(BALANCE, 19_732_521, 59_571_537)
    assert wh._totals(None, hits, None) == (expected if accepted else None)


async def test_private_volleyball_receipt_reconciles_price_and_cells(tmp_path, monkeypatch):
    path = os.environ.get("CLOUD_NTE_AUCTION_RECHECK_FRAME")
    if not path:
        pytest.skip("Set CLOUD_NTE_AUCTION_RECHECK_FRAME to replay the private 10:29 frame")
    s = scan_session(())
    ocr = s.game.vision = Vision(Path(".runtime"))
    data = Path(path).read_bytes()
    image = ocr.decode(data)
    frame = GameFrame(image, data, image.shape[1], image.shape[0], time.monotonic())
    hits = task.captured_lines(frame, ocr)
    assert vision.classify(hits).phase == "warehouse"
    assert wh.thumb(frame, warehouse=True) == (44, 91)
    s.game.frame = AsyncMock(
        side_effect=[
            replace(frame, video_frames=n, captured_at=frame.captured_at + n / 100)
            for n in (11, 12)
        ]
    )
    s.game.texts = AsyncMock(return_value=hits)
    s.settings = enabled(warehouse_on_demand=True)
    s.book = book(tmp_path)
    s.book.begin()
    detail = ("崭新限量排球", 88_600)
    before = wh.Stock(5_611_910, 19_821_121, 59_571_537)
    after = wh.Stock(5_700_510, 19_732_521, 59_571_537)
    monkeypatch.setattr(wh, "_inspect_card", AsyncMock(return_value=(detail, [])))
    page = await wh._sell(s, 3008, (2, 2), detail, before)
    assert page.totals == after and page.marker == (44, 91)
    # Recorded origin (0,9), viewport offset 240. Only the empty cells are visible.
    assert wh._point((0, 9), 240) == (646 / 960, 160 / 540)
    assert all((wh._cells(g[14:70])[:, :2] < 0.02).all() for g in page.grids)
    s.book.close_item(3008, after.assets, after.stock, after.exhibit, *detail)
    with sqlite3.connect(s.book.path) as db:
        assert db.execute("SELECT name,price FROM auction_warehouse_sales").fetchall() == [detail]
        assert not db.execute("SELECT 1 FROM auction_pending").fetchone()
    s.controls.button.assert_awaited_once()
    assert s.controls.button.await_args.args[2] == "出售"
    s.controls.tap.assert_not_awaited()


@pytest.mark.parametrize("case", ["thumb", "recount", "wrong_stock", "unreadable"])
async def test_unlocated_sale_requires_fresh_balanced_totals_before_exit(
    tmp_path, monkeypatch, case
):
    s = scan_session(())
    s.controls.leave_card = AsyncMock()
    s.settings = enabled(warehouse_on_demand=True, warehouse_min_free=40)
    s.book = book(tmp_path)
    s.book.begin()
    entry = vision.Screen("lobby", "", venue="真珠场", assets=5_611_910)
    final = replace(entry, assets=5_700_510)
    before = wh.Page(wh.Stock(entry.assets, 19_821_121, 59_571_537), (7, 54), ())
    after = wh.Stock(final.assets, 19_732_521, 59_571_537)
    detail = ("崭新限量排球", 88_600)
    s.lobby = AsyncMock(return_value=(final, []))
    lost = wh._UnlocatedStock("auction_unconfirmed", "未核实仓库金额、展柜或滚动位置")
    post = wh.Page(after, (44, 91), ()) if case == "recount" else lost
    checks = [before, before, post]
    original = wh._page

    async def page(*args, **kwargs):
        if kwargs.get("totals_only"):
            return await original(*args, **kwargs)
        result = checks.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(wh, "_page", page)
    monkeypatch.setattr(wh, "_scroll", AsyncMock(side_effect=lost))
    monkeypatch.setattr(wh, "_inventory", AsyncMock(return_value=((stock_grid(174),) * 2, before)))
    monkeypatch.setattr(
        wh, "_first_eligible", AsyncMock(return_value=clipped(before, detail, (2, 2)))
    )
    monkeypatch.setattr(wh, "_inspect_card", AsyncMock(return_value=(detail, [])))
    monkeypatch.setattr(wh, "_capture", AsyncMock(return_value=([], warehouse_pair())))
    monkeypatch.setattr(wh, "_scan_pair", AsyncMock(return_value=([1, 2], warehouse_pair(), False)))
    s.game.vision = None
    observed = {"wrong_stock": replace(after, stock=after.stock + 1), "unreadable": None}
    monkeypatch.setattr(wh, "_totals", Mock(return_value=observed.get(case, after)))
    work = wh.ensure_space(s, 8, entry, [])
    failed = case in {"wrong_stock", "unreadable"}
    if failed:
        with pytest.raises(TaskError, match="仓库"):
            await work
        s.lobby.assert_not_awaited()
    else:
        assert await work == (final, [])
        assert s.warehouse_credit == 88_600
        assert s.controls.tap.await_args.args == wh.CLOSE_WAREHOUSE
        s.lobby.assert_awaited_once_with(venue=None, assets=final.assets, warehouse_return=True)
    with sqlite3.connect(s.book.path) as db:
        assert bool(db.execute("SELECT 1 FROM auction_pending").fetchone()) == failed
        assert db.execute("SELECT count(*) FROM auction_actions").fetchone() == (1,)
    assert [c.args[2] for c in s.controls.button.await_args_list] == ["藏品仓库", "出售"]
    wh._first_eligible.assert_awaited_once()


@pytest.mark.parametrize("counts", [(4395, 4395), (4395, 4395, 4395, 4396, 4397, 4397)])
async def test_torn_scan_on_reread_waits_for_two_new_frames(monkeypatch, counts):
    s = scan_session((*counts, 4398, 4399))
    monkeypatch.setattr(wh.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(wh, "thumb", Mock(return_value=(44, 91)))
    monkeypatch.setattr(wh, "_picture", lambda _: stock_grid(0))
    page = await wh._page(s, scan=True, retry=False)
    assert page.counters == (4398, 4399) and page.rechecked
    assert s.controls.last_sample.video_frames == 4399
    assert s.report.call_count == len(counts) // 2
    s.controls.tap.assert_not_awaited()
    s.controls.button.assert_not_awaited()
    s.book.reserve_item.assert_not_called()


async def test_private_scan_conflict_and_weak_stock_label(monkeypatch):
    folder = os.environ.get("CLOUD_NTE_AUCTION_RESCAN_DIR")
    if not folder:
        pytest.skip("Set CLOUD_NTE_AUCTION_RESCAN_DIR to replay the private 10:40 pair")
    s = scan_session(())
    ocr = s.game.vision = Vision(Path(".runtime"))
    frames, labels = [], []
    for index, name in enumerate(("auction", "game_task")):
        path = Path(folder) / f"b32e795d5c50421dbd00c3aec1571b26_{name}_failed.png"
        data = path.read_bytes()
        image = ocr.decode(data)
        frame = GameFrame(image, data, image.shape[1], image.shape[0], time.monotonic())
        frames.append(frame)
        labels.append(task.captured_lines(frame, ocr))
    assert frames[0].data != frames[1].data
    s.game.frame = AsyncMock(
        side_effect=[
            replace(frames[i % 2], video_frames=n, captured_at=frames[0].captured_at + i / 10)
            for i, n in enumerate((4395, 4395, 4400, 4401))
        ]
    )
    s.game.texts = AsyncMock(side_effect=labels * 2)
    monkeypatch.setattr(wh.asyncio, "sleep", AsyncMock())
    page = await wh._page(s, scan=True, retry=False)
    assert page.counters == (4400, 4401) and page.marker == (44, 91)
    for frame, hits in zip(frames, labels, strict=True):
        assert wh._totals(frame, hits, ocr) == wh.Stock(5_759_795, 19_732_521, 59_571_537)
    s.controls.tap.assert_not_awaited()
    s.book.reserve_item.assert_not_called()


async def test_private_scroll_frame_after_two_sales(monkeypatch):
    path = os.environ.get("CLOUD_NTE_AUCTION_SCROLL_FRAME")
    if not path:
        pytest.skip("Set CLOUD_NTE_AUCTION_SCROLL_FRAME to replay the private 08:00 frame")
    ocr = Vision(Path(".runtime"))
    data = Path(path).read_bytes()
    image = ocr.decode(data)
    frame = GameFrame(image, data, image.shape[1], image.shape[0], time.monotonic())
    home = task.captured_lines(frame, ocr)
    assert vision.classify(home).phase == "warehouse"
    expected = wh.Stock(5_965_812, 20_060_320, 59_571_537)
    assert wh._totals(frame, home, ocr) == expected
    assert wh.thumb(frame, warehouse=True) == (44, 91)
    # The saved failure frame is later than the logged pair. Replay the two
    # measured edges on its actual grid and OCR, then read it without a thumb.
    s = scan_session(())
    s.game.vision = ocr
    s.game.scroll = AsyncMock()
    s.controls.leave_card = AsyncMock()
    s.game.frame = AsyncMock(
        side_effect=[
            replace(frame, video_frames=count, captured_at=frame.captured_at + n / 10)
            for n, count in enumerate((82509, 82521, 82533, 82545))
        ]
    )
    s.game.texts = AsyncMock(return_value=home)
    monkeypatch.setattr(wh, "thumb", Mock(side_effect=[(44, 91), (44, 92)]))
    page = await wh._scroll(s, wh.Page(None, (63, 110), ()), -1)
    assert page.marker == (44, 92) and page.counters == (82509, 82521)
    assert wh._position(page.grids, page) == 0
    assert await wh._page(s, expected, totals_only=True) == expected
    s.game.scroll.assert_awaited_once()
    s.controls.tap.assert_not_awaited()
    s.book.reserve_item.assert_not_called()


@pytest.mark.parametrize("pending", [False, True])
async def test_scroll_loss_can_leave_only_after_all_sales_are_reconciled(monkeypatch, pending):
    s = scan_session(())
    s.controls.leave_card = AsyncMock()
    s.settings = enabled(warehouse_on_demand=True, warehouse_min_free=40)
    before = vision.Screen("lobby", "", venue="真珠场", assets=5_714_879)
    after = replace(before, assets=5_965_812)
    s.lobby = AsyncMock(return_value=(after, []))
    stocks = [
        wh.Stock(before.assets, 20_311_253, 59_571_537),
        wh.Stock(5_865_812, 20_160_320, 59_571_537),
        wh.Stock(after.assets, 20_060_320, 59_571_537),
    ]
    pages = [wh.Page(t, (7, 54), ()) for t in stocks]
    items = [
        clipped(pages[0], ("古旧摆钟", 150_933), (2, 5)),
        clipped(pages[1], ("吨吨锤", 100_000), (3, 3)),
    ]
    loss = wh._UnlocatedStock("auction_unconfirmed", "未核对仓库滚动方向")
    monkeypatch.setattr(wh, "_page", AsyncMock(side_effect=[pages[0], pages[0], stocks[-1]]))
    monkeypatch.setattr(
        wh, "_inventory", AsyncMock(return_value=((stock_grid(143),) * 2, pages[0]))
    )
    monkeypatch.setattr(wh, "_first_eligible", AsyncMock(side_effect=[*items, loss]))
    monkeypatch.setattr(
        wh, "_sold_in_place", Mock(side_effect=[(stock_grid(n),) * 2 for n in (153, 162)])
    )
    monkeypatch.setattr(
        wh, "_sell", AsyncMock(side_effect=[pages[1], loss if pending else pages[2]])
    )
    action = wh.ensure_space(s, 12, before, [])
    if pending:
        with pytest.raises(wh._UnlocatedStock):
            await action
        s.lobby.assert_not_awaited()
        assert s.book.close_item.call_count == 1 and s.warehouse_credit == 150_933
    else:
        assert await action == (after, [])
        wh._page.assert_awaited_with(s, stocks[-1], totals_only=True)
        assert s.book.close_item.call_count == 2 and s.warehouse_credit == 250_933
        assert s.controls.tap.await_args.args == wh.CLOSE_WAREHOUSE
        s.lobby.assert_awaited_once_with(venue=None, assets=after.assets, warehouse_return=True)
    assert wh._sell.await_count == 2


@pytest.mark.parametrize("misses", [0, 1, 2, "capture"])
async def test_demand_cleanup_closes_only_the_warehouse(tmp_path, monkeypatch, misses):
    home = HOME
    if misses == "capture":
        path = os.environ.get("CLOUD_NTE_AUCTION_WAREHOUSE_FRAME")
        if not path:
            pytest.skip("Set CLOUD_NTE_AUCTION_WAREHOUSE_FRAME to replay the private 07:15 frame")
        ocr = Vision(Path(".runtime"))
        data = Path(path).read_bytes()
        image = ocr.decode(data)
        frame = GameFrame(image, data, image.shape[1], image.shape[0], time.monotonic())
        home = task.captured_lines(frame, ocr)
        assert wh._totals(frame, home, ocr) == wh.Stock(BALANCE, 19_691_720, 59_571_537)
        misses = 1
    assert vision.classify(home).phase == "warehouse"
    opening = 5_981_955
    start = [*lobby(opening), hit("藏品仓库", 0.27, 0.94)]
    game = sea_game(tmp_path, monkeypatch, start, *([home] * misses), lobby())
    active = AuctionSession(game, enabled(warehouse_on_demand=True, warehouse_min_free=40))
    active.book.begin()
    active.controls.leave_card = AsyncMock()
    before, pair = await active.lobby()
    items = [("崭新限量排球", 88_600), ("白龙王", 300_000)] * 2
    pages = [wh.Page(wh.Stock(opening, 20_468_920, 59_571_537), (7, 54), ())]
    for _, price in items:
        last = pages[-1].totals
        stock = wh.Stock(last.assets + price, last.stock - price, last.exhibit)
        pages.append(wh.Page(stock, (7, 54), ()))
    monkeypatch.setattr(wh, "_page", AsyncMock(side_effect=[pages[0], *pages]))
    monkeypatch.setattr(
        wh, "_inventory", AsyncMock(return_value=((stock_grid(152),) * 2, pages[0]))
    )
    choices = [clipped(p, item, (2, 2)) for p, item in zip(pages, items)]
    monkeypatch.setattr(wh, "_first_eligible", AsyncMock(side_effect=choices))
    detail = [
        replace(s, captured_at=time.monotonic(), hits=[hit("出售", 0.50, 0.66)]) for s in pair
    ]
    monkeypatch.setattr(wh, "_inspect_card", AsyncMock(side_effect=[(i, detail) for i in items]))
    monkeypatch.setattr(wh, "_capture", AsyncMock(return_value=([], warehouse_pair())))
    layouts = [(stock_grid(free),) * 2 for free in (156, 160, 164, 168)]
    monkeypatch.setattr(wh, "_sold_in_place", Mock(side_effect=layouts))

    after, _ = await wh.ensure_space(active, 11, before, pair)
    assert after.phase == "lobby" and after.assets == BALANCE
    assert active.warehouse_credit == BALANCE - opening == 777_200
    assert [c.args for c in game.tap.await_args_list] == (
        [(0.27, 0.94), wh.ORGANIZE_ICON] + [(0.5, 0.66)] * 4 + [wh.CLOSE_WAREHOUSE] * (1 + misses)
    )
    with sqlite3.connect(active.book.path) as db:
        assert (
            db.execute("SELECT name, price FROM auction_warehouse_sales ORDER BY rowid").fetchall()
            == items
        )
        assert not db.execute("SELECT 1 FROM auction_pending").fetchone()
        assert not db.execute("SELECT 1 FROM sea_games").fetchone()


@pytest.mark.parametrize(
    "extra",
    ["确认出售", "购买", "兑换", "补全", "出售", "网络异常", "获得物品", "取消"],
)
async def test_warehouse_never_retries_with_another_control(tmp_path, monkeypatch, extra):
    game = sea_game(tmp_path, monkeypatch, [*HOME, hit(extra, 0.5, 0.66)], lobby())
    active = AuctionSession(game, enabled())
    with pytest.raises(TaskError):
        await active.lobby(assets=BALANCE, warehouse_return=True)
    game.tap.assert_not_awaited()


@pytest.mark.parametrize("case", ["wallet", "ordinary", "persistent", "lobby_balance"])
async def test_warehouse_close_is_scoped_and_bounded(tmp_path, monkeypatch, case):
    panels = [HOME] * 5 if case == "persistent" else [HOME, lobby(BALANCE - 1)]
    game = sea_game(tmp_path, monkeypatch, *panels)
    active = AuctionSession(game, enabled())
    with pytest.raises(TaskError):
        await active.lobby(assets=BALANCE - (case == "wallet"), warehouse_return=case != "ordinary")
    count = {"persistent": 2, "lobby_balance": 1}.get(case, 0)
    assert [c.args for c in game.tap.await_args_list] == [wh.CLOSE_WAREHOUSE] * count


async def test_warehouse_mixed_and_loading_frames_only_wait(tmp_path, monkeypatch):
    game = sea_game(tmp_path, monkeypatch)
    footer = HOME[-2:]
    nav = [hall()[-1]]
    game.texts = AsyncMock(side_effect=[HOME, lobby(), footer, footer, nav, nav, lobby(), lobby()])
    active = AuctionSession(game, enabled())
    view, _ = await active.lobby(venue="真珠场", assets=BALANCE, warehouse_return=True)
    assert view.phase == "lobby" and view.assets == BALANCE
    game.tap.assert_not_awaited()


@pytest.mark.parametrize("issue", ["missing", "frozen", "stale", "disagreement"])
async def test_uncertain_warehouse_pair_is_not_a_reason_to_click(tmp_path, monkeypatch, issue):
    game = sea_game(tmp_path, monkeypatch, HOME, lobby())
    active = AuctionSession(game, enabled())
    if issue == "missing":
        game.texts = AsyncMock(side_effect=[HOME[:2] + HOME[3:]] * 2 + [lobby()] * 2)
    elif issue == "disagreement":
        other = [replace(h, text="6,759,154") if h.text == "6,759,155" else h for h in HOME]
        game.texts = AsyncMock(side_effect=[other, HOME, lobby(), lobby()])
    elif issue == "stale":
        active.controls.last_input = 10
    else:
        capture = game.frame

        async def frozen(fresh):
            frame = await capture(fresh)
            return replace(frame, video_frames=10) if frame.video_frames == 20 else frame

        game.frame = frozen
    view, _ = await active.lobby(assets=BALANCE, warehouse_return=True)
    assert view.assets == BALANCE and view.phase == "lobby"
    game.tap.assert_not_awaited()
