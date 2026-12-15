"""Warehouse sales require explicit opt-in, a complete stock and independent receipts."""

import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from cloud_nte.game.modules.auction import warehouse as wh
from cloud_nte.game.modules.auction.analytics import account_analysis
from cloud_nte.game.modules.auction.config import AuctionConfig
from cloud_nte.game.modules.auction.ledger import SessionBook
from cloud_nte.game.modules.auction.vision import Sample, Screen
from cloud_nte.runtime.browser import TaskError
from tests.test_auction_live import hit


def book(path, run="a"):
    return SessionBook(
        SimpleNamespace(artifact_dir=path / "artifacts", expected_uid="account", run_id=run)
    )


def enabled(**kw):
    return AuctionConfig(mode="red", red_policy="keep_all", clean_full_warehouse=True, **kw)


def test_warehouse_explicit_opt_in():
    assert not AuctionConfig(mode="profit").clean_full_warehouse
    assert not AuctionConfig(mode="red", red_policy="keep_all").clean_full_warehouse
    assert enabled().red_sell_below == 400000
    assert enabled(red_sell_below=315000).red_sell_below == 315000
    for mode, policy, value in [
        ("dividend", "protect", True),
        ("red", "protect", True),
        ("profit", "protect", True),
        ("profit", "sell_all", True),
        ("red", "keep_all", 1),
        ("red", "keep_all", "false"),
    ]:
        with pytest.raises(ValueError):
            AuctionConfig(mode=mode, red_policy=policy, clean_full_warehouse=value)


@pytest.mark.parametrize(
    "name,price,size,threshold,eligible",
    [
        ("霜铁交响", 80608, (2, 3), 400000, True),
        ("便宜", 399999, (2, 1), 400000, True),
        ("刚好", 400000, (1, 1), 400000, False),
        ("烟云盏", 500000, (1, 1), 400000, False),
        ("烟云盏", 500000, (1, 1), 550000, True),
        ("未知", 1300000, (1, 1), 4000000, False),
        ("未知", 11000000, (2, 2), 40000000, False),
        ("「永恒之心」", 125, (1, 1), 400000, False),
        ("碧波天垂", 100, (2, 2), 400000, False),
        ("", 21, (1, 1), 400000, False),
    ],
)
def test_threshold_and_protection(name, price, size, threshold, eligible):
    assert wh.eligible((name, price), size, threshold) is eligible


def test_pair_must_show_every_slot_full_and_bottom():
    np = pytest.importorskip("numpy")
    a = np.full((1692, 282, 3), 100, np.uint8)
    b = a.copy()
    end = (226, 273)
    assert wh.full_layout((a, b), end)
    assert not wh.has_gap((a, b))
    assert wh.full_layout((a[:-4], b[:-4]), (218, 269))
    assert not wh.full_layout((a, b), (217, 264))
    assert not wh.full_layout((a, b), (112, 273))
    assert not wh.full_layout((a[:1665], b[:1665]), end)
    a[-24:-5, -24:-5] = 8
    assert not wh.full_layout((a, b), end)
    assert not wh.has_gap((a, b))
    b[-24:-5, -24:-5] = 8
    assert wh.has_gap((a, b))
    assert not wh.full_layout((a, b), end)


async def test_gap_no_interaction_with_inventory(monkeypatch):
    np = pytest.importorskip("numpy")
    grid = np.full((281, 282, 3), 130, np.uint8)
    grid[-24:-5, -24:-5] = 15
    page = wh.Page(wh.Stock(32980384, 12107728, 13126423), (7, 54), (grid, grid))
    lobby = Screen("lobby", "", venue="真珠场", assets=page.totals.assets)
    session = SimpleNamespace(
        settings=enabled(),
        controls=AsyncMock(),
        lobby=AsyncMock(return_value=(lobby, [])),
        report=Mock(),
        book=Mock(),
    )
    monkeypatch.setattr(wh, "_page", AsyncMock(return_value=page))
    assert await wh.ensure_space(session, 1, lobby, []) == (lobby, [])
    assert [c.args[2] for c in session.controls.button.await_args_list] == ["藏品仓库"]
    assert [c.args for c in session.controls.tap.await_args_list] == [
        wh.ORGANIZE_ICON,
        (917 / 960, 31 / 540),
    ]
    session.book.reserve_item.assert_not_called()
    session.lobby.assert_awaited_once_with(venue=lobby.venue, assets=lobby.assets)


