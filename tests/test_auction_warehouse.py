"""Warehouse sales require explicit opt-in, a complete stock and independent receipts."""

import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call

import pytest

from cloud_nte.game.modules.auction import warehouse as wh
from cloud_nte.game.modules.auction.analytics import account_analysis
from cloud_nte.game.modules.auction.config import AuctionConfig
from cloud_nte.game.modules.auction.controls import Controls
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
    assert not enabled().warehouse_nonred_first
    with pytest.raises(ValueError):
        AuctionConfig(mode="red", red_policy="keep_all", warehouse_nonred_first=True)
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
        ("烟云盏", 500000, (1, 1), 700000, False),
        ("古旧手提箱", 577777, (3, 2), 700000, False),
        ("「古旧手提箱」", 123, (3, 3), 700000, False),
        ("「古旧」手提箱", 123, (3, 3), 700000, False),
        ("「烟云盏」", 111, (1, 2), 700000, False),
        ("未知", 577777, (3, 2), 700000, False),
        ("未知", 500000, (1, 1), 700000, False),
        ("普通", 699999, (2, 2), 700000, False),
        ("普通", 700000, (2, 2), 700000, False),
        ("未知", 1300000, (1, 1), 4000000, False),
        ("未知", 11000000, (2, 2), 40000000, False),
        ("「永恒之心」", 125, (1, 1), 400000, False),
        ("碧波天垂", 100, (2, 2), 400000, False),
        ("", 21, (1, 1), 400000, False),
    ],
)
def test_threshold_and_protection(name, price, size, threshold, eligible):
    assert wh.eligible((name, price), size, threshold) is eligible


def test_tier_seven_reference_and_later_high_values_cannot_be_sold():
    from cloud_nte.game.modules.auction.items import TIER_SEVEN

    assert set(TIER_SEVEN) == {
        "永恒之心",
        "烟云盏",
        "翠刃",
        "碧波天垂",
        "超级存储盘",
        "夜光杯",
        "金锦鲤雕像",
        "古旧手提箱",
        "Pendragon模型",
    }
    for name, price in TIER_SEVEN.items():
        for title, amount in [(name, price), (f"「{name.upper()}」", 123), ("漏读", price)]:
            assert not wh.eligible((title, amount), (3, 3), 99_000_000)
    for name in ["守望者", "乐园巧克力", "家用电影机"]:
        assert not wh.eligible((name, 111), (1, 1), 999_999)
    assert not wh.eligible(("「碧波」", 125), (2, 2), 500_002)


def test_tier_four_pig_is_one_unit_above_the_tier_seven_bowl():
    assert wh.eligible(("储钱小哼", 500_001), (5, 5), 500_002)
    assert not wh.eligible(("储钱小哼", 500_001), (5, 5), 500_001)
    assert not wh.eligible(("储钱小哼", 500_001), (5, 4), 500_002)
    assert not wh.eligible(("储钱小哼", 500_000), (5, 5), 500_002)
    assert not wh.eligible(("储钱小哼", 50_001), (5, 5), 500_002)
    assert not wh.eligible(("烟云盏", 500_001), (5, 5), 500_002)
    assert not wh.eligible(("未知", 500_001), (5, 5), 500_002)


def test_ordinary_red_prices_in_previous_warehouse_receipts():
    # 348 verified single-item receipts, reduced to 27 distinct name/value
    # pairs. Below the floor, a shape alone must never exclude an ordinary red.
    previous = {
        "K01模型": 59_440,
        "一簇幽火": 260_423,
        "九格小食": 240_208,
        "他山之石": 150_051,
        "便携式折叠屏": 239_342,
        "储钱小哼": 500_001,
        "几何摆件": 61_803,
        "古旧摆钟": 150_933,
        "吨吨锤": 100_000,
        "图特U盘": 76_008,
        "家用游戏机": 119_211,
        "崭新限量排球": 88_600,
        "摇星": 31_618,
        "曜目权柄": 288_888,
        "最爱的披萨": 29_977,
        "未知门禁卡": 366_112,
        "永生花环": 200_201,
        "泪滴": 50_000,
        "混沌谜核": 61_740,
        "白龙王": 300_000,
        "细颈莲纹瓶": 101_860,
        "莹碧翡翠": 81_088,
        "酥酥酥天丼": 29_977,
        "酷辣辣辣条": 280_000,
        "霜铁交响": 80_608,
        "鲸歌": 52_000,
        "鸣佩": 78_800,
    }
    assert len(previous) == 27
    for name, price in previous.items():
        for size in [(5, 5)] if name == "储钱小哼" else [(1, 1), (2, 2), (3, 2), (5, 5)]:
            assert wh.eligible((name, price), size, 500_002)
            assert not wh.eligible((name, price), size, price)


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
    assert session.controls.tap.await_args_list[0].kwargs["settle"] == 3.0
    session.book.reserve_item.assert_not_called()
    session.lobby.assert_awaited_once_with(
        venue=lobby.venue, assets=lobby.assets, warehouse_return=True
    )


def test_only_right_stock_can_receive_a_detail_tap():
    for y in range(60):
        for x in range(10):
            cx, cy = wh._point((x, y), round(max(0, y - 4) * 28.2))
            assert 632 < cx * 960 < 914 and 132 < cy * 540 < 413
    assert wh._point((0, 0), 99) is None
    assert wh._point((10, 0), 0) is None
    assert wh._point((3, 10), 0) is None


@pytest.mark.parametrize("compact", [False, True])
@pytest.mark.parametrize("problem", ["", "lock", "exhibit", "toolbar", "faint", "name", "disabled"])
def test_single_active_button_only(monkeypatch, problem, compact):
    np = pytest.importorskip("numpy")
    pytest.importorskip("cv2")
    image = np.full((540, 960, 3), 211, np.uint8)
    f = SimpleNamespace(pixels=image, width=960, height=540)
    x, y = (470, 349) if compact else (480, 367)
    hits = [hit("出售", x / 960, y / 540), hit("霜铁交响", 0.5, 0.372 if compact else 0.39)]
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
        image[y - 11 : y + 9, x - 59 : x - 27] = 124
    assert wh._detail(f, hits, None) == (None if problem else ("霜铁交响", 80608))


@pytest.mark.parametrize(
    "local,price,expected",
    [
        ("「几何」摆件", "61,803", ("几何摆件", 61803)),
        ("‘几何摆件", "61,803", ("几何摆件", 61803)),
        ("‘几何摆件", "61,808", None),
        ("‘几何摆设", "61,803", None),
        ("几‘何摆件", "61,803", None),
        ("几何,摆件", "61,803", ("几何摆件", 61803)),
        ("几何,摆件", "61,808", None),
        ("几,何摆件", "61,803", None),
    ],
)
def test_compact_card_separates_button_from_price_and_keeps_both_reads(
    monkeypatch, local, price, expected
):
    from cloud_nte.game.modules.auction import items

    np = pytest.importorskip("numpy")
    pixels = np.full((540, 960, 3), 211, np.uint8)
    pixels[185:274, 353:608] = (25, 15, 155)
    frame = SimpleNamespace(pixels=pixels, width=960, height=540)
    hits = [hit("出售", 470 / 960, 349 / 540), hit("几何摆件", 495 / 960, 201 / 540)]
    fields = {
        (451, 337, 490, 361): "出售",
        (459, 224, 510, 241): "展览收益",
        (460, 248, 488, 264): "价值",
        (454, 190, 547, 211): local,
        (490, 247, 581, 266): "61,803",
        (490, 248, 568, 264): price,
    }

    def read(frame, vision, box, **kwargs):
        score = 0.774 if local == "几何,摆件" else 0.85778
        return fields[box], score if fields[box] == local else 0.99

    monkeypatch.setattr(wh, "read_crop", read)
    monkeypatch.setattr(items, "read_crop", read)
    assert wh._detail(frame, hits, None) == expected
    if local == "几何,摆件":
        for title, score in [("几何摆件", 0.90), ("别的摆件", 0.99)]:
            hits[1] = hit(title, 495 / 960, 201 / 540, score)
            assert wh._detail(frame, hits, None) is None
        hits[1] = hit("几何摆件", 495 / 960, 201 / 540, 0.99)
        fields[(490, 247, 581, 266)] = fields[(490, 248, 568, 264)] = "61,808"
        assert wh._detail(frame, hits, None) is None


@pytest.mark.parametrize(
    "title,local,inner,score,expected",
    [
        ("「摇星」", "「摇星」", "摇星", 0.999, "摇星"),
        ("泪滴]", "「泪滴", "泪滴", 0.99, "泪滴"),
        ("「几何」摆件", "几何摆件", "几何摆件", 0.99, "几何摆件"),
        ("「几何」摆件", "几何摆件", "几何", 0.99, None),
        ("「摇星」", "「摇星」", "摇星", 0.87, None),
        ("「摇星」", "「摇星」", "摇光", 0.99, None),
        ("「摇光」", "「摇星」", "摇星", 0.99, None),
        ("「烟云盏」", "烟云盏", "烟云盏", 0.99, "烟云盏"),
    ],
)
def test_quoted_card_rechecks_all_characters(monkeypatch, title, local, inner, score, expected):
    np = pytest.importorskip("numpy")
    pytest.importorskip("cv2")
    pixels = np.full((540, 960, 3), 211, np.uint8)
    pixels[195:284, 353:608] = (25, 15, 155)
    frame = SimpleNamespace(pixels=pixels, width=960, height=540)
    hits = [hit("出售", 0.5, 0.68), hit(title, 0.5, 0.39, 0.72409)]
    monkeypatch.setattr(wh, "read_crop", lambda *args: ("出售", 0.99))
    vision = SimpleNamespace(
        text_line=Mock(
            side_effect=[
                ("展览收益", 0.99),
                ("价值", 0.99),
                (local, 0.86),
                (inner, score),
                ("31,618", 0.99),
                ("31,618", 0.99),
            ]
        )
    )
    detail = wh._detail(frame, hits, vision)
    if expected is None:
        assert detail is None
        return
    assert detail == (expected, 31618)
    assert wh.eligible(detail, (2, 2), 700000) == (expected != "烟云盏")
    assert not wh.eligible(detail, (2, 2), 31618)


@pytest.mark.parametrize(
    "case", ["ok", "empty", "partial", "weak", "price", "name", "conflict", "protected", "lock"]
)
async def test_faint_item_rechecks_only_same_card_without_input(monkeypatch, case):
    from cloud_nte.game.common.visual import GameFrame

    np = pytest.importorskip("numpy")
    pytest.importorskip("cv2")
    s = scan_session(())
    s.game.vision = None
    name = "烟云盏" if case == "protected" else "几何摆件"
    prices = [61803, 61804 if case == "conflict" else 61803]
    readings = [dict(name=name, card_name=name, price=p, rejected="单价置信度") for p in prices]
    if case in ("empty", "partial"):
        readings[0].update(price=None, rejected="单价缺读")
        readings[1].update(price=None if case == "empty" else 61804, rejected="单价缺读")
    if case == "lock":
        readings[1]["rejected"] = "详情含锁"
    first = [Sample(i, i, "a", []) for i in (1, 2)]
    second = [Sample(i, i, "a", []) for i in (3, 4)]
    frame = GameFrame(np.zeros((1080, 1920, 3), np.uint8), b"", 1920, 1080, 1)
    capture = AsyncMock(side_effect=[([frame] * 2, pair) for pair in (first, second)])
    monkeypatch.setattr(wh, "_capture", capture)
    detail = ("别的藏品" if case == "name" else name, 61804 if case == "price" else 61803)
    fresh = None if case == "weak" else detail
    read = AsyncMock(side_effect=[(None, None, readings), (fresh, fresh, readings)])
    monkeypatch.setattr(wh, "_read_details", read)
    result, pair = await wh._inspect_card(s, (0.8, 0.5))
    retry = case in ("ok", "empty", "partial", "weak", "price", "name")
    assert capture.await_count == 1 + int(retry)
    assert pair == (second if retry else first)
    assert result == (detail if case in ("ok", "empty") else None)
    if retry:
        assert all(f.width == 960 for f in read.await_args.args[1])
    s.controls.tap.assert_awaited_once()
    s.controls.button.assert_not_awaited()
    s.book.reserve_item.assert_not_called()


async def test_first_verified_unprotected_item_stays_open(monkeypatch):
    page = wh.Page(wh.Stock(32980384, 12107728, 13126423), (7, 54), (stock_grid(0),) * 2)
    session = scan_session(())
    monkeypatch.setattr(
        wh, "candidate_tiles", lambda *_: ([(1, 0), (2, 0), (3, 0), (4, 0), (5, 0)], {(1, 0)})
    )
    monkeypatch.setattr(wh, "tile_size", lambda *a: (1, 1))
    monkeypatch.setattr(wh, "_position", lambda *a: 0)
    monkeypatch.setattr(wh, "_page", AsyncMock(return_value=page))
    proposed = [("烟云盏", 500000), ("「永恒之心」", 921), ("便宜", 201000), ("霜铁交响", 80608)]
    inspect = AsyncMock(side_effect=[(q, []) for q in proposed])
    monkeypatch.setattr(wh, "_inspect_card", inspect)
    assert await wh._first_eligible(
        session, page.grids, page, 700000, {}, expected=page.totals
    ) == wh.Selection((4, 0), (1, 1), proposed[2], page, 0)
    assert inspect.await_count == 3 and session.controls.tap.await_count == 2
    assert inspect.await_args.args[1] == wh._point((4, 0), 0)
    session.controls.button.assert_not_awaited()


