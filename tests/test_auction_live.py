"""CN layout regressions from supervised play. No account images or names."""

import json
import time
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call

import pytest

from cloud_nte.game.common.visual import GameFrame, TextHit, pixel_roi
from cloud_nte.game.inspection.actions import dispatch
from cloud_nte.game.modules.auction import task, vision
from cloud_nte.runtime.browser import TaskError
from scripts.replay_auction import replay_trace


def hit(text, x, y, score=0.99):
    return TextHit(text, score, x, y, 0.05, 0.02)


def hall(nav="兑换入口"):
    return [
        hit("即刻落槌", 0.09, 0.06, 0.84),
        hit("展览柜收益", 0.1, 0.26),
        hit("我的信息", 0.49, 0.06),
        hit("我的资产", 0.58, 0.06),
        hit("1,200,000", 0.73, 0.06),
        hit("当前：海贝场", 0.71, 0.57),
        hit("选择会场", 0.91, 0.63),
        hit("开始匹配", 0.86, 0.92),
        hit(nav, 0.369, 0.952, 0.88),
    ]


def board(*, seconds=40, number=1, button="出价"):
    return [
        hit("我的资产", 0.77, 0.06),
        hit("1,200,000", 0.92, 0.06),
        hit(f"竞拍第{number}回合", 0.485, 0.17),
        hit(f"00:{seconds:02d}", 0.5, 0.075),
        hit("当前估价：", 0.815, 0.155),
        hit("31,000", 0.878, 0.155),
        hit("仪器", 0.21, 0.93),
        hit("放弃", 0.76, 0.93),
        hit("加倍！", 0.5, 0.88),
        hit("完整的包裹（中级藏品概率提升）", 0.5, 0.935),
        hit(button, 0.907, 0.933),
    ]


def keypad(text="可输入范围0~1,200，000", **kwargs):
    return [
        *board(**kwargs)[:6],
        board(**kwargs)[-1],
        hit("请输入你愿意出的价格", 0.685, 0.58),
        hit("推荐出价参考：150,000", 0.685, 0.61),
        hit("确认出价", 0.687, 0.885),
        hit("清空", 0.51, 0.89),
        hit(text, 0.687, 0.72, 0.92 if text.startswith("可") else 0.99),
        hit("2", 0.327, 0.535),
        hit("00", 0.327, 0.891),
        hit("0000", 0.415, 0.891),
    ]


def history_rows():
    rows = [hit("仅显示最近20条竞拍记录", 0.16, 0.89)]
    for i, (result, income) in enumerate(
        [("退出竞拍", None), ("竞拍失败", "0"), ("竞拍成功", "-350")]
    ):
        y = 0.305 + i * 0.137
        rows.extend(
            [
                hit("2026/01/02", 0.14, y - 0.015),
                hit(f"11:0{3 - i}:00", 0.14, y + 0.015),
                hit("海贝场", 0.31, y),
                hit(result, 0.45, y),
                hit("藏品总价值", 0.63, y - 0.02),
                hit("最高出价", 0.748, y - 0.02),
                hit("收益", 0.857, y - 0.02),
            ]
        )
        if income is not None:
            rows.extend(
                [
                    hit("1,650", 0.63, y + 0.014),
                    hit("2,000", 0.748, y + 0.014),
                    hit(income, 0.857, y + 0.014),
                ]
            )
    return rows


def test_lobby_is_spatial_and_cannot_mask_pending_matching_or_exchange():
    for nav in ("兑换入口", "兑换入回"):
        info = vision.classify(hall(nav))
        assert (info.phase, info.venue, info.assets) == ("lobby", "海贝场", 1_200_000)
    for idx in range(len(hall()) - 1):
        if idx != 2:
            assert vision.classify([h for i, h in enumerate(hall()) if i != idx]).phase != "lobby"
    assert vision.classify([*hall(), hit("匹配成功", 0.5, 0.5, 0.5)]).phase == "matching"
    for warning in ("兑换入口", "兑换入回", "确认兑换", "一键补全", "购买"):
        assert vision.classify([*hall(), hit(warning, 0.5, 0.5)]).phase == "blocked"
    cards = [hit("请选择一个拍卖场", 0.5, 0.85)]
    cards.extend(hit(v, x, 0.74) for v, x in zip(("海贝场", "珊瑚场", "真珠场"), (0.24, 0.5, 0.76)))
    assert vision.classify(cards).phase == "venues"