def test_only_right_stock_can_receive_a_detail_tap():
    for y in range(60):
        for x in range(10):
            cx, cy = wh._point((x, y), round(max(0, y - 4) * 28.2))
            assert 632 < cx * 960 < 914 and 132 < cy * 540 < 413
    assert wh._point((0, 0), 99) is None
    assert wh._point((10, 0), 0) is None
    assert wh._point((3, 10), 0) is None


@pytest.mark.parametrize("problem", ["", "lock", "exhibit", "toolbar", "faint", "name", "disabled"])
def test_single_active_button_only(monkeypatch, problem):
    np = pytest.importorskip("numpy")
    pytest.importorskip("cv2")
    image = np.full((540, 960, 3), 211, np.uint8)
    f = SimpleNamespace(pixels=image, width=960, height=540)
    hits = [hit("出售", 0.5, 0.68), hit("霜铁交响", 0.5, 0.39)]
    monkeypatch.setattr(wh, "read_crop", lambda *a: ("出售", 0.85 if problem == "faint" else 0.99))
    monkeypatch.setattr(wh, "item_detail", lambda *a: ("霜铁交响", 80608))
    if problem == "lock":
        hits.append(hit("锁定", 0.6, 0.34))
    if problem == "exhibit":
        hits.append(hit("移出展柜", 0.5, 0.46))
    if problem == "toolbar":
        hits[0] = hit("出售", 0.938, 0.916)
    if problem == "name":
        hits[1] = hit("别的名字", 0.5, 0.39)
    if problem == "disabled":
        image[356:376, 421:453] = 124
    assert wh._detail(f, hits, None) == (None if problem else ("霜铁交响", 80608))


async def test_lowest_verified_unprotected_item_and_relocation(monkeypatch):
    page = wh.Page(wh.Stock(32980384, 12107728, 13126423), (7, 54), (stock_grid(0),) * 2)
    session = SimpleNamespace(controls=AsyncMock(), game=SimpleNamespace())
    monkeypatch.setattr(
        wh, "candidate_tiles", lambda *_: ([(1, 0), (2, 0), (3, 0), (4, 0), (5, 0)], {(1, 0)})
    )
    monkeypatch.setattr(wh, "tile_size", lambda *a: (1, 1))
    monkeypatch.setattr(wh, "_position", lambda *a: 0)
    monkeypatch.setattr(wh, "_page", AsyncMock(return_value=page))
    proposed = [("便宜", 201000), ("烟云盏", 500000), ("「永恒之心」", 921), ("霜铁交响", 80608)]
    inspect = AsyncMock(side_effect=[(q, []) for q in proposed])
    monkeypatch.setattr(wh, "_open", inspect)
    assert await wh._cheapest(session, page.grids, page, 400000, {}) == (
        wh._point((5, 0), 0),
        proposed[-1],
    )
    assert inspect.await_count == 4
    session.controls.button.assert_not_awaited()


def pair(text):
    hits = [hit(text, 0.5, 0.47), hit("确认", 0.61, 0.66), hit("取消", 0.39, 0.66)]
    return [Sample(i, i, str(i), hits) for i in (1, 2)]


def test_no_generic_bulk_or_mismatched_confirmation():
    good = pair("确认出售霜铁交响 80,608")
    assert wh._confirm(good, "霜铁交响", 80608)
    assert not wh._confirm([good[0], good[0]], "霜铁交响", 80608)
    for text in (
        "确认出售",
        "确认出售全部霜铁交响80,608",
        "确认购买霜铁交响80,608",
        "出售霜铁交响80,609",
        "出售烟云盏80,608",
        "确认出售特级霜铁交响80,608",
        "确认出售霜铁交响与烟云盏80,608",
        "确认出售霜铁交响80,608并购买",
        "出售霜铁交响2件80,608",
    ):
        assert not wh._confirm(pair(text), "霜铁交响", 80608)