def pair(text):
    hits = [hit(text, 0.5, 0.47), hit("确认", 0.61, 0.66), hit("取消", 0.39, 0.66)]
    return [Sample(i, i, str(i), hits.copy()) for i in (1, 2)]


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
    monkeypatch.setattr(wh, "_inspect_card", AsyncMock(return_value=(("烟云盏", 500000), [])))
    with pytest.raises(TaskError, match="复读"):
        await wh._sell(
            session, 1, (2, 3), ("霜铁交响", 80608), wh.Stock(32980384, 12107728, 13126423)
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


def test_unsold_requires_original_attempt_and_three_unchanged_assets(tmp_path):
    ledger = book(tmp_path)
    ledger.begin()
    item = (1001, 17_959_937, 29_350_078, 27_742_916, "古旧摆钟", 150_933)
    args = (item[0], "red", *item[1:], 700_000)
    ledger.reserve_item(*args)
    for index, conflict in enumerate((1, 17_959_938, 29_350_077, 27_742_915, "别的藏品", 150_932)):
        other = list(item)
        other[index] = conflict
        with pytest.raises(TaskError):
            ledger.cancel_item(*other)
    with pytest.raises(TaskError):
        book(tmp_path, "b").cancel_item(*item)
    ledger.cancel_item(*item)
    info = account_analysis(ledger.path, "account", 0, time.time())
    assert info["pending"] is None and info["warehouse_sales"]["count"] == 0
    with ledger.write() as db:
        assert db.execute(
            "SELECT action,amount FROM auction_actions ORDER BY rowid"
        ).fetchall() == [("warehouse_sale", 150_933), ("warehouse_unsold", 0)]
    with pytest.raises(TaskError):
        ledger.reserve_item(*args)
    with pytest.raises(TaskError):
        ledger.cancel_item(*item)
    book(tmp_path, "b").begin()


@pytest.mark.parametrize("case", ["unsold", "late", "changed", "marker", "price", "alert", "full"])
async def test_missed_sell_closes_only_the_same_card_and_never_retries(tmp_path, monkeypatch, case):
    detail = ("古旧摆钟", 150_933)
    ledger = book(tmp_path)
    ledger.begin()
    stock = wh.Stock(17_959_937, 29_350_078, 27_742_916)
    hall = Screen("lobby", "", venue="真珠场", assets=stock.assets)
    session = scan_session(())
    session.book, session.game.vision = ledger, None
    session.controls.leave_card = AsyncMock()
    session.lobby = AsyncMock(return_value=(hall, []))
    layout = (stock_grid(0 if case == "full" else 10),) * 2
    page = wh.Page(stock, (7, 54), tuple(g[:281] for g in layout))
    last = page
    if case == "changed":
        last = wh.replace(page, totals=wh.replace(stock, stock=stock.stock - 1))
    if case == "marker":
        last = wh.replace(page, marker=(25, 73))
    choice = wh.Selection((8, 1), (2, 5), detail, page, 0)
    monkeypatch.setattr(wh, "_first_eligible", AsyncMock(return_value=choice))
    monkeypatch.setattr(wh, "_inventory", AsyncMock(return_value=(layout, page)))
    monkeypatch.setattr(wh, "_inspect_card", AsyncMock(return_value=(detail, [])))
    monkeypatch.setattr(wh, "_page", AsyncMock(side_effect=[page, page, page, last]))
    monkeypatch.setattr(wh, "_position", lambda *_: 0)
    monkeypatch.setattr(wh.asyncio, "sleep", AsyncMock())
    still = []
    for k in range(2):
        same = [Sample(i, i, "a", [hit("出售", 0.49, 0.646)]) for i in (2 * k + 1, 2 * k + 2)]
        still.append(([1, 2], same))
    if case == "alert":
        still[-1][1][1].hits.append(hit("异常", 0.5, 0.5))
    next_item = (detail[0], detail[1] + 1) if case == "price" else detail
    monkeypatch.setattr(wh, "item_detail", Mock(side_effect=[detail, detail, detail, next_item]))
    if case == "late":
        credit = whale_receipt()
        for sample in credit:
            sample.hits[2] = hit("150,933", 0.5, 0.58)
        still[-1] = ([], credit)
    monkeypatch.setattr(wh, "_capture", AsyncMock(side_effect=still + [([], warehouse_pair())] * 2))
    if case == "late":
        await wh._sell(session, 1, choice.size, detail, stock)
        session.controls.tap.assert_awaited_once_with(0.5, 0.88, deliberate=True, settle=1.0)
        wh._page.assert_awaited_once()
        assert wh._page.await_args.args[1] == wh.Stock(18_110_870, 29_199_145, stock.exhibit)
    else:
        work = wh.ensure_space(session, 1, hall, [])
        if case == "unsold":
            assert (await work)[0] == hall
        else:
            with pytest.raises(TaskError):
                await work
            session.lobby.assert_not_awaited()
        wh._first_eligible.assert_awaited_once()
        closed = [a for a in session.controls.tap.await_args_list if a.args == (0.5, 0.807)]
        assert len(closed) == int(case not in ("price", "alert"))
    assert sum(c.args[2] == "出售" for c in session.controls.button.await_args_list) == 1
    info = account_analysis(ledger.path, "account", 0, time.time())
    assert (info["pending"] is None) == (case in ("unsold", "full"))
    assert info["warehouse_sales"]["credit"] == 0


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
    monkeypatch.setattr(wh, "_page", AsyncMock(side_effect=[page, page, stock, stock]))
    monkeypatch.setattr(
        wh,
        "_inventory",
        AsyncMock(side_effect=[((stock_grid(0),) * 2, page), ((stock_grid(6),) * 2, stock)]),
    )
    monkeypatch.setattr(wh, "_first_eligible", AsyncMock(side_effect=[clipped(page, detail), None]))
    monkeypatch.setattr(wh, "_inspect_card", AsyncMock(return_value=(detail, [])))
    credit = pair("")
    for s in credit:
        s.hits[:] = [
            hit("获得物品", 0.5, 0.43),
            hit("80,609" if answer == "wrong" else "80,608", 0.5, 0.57),
            hit("点击空白区域关闭", 0.5, 0.89),
        ]
    frames = [([], credit), ([], warehouse_pair())]
    if answer == "confirm":
        frames.insert(0, ([], pair("是否确认出售「霜铁交响」，将获得80,608金贝铢？")))
    monkeypatch.setattr(wh, "_capture", AsyncMock(side_effect=frames))

    async def click(pair, region, label, **kwargs):
        if label != "藏品仓库":
            assert report()["pending"]["phase"] == "warehouse_sale"

    session.controls.button.side_effect = click
    action = wh.ensure_space(session, 1, entry, [])
    if answer == "hall":
        with pytest.raises(TaskError, match="大厅与仓库余额不符"):
            await action
        assert report()["pending"] is None
        assert report()["warehouse_sales"]["credit"] == 80_608
    elif answer == "wrong":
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


def whale_receipt():
    samples = pair("")
    for s in samples:
        s.hits[:] = [
            hit("TIPS", 0.5005, 0.2875, 0.98761),
            hit("获得物品", 0.5000, 0.4347, 0.99672),
            hit("52000", 0.5076, 0.5819, 0.99852),
            hit("点击空白区域关闭", 0.5010, 0.8870, 0.99338),
        ]
    return samples


@pytest.mark.parametrize("case", ["ok", "duplicate", "weak", "offset", "short", "extra"])
def test_background_watermark_does_not_hide_lock_or_wrong_price(case):
    confirm = pair("确认出售鲸歌52,000")
    receipt = whale_receipt()
    for samples in (confirm, receipt):
        uid = hit(
            "UID:12345678901" if case == "short" else "UID:123456789012",
            0.3 if case == "offset" else 0.05,
            0.985,
            0.89 if case == "weak" else 0.94,
        )
        samples[0].hits.append(uid)
        if case == "duplicate":
            samples[0].hits.append(uid)
        if case == "extra":
            samples[0].hits.append(hit("锁定", 0.51, 0.46))
    assert wh._confirm(confirm, "鲸歌", 52000) == (case != "extra")
    assert not wh._confirm(confirm, "鲸歌", 52001)
    assert wh.return_credit(receipt) == (52000 if case != "extra" else None)


async def test_warehouse_only_vetoes_icons_in_either_frame_without_opening(monkeypatch):
    np = pytest.importorskip("numpy")
    pytest.importorskip("cv2")
    assert set(wh.TARGETS) == {"永恒之心", "碧波天垂"}
    layout = (stock_grid(0), stock_grid(0))
    templates = wh._keepsake_templates()
    layout[0][6:54, 4:80] = templates["古旧手提箱"][:, :, np.newaxis]
    layout[1][2:22, 117:137] = templates["烟云盏"][:, :, np.newaxis]
    assert wh._keepsake_cells(layout) == {(x, y) for x in range(3) for y in range(2)} | {(4, 0)}
    s = scan_session(())
    monkeypatch.setattr(wh, "candidate_tiles", lambda *_: ([(0, 0), (1, 1), (4, 0)], set()))
    page = wh.Page(wh.Stock(100, 90, 80), (7, 54), layout)
    assert (
        await wh._first_eligible(s, layout, page, 700000, {}, periodic=True, expected=page.totals)
        is None
    )
    s.controls.tap.assert_not_awaited()
    s.controls.button.assert_not_awaited()


@pytest.mark.parametrize("case", ["assets", "marker", "offset"])
async def test_moved_before_opening_aborts_without_click(monkeypatch, case):
    s = scan_session(())
    grid = stock_grid(0)
    page = wh.Page(wh.Stock(100, 90, 80), (7, 54), (grid, grid))
    before = wh.Page(
        wh.Stock(100, 90, 81) if case == "assets" else page.totals,
        (10, 57) if case == "marker" else (8, 55),
        page.grids,
    )
    monkeypatch.setattr(wh, "candidate_tiles", lambda *_: ([(0, 0)], set()))
    monkeypatch.setattr(wh, "_position", Mock(side_effect=[0, int(case == "offset")]))
    monkeypatch.setattr(wh, "_page", AsyncMock(return_value=before))
    with pytest.raises(TaskError, match="资产或位置变化"):
        await wh._first_eligible(s, page.grids, page, 700000, {}, expected=page.totals)
    s.controls.tap.assert_not_awaited()
    s.book.reserve_item.assert_not_called()


@pytest.mark.parametrize(
    "case", ["ok", "one", "weak", "offset", "duplicate", "extra", "changed", "wrong", "same"]
)
def test_receipt_ignores_heading_noise_but_checks_amount_and_capture_time(case):
    samples = whale_receipt()
    if case == "one":
        samples[1].hits.pop(0)
    if case == "weak":
        samples[0].hits[0] = hit("TIPS", 0.5, 0.29, 0.72)
    if case == "offset":
        samples[0].hits[0] = hit("TIPS", 0.5, 0.4)
    if case == "duplicate":
        samples[0].hits.append(hit("TIPS", 0.5, 0.29))
    if case == "extra":
        samples[0].hits.append(hit("领取", 0.5, 0.66))
    if case == "changed":
        samples[0].hits[2] = hit("52001", 0.5, 0.58)
    if case == "wrong":
        samples[0].hits[0] = hit("TIP", 0.5, 0.29)
    if case == "same":
        samples[1] = samples[0]
    assert wh.return_credit(samples) == (None if case in ("changed", "same") else 52000)


@pytest.mark.parametrize(
    "case,reads",
    [
        ("ok", 2),
        ("delayed", 3),
        ("confirm", 4),
        ("never", 5),
        ("other", 1),
        ("alert", 1),
        ("wrong", 1),
        ("conflict", 1),
        ("home", 1),
    ],
)
async def test_wait_for_sale_receipt_never_repeats_sale(monkeypatch, case, reads):
    s = scan_session(())
    detail = ("鲸歌", 52000)
    before = wh.Stock(25883747, 25496929, 15504025)
    after = wh.Stock(25935747, 25444929, 15504025)
    monkeypatch.setattr(wh, "_inspect_card", AsyncMock(return_value=(detail, [])))
    receipt = whale_receipt()
    moving = whale_receipt()
    moving[0].hits[:] = [hit("TIPS", 0.5, 0.4), hit("UID:123456789012", 0.05, 0.985)]
    if case in ("other", "alert"):
        receipt[1].hits.append(hit("锁定" if case == "other" else "网络异常", 0.4, 0.45))
    if case in ("wrong", "conflict"):
        receipt[0].hits[2] = hit("52001", 0.5, 0.58)
        if case == "wrong":
            receipt[1].hits[2] = hit("52001", 0.5, 0.58)
    frames = [([], receipt)]
    if case == "home":
        frames = [([], warehouse_pair())]
    if case in ("confirm", "delayed"):
        frames.insert(0, ([], moving))
    if case == "confirm":
        frames.insert(0, ([], pair("确认出售鲸歌52,000")))
    if case == "never":
        frames = [([], moving)] * 5
    if case in ("ok", "delayed", "confirm"):
        frames.append(([], warehouse_pair()))
    capture = AsyncMock(side_effect=frames)
    monkeypatch.setattr(wh, "_capture", capture)
    page = AsyncMock()
    monkeypatch.setattr(wh, "_page", page)
    monkeypatch.setattr(wh.asyncio, "sleep", AsyncMock())
    action = wh._sell(s, 1, (2, 3), detail, before)
    if case in ("ok", "delayed", "confirm", "home"):
        await action
        page.assert_awaited_once_with(s, after, frames[-1])
        if case == "home":
            s.controls.tap.assert_not_awaited()
        else:
            s.controls.tap.assert_awaited_once_with(0.5, 0.88, deliberate=True, settle=1.0)
    else:
        with pytest.raises(TaskError, match="保留待核账"):
            await action
        raw = s.report.call_args.kwargs["warehouse_receipt"]
        assert len(raw) == 2 and "123456789012" not in str(raw)
        if case == "alert":
            assert "网络异常" in str(raw)
        page.assert_not_awaited()
        s.controls.tap.assert_not_awaited()
    assert capture.await_count == reads
    assert all(c.kwargs["settle"] == 1.2 for c in s.controls.button.await_args_list)
    wh._inspect_card.assert_awaited_once_with(s, nonred=False)
    assert [c.args[2] for c in s.controls.button.await_args_list] == ["出售"] + (
        ["确认"] if case == "confirm" else []
    )
    s.book.reserve_item.assert_called_once()
    s.book.close_item.assert_not_called()


@pytest.mark.parametrize(
    "case", ["closed", "stuck", "conflict", "wrong", "确认", "取消", "网络异常"]
)
async def test_escape_only_once_on_same_sale_receipt_after_blank_click(monkeypatch, case):
    s = scan_session(())
    s.game.press = AsyncMock()
    detail = ("鲸歌", 52000)
    monkeypatch.setattr(wh, "_inspect_card", AsyncMock(return_value=(detail, [])))
    next_pair = whale_receipt()
    if case == "wrong":
        for sample in next_pair:
            sample.hits[2] = hit("52001", 0.5, 0.58)
    elif case == "conflict":
        next_pair[1].hits[2] = hit("52001", 0.5, 0.58)
    elif case not in ("closed", "stuck"):
        next_pair[1].hits.append(hit(case, 0.5, 0.65))
    frames = [([], whale_receipt()), ([], next_pair)]
    if case == "closed":
        frames.append(([], warehouse_pair()))
    elif case == "stuck":
        frames.append(([], whale_receipt()))
    monkeypatch.setattr(wh, "_capture", AsyncMock(side_effect=frames))
    page = AsyncMock()
    monkeypatch.setattr(wh, "_page", page)
    action = wh._sell(s, 1, (2, 3), detail, wh.Stock(100, 60000, 80))
    if case == "closed":
        await action
        page.assert_awaited_once_with(s, wh.Stock(52100, 8000, 80), frames[-1])
    else:
        with pytest.raises(TaskError, match="保留待核账"):
            await action
        page.assert_not_awaited()
    s.controls.tap.assert_awaited_once_with(0.5, 0.88, deliberate=True, settle=1.0)
    if case in ("closed", "stuck"):
        s.game.press.assert_awaited_once_with("Escape", settle=1.0)
    else:
        s.game.press.assert_not_awaited()
    s.controls.button.assert_awaited_once()
    s.book.reserve_item.assert_called_once()
    s.book.close_item.assert_not_called()


def test_storage_reserve_is_a_separate_explicit_setting():
    assert enabled().warehouse_min_free == 1
    assert enabled(warehouse_min_free=30).warehouse_min_free == 30
    for value in (0, False, 1.1, "30", 101):
        with pytest.raises(ValueError):
            enabled(warehouse_min_free=value)
    with pytest.raises(ValueError):
        AuctionConfig(mode="red", red_policy="keep_all", warehouse_min_free=30)


def clipped(page, detail, size=(2, 3)):
    # Only the top row is visible, so this sale needs a new inventory pass.
    return wh.Selection((0, 9), size, detail, page, 0)


def stock_grid(empty):
    np = pytest.importorskip("numpy")
    g = np.full((1692, 282, 3), 110, np.uint8)
    g[11:26, 12:20] = 230  # unique stationary feature in the first viewport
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


@pytest.mark.parametrize(
    "case",
    ["readonly", "normal", "stale", "changed", "periodic", "finish", "notice", "insufficient"],
)
async def test_reserve_rechecks_capacity_after_each_independent_credit(tmp_path, monkeypatch, case):
    readonly = case == "readonly"
    periodic = case == "periodic"
    finishing = case == "finish"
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
        settings=enabled(
            warehouse_min_free=40
            if case == "insufficient"
            else 1
            if periodic or finishing or case == "notice"
            else 28,
            warehouse_clean_every=2 if periodic else None,
            warehouse_clean_at_end=finishing,
        ),
        controls=AsyncMock(),
        book=ledger,
        report=Mock(),
        game=SimpleNamespace(),
        lobby=AsyncMock(return_value=(halls[0 if readonly else 2], [])),
    )
    session.storage_notice = case == "notice"
    choices = [("泪滴", 51000), ("普通红品", 82000)]
    monkeypatch.setattr(
        wh,
        "_page",
        AsyncMock(
            side_effect=[pages[0]]
            if readonly
            else [pages[0], pages[0], pages[1], pages[2]] + [pages[2]]
        ),
    )
    monkeypatch.setattr(
        wh,
        "_inventory",
        AsyncMock(
            side_effect=[
                ((stock_grid(27),) * 2, pages[0]),
                ((stock_grid(27 if case == "stale" else 29),) * 2, reread),
                ((stock_grid(32),) * 2, pages[2]),
            ]
        ),
    )
    choose = AsyncMock(
        side_effect=[clipped(pages[i], d, (1, 2)) for i, d in enumerate(choices)] + [None]
    )
    monkeypatch.setattr(wh, "_first_eligible", choose)
    monkeypatch.setattr(wh, "_inspect_card", AsyncMock(side_effect=[(d, []) for d in choices]))
    monkeypatch.setattr(wh, "_capture", AsyncMock(return_value=([], warehouse_pair())))
    if case == "insufficient":
        with pytest.raises(TaskError, match="预留空格不足"):
            await wh.ensure_space(session, 2, halls[0], [])
        assert choose.await_count == 3
        assert account_analysis(ledger.path, "account", 0, time.time())["pending"] is None
        session.lobby.assert_not_awaited()
        return
    if case in ("stale", "changed"):
        with pytest.raises(TaskError, match="空位增加|资产发生变化"):
            await wh.ensure_space(session, 2, halls[0], [])
        assert choose.await_count == 1
        result = account_analysis(ledger.path, "account", 0, time.time())
        assert (
            result["pending"]["phase"] == "warehouse_sale"
            and result["warehouse_sales"]["credit"] == 0
        )
        return
    assert (
        await wh.ensure_space(
            session, 2, halls[0], [], inspect_only=readonly, periodic=periodic, finishing=finishing
        )
    )[0] == halls[0 if readonly else 2]
    session.lobby.assert_awaited_once()
    assert [c.args[2] for c in session.controls.button.await_args_list].count("藏品仓库") == 1
    assert [c.args for c in session.controls.tap.await_args_list].count(wh.ORGANIZE_ICON) == int(
        not readonly
    )
    assert choose.await_count == (0 if readonly else 3)
    calls = wh._inventory.await_args_list
    assert calls[0].kwargs["periodic"] == (periodic or finishing or session.storage_notice)
    assert all(c.kwargs["periodic"] for c in calls[1:])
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
    monkeypatch.setattr(wh, "_scan_pair", AsyncMock(return_value=([1, 2], warehouse_pair(), False)))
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
    assert crop.call_count == (1 if ok else 2)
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