def test_storage_toast_is_not_a_sale_or_permission_to_match():
    text = "当前仓库剩余空间少于200格，请及时清理以免自动出售新藏品。"
    toast = hit(text, 0.496, 0.5)
    assert vision.classify([*hall(), toast]).phase == "storage_notice"
    for extra in ("出售", "确认出售", "一键补全", "购买"):
        assert vision.classify([*hall(), toast, hit(extra, 0.6, 0.7)]).phase == "blocked"
    for bad in (hit(text, 0.5, 0.8), hit(text, 0.5, 0.5, 0.80), hit("自动出售新藏品", 0.5, 0.5)):
        assert vision.classify([*hall(), bad]).phase == "blocked"


@pytest.mark.parametrize("fee", [0, 5000, 20000])
def test_admission_reads_only_the_quoted_fee(fee):
    dialog = [
        hit("提示", 0.5, 0.34),
        hit(f"匹配成功后将扣除入场费{fee:,}，是否继续？", 0.5, 0.5),
        hit("取消", 0.4, 0.66),
        hit("确认", 0.6, 0.66),
    ]
    screen = vision.classify([*hall(), *dialog])
    assert (screen.phase, screen.quoted_fee, screen.venue) == ("admission", fee, None)
    assert vision.classify([*hall(), *dialog[:-1]]).phase == "blocked"


def test_cn_keypad_does_not_inherit_estimate_previous_input_or_rounded_badge():
    info = vision.classify(board())
    assert (info.phase, info.lot, info.field, info.estimate) == (
        "bidding",
        "完整的包裹",
        "加倍!",
        31000,
    )
    assert vision.classify(keypad()).phase == "cleared"
    assert vision.classify(keypad("可输入范围0~120")).phase == "unknown"
    assert vision.classify(keypad("8K")).entered is None
    assert vision.classify(keypad("8,000")).entered == 8000
    expired = vision.classify(keypad("8,000", seconds=0))
    assert expired.phase == "expired" and expired.entered is None
    stale = vision.classify(keypad("8,000", number=2, button="8K"), seat_no=1)
    assert stale.phase == "waiting" and stale.entered is None and stale.displayed_bid is None
    rows = [*board(button="8K"), hit("8,050", 0.16, 0.25), hit("8,000", 0.16, 0.398)]
    assert vision.classify(rows, seat_no=2).displayed_bid == 8000
    for seat in (None, 1, 3, 0, True):
        assert vision.classify(rows, seat_no=seat).phase == "waiting"


def test_static_admission_allows_background_but_not_another_action():
    hits = modal("匹配成功后将扣除入场费20,000，是否继续？")
    hits.append(hit("UID:123", 0.05, 0.985, 0.7))
    a, b = [vision.Sample(10, t, "same", hits) for t in (1, 2)]
    assert vision.classify_pair(a, b).phase == "admission"
    assert vision.modal_only(hits)
    assert not vision.modal_only([*hits, hit("额外", 0.62, 0.45)])
    assert not vision.modal_only([*hits, hit("网络异常", 0.05, 0.05)])
    assert vision.classify_pair(a, replace(b, video_frames=9)).phase == "unknown"


def test_cross_frame_disagreements_are_not_confirmations():
    before = vision.Sample(20, 1.0, "a", board(), 2)
    after = vision.Sample(32, 1.6, "b", board(seconds=39), 2)
    assert vision.classify_pair(before, after).phase == "bidding"
    for bad in (
        replace(after, seat_no=3),
        replace(after, captured_at=float("nan")),
        replace(after, video_frames=20),
        replace(after, digest="a"),
        replace(after, hits=board(number=2)),
        replace(after, hits=board(seconds=45)),
    ):
        assert vision.classify_pair(before, bad).phase == "unknown"


def test_history_distinguishes_unsettled_zero_loss_and_rejects_partial_rows():
    hits = history_rows()
    records = vision.classify(hits).records
    assert [r.reported_income for r in records] == [None, 0, -350]
    assert records[0].highest_bid is None and records[1].highest_bid == 2000
    for bad in (
        hits[:-1],
        [*hits, hit("0", 0.857, 0.319)],
        [*hits, hits[-1]],
        [replace(h, text="11:03:00") if h.text == "11:02:00" else h for h in hits],
    ):
        assert vision.classify(bad).phase == "unknown"