async def test_final_price_rechecked_before_irreversible_button(tmp_path, monkeypatch):
    session = SimpleNamespace(
        settings=enabled(), controls=AsyncMock(), game=SimpleNamespace(), book=book(tmp_path)
    )
    session.book.begin()
    monkeypatch.setattr(wh, "_open", AsyncMock(return_value=(("烟云盏", 500000), [])))
    with pytest.raises(TaskError, match="复读"):
        await wh._sell(
            session, 1, (0.7, 0.5), ("霜铁交响", 80608), wh.Stock(32980384, 12107728, 13126423)
        )
    session.controls.button.assert_not_awaited()
    assert account_analysis(session.book.path, "account", 0, time.time())["pending"] is None


def test_warehouse_pending_and_separate_verified_accounting(tmp_path):
    ledger = book(tmp_path)
    ledger.begin()
    args = (1, "red", 32980384, 12107728, 13126423, "霜铁交响", 80608, 400000)
    ledger.reserve_item(*args)
    actual = (1, 33060992, 12027120, 13126423, "霜铁交响", 80608)

    def report(mode=None):
        return account_analysis(ledger.path, "account", 0, time.time(), mode)

    assert report()["pending"]["phase"] == "warehouse_sale"
    with pytest.raises(TaskError):
        book(tmp_path, "b").begin()
    with pytest.raises(TaskError):
        ledger.reserve_item(*args)
    for i, value in enumerate((2, 33060993, 12027121, 13126424, "烟云盏", 80609)):
        bad = list(actual)
        bad[i] = value
        with pytest.raises(TaskError):
            ledger.close_item(*bad)
        assert report()["pending"]["phase"] == "warehouse_sale"
    ledger.close_item(*actual)
    assert report()["pending"] is None
    assert report()["warehouse_sales"]["credit"] == 80608
    assert report("profit")["warehouse_sales"]["count"] == 0
    assert report("red")["warehouse_sales"]["recent"][0]["name"] == "霜铁交响"
    assert (
        report()["summary"]["cash"]
        == report()["summary"]["net"]
        == report()["summary"]["matches"]
        == 0
    )
    with pytest.raises(TaskError):
        ledger.close_item(*actual)
    with pytest.raises(TaskError):
        ledger.reserve_item(*args)
    book(tmp_path, "b").begin()


@pytest.mark.parametrize("answer", ["instant", "confirm", "wrong", "hall"])
async def test_only_a_full_warehouse_can_sell_and_close_one_item(tmp_path, monkeypatch, answer):
    before = wh.Stock(32_980_384, 12_107_728, 13_126_423)
    after = wh.Stock(33_060_992, 12_027_120, before.exhibit)
    entry = Screen("lobby", "", venue="真珠场", assets=before.assets)
    result = Screen("lobby", "", venue="真珠场", assets=after.assets + (answer == "hall"))
    page = wh.Page(before, (7, 54), (None, None))
    stock = wh.Page(after, (7, 54), (None, None))
    ledger = book(tmp_path)
    ledger.begin()
    session = SimpleNamespace(
        settings=enabled(),
        book=ledger,
        controls=AsyncMock(),
        game=SimpleNamespace(),
        lobby=AsyncMock(return_value=(result, [])),
        report=Mock(),
    )

    def report():
        return account_analysis(ledger.path, "account", 0, time.time())

    detail = ("霜铁交响", 80_608)
    monkeypatch.setattr(wh, "_page", AsyncMock(side_effect=[page, page, page, stock]))
    monkeypatch.setattr(
        wh, "_inventory", AsyncMock(side_effect=[((stock_grid(0),) * 2, page), (None, stock)])
    )
    monkeypatch.setattr(wh, "_cheapest", AsyncMock(return_value=((0.7, 0.5), detail)))
    monkeypatch.setattr(wh, "_open", AsyncMock(return_value=(detail, [])))
    credit = pair("")
    for s in credit:
        s.hits[:] = [
            hit("获得物品", 0.5, 0.43),
            hit("80,609" if answer == "wrong" else "80,608", 0.5, 0.57),
            hit("点击空白区域关闭", 0.5, 0.89),
        ]
    frames = [([], credit)]
    if answer == "confirm":
        frames.insert(0, ([], pair("是否确认出售「霜铁交响」，将获得80,608金贝铢？")))
    monkeypatch.setattr(wh, "_capture", AsyncMock(side_effect=frames))

    async def click(pair, region, label, **kwargs):
        if label != "藏品仓库":
            assert report()["pending"]["phase"] == "warehouse_sale"

    session.controls.button.side_effect = click
    action = wh.ensure_space(session, 1, entry, [])
    if answer in ("wrong", "hall"):
        with pytest.raises(TaskError):
            await action
        assert report()["pending"]["phase"] == "warehouse_sale"
        assert report()["warehouse_sales"]["credit"] == 0
    else:
        assert (await action)[0] == result
        assert report()["pending"] is None
        assert report()["warehouse_sales"]["credit"] == 80_608
        assert report()["summary"]["matches"] == 0
    assert [c.args[2] for c in session.controls.button.await_args_list] == ["藏品仓库", "出售"] + (
        ["确认"] if answer == "confirm" else []
    )