@pytest.mark.parametrize("trigger", ["normal", "periodic", "notice"])
async def test_scan_error_skips_cleanup_and_checks_lobby(monkeypatch, trigger):
    hall = Screen("lobby", "", venue="真珠场", assets=100)
    session = SimpleNamespace(
        settings=enabled(warehouse_clean_every=1),
        storage_notice=trigger == "notice",
        controls=AsyncMock(),
        book=Mock(),
        report=Mock(),
        lobby=AsyncMock(return_value=(hall, [])),
    )
    monkeypatch.setattr(
        wh, "_page", AsyncMock(side_effect=TaskError("auction_unconfirmed", "扫描失败"))
    )
    monkeypatch.setattr(wh, "_scan_pair", AsyncMock(return_value=([1, 2], warehouse_pair(), False)))
    if trigger == "notice":
        with pytest.raises(TaskError, match="扫描失败"):
            await wh.ensure_space(session, 1, hall, [])
        session.lobby.assert_not_awaited()
        return
    assert await wh.ensure_space(session, 1, hall, [], periodic=trigger == "periodic") == (hall, [])
    session.book.reserve_item.assert_not_called()
    session.lobby.assert_awaited_once_with(
        venue=hall.venue, assets=hall.assets, warehouse_return=True
    )
    assert "跳过" in session.report.call_args.args[0]


async def test_warehouse_cache_only_reuses_unchanged_two_frame_tiles(monkeypatch):
    pytest.importorskip("cv2")
    grid = stock_grid(0)
    session = scan_session(())
    origins = [(0, 0), (1, 0), (2, 0), (3, 0)]
    monkeypatch.setattr(wh, "candidate_tiles", lambda *_: (origins, set()))
    monkeypatch.setattr(wh, "tile_size", lambda *_: (1, 1))
    monkeypatch.setattr(wh, "_position", lambda *_: 0)
    page = wh.Page(wh.Stock(100, 90, 80), (7, 54), (grid, grid))
    monkeypatch.setattr(wh, "_page", AsyncMock(return_value=page))
    items = [("高价甲", 600), ("高价乙", 500), ("高价丙", 800), ("普通", 300), ("新物品", 150)]
    inspect = AsyncMock(side_effect=[(d, []) for d in items])
    monkeypatch.setattr(wh, "_inspect_card", inspect)
    cache = {}
    choice = await wh._first_eligible(session, page.grids, page, 400, cache, expected=page.totals)
    assert choice.detail == items[3]
    assert inspect.await_count == 4 and (3, 0) not in cache
    origins.pop()
    changed = grid.copy()
    changed[4:23, 60:79] = 200
    # Even a change limited to the second frame invalidates the old valuation.
    assert await wh._first_eligible(
        session, (grid, changed), page, 400, cache, expected=page.totals
    ) == wh.Selection((2, 0), (1, 1), items[-1], page, 0)
    assert inspect.await_count == 5


def scan_session(counts, notice=None):
    frames = [
        SimpleNamespace(video_frames=count, captured_at=i + 1, data=bytes([i]))
        for i, count in enumerate(counts)
    ]
    hits = [warehouse_pair()[0].hits for _ in counts]
    if notice:
        hits[0].append(hit(notice, 0.5, 0.5))
    game = SimpleNamespace(frame=AsyncMock(side_effect=frames), texts=AsyncMock(side_effect=hits))
    controls = Controls(game)
    controls.last_input = 10
    controls.tap = AsyncMock()
    controls.button = AsyncMock()
    return SimpleNamespace(
        game=game, controls=controls, report=Mock(), settings=enabled(), book=Mock()
    )


@pytest.mark.parametrize("counts", [(10, 11, 12, 13), (11, 11, 12, 13)])
async def test_scan_equal_counter_discards_one_pair(monkeypatch, counts):
    monkeypatch.setattr(wh.asyncio, "sleep", AsyncMock())
    s = scan_session(counts)
    _, pair, again = await wh._scan_pair(s)
    assert again and [p.video_frames for p in pair] == [12, 13]
    assert s.controls.last_sample is pair[-1]
    s.controls.tap.assert_not_awaited()
    assert "持平" in s.report.call_args.args[0]


@pytest.mark.parametrize(
    "counts,notice,n",
    [
        ((None, 12), None, 1),
        ((9, 11), None, 1),
        ((11, 10), None, 2),
        ((11, 11, 10, 12), None, 3),
        ((11, 11, 11, 13, 13, 14, 14, 15, 15, 16, 16, 17), None, 12),
        ((11, 11, 12, 12, 13, 13, 14, 14, 15, 15, 16, 16), None, 12),
        ((11, 11), "确认出售", 1),
        ((11, 12), "网络断开", 1),
    ],
)
async def test_scan_unsafe_video_or_dialog_does_not_attempt_exit(monkeypatch, counts, notice, n):
    monkeypatch.setattr(wh.asyncio, "sleep", AsyncMock())
    s = scan_session(counts, notice)
    with pytest.raises(TaskError, match="视频帧|异常提示"):
        await wh.ensure_space(s, 1, Screen("lobby", "", venue="真珠场", assets=100), [])
    assert s.game.frame.await_count == n
    s.controls.tap.assert_not_awaited()
    s.book.reserve_item.assert_not_called()