def frame_with_seat(*seats):
    np = pytest.importorskip("numpy")
    pixels = np.zeros((360, 640, 3), dtype=np.uint8)
    for seat in seats:
        x, y, w, h = pixel_roi((0.082, 0.175 + (seat - 1) * 0.148, 0.086, 0.026), 640, 360)
        pixels[y : y + h, x : x + w] = (15, 125, 249)
    return GameFrame(pixels, b"frame", 640, 360, 1, video_frames=5)


def test_one_orange_seat_required():
    for seat in range(1, 5):
        assert vision.highlighted_seat(frame_with_seat(seat)) == seat
    assert vision.highlighted_seat(frame_with_seat()) is None
    assert vision.highlighted_seat(frame_with_seat(1, 2)) is None


async def test_settlement_ignores_animation_and_rechecks_a_missing_zero():
    game = SimpleNamespace(
        vision=SimpleNamespace(text_line=Mock(return_value=("奖励金获取：0", 0.98)))
    )
    frame = frame_with_seat()
    hits = [
        *board(),
        hit("竞拍结束", 0.1, 0.15),
        hit("最终成交价", 0.1, 0.45),
        hit("实际价值", 0.29, 0.45),
        hit("12,345", 0.11, 0.51),
        hit("5,678", 0.3, 0.51),
        hit("奖励金获取：", 0.48, 0.94),
    ]
    assert vision.classify(hits).sale_price is None
    hits.append(hit("退出(15s)", 0.91, 0.93))
    assert vision.classify(hits).reward is None
    screen = vision.classify(await task.read_reward_line(game, frame, hits))
    assert (screen.sale_price, screen.actual_value, screen.reward) == (12345, 5678, 0)
    other = [*hits, hit("50", 0.55, 0.94)]
    assert vision.classify(await task.read_reward_line(game, frame, other)).reward == 50
    game.vision.text_line.assert_called_once()
    game.vision.text_line.return_value = ("奖励金获取：0", 0.72)
    assert vision.classify(await task.read_reward_line(game, frame, hits)).reward is None
    pair = [vision.Sample(1, 1, "a", hits), vision.Sample(2, 2, "b", other)]
    assert vision.classify_pair(*pair).sale_price is None


def scripted_game(tmp_path, monkeypatch, *steps, seat=2, stalled=False):
    monkeypatch.setattr(task.asyncio, "sleep", AsyncMock())
    panels = iter(hits for hits in steps for _ in range(2))
    frame = frame_with_seat(seat)
    number = 0

    async def capture(fresh):
        nonlocal number
        assert fresh
        number += 10
        game.last_video = (time.monotonic(), number)
        return replace(
            frame, data=number.to_bytes(4), captured_at=time.monotonic(), video_frames=number
        )

    async def checkpoint():
        if not stalled:
            game.last_video = (time.monotonic(), game.last_video[1] + 1)

    game = SimpleNamespace(
        ctx=SimpleNamespace(emit=Mock(), log=Mock(), artifact_dir=tmp_path),
        browser=SimpleNamespace(input=SimpleNamespace(release=AsyncMock())),
        checkpoint=checkpoint,
        frame=capture,
        texts=AsyncMock(side_effect=panels),
        capture_evidence=AsyncMock(return_value="sample.png"),
        tap=AsyncMock(),
        press=AsyncMock(),
    )
    return game


def profile():
    return [
        hit("我的信息", 0.1, 0.06),
        hit("个人信息", 0.66, 0.35),
        hit("总竞拍局数", 0.64, 0.43),
        hit("竞拍历史", 0.87, 0.88),
        hit("1,200,000", 0.9, 0.65),
    ]


async def test_history_route_has_no_match_or_extra_escape_on_partial_return(tmp_path, monkeypatch):
    game = scripted_game(
        tmp_path, monkeypatch, hall(), profile(), history_rows(), profile(), [], hall("兑换入回")
    )
    result = await dispatch(game, {"name": "auction_history", "save_trace": True})
    assert result["lobby_restored"] and not result["submitted"] and result["matches"] == 0
    assert result["observation"] == replay_trace(tmp_path / result["trace"])
    assert game.tap.await_args_list == [
        call(0.49, 0.06),
        call(0.87, 0.88, hover_settle=0.32, press_ms=160, settle=1.2),
    ]
    assert [a.args for a in game.press.await_args_list] == [("Escape",), ("Escape",)]


async def test_history_never_retries_after_different_venue(tmp_path, monkeypatch):
    changed = [replace(h, text="当前：真珠场") if h.text.startswith("当前") else h for h in hall()]
    game = scripted_game(
        tmp_path, monkeypatch, hall(), profile(), history_rows(), profile(), changed
    )
    with pytest.raises(TaskError) as stopped:
        await dispatch(game, {"name": "auction_history"})
    assert not stopped.value.details["lobby_restored"]
    assert game.press.await_count == 2