def test_storage_reserve_is_a_separate_explicit_setting():
    assert enabled().warehouse_min_free == 1
    assert enabled(warehouse_min_free=30).warehouse_min_free == 30
    for value in (0, False, 1.1, "30", 101):
        with pytest.raises(ValueError):
            enabled(warehouse_min_free=value)
    with pytest.raises(ValueError):
        AuctionConfig(mode="red", red_policy="keep_all", warehouse_min_free=30)


def stock_grid(empty):
    np = pytest.importorskip("numpy")
    g = np.full((1692, 282, 3), 110, np.uint8)
    for i in range(empty):
        y, x = round((59 - i // 10) * 28.2), round((9 - i % 10) * 28.2)
        g[y + 3 : y + 25, x + 3 : x + 25] = 8
    return g


@pytest.mark.parametrize(
    "free,reserve,short",
    [(13, 1, False), (13, 30, True), (29, 30, True), (30, 30, False), (31, 30, False)],
)
async def test_reserve_is_checked_only_across_a_complete_aligned_grid(
    monkeypatch, free, reserve, short
):
    layout = (stock_grid(free), stock_grid(free))
    p = wh.Page(wh.Stock(9, 8, 7), (7, 54), tuple(g[:281] for g in layout))
    final = wh.Page(p.totals, (226, 274), tuple(g[-281:] for g in layout))
    s = SimpleNamespace(report=Mock(), settings=enabled(warehouse_min_free=reserve))
    monkeypatch.setattr(wh, "_scroll", AsyncMock(return_value=final))
    monkeypatch.setattr(wh, "paired_stitch", lambda *args: layout)
    assert wh.space_range(layout) == (free, free)
    result, last = await wh._inventory(s, p)
    assert (result is not None) == short and last is final


async def test_ambiguous_capacity_never_authorizes_a_sale(monkeypatch):
    layout = (stock_grid(29), stock_grid(31))
    s = SimpleNamespace(report=Mock(), settings=enabled(warehouse_min_free=30))
    p = wh.Page(wh.Stock(9, 8, 7), (7, 54), tuple(g[:281] for g in layout))
    end = wh.Page(p.totals, (226, 274), tuple(g[-281:] for g in layout))
    monkeypatch.setattr(wh, "_scroll", AsyncMock(return_value=end))
    monkeypatch.setattr(wh, "paired_stitch", lambda *args: layout)
    assert wh.space_range(layout) == (29, 31)
    with pytest.raises(TaskError, match="歧义"):
        await wh._inventory(s, p)


@pytest.mark.parametrize("case", ["readonly", "normal", "stale", "changed"])
async def test_reserve_rechecks_capacity_after_each_independent_credit(tmp_path, monkeypatch, case):
    readonly = case == "readonly"
    amounts = [0, 51000, 133000]
    stocks = [wh.Stock(10000000 + n, 2000000 - n, 710000) for n in amounts]
    halls = [Screen("lobby", "", venue="真珠场", assets=x.assets) for x in stocks]
    pages = [wh.Page(x, (7, 54), (None, None)) for x in stocks]
    reread = (
        wh.Page(wh.Stock(stocks[1].assets, 1, 2), (7, 54), (None, None))
        if case == "changed"
        else pages[1]
    )
    ledger = book(tmp_path)
    ledger.begin()
    session = SimpleNamespace(
        settings=enabled(warehouse_min_free=30),
        controls=AsyncMock(),
        book=ledger,
        report=Mock(),
        game=SimpleNamespace(),
        lobby=AsyncMock(return_value=(halls[0 if readonly else 2], [])),
    )
    choices = [("泪滴", 51000), ("普通红品", 82000)]
    monkeypatch.setattr(
        wh,
        "_page",
        AsyncMock(
            side_effect=[pages[0]]
            if readonly
            else [pages[0], pages[0], pages[0], pages[1], pages[1], pages[2]]
        ),
    )
    monkeypatch.setattr(
        wh,
        "_inventory",
        AsyncMock(
            side_effect=[
                ((stock_grid(27),) * 2, pages[0]),
                ((stock_grid(27 if case == "stale" else 29),) * 2, reread),
                (None, pages[2]),
            ]
        ),
    )
    cheapest = AsyncMock(side_effect=[((0.8, 0.5), d) for d in choices])
    monkeypatch.setattr(wh, "_cheapest", cheapest)
    monkeypatch.setattr(wh, "_open", AsyncMock(side_effect=[(d, []) for d in choices]))
    monkeypatch.setattr(wh, "_capture", AsyncMock(return_value=([], [])))
    if case in ("stale", "changed"):
        with pytest.raises(TaskError, match="空位增加|资产发生变化"):
            await wh.ensure_space(session, 2, halls[0], [])
        assert cheapest.await_count == 1
        result = account_analysis(ledger.path, "account", 0, time.time())
        assert (
            result["pending"]["phase"] == "warehouse_sale"
            and result["warehouse_sales"]["credit"] == 0
        )
        return
    assert (await wh.ensure_space(session, 2, halls[0], [], inspect_only=readonly))[0] == halls[
        0 if readonly else 2
    ]
    session.lobby.assert_awaited_once()
    assert [c.args[2] for c in session.controls.button.await_args_list].count("藏品仓库") == 1
    assert [c.args for c in session.controls.tap.await_args_list].count(wh.ORGANIZE_ICON) == int(
        not readonly
    )
    assert cheapest.await_count == (0 if readonly else 2)
    result = account_analysis(ledger.path, "account", 0, time.time())
    assert not result["pending"] and result["summary"]["matches"] == 0
    assert result["warehouse_sales"]["credit"] == (0 if readonly else 133000)
    assert result["warehouse_sales"]["count"] == (0 if readonly else 2)


async def test_diagnostic_check_cannot_sell_or_start_a_match(monkeypatch):
    from cloud_nte.game.inspection import auction
    from cloud_nte.game.modules.auction import session as sessions

    hall = Screen("lobby", "", venue="真珠场", assets=10000000)
    game = SimpleNamespace(ctx=SimpleNamespace(run_id="auction_live_audit"))
    session = SimpleNamespace(lobby=AsyncMock(return_value=(hall, [])))
    monkeypatch.setattr(sessions, "AuctionSession", lambda *_: session)
    check = AsyncMock(return_value=(hall, []))
    monkeypatch.setattr(wh, "ensure_space", check)
    command = {"record_batch": "audit", "allow_warehouse_sale": True}
    result = await auction.warehouse(game, command, enabled())
    check.assert_awaited_once_with(session, 1, hall, [], inspect_only=True)
    assert result == {"matches": 0, "warehouse_credit": 0, "inspect_only": True}


def warehouse_pair():
    samples = pair("")
    for sample in samples:
        sample.hits[:] = [hit("藏品仓库", 0.1, 0.05, 0.85), hit("我的资产", 0.7, 0.06, 0.85)]
    return samples


@pytest.mark.parametrize(
    "label,score,ok",
    [("出售", 1, False), ("整理", 1, False), ("一键整理", 0.81, False), ("一键整理", 0.82, True)],
)
async def test_scan_needs_only_title_assets_and_one_sort_label(monkeypatch, label, score, ok):
    s = SimpleNamespace(game=SimpleNamespace(vision=None))
    monkeypatch.setattr(wh, "_capture", AsyncMock(return_value=([1, 2], warehouse_pair())))
    monkeypatch.setattr(wh, "thumb", lambda *args, **kwargs: (7, 54))
    monkeypatch.setattr(wh, "_picture", lambda *_: stock_grid(0))
    crop = Mock(return_value=(label, score))
    monkeypatch.setattr(wh, "read_crop", crop)
    action = wh._page(s, scan=True, check_organize=True)
    if ok:
        assert (await action).totals is None
    else:
        with pytest.raises(TaskError, match="一键整理"):
            await action
    crop.assert_called_once()
    with pytest.raises(TaskError, match="仓库金额"):
        await wh._page(s)


@pytest.mark.parametrize(
    "changed", [wh.Stock(101, 90, 80), wh.Stock(100, 91, 80), wh.Stock(100, 90, 81)]
)
async def test_accounting_still_requires_all_totals(monkeypatch, changed):
    s = SimpleNamespace(game=SimpleNamespace(vision=None))
    monkeypatch.setattr(wh, "_capture", AsyncMock(return_value=([1, 2], warehouse_pair())))
    before = wh.Stock(100, 90, 80)
    monkeypatch.setattr(wh, "_totals", Mock(return_value=changed))
    with pytest.raises(TaskError, match="发生变化"):
        await wh._page(s, before)


async def test_scan_error_skips_cleanup_and_checks_lobby(monkeypatch):
    hall = Screen("lobby", "", venue="真珠场", assets=100)
    session = SimpleNamespace(
        settings=enabled(),
        controls=AsyncMock(),
        book=Mock(),
        report=Mock(),
        lobby=AsyncMock(return_value=(hall, [])),
    )
    monkeypatch.setattr(
        wh, "_page", AsyncMock(side_effect=TaskError("auction_unconfirmed", "扫描失败"))
    )
    monkeypatch.setattr(wh, "_capture", AsyncMock(return_value=([1, 2], warehouse_pair())))
    assert await wh.ensure_space(session, 1, hall, []) == (hall, [])
    session.book.reserve_item.assert_not_called()
    session.lobby.assert_awaited_once_with(venue=hall.venue, assets=hall.assets)
    assert "跳过" in session.report.call_args.args[0]


async def test_warehouse_cache_only_reuses_unchanged_two_frame_tiles(monkeypatch):
    pytest.importorskip("cv2")
    grid = stock_grid(0)
    session = SimpleNamespace(game=SimpleNamespace(), controls=AsyncMock())
    origins = [(0, 0), (1, 0), (2, 0), (3, 0)]
    monkeypatch.setattr(wh, "candidate_tiles", lambda *_: (origins, set()))
    monkeypatch.setattr(wh, "tile_size", lambda *_: (1, 1))
    monkeypatch.setattr(wh, "_position", lambda *_: 0)
    page = wh.Page(wh.Stock(100, 90, 80), (7, 54), (grid, grid))
    monkeypatch.setattr(wh, "_page", AsyncMock(return_value=page))
    items = [("最低价", 100), ("次低价", 200), ("普通", 300), ("高价", 600), ("新物品", 150)]
    inspect = AsyncMock(side_effect=[(d, []) for d in items])
    monkeypatch.setattr(wh, "_open", inspect)
    cache = {}
    assert (await wh._cheapest(session, page.grids, page, 400, cache))[1] == items[0]
    assert inspect.await_count == 4 and (0, 0) not in cache
    origins.pop(0)
    changed = grid.copy()
    changed[4:23, 60:79] = 200
    # Even a change limited to the second frame invalidates the old valuation.
    assert await wh._cheapest(session, (grid, changed), page, 400, cache) == (
        wh._point((2, 0), 0),
        items[-1],
    )
    assert inspect.await_count == 5