async def test_exit_recheck_never_replays_sort_or_warehouse_entry(monkeypatch):
    monkeypatch.setattr(wh.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(
        wh, "_page", AsyncMock(side_effect=TaskError("auction_unconfirmed", "滚动位置不明"))
    )
    s = scan_session((11, 11, 12, 13))
    hall = Screen("lobby", "", venue="真珠场", assets=100)
    s.lobby = AsyncMock(return_value=(hall, []))
    assert await wh.ensure_space(s, 1, hall, []) == (hall, [])
    s.controls.button.assert_awaited_once()
    s.controls.tap.assert_awaited_once_with(917 / 960, 31 / 540, deliberate=True, settle=1.1)
    s.book.reserve_item.assert_not_called()


async def test_transaction_capture_allows_static_counter_at_later_time():
    s = scan_session((11, 11, 12, 13))
    _, pair = await wh._capture(s)
    assert pair[0].captured_at < pair[1].captured_at
    assert s.game.frame.await_count == 2


@pytest.mark.parametrize("case", ["ok", "moved", "bad", "used"])
async def test_stitch_rechecks_only_same_position_twice(monkeypatch, case):
    layout = (stock_grid(45),) * 2
    start = wh.Page(None, (7, 54), tuple(g[:281] for g in layout))
    end = wh.Page(None, (26, 73), tuple(g[-281:] for g in layout), (11, 12), case == "used")
    fresh = wh.Page(None, (23, 70) if case == "moved" else (25, 72), end.grids, (13, 14))
    s = scan_session(())
    scroll = AsyncMock(return_value=end)
    reread = AsyncMock(return_value=fresh)
    stitch = Mock(
        side_effect=[(), layout if case == "ok" else (), layout if case == "used" else ()]
    )
    monkeypatch.setattr(wh, "_scroll", scroll)
    monkeypatch.setattr(wh, "_page", reread)
    monkeypatch.setattr(wh, "paired_stitch", stitch)
    if case in ("ok", "used"):
        assert await wh._inventory(s, start) == (None, fresh)
    else:
        with pytest.raises(TaskError, match="重叠区域|位置变化"):
            await wh._inventory(s, start)
    scroll.assert_awaited_once_with(s, start, 1)
    assert reread.await_count == (1 if case in ("ok", "moved") else 2)
    assert stitch.call_count == {"moved": 1, "ok": 2}.get(case, 3)
    s.controls.tap.assert_not_awaited()


@pytest.mark.parametrize("case", ["one", "two", "overshoot", "stuck", "unmatched"])
async def test_inventory_recovers_only_verified_overlap_after_double_scroll(monkeypatch, case):
    s = scan_session(())
    s.game.scroll = AsyncMock()
    s.controls.leave_card = AsyncMock()
    monkeypatch.setattr(wh.asyncio, "sleep", AsyncMock())
    layout = (stock_grid(45),) * 2
    start = wh.Page(None, (7, 54), tuple(g[:281] for g in layout))
    jump = wh.Page(None, (44, 91), start.grids)
    half = wh.Page(None, (35, 82), start.grids)
    back = wh.Page(None, (26, 73), start.grids)
    pages = [jump, half, back, back, back]
    if case == "overshoot":
        pages[1] = start
    if case == "stuck":
        pages[1] = jump
    monkeypatch.setattr(wh, "_page", AsyncMock(side_effect=pages))
    joins = [(), layout if case == "one" else (), layout if case == "two" else (), (), ()]
    monkeypatch.setattr(wh, "_join_page", Mock(side_effect=joins))
    if case in ("one", "two"):
        _, last = await wh._inventory(s, start)
        assert last is (half if case == "one" else back)
    else:
        with pytest.raises(TaskError, match="越过上一页|滚动方向|重叠区域"):
            await wh._inventory(s, start)
    steps = 2 if case in ("two", "unmatched") else 1
    assert [c.args[0] for c in s.game.scroll.await_args_list] == [960] + [-480] * steps
    s.controls.tap.assert_not_awaited()
    s.controls.button.assert_not_awaited()
    s.book.reserve_item.assert_not_called()


@pytest.mark.parametrize("value", [0, -1, 1000, True, "20", 2.5])
def test_periodic_config_requires_opt_in_and_strict_integer(value):
    with pytest.raises(ValueError):
        enabled(warehouse_clean_every=value)
    with pytest.raises(ValueError):
        AuctionConfig(mode="red", red_policy="keep_all", warehouse_clean_every=20)
    assert enabled(warehouse_clean_every=999).warehouse_clean_every == 999


@pytest.mark.parametrize(
    "a,b",
    [
        ((44, 91), (44, 92)),  # 08:00:01, frames 82509 and 82521
        ((226, 274), (226, 273)),
        ((226, 274), (225, 273)),
        ((119, 166), (121, 164)),
        ((7, 54), (9, 56)),
    ],
)
async def test_warehouse_thumb_jitter_is_not_a_page_change(monkeypatch, a, b):
    monkeypatch.setattr(wh, "_picture", lambda *_: stock_grid(0))
    s = scan_session((82509, 82521))
    monkeypatch.setattr(wh, "thumb", Mock(side_effect=[a, b]))
    page = await wh._page(s, scan=True, scroll_marker=(63, 110))
    assert page.counters == (82509, 82521) and page.marker == b
    assert not page.rechecked
    s.controls.tap.assert_not_awaited()
    s.book.reserve_item.assert_not_called()


@pytest.mark.parametrize("other", [None, (47, 91), (44, 88)])
@pytest.mark.parametrize("recovered", [True, False])
async def test_ambiguous_marker_only_rereads_in_place(monkeypatch, other, recovered):
    monkeypatch.setattr(wh, "_picture", lambda *_: stock_grid(0))
    s = scan_session(range(11, 15))
    start = (44, 91)
    marks = [start, other, start, (44, 92) if recovered else other]
    monkeypatch.setattr(wh, "thumb", Mock(side_effect=marks))
    action = wh._page(s, scan=True, scroll_marker=(63, 110))
    if recovered:
        page = await action
        assert page.counters == (13, 14) and page.rechecked
    else:
        with pytest.raises(wh._UnlocatedStock, match="滚动位置"):
            await action
    assert s.game.frame.await_count == 4
    s.controls.tap.assert_not_awaited()
    s.book.reserve_item.assert_not_called()


@pytest.mark.parametrize("phase", ["scan", "receipt", "exit"])
async def test_scroll_followup_keeps_asset_checks_without_replaying_inputs(monkeypatch, phase):
    s = scan_session(range(11, 15))
    s.game.vision = None
    expected = wh.Stock(5_965_812, 20_060_320, 59_571_537)
    wrong = wh.replace(expected, assets=expected.assets + 1)
    monkeypatch.setattr(wh, "_picture", lambda *_: stock_grid(0))
    monkeypatch.setattr(wh, "thumb", Mock(side_effect=[(44, 91), (44, 92)]))
    monkeypatch.setattr(wh, "_totals", Mock(side_effect=[wrong, expected, expected, expected]))
    if phase == "scan":
        monkeypatch.setattr(wh, "read_crop", Mock(side_effect=[("", 0), ("一键整理", 0.95)]))
        monkeypatch.setattr(wh, "thumb", Mock(return_value=(44, 91)))
        page = await wh._page(s, scan=True, check_organize=True)
        assert page.rechecked and page.totals is None
    elif phase == "receipt":
        page = await wh._page(s, expected)
        assert page.totals == expected and page.rechecked and page.marker == (44, 92)
    else:
        assert await wh._page(s, expected, totals_only=True) == expected
        wh.thumb.assert_not_called()
    assert s.game.frame.await_count == 4
    s.controls.tap.assert_not_awaited()
    s.book.reserve_item.assert_not_called()


@pytest.mark.parametrize("offsets,result", [((81, 82), 82), ((81, 83), None), ((None, 82), None)])
def test_position_needs_both_unique_viewport_matches(monkeypatch, offsets, result):
    monkeypatch.setattr(wh, "viewport", Mock(side_effect=offsets))
    page = wh.Page(None, (44, 91), ())
    assert wh._position((1, 2), page) == result


@pytest.mark.parametrize("counts", [(11, 11), (11, 12)])
async def test_static_scan_accepts_identical_pixels_only_for_read_only_pages(monkeypatch, counts):
    session = scan_session(counts)
    session.game.frame.side_effect = [
        SimpleNamespace(video_frames=n, captured_at=i + 1, data=b"stationary")
        for i, n in enumerate(counts)
    ]
    monkeypatch.setattr(wh, "thumb", lambda *args, **kwargs: (7, 54))
    monkeypatch.setattr(wh, "_picture", lambda *_: stock_grid(0))
    page = await wh._page(session, scan=True, retry=False)
    assert page.counters == counts and page.totals is None
    session.controls.tap.assert_not_awaited()
    session.book.reserve_item.assert_not_called()


async def test_periodic_scan_ignores_reserve_and_accepts_no_eligible_items(monkeypatch):
    layout = (stock_grid(45),) * 2
    start = wh.Page(None, (7, 54), tuple(g[:281] for g in layout))
    end = wh.Page(None, (226, 274), tuple(g[-281:] for g in layout))
    s = scan_session(())
    monkeypatch.setattr(wh, "_scroll", AsyncMock(return_value=end))
    monkeypatch.setattr(wh, "paired_stitch", lambda *args: layout)
    assert await wh._inventory(s, start, periodic=True) == (layout, end)
    monkeypatch.setattr(wh, "candidate_tiles", lambda *_: ([], set()))
    assert await wh._first_eligible(s, layout, end, 500000, {}, periodic=True) is None
    s.controls.tap.assert_not_awaited()


async def test_warehouse_scroll_uses_eight_notches_and_checks_direction(monkeypatch):
    s = scan_session(())
    s.game.scroll = AsyncMock()
    s.controls.leave_card = AsyncMock()
    page = wh.Page(None, (7, 54), ())
    moved = wh.Page(None, (26, 73), ())
    monkeypatch.setattr(wh, "_page", AsyncMock(return_value=moved))
    assert await wh._scroll(s, page, 1) is moved
    s.game.scroll.assert_awaited_once_with(
        960, x=0.94, y=0.52, settle=0.08, hover_settle=0.12, notch_interval=0.055
    )
    with pytest.raises(TaskError, match="滚动方向"):
        await wh._scroll(s, moved, 1)


async def test_delayed_thumb_advances_without_a_second_wheel_burst(monkeypatch):
    s = scan_session(())
    s.game.scroll = AsyncMock()
    s.controls.leave_card = AsyncMock()
    start = wh.Page(None, (7, 54), (), (1, 2))
    late = wh.Page(None, (9, 55), (), (3, 4))
    moved = wh.Page(None, (26, 73), (), (5, 6))
    monkeypatch.setattr(wh, "_page", AsyncMock(side_effect=[late, moved]))
    monkeypatch.setattr(wh.asyncio, "sleep", AsyncMock())
    assert await wh._scroll(s, start, 1) is moved
    s.game.scroll.assert_awaited_once()
    assert wh._page.await_count == 2


async def test_protected_neighbour_inside_inferred_footprint_vetoes_detail(monkeypatch):
    s = scan_session(())
    page = wh.Page(wh.Stock(100, 90, 80), (7, 54), (stock_grid(0),) * 2)
    monkeypatch.setattr(wh, "candidate_tiles", lambda *_: ([(0, 0)], {(1, 1)}))
    monkeypatch.setattr(wh, "tile_size", lambda *_: (2, 2))
    assert await wh._first_eligible(s, page.grids, page, 400000, {}, periodic=True) is None
    s.controls.tap.assert_not_awaited()
    s.book.reserve_item.assert_not_called()


@pytest.mark.parametrize(
    "case", ["resume", "new_static", "frozen", "reset", "missing", "alert", "reverse"]
)
async def test_same_scroll_frame_waits_without_replaying(monkeypatch, case):
    # Batch 18: a prior read-only view, then repeated 35275 at the same marker.
    old = 35275
    final = {"reset": old - 1, "missing": None}.get(case, old + 2)
    counts = [old] * 12 if case == "frozen" else [old, old, old, old, final, old + 3]
    if case == "new_static":
        counts[:4] = [old + 1] * 4
    s = scan_session(counts)
    frames = [
        SimpleNamespace(
            video_frames=count,
            captured_at=i + 2,
            data=b"same" if i < 4 or case == "frozen" else bytes([i]),
        )
        for i, count in enumerate(counts)
    ]
    if case == "alert":
        s.game.texts.side_effect = [warehouse_pair()[0].hits] * 2 + [[hit("网络异常", 0.5, 0.5)]]
    s.game.frame.side_effect = frames
    s.game.scroll = AsyncMock()
    s.controls.leave_card = AsyncMock()
    s.controls.last_sample = Sample(old, 1, wh.hashlib.sha256(b"same").hexdigest(), [])
    s.controls.last_input = 35200
    page = wh.Page(None, (135, 183), (), (old, old))
    marker = (117, 165) if case == "reverse" else (154, 202)
    monkeypatch.setattr(wh, "thumb", lambda f, **kw: page.marker if f.data == b"same" else marker)
    monkeypatch.setattr(wh, "_picture", lambda f: stock_grid(0))
    sleep = AsyncMock()
    monkeypatch.setattr(wh.asyncio, "sleep", sleep)
    action = wh._scroll(s, page, 1)
    if case in ("resume", "new_static"):
        result = await action
        assert result.marker == marker and result.counters == (35277, 35278)
        assert sleep.await_count == 2
    else:
        with pytest.raises(TaskError, match="等待耗尽|倒退|异常提示|滚动方向"):
            await action
        assert sleep.await_count == {"frozen": 5, "alert": 1}.get(case, 2)
    assert s.report.call_args_list[0].kwargs["warehouse_frames"] == counts[:2]
    s.game.scroll.assert_awaited_once()
    s.controls.leave_card.assert_awaited_once()
    s.controls.tap.assert_not_awaited()
    s.book.reserve_item.assert_not_called()


async def test_scan_discards_mixed_old_and_new_frames_after_freeze(monkeypatch):
    s = scan_session((10, 10, 10, 11, 12, 13))
    s.game.frame.side_effect = [
        SimpleNamespace(video_frames=count, captured_at=i + 1, data=bytes([count]))
        for i, count in enumerate([10, 10, 10, 11, 12, 13])
    ]
    monkeypatch.setattr(wh.asyncio, "sleep", AsyncMock())
    _, pair, again = await wh._scan_pair(s)
    assert again and [p.video_frames for p in pair] == [12, 13]
    assert s.report.call_count == 2
    s.controls.tap.assert_not_awaited()


@pytest.mark.parametrize("exit_check", [True, False])
async def test_frozen_at_entry_or_before_exit_requires_fresh_page(monkeypatch, exit_check):
    s = scan_session([10, 10, 10, 10, 11, 12])
    s.game.frame.side_effect = [
        SimpleNamespace(
            video_frames=count, captured_at=i + 1, data=b"old" if count == 10 else bytes([i])
        )
        for i, count in enumerate([10, 10, 10, 10, 11, 12])
    ]
    monkeypatch.setattr(wh.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(wh, "thumb", lambda *a, **kw: (7, 54))
    monkeypatch.setattr(wh, "_picture", lambda f: stock_grid(0))
    if exit_check:
        hall = Screen("lobby", "", venue="真珠场", assets=100)
        s.lobby = AsyncMock(return_value=(hall, []))
        monkeypatch.setattr(
            wh, "_page", AsyncMock(side_effect=TaskError("auction_unconfirmed", "扫描失败"))
        )
        assert await wh.ensure_space(s, 1, hall, []) == (hall, [])
        s.controls.tap.assert_awaited_once_with(917 / 960, 31 / 540, deliberate=True, settle=1.1)
        s.lobby.assert_awaited_once_with(venue="真珠场", assets=100, warehouse_return=True)
    else:
        assert (await wh._page(s, scan=True)).counters == (11, 12)
        s.controls.tap.assert_not_awaited()
    assert s.game.frame.await_count == 6
    s.book.reserve_item.assert_not_called()


@pytest.mark.parametrize("case", ["ok", "ambiguous", "motion", "different", "flat"])
def test_seam_diagnostics_preserve_double_checks(case):
    np = pytest.importorskip("numpy")
    pytest.importorskip("cv2")
    grid = np.random.default_rng(73).integers(0, 200, (420, 282, 3), dtype=np.uint8)
    if case == "ambiguous":
        grid = np.tile(grid[:28], (15, 1, 1))
    if case == "flat":
        grid[:] = 10
    a = grid[:281]
    b = grid[120:401]
    c = grid[123:404] if case == "different" else b.copy()
    if case == "motion":
        c[120:] = 0
    info = {}
    result = wh.paired_stitch((a, a), (b, c), info)
    assert bool(result) == (case == "ok")
    assert len(info["frames"]) == 2
    if case == "ok":
        assert all(side["peak"] > 0.99 and side["offset"] == 120 for side in info["frames"])
        assert np.array_equal(result[0], grid[:401])
    else:
        assert info["reason"]
        if case in ("ambiguous", "flat"):
            assert all(side["reason"] for side in info["frames"])


@pytest.mark.parametrize("case", ["stable", "moved", "exhausted"])
async def test_first_page_motion_only_rechecks_in_place(monkeypatch, case):
    a = stock_grid(0)[:281].copy()
    a[31:53, 31:53] = 5
    b = a.copy()
    b[80:160] = 220
    first = wh.Page(None, (7, 54), (a, b), (11, 12))
    fresh = wh.Page(None, (10, 57) if case == "moved" else (8, 55), (a, a), (13, 14))
    read = AsyncMock(return_value=first if case == "exhausted" else fresh)
    monkeypatch.setattr(wh, "_page", read)
    monkeypatch.setattr(wh.asyncio, "sleep", AsyncMock())
    scroll = AsyncMock()
    monkeypatch.setattr(wh, "_scroll", scroll)
    s = scan_session(())
    if case == "stable":
        assert await wh._inventory(s, first) == (None, fresh)
    else:
        with pytest.raises(TaskError, match="复读位置变化|复读耗尽"):
            await wh._inventory(s, first)
    assert read.await_count == (2 if case == "exhausted" else 1)
    scroll.assert_not_awaited()
    s.controls.tap.assert_not_awaited()
    s.book.reserve_item.assert_not_called()


@pytest.mark.parametrize(
    "case",
    [
        "weak",
        "both",
        "final",
        "conflict",
        "lock",
        "exhibit",
        "notice",
        "button",
        "price",
        "duplicate",
        "missing",
    ],
)
async def test_initial_uncertain_item_is_skipped_but_recheck_and_alert_halt(monkeypatch, case):
    np = pytest.importorskip("numpy")
    pytest.importorskip("cv2")
    frame = SimpleNamespace(pixels=np.full((540, 960, 3), 211, np.uint8), width=960, height=540)
    monkeypatch.setattr(wh, "read_crop", lambda *a: ("出售", 0.99))
    name = "曜目权柄"
    other = "另一件" if case == "conflict" else name
    monkeypatch.setattr(
        wh,
        "item_detail",
        Mock(side_effect=[(name, 288888), (other, 288889 if case == "price" else 288888)]),
    )
    first = [hit("出售", 0.5, 0.68), hit(name, 0.5, 0.39, 0.902 if case == "duplicate" else 0.87)]
    second = [hit("出售", 0.5, 0.68), hit(other, 0.5, 0.39, 0.91 if case == "both" else 0.99)]
    if case in ("lock", "exhibit", "notice"):
        second.append(
            hit({"lock": "锁定", "exhibit": "移出展柜", "notice": "重连"}[case], 0.45, 0.42)
        )
    if case == "button":
        second.pop(0)
    if case == "missing":
        second.pop()
    pair = [Sample(1, 1, "a", first), Sample(2, 2, "a" if case == "duplicate" else "b", second)]
    monkeypatch.setattr(wh, "_capture", AsyncMock(return_value=([frame, frame], pair)))
    s = scan_session(())
    s.game.vision = None
    action = wh._inspect_card(s, None if case == "final" else (0.8, 0.5))
    if case == "duplicate":
        assert await action == ((name, 288888), pair)
        s.book.reserve_item.assert_not_called()
        return
    if case not in ("notice", "final"):
        assert await action == (None, pair)
    else:
        with pytest.raises(TaskError, match="未核对单件"):
            await action
    assert s.report.call_args.kwargs["item_frames"] == [1, 2]
    assert s.controls.tap.await_count == int(case != "final")
    s.controls.button.assert_not_awaited()
    s.book.reserve_item.assert_not_called()


@pytest.mark.parametrize(
    "case",
    [
        "ok",
        "final",
        "unknown",
        "locked",
        "disconnected",
        "exhibit",
        "duplicate",
        "missing",
        "marker",
        "assets",
        "grid",
        "protected",
        "weak",
        "blocked",
        "changed",
        "again",
        "stalled",
    ],
)
async def test_only_plain_home_to_red_detail_can_wait_once(monkeypatch, case):
    np = pytest.importorskip("numpy")
    pytest.importorskip("cv2")
    s = scan_session(())
    s.game.vision = None
    grid = stock_grid(0)[:281]
    totals = wh.Stock(100, 90, 80)
    page = wh.Page(totals, (7, 54), (grid, grid))
    pixels = np.full((540, 960, 3), 211, np.uint8)
    pixels[132:413, 632:914] = grid if case != "grid" else 0
    s.game.frame.side_effect = [
        SimpleNamespace(
            video_frames=count, captured_at=i, data=bytes([i]), width=960, height=540, pixels=pixels
        )
        for i, count in enumerate([11, 12, 12 if case == "stalled" else 13, 14])
    ]
    home = [hit(label, x + w / 2, y + h / 2) for (x, y, w, h), label in wh.LABELS]
    extras = {
        "locked": "锁定",
        "unknown": "未知",
        "disconnected": "已断线",
        "duplicate": "展柜价值",
        "exhibit": "移出展柜",
    }
    if case in extras:
        home.append(hit(extras[case], 0.5, 0.45))
    if case == "missing":
        home.pop()
    name = "永恒之心" if case == "protected" else "最爱的披萨"
    card = [hit("出售", 0.5, 0.68), hit(name, 0.5, 0.39)]
    second = card.copy()
    if case == "weak":
        second[-1] = hit(name, 0.5, 0.39, 0.9)
    if case == "blocked":
        second.append(hit("锁定", 0.5, 0.5))
    s.game.texts.side_effect = [home, second, home if case == "again" else card, card]
    monkeypatch.setattr(wh, "_totals", lambda *_: None if case == "assets" else totals)
    monkeypatch.setattr(wh, "thumb", lambda *a, **kw: (10, 57) if case == "marker" else (8, 55))
    monkeypatch.setattr(wh, "read_crop", lambda *_: ("出售", 0.99))
    detail = (name, 29977)
    next_detail = (name, 29978) if case == "changed" else detail
    monkeypatch.setattr(wh, "item_detail", Mock(side_effect=[detail, next_detail, next_detail]))
    wait = AsyncMock()
    monkeypatch.setattr(wh.asyncio, "sleep", wait)
    action = wh._inspect_card(
        s, None if case == "final" else (0.8, 0.5), page=page, expected=totals
    )
    accepted = {"ok", "unknown", "weak", "stalled"}
    if case in accepted:
        result, samples = await action
        assert result == detail and [x.video_frames for x in samples] == [
            12 if case == "stalled" else 13,
            14,
        ]
    elif case in {"disconnected", "final"}:
        with pytest.raises(TaskError, match="未核对单件"):
            await action
    else:
        assert (await action)[0] is None
    retry = case in accepted | {"changed", "again"}
    assert wait.await_count == int(retry)
    assert s.game.frame.await_count == (4 if retry else 2)
    assert s.controls.tap.await_count == int(case != "final")
    s.controls.button.assert_not_awaited()
    s.book.reserve_item.assert_not_called()


@pytest.mark.parametrize("periodic", [False, True])
async def test_largest_area_first_eligible_defers_smaller_checks_and_reuses_cache(
    monkeypatch, periodic
):
    pytest.importorskip("cv2")
    s = scan_session(())
    grid = stock_grid(0)
    page = wh.Page(wh.Stock(110, 100, 90), (7, 54), (grid, grid))
    sizes = {
        (0, 0): (2, 3),
        (2, 0): (3, 2),
        (5, 0): (2, 2),
        (7, 0): (2, 1),
        (9, 0): (1, 1),
        (0, 4): (3, 3),
        (3, 4): (2, 2),
        (6, 4): (1, 1),
    }
    blocked = {(3, 4), (6, 4)}
    monkeypatch.setattr(wh, "candidate_tiles", lambda *_: (list(sizes), blocked))
    monkeypatch.setattr(wh, "tile_size", lambda _, origin: sizes[origin])
    monkeypatch.setattr(wh, "_position", lambda *_: 0)
    monkeypatch.setattr(wh, "_page", AsyncMock(return_value=page))
    items = [
        ("门槛", 500000),
        ("大件甲", 420000),
        ("大件乙", 300000),
        ("碧波天垂", 100),
        ("中件", 80000),
        ("小件", 1000),
    ]
    inspect = AsyncMock(side_effect=[(d, []) for d in items])
    monkeypatch.setattr(wh, "_inspect_card", inspect)
    cache = {}
    for origin, index, checks in [((0, 0), 1, 2), ((2, 0), 2, 3), ((7, 0), 4, 5), ((9, 0), 5, 6)]:
        choice = await wh._first_eligible(
            s, page.grids, page, 500000, cache, periodic=periodic, expected=page.totals
        )
        assert choice == wh.Selection(origin, sizes[origin], items[index], page, 0)
        assert inspect.await_args.args[1] == wh._point(origin, 0)
        assert inspect.await_count == checks and not cache.keys() & blocked
        del sizes[origin]
    if periodic:
        assert await wh._first_eligible(s, page.grids, page, 500000, cache, periodic=True) is None
    else:
        with pytest.raises(TaskError, match="没有低于门槛"):
            await wh._first_eligible(s, page.grids, page, 500000, cache)
    assert inspect.await_count == 6
    s.book.reserve_item.assert_not_called()


@pytest.mark.parametrize(
    "origin,size,offset,marker",
    [((4, 13), (4, 4), 120, (25, 73)), ((0, 16), (3, 3), 240, (44, 91))],
)
async def test_open_clipped_stock_item_only_after_positioning_whole_footprint(
    monkeypatch, origin, size, offset, marker
):
    s = scan_session(())
    grid = stock_grid(0)
    page = wh.Page(wh.Stock(110, 100, 90), marker, (grid, grid))
    lower = wh.Page(page.totals, (marker[0] + 19, marker[1] + 19), page.grids)
    monkeypatch.setattr(wh, "_position", lambda _, p: offset if p is page else offset + 120)
    monkeypatch.setattr(wh, "_page", AsyncMock(return_value=lower))
    monkeypatch.setattr(wh, "_scroll", AsyncMock(return_value=lower))
    cheap = ("普通红品", 30000)
    monkeypatch.setattr(wh, "_inspect_card", AsyncMock(return_value=(cheap, [])))
    assert wh._point(origin, offset) is not None
    assert round((origin[1] + size[1]) * wh.PITCH) - offset > 281
    _, choice = await wh._inspect_group(
        s, page.grids, page, {origin: (size, None)}, {}, page.totals, 700000
    )
    assert choice == wh.Selection(origin, size, cheap, lower, offset + 120)
    wh._scroll.assert_awaited_once_with(s, page, 1)
    assert wh._inspect_card.await_count == 1
    assert wh._inspect_card.await_args.args[1] == wh._point(origin, offset + 120)
    s.book.reserve_item.assert_not_called()


async def test_next_area_can_scroll_back_down_to_unseen_items(monkeypatch):
    s = scan_session(())
    grid = stock_grid(0)
    top = wh.Page(wh.Stock(110, 100, 90), (7, 54), (grid, grid))
    lower = wh.Page(wh.Stock(110, 100, 90), (25, 73), (grid, grid))
    sizes = {(0, 0): (3, 2), (1, 12): (1, 1)}
    monkeypatch.setattr(wh, "candidate_tiles", lambda *_: (list(sizes), set()))
    monkeypatch.setattr(wh, "tile_size", lambda _, origin: sizes[origin])
    monkeypatch.setattr(wh, "_position", lambda _, page: 0 if page is top else 120)
    monkeypatch.setattr(wh, "_page", AsyncMock(side_effect=[top, top, lower]))
    scroll = AsyncMock(side_effect=[top, lower])
    monkeypatch.setattr(wh, "_scroll", scroll)
    cheap = ("普通红品", 30000)
    monkeypatch.setattr(
        wh, "_inspect_card", AsyncMock(side_effect=[(("高价", 500000), []), (cheap, [])])
    )
    assert await wh._first_eligible(
        s, top.grids, lower, 500000, {}, expected=top.totals
    ) == wh.Selection((1, 12), (1, 1), cheap, lower, 120)
    assert wh._inspect_card.await_args.args[1] == wh._point((1, 12), 120)
    assert [c.args[-1] for c in scroll.await_args_list] == [-1, 1]


async def test_skipped_detail_is_closed_relocated_and_never_ranked(monkeypatch):
    grid = stock_grid(0)
    page = wh.Page(wh.Stock(110, 100, 90), (7, 54), (grid, grid))
    s = scan_session(())
    monkeypatch.setattr(wh, "candidate_tiles", lambda *_: ([(0, 0), (1, 0)], set()))
    monkeypatch.setattr(wh, "tile_size", lambda *_: (1, 1))
    position = Mock(return_value=0)
    monkeypatch.setattr(wh, "_position", position)
    monkeypatch.setattr(wh, "_page", AsyncMock(return_value=page))
    good = ("普通红品", 320000)
    read = AsyncMock(side_effect=[(None, []), (good, [])])
    monkeypatch.setattr(wh, "_inspect_card", read)
    cache = {}
    assert await wh._first_eligible(
        s, page.grids, page, 500000, cache, expected=page.totals
    ) == wh.Selection((1, 0), (1, 1), good, page, 0)
    assert cache[(0, 0)][2] is None
    assert all(c.args[1] is not None for c in read.await_args_list)
    assert s.controls.tap.await_count == 1 and position.call_count == 4
    assert all(
        call.args == (0.5, 0.807) and call.kwargs == {"deliberate": True, "settle": 1.25}
        for call in s.controls.tap.await_args_list
    )
    s.book.reserve_item.assert_not_called()


@pytest.mark.parametrize(
    "case", ["ok", "marker", "grid", "assets", "lock", "unknown", "lost", "final"]
)
async def test_missed_initial_open_never_clicks_twice(monkeypatch, case):
    grid = stock_grid(0)[:281]
    grid[25:80, 40:95] = 210  # textured page lets us exercise the missed tap
    totals = wh.Stock(100, 90, 80)
    page = wh.Page(totals, (7, 54), (grid, grid))
    other = grid.copy()
    if case == "grid":
        other[80:120] = 210
    fresh = wh.Page(
        wh.Stock(101, 90, 80) if case == "assets" else totals,
        (10, 57) if case == "marker" else (8, 55),
        (other, other),
    )
    s = scan_session(())
    s.game.vision = None
    samples = warehouse_pair()
    later = warehouse_pair()
    if case in ("lock", "unknown"):
        later[0].hits.append(hit("锁定" if case == "lock" else "未知", 0.5, 0.5))
    if case == "lost":
        later[0].hits.clear()
    capture = AsyncMock(side_effect=[([1, 2], samples), ([3, 4], later)])
    monkeypatch.setattr(wh, "_capture", capture)
    monkeypatch.setattr(wh.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(wh, "_position", lambda *_: 0)
    monkeypatch.setattr(wh, "candidate_tiles", lambda *_: ([(1, 0)], set()))
    monkeypatch.setattr(wh, "tile_size", lambda *_: (1, 1))
    read = AsyncMock(side_effect=[page, page, fresh])
    monkeypatch.setattr(wh, "_page", read)
    cache = {}
    if case == "final":
        with pytest.raises(TaskError, match="未核对单件"):
            await wh._inspect_card(s, page=page, layout=page.grids, expected=totals)
        read.assert_not_awaited()
    else:
        attempt = wh._first_eligible(
            s, page.grids, page, 500000, cache, periodic=True, expected=totals
        )
        if case in ("ok", "unknown"):
            assert await attempt is None and cache[(1, 0)][2] is None
            assert capture.await_count == 2 and read.await_count == 3
            assert all(
                c.args[1] == totals and not c.kwargs["retry"] and c.kwargs["check_organize"]
                for c in read.await_args_list[1:]
            )
        else:
            with pytest.raises(TaskError, match="初查后"):
                await attempt
            assert not cache
        assert s.controls.tap.await_args.kwargs == {"deliberate": True, "settle": 1.25}
    assert s.controls.tap.await_count == int(case != "final")
    s.controls.button.assert_not_awaited()
    s.book.reserve_item.assert_not_called()


@pytest.mark.parametrize(
    "case,reads",
    [("normal", 1), ("one", 2), ("two", 3), ("missing", 3), ("alert", 1), ("slider", 2)],
)
async def test_detail_return_waits_for_labels_without_extra_clicks(monkeypatch, case, reads):
    s = scan_session(())
    samples = []
    for i in range(3):
        pair = warehouse_pair()
        if case == "alert":
            pair[1].hits.append(hit("网络异常", 0.5, 0.5))
        if case == "missing" or case == "one" and i == 0 or case == "two" and i < 2:
            pair[i % 2].hits.pop(i % 2)
        samples.append(([1, 2], pair, False))
    read = AsyncMock(side_effect=samples)
    wait = AsyncMock()
    monkeypatch.setattr(wh, "_scan_pair", read)
    monkeypatch.setattr(wh.asyncio, "sleep", wait)
    monkeypatch.setattr(wh, "thumb", lambda f, **kwargs: (7 + 3 * f if case == "slider" else 7, 54))
    monkeypatch.setattr(wh, "_picture", lambda *_: stock_grid(0))
    action = wh._page(s, scan=True, after_detail=True)
    if case in ("missing", "alert", "slider"):
        with pytest.raises(TaskError, match="复读耗尽|异常提示|滚动位置"):
            await action
    else:
        assert (await action).marker == (7, 54)
    assert read.await_count == reads
    assert wait.await_count == (0 if case == "slider" else reads - 1)
    assert all(call.args == (0.6,) for call in wait.await_args_list)
    if wait.await_count:
        assert s.report.call_args_list[0].kwargs["warehouse_labels"][0]["missing"] == ["藏品仓库"]
    s.controls.tap.assert_not_awaited()
    s.book.reserve_item.assert_not_called()


def test_empty_overlap_requires_two_aligned_borders_and_scrollbar():
    np = pytest.importorskip("numpy")
    pytest.importorskip("cv2")
    grid = np.full((600, 282, 3), 10, np.uint8)
    for i in range(20):
        y = round(i * wh.PITCH)
        grid[y : y + 2] = 30
    layout = (grid[:281],) * 2
    window = grid[120:401]
    good = wh.Page(None, (25, 73), (window, window))
    joined = wh._empty_overlap(layout, good)
    assert len(joined) == 2 and all(np.array_equal(g, grid[:401]) for g in joined)
    # A mild brightness change and one pixel of compression jitter can
    # otherwise suppress the normalized image peak in the empty tail.
    shifted = grid[121:402] + 5
    assert wh._empty_overlap(layout, wh.Page(None, (25, 73), (window, shifted)))
    conflict = window.copy()
    conflict[100:150, 40:180] = 200
    assert not wh._empty_overlap(layout, wh.Page(None, (25, 73), (conflict, conflict)))
    assert not wh._empty_overlap(layout, wh.Page(None, (35, 83), (window, window)))
    for marker, other in [
        ((25, 73), grid[123:404]),
        ((35, 83), window),
        ((25, 73), np.zeros_like(window)),
    ]:
        assert not wh._empty_overlap(layout, wh.Page(None, marker, (window, other)))


@pytest.mark.parametrize("case", ["same", "corner", "disjoint", "phase", "marker"])
def test_last_page_mixed_overlap_checks_both_empty_columns_and_artwork(case):
    np = pytest.importorskip("numpy")
    pytest.importorskip("cv2")
    grid = np.full((1692, 282, 3), 9, np.uint8)
    for i in range(60):
        y = round(i * wh.PITCH)
        grid[y : y + 2] = 32
    grid[1496:1600, :84] = (32, 24, 125)
    other = grid.copy()
    marker = (226, 273)
    if case == "disjoint":
        grid[1496:1600, :150] = 125
        other[1496:1600, 140:] = 125
    elif case == "marker":
        marker = (214, 261)
    layout = (grid[:1603], other[:1603])
    windows = (grid[1411:].copy(), other[1411:].copy())
    if case == "corner":
        for w in windows:
            w[85:93, 5:80] = 9
    elif case == "phase":
        windows[1][:, 85:] = np.roll(windows[1][:, 85:], 4, axis=0)
    joined = wh._empty_overlap(layout, wh.Page(None, marker, windows))
    if case == "same":
        assert len(joined) == 2 and all(np.array_equal(g, grid) for g in joined)
    else:
        assert not joined


async def test_size_conflict_skips_one_without_opening(monkeypatch):
    s = scan_session(())
    grid = stock_grid(0)
    page = wh.Page(wh.Stock(100, 90, 80), (7, 54), (grid, grid))
    monkeypatch.setattr(wh, "candidate_tiles", lambda *_: ([(0, 0)], set()))
    monkeypatch.setattr(wh, "tile_size", Mock(side_effect=[(2, 2), (2, 3)]))
    assert await wh._first_eligible(s, page.grids, page, 700000, {}, periodic=True) is None
    s.controls.tap.assert_not_awaited()


def test_isolated_stock_zero_requires_one_closed_digit_and_no_conflict(monkeypatch):
    np = pytest.importorskip("numpy")
    pixels = np.zeros((540, 960, 3), np.uint8)
    frame = SimpleNamespace(pixels=pixels, width=960, height=540)
    vision = Mock()
    vision.text_line.return_value = ("0", 0.97)
    hits = [hit(label, x + w / 2, y + h / 2) for (x, y, w, h), label in wh.LABELS]
    hits.extend([hit("37,965,394", 0.85, 0.065), hit("27,742,916", 0.25, 0.88)])
    crops = dict(zip([box for _, box in wh.TOTALS], ["37,965,394", "：", "27,742,916"]))
    monkeypatch.setattr(wh, "read_crop", lambda f, v, box: (crops[box], 0.99))
    assert wh._totals(frame, hits, vision) is None
    pixels[98:109, 786:794] = (40, 165, 249)
    pixels[100:107, 788:792] = 0
    assert wh._totals(frame, hits, vision) == wh.Stock(37965394, 0, 27742916)
    assert wh._totals(frame, hits + [hit("9", 0.83, 0.191)], vision) is None
    vision.text_line.return_value = ("8", 0.99)
    assert wh._totals(frame, hits, vision) is None
    vision.text_line.return_value = ("0", 0.97)
    pixels[98:109, 796:801] = 180
    assert wh._totals(frame, hits, vision) is None


@pytest.mark.parametrize(
    "sell_last,free,stock", [(False, 600, 0), (True, 600, 0), (True, 599, 0), (False, 600, 52000)]
)
async def test_empty_warehouse_must_agree_with_stock_before_exit(
    monkeypatch, sell_last, free, stock
):
    s = scan_session(())
    s.controls.leave_card = AsyncMock()
    s.settings = enabled(warehouse_nonred_first=True)
    last = wh.Page(wh.Stock(20052000, stock, 1000000), (7, 54), ())
    start = wh.Page(wh.Stock(20000000, 52000, 1000000), (7, 54), ()) if sell_last else last
    hall = Screen("lobby", "", venue="真珠场", assets=start.totals.assets)
    final = Screen("lobby", "", venue="真珠场", assets=last.totals.assets)
    s.lobby = AsyncMock(return_value=(final, []))
    inventories = [((stock_grid(free),) * 2, last)]
    if sell_last:
        inventories.insert(0, ((stock_grid(594),) * 2, start))
    monkeypatch.setattr(wh, "_page", AsyncMock(return_value=start))
    monkeypatch.setattr(wh, "_inventory", AsyncMock(side_effect=inventories))
    monkeypatch.setattr(
        wh, "_first_eligible", AsyncMock(return_value=clipped(start, ("鲸歌", 52000)))
    )
    monkeypatch.setattr(wh, "_sell", AsyncMock(return_value=last))
    if free != 600 or stock:
        with pytest.raises(TaskError, match="空仓格数不符"):
            await wh.ensure_space(s, 1, hall, [])
        s.book.close_item.assert_not_called()
        s.lobby.assert_not_awaited()
    else:
        assert await wh.ensure_space(s, 1, hall, []) == (final, [])
        assert s.book.close_item.call_count == int(sell_last)
        s.lobby.assert_awaited_once_with(venue="真珠场", assets=20052000, warehouse_return=True)
    assert wh._first_eligible.await_count == wh._sell.await_count == int(sell_last)


async def test_opening_cleanup_nonred_before_red_with_independent_receipts(tmp_path, monkeypatch):
    s = scan_session(())
    s.controls.leave_card = AsyncMock()
    s.book = book(tmp_path)
    s.book.begin()
    s.settings = enabled(warehouse_nonred_first=True, red_sell_below=700000)
    pages = [
        wh.Page(wh.Stock(20000000 + n * 52000, 3000000 - n * 52000, 1000000), (7, 54), ())
        for n in range(3)
    ]
    hall = Screen("lobby", "", venue="真珠场", assets=pages[0].totals.assets)
    final = Screen("lobby", "", venue="真珠场", assets=pages[-1].totals.assets)
    s.lobby = AsyncMock(return_value=(final, []))
    monkeypatch.setattr(
        wh,
        "_page",
        AsyncMock(side_effect=[pages[0], pages[0], pages[1], pages[1], pages[2], pages[2]]),
    )
    monkeypatch.setattr(
        wh,
        "_inventory",
        AsyncMock(
            side_effect=[((stock_grid(200 + n * 6),) * 2, page) for n, page in enumerate(pages)]
        ),
    )
    first, second = ("普通藏品", 52000), ("鲸歌", 52000)
    monkeypatch.setattr(
        wh,
        "_first_eligible",
        AsyncMock(side_effect=[clipped(pages[0], first), None, clipped(pages[1], second), None]),
    )
    monkeypatch.setattr(wh, "_inspect_card", AsyncMock(side_effect=[(first, []), (second, [])]))
    monkeypatch.setattr(
        wh, "_capture", AsyncMock(side_effect=[([], whale_receipt()), ([], warehouse_pair())] * 2)
    )
    assert await wh.ensure_space(s, 1, hall, []) == (final, [])
    assert wh._inventory.await_args_list[0].kwargs["periodic"]
    assert [c.kwargs["nonred"] for c in wh._first_eligible.await_args_list] == [
        True,
        True,
        False,
        False,
    ]
    assert [c.kwargs["nonred"] for c in wh._inspect_card.await_args_list] == [True, False]
    assert [c.args[2] for c in s.controls.button.await_args_list] == ["藏品仓库", "出售", "出售"]
    assert s.warehouse_credit == 104000
    assert account_analysis(s.book.path, "account", 0, time.time())["pending"] is None


async def test_fast_return_only_moves_up_to_verified_top(monkeypatch):
    s = scan_session(())
    s.game.scroll = AsyncMock()
    s.controls.leave_card = AsyncMock()
    start = wh.Page(None, (48, 95), ())
    near = wh.Page(None, (20, 67), ())
    top = wh.Page(None, (7, 54), ())
    monkeypatch.setattr(wh, "_page", AsyncMock(side_effect=[near, top]))
    assert await wh._top(s, start) == top
    assert [c.args[0] for c in s.game.scroll.await_args_list] == [-1440, -960]
    assert [c.kwargs["scroll_marker"] for c in wh._page.await_args_list] == [
        start.marker,
        near.marker,
    ]
    s.controls.tap.assert_not_awaited()


async def test_full_trigger_sells_thirty_even_when_first_sale_meets_reserve(tmp_path, monkeypatch):
    ledger = book(tmp_path)
    ledger.begin()
    pages = [
        wh.Page(wh.Stock(20_000_000 + n * 52000, 3_000_000 - n * 52000, 1_000_000), (7, 54), ())
        for n in range(31)
    ]
    entry = Screen("lobby", "", venue="真珠场", assets=pages[0].totals.assets)
    final = Screen("lobby", "", venue="真珠场", assets=pages[-1].totals.assets)
    session = SimpleNamespace(
        settings=enabled(warehouse_min_free=1),
        book=ledger,
        controls=AsyncMock(),
        game=SimpleNamespace(),
        lobby=AsyncMock(return_value=(final, [])),
        report=Mock(),
    )
    detail = ("鲸歌", 52000)
    monkeypatch.setattr(wh, "_page", AsyncMock(side_effect=[pages[0], *pages, pages[-1]]))
    monkeypatch.setattr(
        wh,
        "_inventory",
        AsyncMock(side_effect=[((stock_grid(n * 6),) * 2, page) for n, page in enumerate(pages)]),
    )
    monkeypatch.setattr(
        wh,
        "_first_eligible",
        AsyncMock(side_effect=[clipped(p, detail) for p in pages[:-1]] + [None]),
    )
    monkeypatch.setattr(wh, "_inspect_card", AsyncMock(return_value=(detail, [])))
    frames = [([], whale_receipt()), ([], warehouse_pair())] * 30
    monkeypatch.setattr(wh, "_capture", AsyncMock(side_effect=frames))
    assert await wh.ensure_space(session, 1, entry, []) == (final, [])
    assert wh._inspect_card.await_count == 30
    assert wh._inventory.await_count == 31
    assert all(c.kwargs["periodic"] for c in wh._inventory.await_args_list[1:])
    assert [c.args[2] for c in session.controls.button.await_args_list] == ["藏品仓库"] + [
        "出售"
    ] * 30
    summary = account_analysis(ledger.path, "account", 0, time.time())
    assert summary["pending"] is None
    assert summary["warehouse_sales"]["count"] == 30
    assert summary["warehouse_sales"]["credit"] == 30 * 52000 == session.warehouse_credit


async def test_disputed_tile_reported_and_blank_pair_never_authorizes_exit(monkeypatch):
    np = pytest.importorskip("numpy")
    from tests.test_auction_items import board

    s = scan_session(())
    a, b = board(), board()
    b[85:112, 30:54] = 10
    page = wh.Page(wh.Stock(100, 90, 80), (7, 54), (a, b))
    inspect = AsyncMock(return_value=(page, None))
    monkeypatch.setattr(wh, "_inspect_group", inspect)
    assert await wh._first_eligible(s, (a, b), page, 700000, {}, periodic=True) is None
    assert set(inspect.await_args.args[3]) == {(1, 1)}
    assert s.report.call_args_list[0].kwargs["warehouse_disputed"] == [(1, 3)]
    with pytest.raises(TaskError, match="空白或无效"):
        await wh._first_eligible(s, (np.zeros_like(a),) * 2, page, 700000, {}, periodic=True)
    s.controls.tap.assert_not_awaited()
    s.book.reserve_item.assert_not_called()


@pytest.mark.parametrize("case", ["edge", "faint", "empty", "top", "unmatched", "fragment"])
async def test_sparse_view_only_scrolls_up_until_independently_located(monkeypatch, case):
    np = pytest.importorskip("numpy")
    s = scan_session(())
    sparse = np.full((281, 282, 3), 12, np.uint8)
    if case == "faint":
        sparse[22:27, 145:186] = 100
    elif case != "empty":
        sparse[:7, 142:198] = 165
    if case == "edge":
        sparse[-8:] = 165
    totals = wh.Stock(110, 100, 90)
    low = wh.Page(totals, (7, 54) if case == "top" else (207, 255), (sparse, sparse))
    grid = np.random.default_rng(42).integers(0, 180, (1692, 282, 3), dtype=np.uint8)
    if case == "fragment":
        # One clipped bright 5-column item after a sale, with two plausible positions.
        sparse[:109, :141] = (91, 20, 157)
        grid[240:521] = grid[720:1001] = sparse
        assert not wh._sparse(low) and wh._position((grid, grid), low) is None
    target = wh.Page(totals, (188, 236), (grid[1160:1441],) * 2)
    scroll = AsyncMock(return_value=target)
    monkeypatch.setattr(wh, "_scroll", scroll)
    monkeypatch.setattr(wh, "_page", AsyncMock(return_value=low if case == "unmatched" else target))
    detail = ("普通红品", 30000)
    inspect = AsyncMock(return_value=(detail, []))
    monkeypatch.setattr(wh, "_inspect_card", inspect)
    action = wh._inspect_group(s, (grid, grid), low, {(1, 43): ((1, 1), ())}, {}, totals, 700000)
    if case in ("top", "unmatched"):
        with pytest.raises(TaskError, match="定位|打开详情前仓库资产或位置变化"):
            await action
        inspect.assert_not_awaited()
    else:
        assert await action == (target, wh.Selection((1, 43), (1, 1), detail, target, 1160))
        assert inspect.await_args.args[1] == wh._point((1, 43), 1160)
    assert [c.args[-1] for c in scroll.await_args_list] == ([] if case == "top" else [-1])
    s.controls.tap.assert_not_awaited()
    s.book.reserve_item.assert_not_called()


@pytest.mark.parametrize("case", ["ok", "changed", "notice", "tight", "unsafe"])
async def test_unlocated_stock_only_ends_demand_relief_on_verified_home(monkeypatch, case):
    s = scan_session(())
    s.controls.leave_card = AsyncMock()
    s.settings = enabled(warehouse_on_demand=True, warehouse_min_free=40)
    s.storage_notice = case == "notice"
    hall = Screen("lobby", "", venue="真珠场", assets=5_428_295)
    page = wh.Page(wh.Stock(hall.assets, 19_527_156, 59_571_537), (7, 54), ())
    s.lobby = AsyncMock(return_value=(hall, []))
    changed = TaskError("auction_unconfirmed", "三项资产发生变化")
    checks = AsyncMock(side_effect=[page, page, changed if case == "changed" else page])
    monkeypatch.setattr(wh, "_page", checks)
    layout = (stock_grid(39 if case == "tight" else 260),) * 2
    monkeypatch.setattr(wh, "_inventory", AsyncMock(return_value=(layout, page)))
    failure = wh._UnsafeScan if case == "unsafe" else wh._UnlocatedStock
    monkeypatch.setattr(
        wh, "_first_eligible", AsyncMock(side_effect=failure("auction_unconfirmed", "未能定位"))
    )
    work = wh.ensure_space(s, 1, hall, [])
    if case in ("ok", "notice"):
        assert await work == (hall, [])
        checks.assert_awaited_with(s, page.totals, totals_only=True)
        s.lobby.assert_awaited_once_with(venue=None, assets=hall.assets, warehouse_return=True)
    else:
        with pytest.raises(TaskError, match="发生变化" if case == "changed" else "未能定位"):
            await work
        s.lobby.assert_not_awaited()
    s.book.reserve_item.assert_not_called()
    assert [c.args[2] for c in s.controls.button.await_args_list] == ["藏品仓库"]


@pytest.mark.parametrize(
    "case",
    [
        "ok",
        "crop",
        "single",
        "changed",
        "one_frame",
        "zero",
        "cancel",
        "sale",
        "wrong_title",
        "no_close",
        "after_sort",
        "repeat",
        "balance",
        "offline",
    ],
)
async def test_entry_reward_only_before_organize_and_once(monkeypatch, case):
    s = scan_session((11, 12, 13, 14))
    s.game.vision = None

    def rewards():
        return [
            hit("获得物品", 0.5, 0.435),
            hit("点击空白区域关闭", 0.5, 0.887),
            hit("06" if case == "crop" else "72", 0.484, 0.58),
            hit("18235", 0.538, 0.58),
            hit("背景", 0.1, 0.1),
        ]

    first, second = rewards(), rewards()
    if case == "single":
        first[2:4] = [hit("59440", 0.507, 0.58)]
    if case in ("changed", "zero"):
        second[2] = hit("71" if case == "changed" else "0", 0.484, 0.58)
    if case == "one_frame":
        second = warehouse_pair()[0].hits
    if case in ("cancel", "sale", "offline"):
        second.append(
            hit({"cancel": "取消", "sale": "交易出售", "offline": "网络断开"}[case], 0.6, 0.65)
        )
    if case == "wrong_title":
        second[0] = hit("获得物品", 0.7, 0.1)
    if case == "no_close":
        second.pop(1)
    home = [sample.hits for sample in warehouse_pair()]
    s.game.texts = AsyncMock(
        side_effect=[first, second, *(home if case != "repeat" else [first, second])]
    )
    monkeypatch.setattr(wh, "_picture", lambda *_: stock_grid(0))
    monkeypatch.setattr(wh, "thumb", lambda *a, **kw: (7, 54))
    monkeypatch.setattr(
        wh, "read_crop", lambda *a, **kw: ("一键整理", 1) if kw.get("canonical") else ("62", 0.95)
    )
    totals = wh.Stock(101 if case == "balance" else 100, 90, 80)
    monkeypatch.setattr(wh, "_totals", lambda *_: totals)
    action = wh._page(
        s, scan=True, check_organize=True, entry_assets=None if case == "after_sort" else 100
    )
    if case in ("ok", "crop"):
        assert (await action).totals == totals
        assert str([62 if case == "crop" else 72, 18235]) in s.report.call_args.args[0]
    else:
        with pytest.raises(wh._UnsafeScan):
            await action
    if case in ("ok", "crop", "repeat", "balance"):
        s.controls.tap.assert_awaited_once_with(0.5, 0.88, deliberate=True, settle=1.25)
    else:
        s.controls.tap.assert_not_awaited()
    s.controls.button.assert_not_awaited()
    s.book.reserve_item.assert_not_called()


@pytest.mark.parametrize("case", ["sorted", "one_frame", "dim_item", "gap", "empty", "notice"])
async def test_inventory_stops_only_at_verified_empty_tail(monkeypatch, case):
    np = pytest.importorskip("numpy")
    grid = np.full((1692, 282, 3), 10, np.uint8)
    for i in range(60):
        y = round(i * wh.PITCH)
        grid[y : y + 2] = 30
    if case != "empty":
        grid[5:50, 6:53] = (23, 30, 159)
    else:
        grid[5:50, 6:53] = 21
    window = grid[120:401].copy()
    other = window.copy()
    if case == "one_frame":
        other[220:241, 5:24] = 82
    if case == "dim_item":
        window[220:241, 5:24] = other[220:241, 5:24] = 71
    top = wh.Page(None, (7, 54), (grid[:281],) * 2)
    page = wh.Page(None, (25, 73), (window, other))
    s = scan_session(())
    s.settings = enabled(warehouse_min_free=40, warehouse_on_demand=case == "notice")
    s.storage_notice = case == "notice"
    scroll = AsyncMock(side_effect=[page, RuntimeError("扫描下一页")])
    monkeypatch.setattr(wh, "_scroll", scroll)
    action = wh._inventory(s, top, periodic=True, min_rows=21 if case == "gap" else 0)
    if case == "sorted":
        layout, last = await action
        assert last is page and len(layout[0]) == 401
        assert wh.space_range(layout) == (136, 136)
        assert scroll.await_count == 1
        assert "整屏双帧为空" in s.report.call_args.args[0]
        assert all("纹理不足" not in c.args[0] for c in s.report.call_args_list)
    else:
        with pytest.raises(RuntimeError, match="扫描下一页"):
            await action
    s.controls.tap.assert_not_awaited()
    s.book.reserve_item.assert_not_called()


async def test_extra_empty_rows_cannot_close_a_sale(monkeypatch):
    s = scan_session(())
    s.controls.leave_card = AsyncMock()
    s.settings = enabled(warehouse_nonred_first=True)
    before = wh.Page(wh.Stock(20000000, 152000, 1000000), (7, 54), ())
    after = wh.Page(wh.Stock(20052000, 100000, 1000000), (7, 54), ())
    grid = stock_grid(550)
    entry = Screen("lobby", "", venue="真珠场", assets=before.totals.assets)
    monkeypatch.setattr(wh, "_page", AsyncMock(return_value=before))
    monkeypatch.setattr(
        wh,
        "_inventory",
        AsyncMock(side_effect=[((grid[:401],) * 2, before), ((grid[:521],) * 2, after)]),
    )
    monkeypatch.setattr(
        wh, "_first_eligible", AsyncMock(return_value=clipped(before, ("鲸歌", 52000)))
    )
    monkeypatch.setattr(wh, "_sell", AsyncMock(return_value=after))
    with pytest.raises(TaskError, match="空位增加"):
        await wh.ensure_space(s, 1, entry, [])
    assert wh._inventory.await_args.kwargs["min_rows"] == 14
    assert any("已点击一键整理" in c.args[0] for c in s.report.call_args_list)
    wh._sell.assert_awaited_once()
    s.book.close_item.assert_not_called()


@pytest.mark.parametrize(
    "wide,tight,ok",
    [
        (("9,615,019 ", 0.88669), ("9,615,019 ", 0.95643), True),
        (("9,615,019", 0.88), ("9,615,019", 0.88), False),
        (("9,615,019", 0.88), ("9,615,010", 0.99), False),
        (("9,615,010", 0.88), None, False),
        (("9,615,019", 0.96), None, True),
    ],
)
def test_stock_crop_only_retries_agreeing_digits(monkeypatch, wide, tight, ok):
    hits = [hit(label, x + w / 2, y + h / 2) for (x, y, w, h), label in wh.LABELS]
    values = ("28,666,679", "9,615,019", "27,742,916")
    for ((x, y, w, h), _), value in zip(wh.TOTALS, values):
        hits.append(hit(value, x + w / 2, y + h / 2))
    reads = {box: (value, 0.99) for (_, box), value in zip(wh.TOTALS, values)}
    reads[wh.TOTALS[1][1]] = wide
    narrow = (778, 94, 877, 114)
    if tight:
        reads[narrow] = tight
    crop = Mock(side_effect=lambda f, v, box: reads[box])
    monkeypatch.setattr(wh, "read_crop", crop)
    assert wh._totals(None, hits, None) == (wh.Stock(28666679, 9615019, 27742916) if ok else None)
    assert crop.call_args_list.count(call(None, None, narrow)) == int(tight is not None)


@pytest.mark.parametrize("change", ["none", "other", "shift", "one_frame", "partial", "zero"])
def test_in_place_requires_same_view_and_exact_vacated_tile(change):
    np = pytest.importorskip("numpy")
    pytest.importorskip("cv2")
    grid = np.full((760, 282, 3), 10, np.uint8)
    grid[284:365, 58:83] = (30, 20, 155)
    grid[290:316, 117:140] = (50, 40, 178)
    offset = 240
    view = grid[offset : offset + 281].copy()
    before = wh.Page(wh.Stock(100, 200, 80), (44, 91), (view, view))
    choice = wh.Selection((2, 10), (1, 3), ("细颈莲纹瓶", 101860), before, offset)
    a, b = view.copy(), view.copy()
    a[44:125, 58:83] = 10
    if change != "one_frame":
        b[44:125, 58:83] = 10
    if change == "other":
        b[50:76, 117:140] = 10
    if change == "partial":
        a[50:66, 58:83] = 152
    after = wh.Page(
        wh.Stock(120, 0 if change == "zero" else 180, 80),
        (47, 94) if change == "shift" else (45, 92),
        (a, b),
    )
    result = wh._sold_in_place((grid, grid), choice, after)
    if change != "none":
        assert result is None
        return
    assert wh.space_range(result)[0] == wh.space_range((grid, grid))[0] + 3
    assert grid[300, 68, 2] == 155 and all(g[300, 68, 2] == 10 for g in result)
    assert all(g[300, 121, 2] == 178 for g in result)


@pytest.mark.parametrize("reordered", [False, True])
async def test_two_sales_scan_once_unless_slots_move(tmp_path, monkeypatch, reordered):
    from tests.test_auction_items import board

    pytest.importorskip("cv2")
    s = scan_session(())
    s.controls.leave_card = AsyncMock()
    s.settings = enabled(warehouse_clean_every=20)
    s.book = book(tmp_path)
    s.book.begin()
    grid = board()
    grid[145:190, 120:166] = 240  # stable non-red landmark
    second = grid.copy()
    second[85:112, 30:54] = 10
    if reordered:
        second[145:190, 120:166] = 11
        second[175:220, 170:220] = 240
    last = second.copy()
    last[30:54, 30:54] = 10
    pages = [
        wh.Page(wh.Stock(20000000 + n * 52000, 3000000 - n * 52000, 1000000), (7, 54), (g, g))
        for n, g in enumerate((grid, second, last))
    ]
    hall = Screen("lobby", "", venue="真珠场", assets=pages[0].totals.assets)
    final = Screen("lobby", "", venue="真珠场", assets=pages[-1].totals.assets)
    s.lobby = AsyncMock(return_value=(final, []))
    monkeypatch.setattr(wh, "_inventory", AsyncMock(side_effect=[(p.grids, p) for p in pages[:2]]))
    monkeypatch.setattr(
        wh,
        "_page",
        AsyncMock(
            side_effect=[pages[0], pages[0], pages[0], pages[1], pages[1], pages[2], pages[2]]
        ),
    )
    monkeypatch.setattr(wh, "_scroll", AsyncMock(side_effect=AssertionError("不应滚动")))
    monkeypatch.setattr(wh, "_inspect_card", AsyncMock(return_value=(("普通红品", 52000), [])))
    monkeypatch.setattr(
        wh, "_capture", AsyncMock(side_effect=[([], whale_receipt()), ([], warehouse_pair())] * 2)
    )
    assert await wh.ensure_space(s, 20, hall, [], periodic=True) == (final, [])
    assert wh._inventory.await_count == 1 + reordered
    assert [c.args[2] for c in s.controls.button.await_args_list] == ["藏品仓库", "出售", "出售"]
    assert [c.args[1] for c in wh._inspect_card.await_args_list if len(c.args) > 1] == [
        wh._point((1, 3), 0),
        wh._point((1, 1), 0),
    ]
    report = account_analysis(s.book.path, "account", 0, time.time())
    assert report["pending"] is None and report["warehouse_sales"]["credit"] == 104000
    assert (
        sum(bool(c.kwargs.get("warehouse_freed_in_place")) for c in s.report.call_args_list)
        == 2 - reordered
    )


def test_empty_first_view_after_sale_goes_back_to_inventory():
    np = pytest.importorskip("numpy")
    pytest.importorskip("cv2")
    grid = np.full((560, 282, 3), 10, np.uint8)
    grid[30:54, 30:54] = (37, 25, 143)
    grid[350:420, 125:197] = (37, 25, 143)
    before = wh.Page(wh.Stock(100, 200, 80), (7, 54), (grid[:281],) * 2)
    sold = wh.Selection((1, 1), (1, 1), ("普通", 20), before, 0)
    empty = np.full_like(grid[:281], 10)
    after = wh.Page(wh.Stock(120, 180, 80), before.marker, (empty,) * 2)
    assert wh._sold_in_place((grid, grid), sold, after) is None


@pytest.mark.parametrize("case", ["dark", "empty", "unchanged", "partial", "neighbour"])
def test_dark_item_must_disappear_across_cell_interiors(case):
    np = pytest.importorskip("numpy")
    pytest.importorskip("cv2")
    grid = np.full((560, 282, 3), 10, np.uint8)
    grid[30:110, 30:110] = (35, 20, 147)
    grid[62:78, 62:70] = 50
    if case == "empty":
        grid[62:78, 62:78] = 10
    if case == "unchanged":
        grid[62:78, 62:70] = 24
    view = grid[:281]
    before = wh.Page(wh.Stock(100, 200, 80), (44, 91), (view, view))
    choice = wh.Selection((1, 1), (3, 3), ("普通", 20), before, 0)
    a = np.full_like(view, 10)
    b = a.copy()
    if case == "partial":
        b[62:78, 62:78] = 100
    if case == "neighbour":
        b[121:142, 121:142] = 120
    after = wh.Page(wh.Stock(120, 180, 80), before.marker, (a, b))
    result = wh._sold_in_place((grid, grid), choice, after)
    if case == "dark":
        assert wh.space_range(result)[0] == wh.space_range((grid, grid))[0] + 9
    else:
        assert result is None


@pytest.mark.parametrize("case", ["current", "scan", "input", "newer", "conflict"])
async def test_reuse_only_latest_verified_warehouse_pair(monkeypatch, case):
    s = scan_session(())
    grid = stock_grid(600)
    totals = wh.Stock(110, 100, 90)
    s.controls.last_sample = Sample(13 if case == "newer" else 12, 2, "b", [])
    if case == "input":
        s.controls.last_input = 12
    current = wh.Page(totals, (7, 54), (grid[:281],) * 2, (11, 12))
    page = (
        wh.Page(None, current.marker, current.grids, current.counters)
        if case == "scan"
        else current
    )
    read = AsyncMock(return_value=current)
    inspect = AsyncMock(return_value=(("普通", 80000), []))
    monkeypatch.setattr(wh, "_page", read)
    monkeypatch.setattr(wh, "_inspect_card", inspect)
    monkeypatch.setattr(wh, "_position", lambda *_: 0)
    expected = wh.Stock(109, 101, 90) if case == "conflict" else totals
    action = wh._inspect_group(s, (grid, grid), page, {(1, 3): ((1, 1), ())}, {}, expected, 700000)
    if case == "conflict":
        with pytest.raises(TaskError, match="打开详情前"):
            await action
        inspect.assert_not_awaited()
        return
    _, choice = await action
    assert choice.before is current
    assert read.await_count == int(case != "current")
    inspect.assert_awaited_once()


async def test_same_area_full_tile_before_clipped_tile(monkeypatch):
    s = scan_session(())
    grid = stock_grid(600)
    grid[115:195, 88:109] = (30, 20, 155)
    grid[256:335, 59:80] = (30, 20, 155)
    page = wh.Page(wh.Stock(100, 200, 80), (7, 54), (grid[:281],) * 2)
    monkeypatch.setattr(wh, "_position", lambda *_: 0)
    monkeypatch.setattr(wh, "_page", AsyncMock(return_value=page))
    monkeypatch.setattr(wh, "_inspect_card", AsyncMock(return_value=(("普通", 20), [])))
    pending = {(2, 9): ((1, 3), ()), (3, 4): ((1, 3), ())}
    _, choice = await wh._inspect_group(s, (grid, grid), page, pending, {}, page.totals, 700000)
    assert choice.origin == (3, 4) and set(pending) == {(2, 9)}
    wh._inspect_card.assert_awaited_once()


def test_on_demand_requires_warehouse_and_replaces_periodic_cleaning():
    with pytest.raises(ValueError):
        AuctionConfig(mode="red", red_policy="keep_all", warehouse_clean_at_end=True)
    with pytest.raises(ValueError):
        enabled(warehouse_on_demand=True, warehouse_clean_at_end=True)
    with pytest.raises(ValueError):
        enabled(warehouse_clean_at_end=1)
    assert not enabled().warehouse_clean_at_end
    with pytest.raises(ValueError):
        AuctionConfig(mode="red", red_policy="keep_all", warehouse_on_demand=True)
    with pytest.raises(ValueError):
        enabled(warehouse_on_demand=True, warehouse_clean_every=20)
    assert not enabled().warehouse_cash_goal(1)
    assert enabled(warehouse_on_demand=True).warehouse_cash_goal(5_999_999) == 6_500_000
    assert enabled(warehouse_on_demand=True).warehouse_cash_goal(6_000_000) == 0
    coral = enabled(warehouse_on_demand=True, venue="珊瑚场")
    assert coral.warehouse_cash_goal(1_199_999) == 1_500_000
    assert coral.warehouse_cash_goal(1_200_000) == 0


async def test_on_demand_no_trigger_does_not_even_open_warehouse():
    s = scan_session(())
    s.settings = enabled(warehouse_on_demand=True, warehouse_nonred_first=True)
    hall = Screen("lobby", "", venue="真珠场", assets=6_000_000)
    assert await wh.ensure_space(s, 1, hall, []) == (hall, [])
    s.controls.button.assert_not_awaited()


@pytest.mark.parametrize("first_nonred", [False, True])
async def test_cash_recovery_uses_both_qualities_once_with_stricter_limit(
    tmp_path, monkeypatch, first_nonred
):
    s = scan_session(())
    s.controls.leave_card = AsyncMock()
    s.settings = enabled(
        warehouse_on_demand=True,
        warehouse_nonred_first=first_nonred,
        red_sell_below=600_000,
        protect_red_min=400_000,
    )
    s.book = book(tmp_path)
    s.book.begin()
    entry = Screen("lobby", "", venue="珊瑚场", assets=4_818_594)
    final = Screen("lobby", "", venue="珊瑚场", assets=4_870_594)
    before = wh.Page(wh.Stock(entry.assets, 2_000_000, 1_000_000), (7, 54), ())
    after = wh.Page(wh.Stock(final.assets, 1_948_000, 1_000_000), (7, 54), ())
    s.lobby = AsyncMock(return_value=(final, []))
    monkeypatch.setattr(wh, "_page", AsyncMock(side_effect=[before] * 3 + [after] * 2))
    monkeypatch.setattr(wh, "_inventory", AsyncMock(return_value=((stock_grid(200),) * 2, before)))
    monkeypatch.setattr(wh, "_sold_in_place", Mock(return_value=(stock_grid(206),) * 2))
    detail = ("鲸歌", 52_000)
    choices = AsyncMock(side_effect=[None, clipped(before, detail), None])
    monkeypatch.setattr(wh, "_first_eligible", choices)
    monkeypatch.setattr(wh, "_inspect_card", AsyncMock(return_value=(detail, [])))
    monkeypatch.setattr(
        wh, "_capture", AsyncMock(side_effect=[([], whale_receipt()), ([], warehouse_pair())])
    )
    assert await wh.ensure_space(s, 1, entry, []) == (final, [])
    assert [c.kwargs["nonred"] for c in choices.await_args_list] == [
        first_nonred,
        not first_nonred,
        not first_nonred,
    ]
    assert all(c.args[3] == 400_000 for c in choices.await_args_list)
    assert [c.args[2] for c in s.controls.button.await_args_list] == ["藏品仓库", "出售"]
    assert s.warehouse_credit == 52_000


@pytest.mark.parametrize(
    "name,price",
    [
        ("普通", 400_000),
        ("普通", 500_000),
        ("普通", None),
        ("", 100),
        *((n, 100) for n in wh.PROTECTED),
    ],
)
async def test_cash_recovery_veto_before_reserving_any_sale(monkeypatch, name, price):
    s = scan_session(())
    s.settings = enabled(warehouse_on_demand=True, red_sell_below=600_000, protect_red_min=400_000)
    detail = (name, price)
    monkeypatch.setattr(wh, "_inspect_card", AsyncMock(return_value=(detail, [])))
    with pytest.raises(TaskError, match="未出售"):
        await wh._sell(s, 1, (1, 1), detail, wh.Stock(4_818_594, 2_000_000, 1_000_000))
    s.book.reserve_item.assert_not_called()
    s.controls.button.assert_not_awaited()


@pytest.mark.parametrize("cash,notice", [(True, False), (False, True), (True, True)])
async def test_demand_stops_on_first_verified_sale_meeting_goals(
    tmp_path, monkeypatch, cash, notice
):
    s = scan_session(())
    s.controls.leave_card = AsyncMock()
    s.book = book(tmp_path)
    s.book.begin()
    s.settings = enabled(venue="珊瑚场", warehouse_on_demand=True, warehouse_min_free=40)
    s.storage_notice = notice
    opening = 1_190_000 if cash else 2_000_000
    price = 320_000
    detail = ("普通红品", price)
    pages = [
        wh.Page(wh.Stock(opening + n * price, 3000000 - n * price, 1000000), (7, 54), ())
        for n in range(2)
    ]
    hall = Screen("lobby", "", venue="珊瑚场", assets=opening)
    final = Screen("lobby", "", venue="珊瑚场", assets=opening + price)
    s.lobby = AsyncMock(return_value=(final, []))
    monkeypatch.setattr(wh, "_page", AsyncMock(side_effect=[pages[0], pages[0], pages[1]]))
    monkeypatch.setattr(
        wh, "_inventory", AsyncMock(return_value=((stock_grid(234),) * 2, pages[0]))
    )
    monkeypatch.setattr(wh, "_first_eligible", AsyncMock(side_effect=[clipped(pages[0], detail)]))
    monkeypatch.setattr(wh, "_inspect_card", AsyncMock(return_value=(detail, [])))
    monkeypatch.setattr(wh, "_sold_in_place", Mock(return_value=(stock_grid(240),) * 2))
    receipt = whale_receipt()
    for sample in receipt:
        sample.hits[2] = hit(str(price), 0.5076, 0.5819, 0.99852)
    monkeypatch.setattr(
        wh, "_capture", AsyncMock(side_effect=[([], receipt), ([], warehouse_pair())])
    )
    assert await wh.ensure_space(s, 2, hall, []) == (final, [])
    wh._first_eligible.assert_awaited_once()
    assert [c.args[2] for c in s.controls.button.await_args_list] == ["藏品仓库", "出售"]
    assert s.warehouse_credit == price
    assert account_analysis(s.book.path, "account", 0, time.time())["pending"] is None