@pytest.mark.parametrize(("limit", "amount"), [(8000, 8000), (50000, 10000), (3912, 3912)])
async def test_prefill_reads_each_stage_and_never_taps_confirm(
    tmp_path, monkeypatch, limit, amount
):
    game = scripted_game(
        tmp_path, monkeypatch, board(), keypad(seconds=32), keypad(f"{amount:,}", seconds=25)
    )
    result = await dispatch(game, {"name": "auction_prefill", "auction": {"spend_limit": limit}})
    assert result["submitted"] is False and result["observation"]["entered"] == amount
    assert len(result["traces"]) == 3 and result["observation"]["seat_no"] == 2
    assert replay_trace(tmp_path / result["traces"][2]) == result["observation"]
    assert game.tap.await_args_list[0].args == (0.907, 0.933)
    digits = [a.args for a in game.tap.await_args_list[1:]]
    assert len(digits) == len(str(amount)) and all(x < 0.45 for x, _ in digits)
    if amount == 8000:
        assert digits == [(0.327, 0.773)] + [(0.24, 0.891)] * 3
    game.browser.input.release.assert_awaited_once()


@pytest.mark.parametrize(
    ("steps", "clicks", "stalled"),
    [
        ([board(number=2)], 0, False),
        ([board(seconds=17)], 0, False),
        ([board(), keypad(number=2)], 1, True),
        ([board(), keypad("8,000")], 1, False),
        ([board(), keypad(number=2)], 1, False),
        ([board(), keypad()[:-3], keypad("800")], 5, False),
        ([board(), keypad(seconds=3)], 1, False),
        ([board(), keypad(), keypad("800")], 5, False),
    ],
)
async def test_prefill_stops_without_repeating_inputs(
    tmp_path, monkeypatch, steps, clicks, stalled
):
    game = scripted_game(tmp_path, monkeypatch, *steps, stalled=stalled)
    with pytest.raises(TaskError) as stopped:
        await dispatch(game, {"name": "auction_prefill", "auction": {"spend_limit": 8000}})
    assert stopped.value.details["submitted"] is False
    assert game.tap.await_count == clicks
    game.browser.input.release.assert_awaited_once()


async def test_prefill_needs_explicit_limit_and_releases_on_input_timeout(tmp_path, monkeypatch):
    game = scripted_game(tmp_path, monkeypatch, board())
    with pytest.raises(TaskError, match="上限"):
        await dispatch(game, {"name": "auction_prefill"})
    game.tap.assert_not_awaited()
    game.tap.side_effect = TimeoutError()
    with pytest.raises(TaskError, match="输入超时"):
        await dispatch(game, {"name": "auction_prefill", "auction": {"spend_limit": 8000}})
    assert game.tap.await_count == 1
    game.browser.input.release.assert_awaited_once()


async def test_equal_video_counter_during_digits_still_requires_correct_echo(tmp_path, monkeypatch):
    game = scripted_game(tmp_path, monkeypatch, board(), keypad(), keypad("800"))
    original = game.checkpoint

    async def progress():
        if game.tap.await_count < 2:
            await original()

    game.checkpoint = progress
    with pytest.raises(TaskError, match="输入金额"):
        await dispatch(game, {"name": "auction_prefill", "auction": {"spend_limit": 8000}})
    assert [a.args for a in game.tap.await_args_list] == [(0.907, 0.933), (0.327, 0.773)] + [
        (0.24, 0.891)
    ] * 3
    game.browser.input.release.assert_awaited_once()


def modal(text):
    return [
        hit("提示", 0.5, 0.34),
        hit(text, 0.5, 0.5),
        hit("取消", 0.4, 0.66),
        hit("确认", 0.6, 0.66),
    ]


FREE = modal("匹配成功后将扣除入场费0，是否继续？")
PASS = modal("放弃后将无法出价并被视为放弃本局游戏，是否确认放弃？")


def wallet(hits, assets):
    return [replace(h, text=f"{assets:,}") if h.text == "1,200,000" else h for h in hits]


def final_card(*, assets=1200000, reward=0, price=7000, value=17000):
    return [
        *wallet(board()[:2], assets),
        hit("竞拍结束", 0.1, 0.15),
        hit("最终成交价", 0.1, 0.45),
        hit("实际价值", 0.29, 0.45),
        hit(f"{price:,}", 0.11, 0.51),
        hit(f"{value:,}", 0.3, 0.51),
        hit(f"奖励金获取：{reward:,}", 0.48, 0.94),
        hit("退出(55s)", 0.91, 0.93),
    ]


