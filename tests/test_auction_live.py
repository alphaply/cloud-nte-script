"""CN layout regressions from supervised play. No account images or names."""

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
            frame, data=bytes([number]), captured_at=time.monotonic(), video_frames=number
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
    assert game.tap.await_args_list == [call(0.49, 0.06), call(0.87, 0.88)]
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
        ([board()], 0, True),
        ([board(), keypad("8,000")], 1, False),
        ([board(), keypad(number=2)], 1, False),
        ([board(), keypad()[:-1]], 1, False),
        ([board(), keypad(seconds=10)], 1, False),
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


async def test_no_more_digits_after_video_stalls_mid_input(tmp_path, monkeypatch):
    game = scripted_game(tmp_path, monkeypatch, board(), keypad())
    original = game.checkpoint

    async def progress():
        if game.tap.await_count < 2:
            await original()

    game.checkpoint = progress
    with pytest.raises(TaskError, match="视频未推进"):
        await dispatch(game, {"name": "auction_prefill", "auction": {"spend_limit": 8000}})
    assert [a.args for a in game.tap.await_args_list] == [(0.907, 0.933), (0.327, 0.773)]
    game.browser.input.release.assert_awaited_once()