def sea_game(tmp_path, monkeypatch, *steps, **kwargs):
    game = scripted_game(tmp_path, monkeypatch, *steps, **kwargs)
    game.ctx.artifact_dir = tmp_path / "artifacts"
    game.ctx.expected_uid, game.ctx.run_id = "account", "test"
    game.ctx.diagnostics = {"auction": True}
    game.map_ready = AsyncMock(return_value=False)
    return game


async def run_sea(game, mode="dividend", limit=0, matches=1):
    from cloud_nte.game.modules.auction.config import AuctionConfig
    from cloud_nte.game.modules.auction.session import run_session

    settings = AuctionConfig(mode=mode, spend_limit=limit, max_matches=matches)
    return await run_session(game, settings)


def revealed(turn, value):
    return [*board(number=turn, button=f"{value // 1000}K"), hit(f"{value:,}", 0.16, 0.398)]


def test_zero_clock_reads_only_a_revealed_seat_and_badge():
    hits = [
        *board(seconds=0, button="4.14K"),
        hit("4,137", 0.16, 0.25),
        hit("800,000", 0.16, 0.398),
    ]
    screen = vision.classify(hits, seat_no=1)
    assert (screen.phase, screen.displayed_bid, screen.seconds) == ("revealed", 4137, 0)
    assert vision.classify(hits, seat_no=2).phase == "expired"
    assert vision.classify(hits, seat_no=None).phase == "expired"
    assert vision.classify([*hits, hit("确认出价", 0.685, 0.885)], seat_no=1).phase == "expired"
    assert vision.classify(board(seconds=0), seat_no=1).phase == "expired"


async def test_free_dividend_matches_twice_and_restores_original_hall(tmp_path, monkeypatch):
    def pearl(assets):
        return [
            replace(h, text="当前：真珠场") if h.text.startswith("当前") else h
            for h in wallet(hall(), assets)
        ]

    cards = [
        hit("请选择一个拍卖场", 0.5, 0.85),
        hit("海贝场", 0.24, 0.74),
        hit("珊瑚场", 0.50, 0.74),
        hit("真珠场", 0.76, 0.74),
    ]
    game = sea_game(
        tmp_path,
        monkeypatch,
        pearl(1200000),
        cards,
        hall(),
        FREE,
        [*hall(), hit("匹配成功", 0.5, 0.5)],
        board(),
        PASS,
        board(button="0"),
        final_card(),
        hall(),
        FREE,
        board(),
        PASS,
        final_card(assets=1219465, price=300008, value=105349, reward=19465),
        wallet(hall(), 1219465),
        cards,
        pearl(1219465),
    )
    result = await run_sea(game, matches=2)
    assert result.verified and result.details["matches"] == 2
    assert result.details["restored_venue"] == "真珠场"
    assert result.details["net_income"] == result.details["cash_change"] == 19465
    assert not result.details["submitted"] and result.details["spent"] == 0
    one = [(0.86, 0.92), (0.6, 0.66), (0.76, 0.93), (0.6, 0.66), (0.91, 0.93)]
    assert [a.args for a in game.tap.await_args_list] == [
        (0.91, 0.63),
        (0.24, 0.74),
        *one,
        *one,
        (0.91, 0.63),
        (0.76, 0.74),
    ]
    game.browser.input.release.assert_awaited_once()


async def test_low_bid_stops_after_first_and_checks_prior_receipt(tmp_path, monkeypatch):
    game = sea_game(
        tmp_path,
        monkeypatch,
        hall(),
        FREE,
        board(),
        keypad(seconds=33),
        keypad("8,000", seconds=27),
        revealed(1, 8000),
        board(number=2),
        PASS,
        final_card(price=23000),
        hall(),
    )
    result = await run_sea(game, "bargain", 8000)
    assert result.details["submitted"] and not result.details["spent"]
    assert result.details["receipts"][0]["bids"] == [
        dict(bid=8000, round_no=1, estimate=31000, verified=True)
    ]
    assert [a.args for a in game.tap.await_args_list].count((0.687, 0.885)) == 1


async def test_progressive_turns_and_budget_stop_after_sale(tmp_path, monkeypatch):
    game = sea_game(
        tmp_path,
        monkeypatch,
        hall(),
        FREE,
        board(),
        keypad(seconds=33),
        keypad("18,000", seconds=27),
        revealed(1, 18000),
        board(number=2),
        keypad(number=2, seconds=32),
        keypad("20,000", number=2, seconds=24),
        final_card(assets=1180000, price=20000, value=31000),
        wallet(hall(), 1180000),
    )
    result = await run_sea(game, "progressive", 20000, 3)
    assert result.details["matches"] == 1 and result.details["spent"] == 20000
    assert result.details["cash_change"] == -20000 and result.details["net_income"] == 11000
    assert result.details["inventory_value"] == 31000
    assert [a.args for a in game.tap.await_args_list].count((0.687, 0.885)) == 2


@pytest.mark.parametrize(
    ("panels", "taps"),
    [
        ([modal("匹配成功后将扣除入场费5,000，是否继续？")], 1),
        ([FREE, board(), modal("是否确认放弃？")], 3),
        ([FREE, board(), [*PASS, hit("购买", 0.5, 0.3)]], 3),
        ([FREE, board(), PASS, final_card(assets=1199999)], 4),
        ([FREE, board(), PASS, final_card(), wallet(hall(), 1199000)], 5),
    ],
)
async def test_uncertain_free_session_never_retries(tmp_path, monkeypatch, panels, taps):
    game = sea_game(tmp_path, monkeypatch, hall(), *panels)
    with pytest.raises(TaskError):
        await run_sea(game, matches=3)
    assert game.tap.await_count == taps
    game.browser.input.release.assert_awaited_once()


async def test_incorrect_echo_never_submits(tmp_path, monkeypatch):
    game = sea_game(tmp_path, monkeypatch, hall(), FREE, board(), keypad(), keypad("80,000"))
    with pytest.raises(TaskError, match="金额"):
        await run_sea(game, "bargain", 8000)
    assert (0.687, 0.885) not in [a.args for a in game.tap.await_args_list]


async def test_bad_reveal_blocks_future_run_before_matching(tmp_path, monkeypatch):
    game = sea_game(
        tmp_path, monkeypatch, hall(), FREE, board(), keypad(), keypad("8,000"), revealed(1, 9000)
    )
    with pytest.raises(TaskError, match="揭价") as failure:
        await run_sea(game, "bargain", 8000)
    assert failure.value.details["committed"] == 8000
    next_game = sea_game(tmp_path, monkeypatch, hall())
    next_game.ctx.run_id = "new"
    with pytest.raises(TaskError, match="未核对的报价"):
        await run_sea(next_game)
    next_game.tap.assert_not_awaited()


def test_dividend_banner_with_settlement_text_never_authorizes_an_input():
    intro = [hit("福利多多", 0.5, 0.45), hit("本局结算时，奖励金的获取倍率提升至30%。", 0.5, 0.54)]
    assert vision.classify(intro).phase == "intro"
    assert vision.classify([*intro, *board()]).phase == "settlement"
    assert vision.classify([*intro, *final_card()]).phase == "settlement"


@pytest.mark.parametrize(
    ("mode", "prices"),
    [
        ("dividend", [0, 0, 0, 0]),
        ("bargain", [70000, 0, 0, 0]),
        ("progressive", [60000, 75000, 85000, 0]),
    ],
)
def test_sea_policy_caps_and_never_reinvests_rewards(mode, prices):
    from cloud_nte.game.modules.auction.strategy import Funds, sea_price

    funds = Funds(150000, 100000, 0, 150000)
    assert [sea_price(mode, n, 100000, funds) for n in range(1, 5)] == prices
    assert sea_price(mode, 1, 100000, Funds(150000, 100000, 99500, 250000)) == 0
    assert sea_price(mode, 1, 100000, Funds(150000, 100000, 50000, 250000)) <= 50000
    assert sea_price(mode, 1, 100000, Funds(100000, 100000, 0, 6500)) <= 6000
    assert sea_price(mode, 1, 0, funds) == 0
    assert sea_price(mode, 1, 999999999, Funds(999999999, 999999999, 0, 999999999)) <= 999000


async def test_no_foreign_bid_or_second_submission_after_missing_ack(tmp_path, monkeypatch):
    game = sea_game(
        tmp_path,
        monkeypatch,
        hall(),
        FREE,
        board(),
        keypad(),
        keypad("8,000"),
        wallet(board(number=2), 1_199_000),
        final_card(price=18000),
        hall(),
    )
    result = await run_sea(game, "progressive", 8000)
    assert result.details["receipts"][0]["bids"][0]["verified"] is False
    assert [a.args for a in game.tap.await_args_list].count((0.687, 0.885)) == 1


async def test_missing_ack_only_advances_to_the_next_round_of_the_same_lot(tmp_path, monkeypatch):
    game = sea_game(
        tmp_path,
        monkeypatch,
        hall(),
        FREE,
        board(),
        keypad(),
        keypad("8,000"),
        board(number=2),
        keypad(number=2),
        keypad("8,000", number=2),
        final_card(price=18000),
        hall(),
    )
    result = await run_sea(game, "progressive", 8000)
    first, second = result.details["receipts"][0]["bids"]
    assert first["round_no"] == 1 and first["late_verified"] and first["verified"]
    assert any(
        "上一轮已提交 8,000，揭价未核实" in evt.args[0].get("message", "")
        for evt in game.ctx.emit.call_args_list
    )
    assert second["round_no"] == 2 and not second["verified"]
    assert [a.args for a in game.tap.await_args_list].count((0.687, 0.885)) == 2


async def test_replaying_a_finished_run_cannot_rematch(tmp_path, monkeypatch):
    game = sea_game(tmp_path, monkeypatch, hall(), FREE, board(), PASS, final_card(), hall())
    await run_sea(game)
    replay = sea_game(tmp_path, monkeypatch, hall())
    with pytest.raises(TaskError, match="本次运行已执行"):
        await run_sea(replay)
    replay.tap.assert_not_awaited()


async def test_skip_only_once_and_record_final_numbers(tmp_path, monkeypatch):
    animation = [*final_card(price=100000, value=146405)[:-2], hit("跳过动画", 0.755, 0.928)]
    final = [*final_card(price=100000, value=159767), hit("跳过动画", 0.755, 0.928)]
    game = sea_game(
        tmp_path, monkeypatch, hall(), FREE, board(), PASS, animation, animation, final, hall()
    )
    result = await run_sea(game)
    assert result.details["receipts"][0]["actual_value"] == 159767
    assert [a.args for a in game.tap.await_args_list][-2:] == [(0.755, 0.928), (0.91, 0.93)]
    assert all(a.kwargs["press_ms"] == 160 for a in game.tap.await_args_list[-2:])
    log = tmp_path / "auction-history" / result.details["history_file"]
    rows = [json.loads(line) for line in log.read_text().splitlines()]
    assert [r["event"] for r in rows].count("skip_sent") == 1
    assert rows[-1]["receipt"]["actual_value"] == 159767
    assert any(r.get("round_no") == 1 and r.get("estimate") == 31000 for r in rows)


@pytest.mark.parametrize(
    "case", ["playing", "early", "flat", "falling", "price", "glyph", "old", "exit", "gap"]
)
async def test_one_skip_retry_only_while_same_card_counts_up(tmp_path, monkeypatch, case):
    from cloud_nte.game.modules.auction.config import AuctionConfig
    from cloud_nte.game.modules.auction.session import AuctionSession

    game = sea_game(tmp_path, monkeypatch)
    session = AuctionSession(game, AuctionConfig(mode="dividend", dividend_bid=10_000))
    session.controls.button = AsyncMock()
    now = time.monotonic()

    def animation(index, value, *, price=166_666):
        hits = [*final_card(price=price, value=value)[:-2], hit("跳过动画", 0.755, 0.928)]
        if case == "exit" and index >= 3:
            hits.append(hit("退出(56s)", 0.91, 0.93))
        numbers = {"price": price, "value": value + int(case == "glyph" and index >= 3)}
        when = now - (7 if index < 3 and case != "early" else 2) + index / 10
        vf = 2 if case == "old" and index >= 3 else index
        return vision.Sample(vf, when, str(index), hits, numbers=numbers)

    first = [animation(1, 800), animation(2, 900)]
    last = {"flat": 15_097, "falling": 10_000}.get(case, 18_749)
    price = 166_665 if case == "price" else 166_666
    later = [animation(3, 15_097, price=price), animation(4, last, price=price)]
    finished = final_card(price=166_666, value=135_321, reward=3_134, assets=1_203_134)
    final = [vision.Sample(i, now, str(i), finished) for i in (7, 8)]
    pending = vision.Screen("settlement", "")
    steps = [(pending, first)]
    if case == "gap":
        steps.append((vision.Screen("unknown", ""), []))
    steps.extend([(pending, later), (pending, later), (vision.classify(finished), final)])
    session.read = AsyncMock(side_effect=steps)
    session.lobby = AsyncMock(return_value=(vision.Screen("lobby", "", assets=1_203_134), []))
    _, _, end, _, _ = await session.settle(vision.Screen("bidding", "", assets=1_200_000))
    assert end.actual_value == 135_321 and end.reward == 3_134
    buttons = [c.args[2] for c in session.controls.button.await_args_list]
    assert buttons.count("跳过动画") == (2 if case == "playing" else 1)
    assert len(buttons) == buttons.count("跳过动画") + 1


async def test_skip_never_clicks_a_timed_exit_overlay_or_unstable_price(tmp_path, monkeypatch):
    animation = [*final_card()[:-2], hit("跳过动画", 0.755, 0.928)]
    a = vision.Sample(1, 1, "a", animation)
    assert vision.can_skip_animation([a, replace(a, digest="b")])
    for other in (
        animation[:-1],
        [*animation, hit("退出(50s)", 0.91, 0.93)],
        [*animation, hit("确认购买", 0.5, 0.5)],
        [*final_card(price=7777)[:-2], animation[-1]],
    ):
        assert not vision.can_skip_animation([a, replace(a, hits=other)])
    game = sea_game(tmp_path, monkeypatch, hall(), FREE, board(seconds=8), final_card(), hall())
    await run_sea(game, "bargain", 8000)
    assert [a.args for a in game.tap.await_args_list] == [(0.86, 0.92), (0.6, 0.66), (0.91, 0.93)]


def test_red_count_requires_both_edges_and_two_agreeing_frames():
    np = pytest.importorskip("numpy")
    from types import SimpleNamespace

    from cloud_nte.game.modules.auction.evidence import visible_red, visible_red_origins

    data = np.full((540, 960, 3), 20, dtype=np.uint8)
    frame = SimpleNamespace(width=960, height=540, pixels=data)
    assert visible_red_origins(frame) is None
    data[108:189, 659:740] = (28, 14, 130)
    data[192:217, 659:684] = (28, 14, 130)
    data[116:126, 780:795] = (28, 14, 130)
    origins = visible_red_origins(frame)
    assert origins == ((0, 0), (0, 3))
    a = vision.Sample(1, 1, "a", [], red_origins=origins)
    assert visible_red([a, a]) == 2
    assert visible_red([a, replace(a, red_origins=())]) is None


def test_rivals_log_never_uses_rounded_or_unstable_rows():
    hits = [
        *revealed(1, 8000),
        hit("100,000", 0.16, 0.25),
        hit("30K", 0.16, 0.546),
        hit("150,000", 0.16, 0.694),
    ]
    pair = [vision.Sample(1, 1, "a", hits, 2), vision.Sample(2, 2, "b", hits[:-1], 2)]
    assert vision.revealed_rivals(pair, 2) == {"1": 100000}
    assert vision.revealed_rivals(pair, 3) == {}
    conflict = [replace(s, numbers={"seat_1": 900000}) for s in pair]
    assert not vision.revealed_rivals(conflict, 2)
    zero = [replace(s, hits=revealed(1, 8000), numbers={"seat_1": 0}) for s in pair]
    assert vision.revealed_rivals(zero, 2) == {"1": 0}
    assert vision.revealed_rivals([zero[0], replace(zero[1], numbers={})], 2) == {}
    assert not vision.revealed_rivals([replace(s, numbers={"seat_1": 0}) for s in pair], 2)


async def test_overlap_reveal_retains_only_consecutive_verified_frames(tmp_path, monkeypatch):
    game = sea_game(
        tmp_path,
        monkeypatch,
        hall(),
        FREE,
        board(),
        keypad(),
        keypad("8,000"),
        board(button="8K"),
        revealed(1, 8000),
        board(number=2),
        PASS,
        final_card(price=23000),
        hall(),
    )
    # Put both valid frames on opposite sides of a read_pair boundary.
    rows = [hall(), FREE, board(), keypad(), keypad("8,000")]
    game.texts.side_effect = [panel for panel in rows for _ in range(2)] + [
        board(button="8K"),
        revealed(1, 8000),
        revealed(1, 8000),
        [],
        *[
            panel
            for panel in [board(number=2), PASS, final_card(price=23000), hall()]
            for _ in range(2)
        ],
    ]
    result = await run_sea(game, "bargain", 8000)
    assert result.details["receipts"][0]["bids"][0]["verified"] is True
    assert [a.args for a in game.tap.await_args_list].count((0.687, 0.885)) == 1
