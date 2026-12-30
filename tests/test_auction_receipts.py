"""Regression tests for the CN keyboard, instrument kit and actual won-card flow."""

import json
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from cloud_nte.game.common.visual import load_template
from cloud_nte.game.modules.auction import task
from cloud_nte.game.modules.auction.analytics import analysis, closing_review, standalone_refills
from cloud_nte.game.modules.auction.config import VERSION, AuctionConfig
from cloud_nte.game.modules.auction.ledger import SessionBook
from cloud_nte.game.modules.auction.loadout import (
    KIT,
    TOOL_ROWS,
    TOOLS,
    kit_info,
    prepare_kit,
    read_kit,
    refill_prompt,
    selected_tool_row,
    tool_choice,
)
from cloud_nte.game.modules.auction.policy import fixed_offer
from cloud_nte.game.modules.auction.sale import NONRED, SELECTORS, filters, selection
from cloud_nte.game.modules.auction.session import run_session
from cloud_nte.game.modules.auction.templates import descriptors, history_slashes, keypad_lines
from cloud_nte.game.modules.auction.vision import Sample, Screen, classify, classify_pair
from cloud_nte.runtime.browser import TaskError
from cloud_nte.runtime.vision import try_write_png
from scripts.replay_auction import enrich_turns, replay_receipts
from tests.test_auction_live import (
    FREE,
    PASS,
    board,
    final_card,
    hall,
    hit,
    keypad,
    modal,
    sea_game,
)

np = pytest.importorskip("numpy")
cv2 = pytest.importorskip("cv2")


def samples(hits, **kwargs):
    first = Sample(1, 1, "a", hits, seat_no=2, **kwargs)
    return first, replace(first, digest="b", video_frames=2, captured_at=2)


def frame():
    return SimpleNamespace(width=960, height=540, pixels=np.zeros((540, 960, 3), dtype=np.uint8))


def test_compressed_empty_prompt_needs_literal_prefix_and_two_identical_amounts():
    from cloud_nte.game.modules.auction.templates import empty_range

    f = frame()
    f.pixels[376:402, 575:662] = load_template(
        Path(__file__).parent / "fixtures/auction/keypad-range.png"
    )
    hits = [hit("可输入范围0~35.752724", 0.685, 0.72, 0.86)]
    vision = Mock()
    prefix = ("可输入范围0~", 0.965)
    price = ("35,752,724", 0.953)
    vision.text_line.side_effect = [prefix, price, price]
    assert empty_range(f, hits, vision)[0].text == "可输入范围0~35,752,724"
    for values in (
        [("可输入范围0", 0.99)],
        [("可输入范围0~", 0.91)],
        [prefix, ("35,752,725", 0.99)],
        [prefix, price, ("35,752,725", 0.98)],
        [prefix, price, ("35,752,724", 0.93)],
    ):
        vision.text_line.side_effect = values
        assert empty_range(f, hits, vision) == hits
    for text in ("35,752,724", "35752724", "可输入范围0~35,752,72"):
        vision.text_line.side_effect = []
        target = [replace(hits[0], text=text)]
        assert empty_range(f, target, vision) == target


def test_empty_prompt_correction_needs_matching_range_and_template():
    import cv2

    from cloud_nte.game.modules.auction.templates import BOXES, empty_range

    f = frame()
    hits = [hit("可输入范围0~39,880.472", 0.685, 0.72, 0.89)]
    vision = Mock()
    vision.text_line.return_value = ("39,880,472", 0.98)
    assert empty_range(f, hits, vision) == hits
    x, y, r, b = BOXES["输入范围"]
    template = cv2.resize(
        descriptors()["输入范围"], (r - x, b - y), interpolation=cv2.INTER_NEAREST
    )
    f.pixels[y:b, x:r] = template[:, :, None]
    assert empty_range(f, hits, vision)[0].text == "可输入范围0~39,880,472"
    for text in ("39,880.472", "可输入范围0~38,880.472", "可输入范围0~39,880.47"):
        target = [replace(hits[0], text=text)]
        assert empty_range(f, target, vision) == target
    vision.text_line.return_value = ("39,880,472", 0.81)
    assert empty_range(f, hits, vision) == hits
    assert empty_range(f, hits * 2, vision) == hits * 2


@pytest.mark.parametrize("prefix", ["范圈", "范围", "范国"])
def test_empty_prompt_secondary_read_preserves_every_digit(prefix):
    from cloud_nte.game.modules.auction.templates import BOXES, empty_range

    f = frame()
    x, y, r, b = BOXES["输入范围"]
    f.pixels[y:b, x:r] = cv2.resize(
        descriptors()["输入范围"], (r - x, b - y), interpolation=cv2.INTER_NEAREST
    )[:, :, None]
    hits = [hit(f"可输入{prefix}0~37,180.568", 0.685, 0.72, 0.87)]
    vision = Mock()
    vision.text_line.side_effect = [("37,180,568", 0.937), ("37,180,568", 0.955)]
    assert empty_range(f, hits, vision)[0].text == "可输入范围0~37,180,568"
    for a, b in (
        (("37,180,568", 0.937), ("37,180,569", 0.955)),
        (("37,180,569", 0.937), ("37,180,568", 0.955)),
        (("37,180,568", 0.937), ("37,180,568", 0.91)),
    ):
        vision.text_line.side_effect = [a, b]
        assert empty_range(f, hits, vision) == hits


def test_replay_enrichment_only_accepts_pre_submit_evidence_for_the_same_match():
    base = dict(mode="red", match_index=2, version=VERSION)
    turn = dict(round_no=1, estimate=12345, planned=8000)

    def check(events):
        result = dict(turn)
        enrich_turns(dict(base, rounds=[result]), events)
        return result

    decision = dict(base, event="decision", round_no=1, estimate=12345, amount=8000)
    intent = dict(base, event="bid_intent", round_no=1, estimate=12345, bid=8000, remaining=40000)
    tool = dict(base, event="instrument_intent", round_no=1, name="超级品鉴仪器")
    assert check([tool, decision, intent]) == dict(turn, available=40000, instrument_cost=10000)
    for events in (
        [intent, decision],
        [decision, dict(intent, match_index=1)],
        [decision, dict(intent, estimate=23456)],
        [decision, dict(intent, bid=8100)],
        [decision, dict(intent, remaining=7000)],
        [decision, dict(base, event="closed"), intent],
    ):
        assert check(events) == turn


@pytest.mark.parametrize(
    "bad", ["", "dialog", "seat", "stale", "wrong", "partial", "transition", "header"]
)
async def test_brief_reveal_window_requires_two_complete_matching_rows(monkeypatch, bad):
    from cloud_nte.game.common.visual import GameFrame
    from cloud_nte.game.modules.auction.vision import highlighted_seat

    def capture(i):
        pic = frame().pixels
        pic[95:108, 80:160] = (0, 130, 248)
        if i and bad == "dialog":
            pic[235:282, 370:502] = 247
        if i and bad == "header":
            pic[89:100, 460:480] = 255
        return GameFrame(
            pic, bytes([i]), 960, 540, i * 0.2, video_frames=1 if bad == "stale" else i + 1
        )

    game = SimpleNamespace(
        current=capture(0), frame=AsyncMock(side_effect=[capture(i) for i in range(1, 6)])
    )
    assert highlighted_seat(game.current) == 1
    values = dict(seat_1=142749, seat_2=999999, seat_3=260921, seat_4=1111111)
    if bad == "partial":
        values.pop("seat_4")
    first = dict(values, seat_2=666666) if bad == "transition" else values
    seen = Mock(side_effect=[first, values, first, values, first])
    monkeypatch.setattr(task, "seat_numbers", seen)
    monkeypatch.setattr(task.asyncio, "sleep", AsyncMock())
    prices = await task.watch_reveal(
        game, 2 if bad == "seat" else 1, 99999 if bad == "wrong" else 142749
    )
    assert prices == ({} if bad else {"2": 999999, "3": 260921, "4": 1111111})
    assert game.frame.await_count <= 5


@pytest.mark.parametrize(
    "bad", ["", "badge", "seat", "missing", "old", "overlay", "label", "transition", "incomplete"]
)
async def test_read_full_prices_during_wait_needs_badges_and_continuous_video(monkeypatch, bad):
    from cloud_nte.game.common.visual import GameFrame
    from cloud_nte.game.modules.auction.vision import Sample

    def capture(i):
        image = frame().pixels
        image[95:108, 80:160] = (0, 130, 248)
        if i >= 3 and bad == "overlay":
            image[243:290, 375:502] = 247
        if i >= 3 and bad == "label":
            image[498:510, 851:899] = 255
        return GameFrame(image, bytes([i]), 960, 540, i * 0.25, video_frames=i)

    game = SimpleNamespace(
        current=capture(2), frame=AsyncMock(side_effect=[capture(i) for i in range(3, 11)])
    )
    hits = board(button="550K")
    a = Sample(1, 0.25, "a", hits, 1)
    b = Sample(2, 0.5, "b", hits, 1)
    if bad == "badge":
        b = replace(b, hits=board(button="551K"))
    if bad == "seat":
        a = replace(a, seat_no=4)
    if bad == "missing":
        a = replace(a, hits=board())
    if bad == "old":
        b = replace(b, captured_at=0.4)
    rows = dict(seat_1=550_000, seat_2=0, seat_3=1_150_000, seat_4=900_000)
    if bad == "incomplete":
        rows.pop("seat_3")
    reads = [{}, {}, {**rows, "seat_2": 410_000}, rows, rows]
    if bad == "transition":
        reads[2]["seat_1"] = 550_010
    monkeypatch.setattr(task, "seat_numbers", Mock(side_effect=reads + [rows] * 3))
    monkeypatch.setattr(task.asyncio, "sleep", AsyncMock())
    actual = await task.watch_reveal(game, 1, 550_000, waiting=(a, b))
    assert actual == ({} if bad else {"2": 0, "3": 1_150_000, "4": 900_000})
    assert game.frame.await_count <= 8


@pytest.mark.parametrize(
    "bad", ["", "seat", "old", "badge", "header", "conflict", "stale", "rank", "amount", "round"]
)
async def test_dark_rank_between_slow_reads(monkeypatch, bad):
    from cloud_nte.game.common.visual import GameFrame

    def capture(i):
        image = frame().pixels
        image[95:108, 80:160] = (0, 130, 248)
        if i >= 3 and bad == "header":
            image[83:104, 418:514] = 245
        if i >= 3 and bad == "conflict":
            image[243:290, 375:502] = 247
        return GameFrame(
            image, bytes([min(3, i) if bad == "stale" else i]), 960, 540, i * 0.25, video_frames=i
        )

    def lines(frame, vision, dark_seat):
        assert dark_seat == 1
        row = "第3名" if bad == "rank" and frame.video_frames % 2 else "第4名"
        price = "431K" if bad == "amount" else "430K"
        return [
            *board(button=price, number=2 if bad == "round" else 1)[:4],
            hit("天黑了", 0.5, 0.88),
            hit(row, 0.164, 0.249),
            hit(price, 0.907, 0.933),
        ]

    game = SimpleNamespace(
        current=capture(2),
        vision=Mock(),
        frame=AsyncMock(side_effect=[capture(i) for i in range(3, 11)]),
    )
    wait = [*board(button="430K")[:6], hit("天黑了", 0.5, 0.88), hit("430K", 0.907, 0.933)]
    a = Sample(1, 0.25, "a", wait, 1)
    b = Sample(2, 0.5, "b", wait, 1)
    if bad == "seat":
        a = replace(a, seat_no=4)
    if bad == "old":
        b = replace(b, captured_at=0.4)
    if bad == "badge":
        a = replace(a, hits=board(button="429K"))
    monkeypatch.setattr(task, "reveal_lines", lines)
    monkeypatch.setattr(task, "amber_rows", lambda f: {1: (133, True)})
    monkeypatch.setattr(task, "hud", lambda frame, hits: (hits, {}))
    monkeypatch.setattr(task.asyncio, "sleep", AsyncMock())
    rank = await task.watch_dark_rank(game, 1, 430_000, (a, b), 1)
    assert rank == (None if bad else 4)
    assert game.frame.await_count <= 8


def test_rival_crop_miss_still_reads_own_row(monkeypatch):
    from cloud_nte.game.modules.auction import templates

    row = hit("550,000", 0.167, 0.248)
    monkeypatch.setattr(
        templates,
        "fixed_lines",
        Mock(side_effect=[board(button="550K"), [row], [hit("?", 0.167, 0.396)]]),
    )
    monkeypatch.setattr(
        templates, "seat_numbers", Mock(return_value={"seat_1": 550000, "seat_2": 950000})
    )
    hits = templates.reveal_lines(frame(), Mock())
    assert row in hits and all(h.text != "?" for h in hits)


@pytest.mark.parametrize(
    "label,rank,phase",
    [
        ("天黑了", "第3名", "ranked"),
        ("天黑了", "?", "waiting"),
        ("天黑了", "第5名", "waiting"),
        ("标准对局", "第1名", None),
    ],
)
def test_dark_crop_needs_own_rank_and_field(monkeypatch, label, rank, phase):
    from cloud_nte.game.modules.auction import templates

    base = board(button="1.01M")
    read = Mock(
        side_effect=[base[:6] + base[-1:], [hit(label, 0.5, 0.88)], [hit(rank, 0.164, 0.398)]]
    )
    monkeypatch.setattr(templates, "fixed_lines", read)
    hits = templates.reveal_lines(frame(), Mock(), dark_seat=2)
    if phase is None:
        assert hits is None
        return
    assert read.call_args.args[3] == ((121, 198, 191, 226),)
    own = classify(hits, seat_no=2)
    assert own.phase == phase
    assert classify(hits, seat_no=1).phase == "waiting"
    if phase == "ranked":
        assert (own.rank, own.displayed_bid) == (3, 1_010_000)


@pytest.mark.parametrize(
    "retry,score,expected",
    [("第3名", 0.99, "ranked"), ("第2名", 0.99, "waiting"), ("第3名", 0.93, "waiting")],
)
def test_compressed_third_place_needs_matching_tighter_crop(monkeypatch, retry, score, expected):
    from cloud_nte.game.modules.auction import templates

    base = board(button="1.26M")
    read = Mock(
        side_effect=[
            base[:4] + base[-1:],
            [hit("天黑了", 0.5, 0.88)],
            [hit("第3名", 0.164, 0.248, 0.855)],
            [hit(retry, 0.164, 0.248, score)],
        ]
    )
    monkeypatch.setattr(templates, "fixed_lines", read)
    hits = templates.reveal_lines(frame(), Mock(), dark_seat=1)
    assert read.call_args.args[3] == ((130, 122, 182, 145),)
    result = classify(hits, seat_no=1)
    assert result.phase == expected
    if expected == "ranked":
        assert (result.rank, result.displayed_bid) == (3, 1_260_000)


@pytest.mark.parametrize(
    "bad", ["", "reversed", "amount", "estimate", "wallet", "rank", "seat", "round", "stalled"]
)
def test_mixed_dark_receipt_requires_matching_badge_rank_and_wallet(bad):
    hits = [
        *board(button="928.97K", number=4)[:4],
        hit("天黑了", 0.5, 0.88),
        hit("第3名", 0.164, 0.398),
        hit("928.97K", 0.907, 0.933),
    ]
    a, b = samples(hits)
    full = hits + [hit("当前估价：", 0.815, 0.155), hit("233,572", 0.878, 0.155)]
    if bad == "estimate":
        a = replace(a, hits=hits + [hit("当前估价：", 0.815, 0.155), hit("333,572", 0.878, 0.155)])
    if bad == "reversed":
        a, full = replace(a, hits=full), hits
    if bad in {"amount", "rank", "round", "wallet"}:
        i, text = {
            "amount": (6, "928.98K"),
            "rank": (5, "第2名"),
            "round": (2, "竞拍第5回合"),
            "wallet": (1, "1,200,010"),
        }[bad]
        full[i] = replace(full[i], text=text)
    if bad == "seat":
        b = replace(b, seat_no=1)
    if bad == "stalled":
        b = replace(b, digest=a.digest)
    result = classify_pair(a, replace(b, hits=full))
    if bad in {"", "reversed"}:
        assert (result.phase, result.rank, result.displayed_bid) == ("ranked", 3, 928970)
        assert result.estimate is None
    else:
        assert result.phase != "ranked"


def test_exit_history_needs_three_slashes_and_ignores_only_clipped_footer():
    from tests.test_auction_live import history_rows

    f = frame()
    f.pixels[:] = 230
    partial = history_rows() + [hit("最高出价", 0.744, 449 / 540)]
    hits = partial + [hit("1", 601 / 960, 171 / 540, 0.50)]

    def slash(x):
        cv2.line(f.pixels, (x + 2, 165), (x - 1, 176), (65, 65, 65), 1)
        cv2.line(f.pixels, (x + 1, 165), (x - 2, 176), (65, 65, 65), 1)

    slash(602)
    slash(714)
    assert classify(history_slashes(f, hits)).phase == "unknown"
    slash(818)
    assert classify(history_slashes(f, hits)).phase == "history"
    assert (
        classify(history_slashes(f, [*partial, hit("1", 601 / 960, 171 / 540, 0.98)])).phase
        == "unknown"
    )
    cv2.line(f.pixels, (818, 165), (820, 176), (65, 65, 65), 3)
    assert classify(history_slashes(f, hits)).phase == "unknown"


@pytest.mark.parametrize(
    "second,expected",
    [
        (("奖励金获取：0", 0.979), 0),
        (("奖励金获取：9", 0.999), None),
        (("奖励金获取：", 0.999), None),
        (("奖励金获取：0", 0.93), None),
    ],
)
async def test_scroll_faded_zero_needs_second_full_line(second, expected):
    hits = [
        *final_card(assets=1243657)[:-2],
        hit("奖励金获取：", 0.489, 0.938),
        hit("退出（70s）", 0.91, 0.929),
    ]
    vision = Mock()
    vision.text_line.side_effect = [("奖励金获取：0", 0.93889), second]
    game = SimpleNamespace(vision=vision)
    assert classify(await task.read_reward_line(game, frame(), hits)).reward == expected
    assert vision.text_line.call_count == 2


@pytest.mark.parametrize(
    "second,expected",
    [
        (("37,761", 0.975), 37761),
        (("37,761", 0.959), None),
        (("37,161", 0.998), None),
        (("7,761", 0.998), None),
    ],
)
async def test_low_contrast_dividend_needs_same_complete_amount(second, expected):
    hits = [
        *final_card(assets=1237761)[:-2],
        hit("奖励金获取：37，761", 0.50, 0.938, 0.87),
        hit("退出(55s)", 0.91, 0.93),
    ]
    vision = Mock()
    vision.text_line.side_effect = [("奖励金获取：37，761", 0.939), second]
    assert (
        classify(await task.read_reward_line(SimpleNamespace(vision=vision), frame(), hits)).reward
        == expected
    )
    assert vision.text_line.call_count == 2


async def test_faint_dividend_label_and_comma_can_be_checked_with_digits():
    hits = [
        *final_card(assets=29250036, price=1300000, value=1167483)[:-2],
        hit("奖励金获取：13，251", 0.50, 0.938, 0.87),
        hit("退出(91s)", 0.91, 0.93),
    ]
    vision = Mock()
    vision.text_line.side_effect = [("奖励金获取：13，251", 0.93723), ("13,251", 0.97031)]
    card = classify(await task.read_reward_line(SimpleNamespace(vision=vision), frame(), hits))
    assert card.reward == 13251 and card.assets == 29250036
    assert vision.text_line.call_count == 2


@pytest.mark.parametrize(
    "score,file",
    [
        (0.857, "history-income-zero.png"),
        (0.724, "history-zero-low.png"),
        # A real 1080p history capture where the zero passes the 40 threshold
        # after resize but loses its anti-aliased edge at threshold 60.
        (0.78469, "history-income-zero-live.png"),
    ],
)
def test_history_income_zero_needs_price_heading_and_single_zero_in_cell(score, file):
    from cloud_nte.game.modules.auction.templates import history_numbers

    f = frame()
    hits = [
        hit("最高出价", 714 / 960, 227 / 540),
        hit("收益", 818 / 960, 227 / 540),
        hit("0", 818 / 960, 245 / 540, score),
    ]
    tile = load_template(Path(__file__).parent / "fixtures/auction" / file)
    f.pixels[236:254, 777:859] = cv2.resize(tile, (82, 18), interpolation=cv2.INTER_AREA)
    assert history_numbers(f, Mock(), hits)[-1].score >= 0.94
    assert history_numbers(f, Mock(), hits[::2]) == hits[::2]
    wrong = [*hits[:-1], replace(hits[-1], text="9")]
    assert history_numbers(f, Mock(), wrong) == wrong
    f.pixels[241:250, 792:797] = (40, 45, 228)
    assert history_numbers(f, Mock(), hits) == hits


@pytest.mark.parametrize("problem", ["none", "price", "phase", "reward", "missing"])
async def test_scroll_only_needs_settlement_and_same_price(problem):
    from cloud_nte.game.modules.auction import sale

    end = Screen("settlement", "", sale_price=874407, actual_value=1076670, reward=0)
    first = replace(end, reward=None)
    if problem == "price":
        first = replace(first, sale_price=874408)
    if problem == "phase":
        first = replace(first, phase="blocked")
    if problem == "reward":
        first = replace(first, reward=1234)
    if problem == "missing":
        first = replace(first, sale_price=None)
    session = SimpleNamespace(
        game=SimpleNamespace(scroll=AsyncMock()),
        controls=SimpleNamespace(leave_card=AsyncMock()),
        read=AsyncMock(side_effect=[(first, "original"), (end, "fresh")]),
    )
    if problem in ("price", "phase"):
        with pytest.raises(TaskError, match="结算卡发生变化"):
            await sale._next_window(session, end)
    else:
        assert await sale._next_window(session, end) == (
            "fresh" if problem == "missing" else "original"
        )
    session.game.scroll.assert_awaited_once()
    assert session.read.await_count == (2 if problem == "missing" else 1)


@pytest.mark.parametrize(
    "reread,expected",
    [("奖励金获取：5,679", 5_679), ("奖励金获取：15,679", None), ("奖励金获取：！5,679", None)],
)
async def test_split_reward_with_extra_mark_needs_independent_full_line(reread, expected):
    hits = [
        *final_card(assets=9_660_303, price=250_000, value=193_205)[:-2],
        hit("奖励金获取：！", 460 / 960, 506 / 540, 0.966),
        hit("5,679", 520 / 960, 506 / 540, 1.0),
        hit("退出（104s）", 0.91, 0.929),
    ]
    vision = SimpleNamespace(text_line=Mock(return_value=(reread, 0.98)))
    assert classify(hits).reward is None
    checked = await task.read_reward_line(SimpleNamespace(vision=vision), frame(), hits)
    assert classify(checked).reward == expected
    vision.text_line.assert_called_once()


async def test_overlapping_reward_colon_requires_matching_crop():
    # Two OCR boxes can both include the colon. Only the full-line crop disambiguates it.
    hits = [
        *final_card(assets=1243657)[:-2],
        hit("奖励金获取：", 0.469, 0.938),
        hit(":43,657", 0.537, 0.938, 0.934),
        hit("退出（70s）", 0.91, 0.929),
    ]
    v = SimpleNamespace(text_line=Mock(return_value=("奖励金获取：43,657", 0.97)))
    game = SimpleNamespace(vision=v)
    assert classify(hits).reward is None
    assert classify(await task.read_reward_line(game, frame(), hits)).reward == 43657
    v.text_line.return_value = ("奖励金获取：4,657", 0.997)
    assert classify(await task.read_reward_line(game, frame(), hits)).reward is None
    v.text_line.return_value = ("奖励金获取：43,657", 0.997)
    assert (
        classify(await task.read_reward_line(game, frame(), hits[:-2] + hits[-1:])).reward is None
    )


@pytest.mark.parametrize("flags", [NONRED, (True,) * 6, (False,) * 6])
def test_pink_rings_and_core_colours_are_independent(flags):
    f = frame()
    hsv = np.zeros_like(f.pixels)
    for x, hue, on in zip(SELECTORS, (0, 81, 105, 137, 12, 3), flags):
        cv2.circle(hsv, (x, 403), 6, (hue, 0 if x == 681 else 195, 220), -1)
        if on:
            cv2.circle(hsv, (x, 403), 9, (168, 117, 180), 1)
            cv2.circle(hsv, (x, 403), 8, (168, 117, 180), 1)
    f.pixels = cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)
    assert filters(f) == flags
    f.pixels[390:416, 907:933] = 0
    assert filters(f) is None


@pytest.mark.parametrize(
    "first",
    ["partial", "filters", "unknown", "wrong_price", "wrong_wallet", "blocked", "timeout"],
)
async def test_delayed_post_sale_verification_is_read_only(first):
    from cloud_nte.game.modules.auction.sale import verify_sold_card

    end = Screen(
        "settlement", "", sale_price=720999, actual_value=523327, assets=38389543, reward=0
    )
    final = replace(end, assets=38912870)
    cleared = samples([hit("退出(81s)", 0.909, 0.927)], filters=(False,) * 6)
    stale = samples([hit("退出(85s)", 0.909, 0.927)], filters=(False,) * 5 + (True,))
    interim = {
        "partial": (Screen("settlement", ""), cleared),
        "filters": (final, stale),
        "unknown": (Screen("unknown", ""), cleared),
        "wrong_price": (replace(final, sale_price=720998), cleared),
        "wrong_wallet": (replace(final, assets=38912871), cleared),
        "blocked": (Screen("blocked", ""), cleared),
        "timeout": (end, stale),
    }[first]
    readings = [interim] * 8 if first == "timeout" else [interim, (final, cleared)]
    session = SimpleNamespace(read=AsyncMock(side_effect=readings), log=Mock())
    if first in {"wrong_price", "wrong_wallet", "blocked", "timeout"}:
        with pytest.raises(TaskError, match="出售后"):
            await verify_sold_card(session, end, 523327)
        assert session.read.await_count == (8 if first == "timeout" else 1)
    else:
        assert await verify_sold_card(session, end, 523327) == cleared
        assert session.read.await_count == 2


def test_sale_requires_verified_red_exclusion_and_price():
    hits = [
        *final_card(),
        hit("一键出售", 0.896, 0.85),
        hit("出售价值", 0.72, 0.813),
        hit("9,000", 0.818, 0.813),
    ]
    pair = samples(hits, filters=NONRED)
    end = classify_pair(*pair)
    assert selection(pair, end) == (NONRED, 9000)
    timed = [*hits]
    timed[-4] = replace(timed[-4], text="退出(10s)")
    assert selection(samples(timed, filters=NONRED), end) == (NONRED, 9000)
    timed[-4] = replace(timed[-4], text="退出(9s)")
    with pytest.raises(TaskError, match="剩余时间不足"):
        selection(samples(timed, filters=NONRED), end)
    for wrong in ((True,) * 6, None, (False,) * 6):
        with pytest.raises(TaskError):
            selection((pair[0], replace(pair[1], filters=wrong)), end)
    with pytest.raises(TaskError):
        selection(pair, replace(end, actual_value=5000))
    for title in ("出售", "购买并使用", "一键出售并退出"):
        with pytest.raises(TaskError):
            selection(
                samples(hits[:-3] + [hit(title, 0.896, 0.85)] + hits[-2:], filters=NONRED), end
            )


def test_instrument_panel_follows_compacted_row_and_selection_outline():
    f = frame()
    hsv = np.zeros_like(f.pixels)

    def border(i):
        y = 140 + i * 66
        for mark in (y - 16, y + 42):
            hsv[mark : mark + 2, 70:315] = (166, 100, 225)
        f.pixels = cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)

    border(2)
    assert selected_tool_row(f) == 2
    b = Screen("bidding", "", round_no=2, assets=1200000)
    hits = [
        *board(number=2),
        hit("仪器列表", 0.07, 0.151),
        hit("使用", 0.20, 0.89),
        hit("超级鉴定仪器", 0.16, 272 / 540),
    ]
    pair = samples(hits, tool_row=2)
    assert tool_choice(pair, b, "超级鉴定仪器") == 2
    assert tool_choice(pair, b, "超级品鉴仪器") is None
    assert tool_choice(samples(hits + [hit("购买", 0.13, 0.65)]), b, "超级鉴定仪器") is None
    border(3)
    assert selected_tool_row(f) is None


@pytest.mark.parametrize(
    "frames,remaining,clicks,checks",
    [
        ([31], 5, 1, 1),
        ([30, 30, 31], 5, 1, 3),
        ([30, 30, 30, 30, 30], 5, 1, 5),
        ([29, 31], 5, 0, 1),
        ([30, 29, 31], 5, 0, 2),
        ([30, 31], 0.30, 0, 1),
    ],
)
async def test_equal_frame_waits_before_one_input_and_never_after(
    monkeypatch, frames, remaining, clicks, checks
):
    from cloud_nte.game.modules.auction.controls import Controls

    source = iter(frames)
    game = SimpleNamespace(tap=AsyncMock())

    async def checkpoint():
        game.last_video = (time.monotonic(), next(source))

    game.checkpoint = AsyncMock(side_effect=checkpoint)
    monkeypatch.setattr(task.asyncio, "sleep", AsyncMock())
    controls = Controls(game)
    now = time.monotonic()
    controls.last_sample = Sample(30, now, "refreshed", [])
    action = controls.tap(0.91, 0.93, deliberate=True, deadline=now + remaining)
    if clicks:
        await action
        assert controls.last_input == frames[checks - 1]
    else:
        with pytest.raises(TaskError, match="视频未推进"):
            await action
        assert controls.last_input == 0
    assert game.tap.await_count == clicks
    assert game.checkpoint.await_count == checks
    assert controls.frame_rechecks == checks - 1


async def test_equal_frame_wait_propagates_account_conflict(monkeypatch):
    from cloud_nte.game.modules.auction.controls import Controls

    game = SimpleNamespace(last_video=(0, 30), tap=AsyncMock())
    game.checkpoint = AsyncMock(
        side_effect=[None, TaskError("account_in_use", "账号已在其他设备登录")]
    )
    monkeypatch.setattr(task.asyncio, "sleep", AsyncMock())
    controls = Controls(game)
    controls.last_sample = Sample(30, time.monotonic(), "refreshed", [])
    with pytest.raises(TaskError, match="账号已在其他设备登录"):
        await controls.tap(0.91, 0.93)
    game.tap.assert_not_awaited()
    assert controls.last_input == 0


async def test_instrument_click_uses_fresh_frame_but_animation_can_outlive_it(monkeypatch):
    from cloud_nte.game.modules.auction.controls import Controls

    # The game accepts Use on a frame 2.6s old, then plays a 4.5s reveal.
    wait = AsyncMock()
    monkeypatch.setattr(task.asyncio, "sleep", wait)
    game = SimpleNamespace(checkpoint=AsyncMock(), last_video=(0, 3), tap=AsyncMock())
    controls = Controls(game)
    now = time.monotonic()
    controls.last_sample = Sample(2, now - 2.6, "selected", [])
    await controls.tap(0.20, 0.89, settle=4.5, deadline=now + 3)
    game.tap.assert_awaited_once_with(0.20, 0.89, settle=0)
    wait.assert_awaited_once_with(4.5)
    with pytest.raises(TaskError, match="过期"):
        await controls.tap(0.20, 0.89, deadline=now - 1)
    assert game.tap.await_count == 1


@pytest.mark.parametrize(
    "problem", ["", "transient", "ambiguous", "wrong", "short", "wallet", "other_row"]
)
async def test_instrument_hover_must_clear_before_use(problem, monkeypatch):
    from cloud_nte.game.modules.auction.loadout import use_tool

    name = "超级鉴定仪器"
    hits = [
        *board(),
        hit("仪器列表", 0.07, 0.151),
        hit("使用", 0.20, 0.89),
        hit(name, 0.16, 338 / 540),
    ]
    panel = Screen("bidding", "", round_no=1, assets=1_200_000, seconds=40)
    origin = replace(samples(board())[0], captured_at=time.monotonic())
    log = Mock(rounds={})
    session = SimpleNamespace(
        controls=AsyncMock(),
        book=Mock(),
        log=log,
        available={name},
        consumed=[],
        pending_tool=None,
        report=Mock(),
    )
    reads = 0

    async def read(*, scene):
        nonlocal reads
        if scene in ("effect", "board"):
            assert (scene == "effect") == bool(session.pending_tool)
            return panel, samples([hit(name, 0.45, 0.54)])
        reads += 1
        if reads == 1:
            return None, samples(hits, tool_row=4)
        after = list(hits)
        if problem == "wallet":
            after[1] = hit("1,199,999", 0.92, 0.06)
        picked = 4 if problem == "other_row" else 3
        pair = samples(after, tool_row=picked)
        # Two rows were outlined during the real cursor transition.
        if problem in ("transient", "short", "wrong") and reads == 2:
            return None, (replace(pair[0], tool_row=None), pair[1])
        if problem == "wrong":
            return None, samples(after, tool_row=1)
        if not session.controls.leave_card.await_count or problem == "ambiguous":
            return None, (pair[0], replace(pair[1], tool_row=None))
        return None, pair

    session.read = read
    if problem == "short":
        # Enough time to select, too little to spend another pair on a fade.
        now = origin.captured_at
        monkeypatch.setattr(time, "monotonic", lambda: now + (9 if reads >= 2 else 0))
    await use_tool(session, 1, panel, (origin, origin), name)
    session.controls.leave_card.assert_awaited_once()
    use = problem in ("", "transient")
    assert session.controls.button.await_count == 1 + int(use)
    assert session.book.action.call_count == int(use)
    assert session.consumed == ([name] if use else [])
    if problem in ("transient", "wrong", "ambiguous"):
        assert reads == 3
    if problem in ("other_row", "short"):
        assert reads == 2


@pytest.mark.parametrize(
    "remaining,warm,use", [(28.55, True, True), (28, True, False), (28.55, False, False)]
)
async def test_selected_tool_keeps_slowest_keypad_budget(remaining, warm, use):
    from cloud_nte.game.modules.auction.loadout import use_tool
    from cloud_nte.game.modules.auction.scan import BidTiming

    name = "超级鉴定仪器"
    timing = BidTiming(submit=14.05)
    for _ in range(4):
        timing.observe_board(1.0)
    if warm:
        timing.tools.extend([10.5, 11.2])
    panel = Screen("bidding", "", round_no=1, assets=1_200_000, seconds=40)
    hits = [
        *board(),
        hit("仪器列表", 0.07, 0.151),
        hit("使用", 0.20, 0.89),
        hit(name, 0.16, 338 / 540),
    ]
    session = SimpleNamespace(
        controls=AsyncMock(),
        book=Mock(),
        log=Mock(rounds={}),
        available={name},
        consumed=[],
        pending_tool=None,
        report=Mock(),
        bid_timing=timing,
        read=AsyncMock(
            side_effect=[
                (None, samples(hits, tool_row=3)),
                (replace(panel, seconds=21), samples([hit(name, 0.45, 0.54)])),
            ]
        ),
    )
    origin = replace(samples(board())[0], captured_at=time.monotonic() - 40 + remaining)
    await use_tool(session, 1, panel, (origin, origin), name)
    assert session.controls.button.await_count == 1 + int(use)
    assert session.book.action.call_count == int(use)
    assert session.consumed == ([name] if use else [])


@pytest.mark.parametrize("case", ["open", "miss", "short", "same", "round", "wallet", "seat"])
async def test_missed_instrument_opening_uses_the_live_board_at_most_once(case):
    from cloud_nte.game.modules.auction.loadout import use_tool

    name = "超级品鉴仪器"
    opening = Screen("bidding", "", round_no=2, seat_no=2, assets=1_200_000, seconds=39)
    seconds = {"short": 27, "same": 39}.get(case, 36)
    changed = {"round": dict(round_no=3), "wallet": dict(assets=1), "seat": dict(seat_no=3)}
    current = replace(opening, seconds=seconds, **changed.get(case, {}))
    now = time.monotonic()
    origin = replace(samples(board())[0], captured_at=now - 3)
    a, b = samples(board(number=2, seconds=seconds))
    fresh = replace(a, captured_at=now - 0.2), replace(b, captured_at=now)
    reads = [(current, fresh)]
    latest = (replace(opening, seconds=23), samples(board(number=2, seconds=23)))
    if case == "open":
        hits = [
            *board(number=2, seconds=34),
            hit("仪器列表", 0.07, 0.151),
            hit("使用", 0.20, 0.89),
            hit(name, 0.16, 206 / 540),
        ]
        reads.append((None, samples(hits, tool_row=1)))
        latest = (latest[0], samples([hit(name, 0.45, 0.54)]))
    if case in ("open", "miss"):
        reads.append(latest)
    session = SimpleNamespace(
        controls=AsyncMock(),
        book=Mock(),
        log=Mock(rounds={}),
        available={name},
        consumed=[],
        pending_tool=None,
        report=Mock(),
        read=AsyncMock(side_effect=reads),
    )
    result = await use_tool(session, 4, opening, (origin, origin), name)
    clicks = session.controls.button.await_args_list
    labels = [call.args[2] for call in clicks]
    if case in ("open", "miss"):
        assert result == latest
        assert clicks[1].args[0] is fresh and clicks[1].kwargs["deliberate"]
        assert labels == (["仪器", "仪器", "使用"] if case == "open" else ["仪器", "仪器"])
    else:
        assert result == (None if case in changed else (current, fresh))
        assert labels == ["仪器"]
    assert session.read.await_count == len(reads)
    assert session.book.action.call_count == int(case == "open")
    assert session.consumed == ([name] if case == "open" else [])


@pytest.mark.parametrize(
    "case", ["retry", "stuck", "short", "round", "wallet", "row", "receipt", "stale", "prompt"]
)
async def test_selected_instrument_retry_is_bound_to_one_slot_and_round(case):
    from cloud_nte.game.modules.auction.loadout import use_tool

    name = "超级鉴定仪器"
    opening = Screen("bidding", "", round_no=1, assets=1_200_000, seconds=43)
    panel = [
        hit("仪器列表", 0.07, 0.151),
        hit("使用", 0.20, 0.89),
        hit(name, 0.16, 338 / 540),
    ]
    original = samples(board() + panel, tool_row=3)
    now = time.monotonic()
    origin = replace(original[0], captured_at=now)
    hits = board(seconds=23 if case == "short" else 34, number=2 if case == "round" else 1)
    if case == "wallet":
        hits[1] = hit("1,190,000", 0.92, 0.06)
    if case == "prompt":
        hits.append(hit("确认", 0.55, 0.65))
    if case == "receipt":
        hits.append(hit(name, 0.45, 0.54))
    a, b = samples(hits + panel, tool_row=3)
    stuck = (
        replace(a, video_frames=4 if case == "stale" else 3, captured_at=now - 0.3),
        replace(b, video_frames=4, captured_at=now, tool_row=None if case == "row" else 3),
    )
    unknown = Screen("unknown", "仪器列表")
    current = replace(opening, seconds=22)
    back = samples([hit(name, 0.45, 0.54)] if case == "retry" else board(seconds=22))
    reads = [(unknown, original), (unknown, stuck)]
    if case == "stuck":
        reads.append((unknown, stuck))
    reads.append((current, back))
    session = SimpleNamespace(
        controls=AsyncMock(),
        book=Mock(),
        log=Mock(rounds={}),
        report=Mock(),
        available={name},
        pending_tool=None,
        consumed=[],
        read=AsyncMock(side_effect=reads),
    )
    assert await use_tool(session, 10, opening, (origin, origin), name) == (current, back)
    uses = [c for c in session.controls.button.await_args_list if c.args[-1] == "使用"]
    assert len(uses) == (2 if case in ("retry", "stuck") else 1)
    assert all(c.kwargs["deliberate"] for c in uses)
    if len(uses) == 2:
        assert uses[1].args[0] is stuck
    if case in ("short", "stuck"):
        assert session.controls.tap.await_args.args == (347 / 960, 79 / 540)
    else:
        session.controls.tap.assert_not_awaited()
    session.book.action.assert_called_once_with(
        10, "instrument_1", 1_200_000, 10000, instrument=name
    )
    assert session.consumed == ([name] if case == "retry" else [])
    assert session.pending_tool == (None if case == "retry" else (name, 1))


@pytest.mark.parametrize("stale", [True, False])
async def test_second_instrument_needs_its_own_receipt(stale):
    from cloud_nte.game.modules.auction.loadout import use_tool

    first, name = "超级鉴定仪器", "超级品鉴仪器"
    panel = Screen("bidding", "", round_no=2, assets=1_200_000, seconds=44)
    hits = [
        *board(number=2),
        hit("仪器列表", 0.07, 0.151),
        hit("使用", 0.20, 0.89),
        hit(name, 0.16, 206 / 540),
    ]
    origin = replace(samples(hits)[0], captured_at=time.monotonic())
    effect = [hit(first, 0.45, 0.54)]
    if not stale:
        effect.append(hit(name, 0.45, 0.64))
    session = SimpleNamespace(
        controls=AsyncMock(),
        book=Mock(),
        log=Mock(rounds={1: {"instrument": first}}),
        available={name},
        consumed=[first],
        pending_tool=None,
        report=Mock(),
        read=AsyncMock(side_effect=[(None, samples(hits, tool_row=1)), (panel, samples(effect))]),
    )
    await use_tool(session, 1, panel, (origin, origin), name)
    session.book.action.assert_called_once_with(
        1, "instrument_2", 1_200_000, 10_000, instrument=name
    )
    assert session.controls.button.await_count == 2
    assert session.pending_tool == ((name, 2) if stale else None)
    assert session.consumed == ([first] if stale else [first, name])
    assert sum(TOOLS[n] for n in session.consumed) == (10_000 if stale else 20_000)


@pytest.mark.parametrize("problem", ["", "same", "short", "seat", "wallet", "timer"])
async def test_instrument_effect_rechecks_moving_grid_without_reuse(problem):
    from cloud_nte.game.modules.auction.loadout import use_tool

    name = "超级鉴定仪器"
    panel = Screen(
        "bidding",
        "",
        round_no=1,
        seat_no=1,
        assets=33_746_537,
        seconds=42,
        field="天黑了",
        lot="完整的保险箱",
        estimate=112_377,
    )
    hits = [
        *board(),
        hit("仪器列表", 0.07, 0.151),
        hit("使用", 0.20, 0.89),
        hit(name, 0.16, 338 / 540),
    ]
    hits[1] = hit("33,746,537", 0.92, 0.06)
    origin = replace(samples(board())[0], captured_at=time.monotonic())
    current = replace(panel, seconds=21 if problem == "short" else 32, estimate=231_970)
    receipt = samples([hit(name, 0.45, 0.54)], red_origins=((0, 4),), gold_origins=((2, 8),))
    moving = (replace(receipt[0], red_origins=(), gold_origins=()), receipt[1])
    next_panel = replace(current, seconds=29)
    if problem in ("seat", "wallet", "timer"):
        next_panel = replace(
            next_panel,
            **{"seat": dict(seat_no=2), "wallet": dict(assets=1), "timer": dict(seconds=33)}[
                problem
            ],
        )
    log = Mock(rounds={})
    session = SimpleNamespace(
        controls=AsyncMock(),
        book=Mock(),
        log=log,
        available={name},
        consumed=[],
        pending_tool=None,
        report=Mock(),
        read=AsyncMock(
            side_effect=[
                (None, samples(hits, tool_row=3)),
                (current, receipt if problem == "same" else moving),
                (next_panel, receipt),
            ]
        ),
    )
    result = use_tool(session, 1, panel, (origin, origin), name)
    if problem in ("seat", "wallet", "timer"):
        with pytest.raises(TaskError):
            await result
    elif problem in ("same", "short"):
        assert (await result)[0] == current
        assert session.read.await_count == 2
    else:
        assert await result == (next_panel, receipt)
    assert session.controls.button.await_count == 2
    session.book.action.assert_called_once()
    assert session.consumed == [name]


def kit(used, assets):
    return [
        hit("仪器组合", 0.07, 0.15),
        hit("内含下列仪器", 0.307, 0.23),
        hit(f"{assets:,}", 0.201, 0.06),
        *(hit(t, 0.35, y) for t, y in TOOL_ROWS.items()),
        *(hit("已使用", 0.531, TOOL_ROWS[t]) for t in used),
        hit(f"{sum(TOOLS[t] for t in used):,}", 0.24, 0.893),
        hit("一键补全" if used else "使用", 0.38, 0.893),
    ]


@pytest.mark.parametrize("case", ["missing", "present", "conflict", "low", "short", "other"])
def test_kit_assets_crop_only_fills_a_missing_line(case):
    used = ("超级鉴定仪器",)
    hits = kit(used, 11999979)
    if case == "conflict":
        hits[2] = hit("11,999,979", 0.201, 0.06, 0.70)
    elif case != "present":
        hits.pop(2)
    if case == "other":
        hits.pop(0)
    vision = Mock()
    vision.text_line.return_value = (
        "11,99,979" if case == "short" else "11,999,979",
        0.91 if case == "low" else 0.98,
    )
    actual = task.kit_assets_line(frame(), vision, hits)
    if case in ("missing", "short", "low"):
        vision.text_line.assert_called_once()
        assert vision.text_line.call_args.args[0].shape == (23, 101, 3)
    else:
        vision.text_line.assert_not_called()
    if case == "missing":
        assert kit_info(actual) == (used, 10000, 11999979)
    else:
        assert actual is hits


@pytest.mark.parametrize("valid", [True, False])
async def test_complete_kit_uses_scrollbar_and_verifies_footer_before_selecting(valid):
    controls = AsyncMock()
    lobby = samples([hit(KIT, 0.68, 0.731)])
    page = [hit("仪器组合", 0.07, 0.15), hit("6,000,000", 0.20, 0.06)]
    top = samples([*page, hit("初级泛用仪器组", 0.09, 0.24), hit("购买并使用", 0.38, 0.89)])
    bottom = samples(
        [*page, hit(KIT, 0.09, 0.366), hit("至尊仪器组" if valid else "进阶泛用仪器组", 0.08, 0.69)]
    )
    selected = samples(kit([], 6000000))
    session = SimpleNamespace(
        controls=controls, read=AsyncMock(side_effect=[(None, p) for p in (top, bottom, selected)])
    )
    request = read_kit(session, SimpleNamespace(assets=6000000), lobby)
    if valid:
        assert await request == (selected, ((), 0, 6000000))
        assert controls.button.await_count == 1 and controls.button.await_args.args[-1] == KIT
    else:
        with pytest.raises(TaskError, match="列表末尾"):
            await request
        controls.button.assert_not_awaited()
    assert controls.tap.await_count == 2
    assert controls.tap.await_args.args == (226 / 960, 426 / 540)


def test_refill_prompt_ignores_background_except_for_transaction_or_network_warning():
    popup = modal("是否消耗10，000金贝铢一键补全？")
    uid = hit("UID:123456789012", 0.048, 0.989)
    first, second = samples([*popup, uid])
    assert refill_prompt((first, second), 10_000)
    assert refill_prompt((first, replace(second, hits=popup)), 10_000)
    assert not refill_prompt((first,), 10_000)
    for extra in (
        replace(uid, x=0.5),
        replace(uid, y=0.9),
        replace(uid, score=0.8),
        replace(uid, text="UID:123"),
    ):
        assert refill_prompt((first, replace(second, hits=[*popup, extra])), 10_000)
    assert refill_prompt((first, replace(second, hits=[*popup, uid, uid])), 10_000)
    for extra in (
        replace(uid, x=0.5, y=0.5),
        replace(uid, text="UID:123456789012确认购买"),
        replace(uid, text="网络异常"),
        replace(uid, text="确认出售"),
    ):
        assert not refill_prompt((first, replace(second, hits=[*popup, extra])), 10_000)
    for hits in (
        [*popup, uid, hit("确认购买", 0.5, 0.4)],
        [*popup[:-1], uid],
        [*modal("是否消耗20,000金贝铢一键补全？"), uid],
    ):
        assert not refill_prompt((first, replace(second, hits=hits)), 10_000)


def test_refill_requires_same_gold_amount_and_no_extra_button():
    valid = modal("是否消耗20,000金贝铢一键补全？")
    assert refill_prompt(samples(valid), 20000)
    assert not refill_prompt(samples(valid), 10000)
    assert not refill_prompt(samples(valid + [hit("购买并使用", 0.52, 0.45)]), 20000)
    for other in (
        "是否消耗20,000一键补全？",
        "是否消耗20,000方斯一键补全？",
        "是否消耗20,000金贝铢购买？",
    ):
        assert not refill_prompt(samples(modal(other)), 20000)


@pytest.mark.parametrize(
    "fault", ["", "missing", "weak", "twice", "changed", "network", "movement", "empty", "kit"]
)
async def test_verified_refill_auto_returns_to_lobby_and_does_not_press_escape(fault, monkeypatch):
    monkeypatch.setattr(task.asyncio, "sleep", AsyncMock())
    used = ("超级品鉴仪器", "超级鉴定仪器")
    assert kit_info(kit(used, 6000000)) == (used, 20000, 6000000)
    pair = samples([hit(KIT, 0.68, 0.731)])
    h = Screen("lobby", "", venue="真珠场", assets=6000000)
    prompt = modal("是否消耗20,000金贝铢一键补全？")
    now = time.monotonic()
    a, b = samples(prompt)
    a, b = replace(a, captured_at=now - 0.4), replace(b, captured_at=now - 0.3)
    altered = list(prompt)
    if fault in ("missing", "twice"):
        del altered[1]
    if fault == "weak":
        altered[1] = replace(altered[1], score=0.89)
    if fault == "changed":
        altered = modal("是否消耗10,000金贝铢一键补全？")
    if fault == "network":
        altered.append(hit("网络异常", 0.45, 0.5))
    if fault == "movement":
        altered[-1] = replace(altered[-1], x=0.617)
    if fault == "empty":
        altered = []
    if fault == "kit":
        altered = kit(used, h.assets)
    first = (a, replace(b, hits=altered))
    second = (
        replace(
            a, video_frames=3, captured_at=now - 0.2, hits=altered if fault == "twice" else prompt
        ),
        replace(b, video_frames=4, captured_at=now - 0.1),
    )
    after = replace(h, assets=5980000)
    session = SimpleNamespace(
        game=SimpleNamespace(press=AsyncMock()),
        log=Mock(),
        controls=AsyncMock(),
        read=AsyncMock(
            side_effect=[
                (None, samples(kit(used, h.assets))),
                (None, first),
                *([(None, second)] if fault else []),
                (after, pair),
            ]
        ),
        settings=AuctionConfig(mode="red", instruments="refill"),
        spent=0,
        lobby=AsyncMock(return_value=(after, pair)),
        book=Mock(),
        report=Mock(),
    )
    if fault in ("twice", "changed", "network"):
        with pytest.raises(TaskError):
            await prepare_kit(session, h, pair, 1)
        assert session.read.await_count == (3 if fault == "twice" else 2)
        session.book.action.assert_not_called()
        assert [call.args[2] for call in session.controls.button.await_args_list] == ["一键补全"]
        assert len(session.report.call_args.kwargs["refill_scores"]) == 2
        return
    returned, _ = await prepare_kit(session, h, pair, 1)
    assert session.read.await_count == (4 if fault else 3)
    assert session.lobby.await_args.kwargs["observed"] == (after, pair)
    assert [call.args[2] for call in session.controls.button.await_args_list] == [
        "一键补全",
        "确认",
    ]
    assert session.controls.button.await_args_list[0].kwargs["settle"] == 1.8
    assert returned.assets == 5980000 and session.available == set(TOOLS)
    assert session.spent == session.refill == 20000
    session.game.press.assert_not_awaited()
    session.book.action.assert_called_once_with(1, "refill", 6000000, 20000, items=used)


def _refill_session(tmp_path, monkeypatch, *steps):
    from cloud_nte.game.modules.auction.session import AuctionSession

    # Game 42: only the 10,000 identification tool was marked as used.
    before = 7_746_571
    used = ("超级鉴定仪器",)
    opening = kit(used, before)
    opening[-1] = hit("一键补全", 736 / 1920, 964 / 1080)
    prompt = modal("是否消耗10,000金贝铢一键补全？")

    def lobby(assets):
        hits = hall()
        hits[4] = hit(f"{assets:,}", 0.73, 0.06)
        hits[5] = hit("当前：真珠场", 0.71, 0.57)
        return [*hits, hit(KIT, 0.68, 0.731)]

    screens = {
        "kit": opening,
        "popup": prompt,
        "loading": prompt[:-1],
        "before": lobby(before),
        "after": lobby(before - 10_000),
        "changed": kit(used, before - 10_000),
        "other": kit(("超级品鉴仪器",), before),
        "wrong": modal("是否消耗20,000金贝铢一键补全？"),
        "extra": [*prompt, hit("额外文字", 0.56, 0.53, 0.3)],
        "paid": [*prompt, hit("使用付费时长", 0.85, 0.05, 0.4)],
        "debit": [*prompt, hit("7,736,571", 0.20, 0.06)],
        "restored": [*prompt, hit("使用", 0.38, 0.893)],
        "wrong_wallet": lobby(before - 20_000),
    }
    game = sea_game(tmp_path, monkeypatch, *(screens[k] for k in ("before", "kit", *steps)))
    session = AuctionSession(
        game, AuctionConfig(mode="red", assistant="小吱", instruments="refill")
    )
    session.book.begin()
    session.book.action = Mock(wraps=session.book.action)
    session.log.begin_match(42)
    return session


@pytest.mark.parametrize("changed", [False, True])
@pytest.mark.parametrize("transition", [False, True])
async def test_venue_selector_reopens_only_from_unchanged_lobby(
    tmp_path, monkeypatch, changed, transition
):
    from cloud_nte.game.modules.auction.session import AuctionSession

    original = classify(hall())
    other = replace(original, assets=original.assets - 100) if changed else original
    cards = Screen("venues", "")
    session = AuctionSession(sea_game(tmp_path, monkeypatch), AuctionConfig(mode="red"))
    session.controls.button = AsyncMock()
    session.lobby = AsyncMock(return_value=(replace(original, venue="真珠场"), []))
    reads = [(original, []), (other, []), (cards, [])]
    if transition:
        reads = [(Screen("unknown", ""), []), *reads[:2], (original, []), (cards, [])]
    session.read = AsyncMock(side_effect=reads)
    action = session.select(original, [], "真珠场")
    if changed:
        with pytest.raises(TaskError, match="会场卡片"):
            await action
    else:
        assert (await action)[0].venue == "真珠场"
    assert [c.args[2] for c in session.controls.button.await_args_list] == (
        ["选择会场"] if changed else ["选择会场", "选择会场", "真珠场"]
    )


@pytest.mark.parametrize(
    "steps, opens, confirms",
    [
        (["kit", "popup", "after"], 1, 1),  # delayed opening
        (["kit", "kit", "popup", "after"], 2, 1),
        (["kit", "kit", "popup", "popup", "after"], 2, 2),
        (["kit"] * 4 + ["popup"] * 3 + ["after"], 3, 3),
        (["popup", "loading", "after"], 1, 1),
        (["popup", "before", "after"], 1, 1),  # lobby before wallet refresh
        (["kit"] * 6 + ["before"], 3, 0),  # no preview, no charge, stock only
    ],
)
async def test_refill_missed_clicks_share_one_intent(tmp_path, monkeypatch, steps, opens, confirms):
    session = _refill_session(tmp_path, monkeypatch, *steps)
    page, pair = await session.lobby()
    result, _ = await prepare_kit(session, page, pair, 42)
    assert [c.args for c in session.game.tap.await_args_list] == [
        (0.732, 0.778),
        *[(736 / 1920, 964 / 1080)] * opens,
        *[(0.6, 0.66)] * confirms,
    ]
    assert session.refill == session.spent == (10_000 if confirms else 0)
    assert result.assets == page.assets - session.refill
    if confirms:
        session.book.action.assert_called_once_with(
            42, "refill", 7_746_571, 10_000, items=("超级鉴定仪器",)
        )
        assert session.available == set(TOOLS)
        session.game.press.assert_not_awaited()
    else:
        session.book.action.assert_not_called()
        assert "超级鉴定仪器" not in session.available
        session.game.press.assert_awaited_once_with("Escape", settle=0.55)


@pytest.mark.parametrize(
    "steps, confirms",
    [
        (["kit", "changed"], 0),
        (["kit", "other"], 0),
        (["wrong"], 0),
        (["extra"], 0),
        (["paid"], 0),
        (["popup", "wrong"], 1),
        (["popup", "extra"], 1),
        (["popup", "paid"], 1),
        (["popup", "restored"], 1),
        (["popup", "debit"], 1),
        (["popup", "wrong_wallet"], 1),
        (["popup", "loading", "popup"], 1),
        (["popup"] * 4, 3),
    ],
)
async def test_refill_never_replays_an_uncertain_charge(tmp_path, monkeypatch, steps, confirms):
    session = _refill_session(tmp_path, monkeypatch, *steps)
    page, pair = await session.lobby()
    with pytest.raises(TaskError):
        await prepare_kit(session, page, pair, 42)
    assert session.game.tap.await_count == 2 + confirms
    assert session.book.action.call_count == int(bool(confirms))
    assert session.spent == session.refill == 0
    session.game.press.assert_not_awaited()


@pytest.mark.parametrize("stalled", ["counter", "age", "time"])
async def test_stale_refill_prompt_only_waits_for_wallet(tmp_path, monkeypatch, stalled):
    session = _refill_session(tmp_path, monkeypatch, "popup", "popup", "after")
    read = session.read
    previews = []

    async def stale_read(**options):
        view, pair = await read(**options)
        if refill_prompt(pair, 10_000):
            previews.append(pair)
            if len(previews) == 2:
                a, b = pair
                if stalled == "counter":
                    a = replace(a, video_frames=b.video_frames)
                elif stalled == "age":
                    b = replace(b, captured_at=b.captured_at - 10)
                    a = replace(a, captured_at=a.captured_at - 10)
                else:
                    a = replace(a, captured_at=previews[0][-1].captured_at)
                pair = a, b
        return view, pair

    session.read = stale_read
    page, pair = await session.lobby()
    result, _ = await prepare_kit(session, page, pair, 42)
    assert result.assets == 7_736_571 and len(previews) == 2
    assert session.game.tap.await_count == 3
    session.book.action.assert_called_once()


@pytest.mark.parametrize("complete", [True, False])
def test_interrupted_refill_needs_exact_wallet_and_same_inventory(tmp_path, complete):
    ctx = SimpleNamespace(expected_uid="one", run_id="r", artifact_dir=tmp_path / "artifacts")
    b = SessionBook(ctx)
    b.begin()
    used = ("超级品鉴仪器",)
    b.action(1, "refill", 7000000, 10000, items=used)
    with pytest.raises(TaskError):
        b.reconcile_refill(1, assets=6990001, price=None, used=())
    ctx.run_id = "new"
    with pytest.raises(TaskError):
        SessionBook(ctx).begin()
    debit = b.reconcile_refill(
        1,
        assets=6990000 if complete else 7000000,
        price=None if complete else 10000,
        used=() if complete else used,
    )
    assert debit == (10000 if complete else 0)
    with pytest.raises(TaskError):
        b.reconcile_refill(1, assets=6990000, price=None, used=())
    assert standalone_refills(b.path, "two", 0, time.time() + 1) == 0
    assert standalone_refills(b.path, "one", 0, time.time() + 1) == debit
    assert analysis([], unassigned=debit)["summary"]["cash"] == -debit
    SessionBook(ctx).begin()


def test_descriptors_require_matching_layout_and_fresh_notice_region():
    d = descriptors()
    assert set(("2", "00", "0000", "出价", "确认出价", "跳过动画", "regular", "italic")) <= d.keys()
    assert keypad_lines(frame(), Mock()) is None


@pytest.mark.parametrize("animation", [True, False])
@pytest.mark.parametrize("conflict", ["", "crop", "detector", "missing"])
def test_joined_sevens_on_1080p_card_require_independent_price(animation, conflict):
    from cloud_nte.game.modules.auction.templates import card_numbers, hud
    from cloud_nte.game.modules.auction.vision import can_skip_animation

    # Game 40. The detector omitted the price, and downsampling merged 77.
    f = SimpleNamespace(width=1920, height=1080, pixels=np.zeros((1080, 1920, 3), np.uint8))
    if conflict != "missing":
        tile = Path(__file__).parent / "fixtures/auction/settlement-977999.png"
        f.pixels[514:570, 96:404] = load_template(tile)
    hits = final_card(assets=26286382, price=977999, value=630526)
    hits = [h for h in hits if h.text != "977,999"]
    if animation:
        hits = hits[:-2]
    hits.append(hit("跳过动画", 0.755, 0.928))
    if conflict == "detector":
        hits.append(hit("977,998", 0.11, 0.51))
    vision = Mock()
    vision.text_line.return_value = ("977,998" if conflict == "crop" else "977,999", 0.995)
    hits, numbers = hud(f, hits)
    assert numbers.get("price") == (None if conflict == "missing" else 977999)
    pair = samples(card_numbers(f, vision, hits, numbers), numbers=numbers)
    assert can_skip_animation(pair) == (animation and not conflict)
    end = classify_pair(*pair)
    if not animation and not conflict:
        assert (end.sale_price, end.actual_value, end.assets) == (977999, 630526, 26286382)
    else:
        assert end.sale_price is None


@pytest.mark.parametrize("price", ["1", "7"])
@pytest.mark.parametrize("reward", ["0", "9"])
async def test_single_digit_price_and_weak_zero_need_independent_matches(price, reward):
    from cloud_nte.game.modules.auction.templates import card_numbers
    from cloud_nte.game.modules.auction.vision import can_skip_animation

    vision = Mock()
    hits = [h for h in final_card(price=1, value=4548597) if h.text != "1"]
    hits[-2:-1] = [hit("奖励金获取：", 0.48, 0.937), hit("0", 0.545, 0.937, 0.754)]
    vision.text_line.return_value = (f"奖励金获取：{reward}", 0.99)
    card = await task.read_reward_line(SimpleNamespace(vision=vision), frame(), hits)
    vision.text_line.return_value = (price, 0.98)
    numbers = {"price": 1}
    end = classify_pair(*samples(card_numbers(frame(), vision, card, numbers), numbers=numbers))
    assert end.sale_price == (1 if price == "1" else None)
    assert end.reward == (0 if price == "1" and reward == "0" else None)
    animation = hits[:-3] + [hit("跳过动画", 0.755, 0.928)]
    pair = samples(card_numbers(frame(), vision, animation, numbers), numbers=numbers)
    assert can_skip_animation(pair) == (price == "1")
    assert classify_pair(*pair).sale_price is None


def test_missing_italic_final_value_needs_both_numeric_readings_and_timed_card():
    from cloud_nte.game.modules.auction.templates import card_numbers

    vision = Mock()
    vision.text_line.return_value = ("999,729", 0.93)
    hits = [hit("竞拍结束", 0.1, 0.155), hit("退出（43s）", 0.91, 0.928)]
    f = frame()
    numbers = {"value": 999729}
    assert card_numbers(f, vision, hits, numbers)[-1].text == "999,729"
    assert card_numbers(f, vision, hits, {"value": 9997290}) == hits
    assert card_numbers(f, vision, hits[:1], numbers) == hits[:1]
    conflict = hits + [hit("999,720", 0.30, 0.5)]
    assert card_numbers(f, vision, conflict, numbers) == conflict
    vision.text_line.return_value = ("999,729", 0.82)
    assert card_numbers(f, vision, hits, numbers) == hits


def test_rotated_amount_needs_upright_pixels_and_corroboration():
    from cloud_nte.game.modules.auction.templates import card_numbers, history_numbers

    f = frame()
    vision = Mock()
    vision.text_line.return_value = ("1,999,999", 0.99)
    hits = [hit("最高出价", 714 / 960, 154 / 540), hit("666′666", 714 / 960, 172 / 540)]
    assert history_numbers(f, vision, hits)[1].text == "1,999,999"
    assert history_numbers(f, vision, hits[1:]) == hits[1:]
    card = [hit("退出（43s）", 0.91, 0.928), hit("666′666", 0.1, 0.5)]
    assert card_numbers(f, vision, card, {"price": 1999999})[-1].text == "1,999,999"
    assert card_numbers(f, vision, card, {"price": 999999}) == card
    vision.text_line.side_effect = [("1,999,999", 0.99), ("999,999", 0.99)]
    assert history_numbers(f, vision, hits) == hits


def test_history_time_needs_both_local_reads_to_match_the_original():
    from cloud_nte.game.modules.auction.templates import history_numbers

    clock = hit("23:30:40", 128 / 960, 176 / 540, 0.927)
    hits = [hit("最高出价", 0.744, 153 / 540), clock]
    vision = Mock()
    vision.text_line.return_value = ("23:30:40", 0.975)
    assert history_numbers(frame(), vision, hits)[1].score >= 0.96
    vision.text_line.side_effect = [("23:30:40", 0.975), ("23:30:48", 0.99)]
    assert history_numbers(frame(), vision, hits) == hits


@pytest.mark.parametrize("last", ["21:12:21", "21:12:27"])
def test_history_clock_can_retry_with_more_vertical_margin_only_on_agreement(last):
    from cloud_nte.game.modules.auction.templates import history_numbers

    stamp = "21:12:21"
    hits = [hit("最高出价", 0.744, 302 / 540), hit(stamp, 128 / 960, 324 / 540, 0.927)]
    vision = Mock()
    vision.text_line.side_effect = [(stamp, 0.948), (stamp, 0.938), (stamp, 0.975), (last, 0.971)]
    result = history_numbers(frame(), vision, hits)
    assert (result[1].score >= 0.96) == (last == stamp)
    assert result[1].text == stamp


@pytest.mark.parametrize("reader", [task.board_texts, task.keypad_texts])
async def test_reread_changed_central_animation_and_reject_new_prompt(monkeypatch, reader):
    first, second = frame(), frame()
    game = SimpleNamespace(vision=Mock(), browser=SimpleNamespace(input=AsyncMock()))
    monkeypatch.setattr(task, "board_lines", lambda *args: board())
    monkeypatch.setattr(task, "keypad_lines", lambda *args: keypad())
    assert await reader(game, second, first)
    game.vision.text.assert_not_called()
    second.pixels[250:270, 410:640] = 201
    game.vision.text.return_value = notice_ocr("抽牌！", "拍卖师公开情报")
    assert await reader(game, second, first)
    assert game.vision.text.call_count == 1
    game.vision.text.return_value = notice_ocr("确认购买")
    assert await reader(game, second, first) is None
    game.vision.text.return_value = notice_ocr("账号已在其他设备登录", "此客户端被强制下线")
    with pytest.raises(TaskError):
        await reader(game, second, first)
    assert game.vision.text.call_count == 3


async def test_changed_notice_with_no_controls_requires_full_frame():
    a, b = frame(), frame()
    b.pixels[240:302, 316:647] = 255
    game = SimpleNamespace(vision=Mock())
    assert await task.keypad_texts(game, b, a) is None
    assert await task.board_texts(game, b, a) is None
    game.vision.text_line.assert_not_called()


def notice_ocr(*words):
    return {
        "texts": words,
        "scores": [0.99] * len(words),
        "boxes": [
            [[100, 28 + i * 15], [300, 28 + i * 15], [300, 40 + i * 15], [100, 40 + i * 15]]
            for i in range(len(words))
        ],
    }


@pytest.mark.parametrize("reader, key", [(task.board_texts, False), (task.keypad_texts, True)])
async def test_narrow_reads_check_full_notice_before_accepting_controls(monkeypatch, reader, key):
    game = SimpleNamespace(vision=Mock(), browser=SimpleNamespace(input=AsyncMock()))
    monkeypatch.setattr(task, "board_lines", lambda *args: board())
    monkeypatch.setattr(task, "keypad_lines", lambda *args: keypad())
    game.vision.text.return_value = notice_ocr("确认购买")
    assert await reader(game, frame(), None) is None
    crop = game.vision.text.call_args.args[0]
    assert crop.shape == (480, 480, 3)
    game.vision.text.return_value = notice_ocr("账号已在其他设备登录", "此客户端被强制下线")
    with pytest.raises(TaskError) as e:
        await reader(game, frame(), None)
    assert e.value.code == "account_in_use"
    game.browser.input.release.assert_awaited_once()
    game.vision.text.return_value = notice_ocr("本局情报")
    accepted = await reader(game, frame(), None)
    assert classify(accepted).phase == ("cleared" if key else "bidding")


@pytest.mark.parametrize("number,accept", [(None, False), (80000, False), (8000, True)])
async def test_cropped_filled_keypad_requires_an_independent_exact_number(
    monkeypatch, number, accept
):
    game = SimpleNamespace(vision=Mock())
    game.vision.text.return_value = notice_ocr()
    monkeypatch.setattr(task, "keypad_lines", lambda *args: keypad("8,000"))
    monkeypatch.setattr(task, "hud", lambda f, h: (h, {} if number is None else {"amount": number}))
    assert bool(await task.keypad_texts(game, frame(), None)) is accept


def high_warning(label="3，481，977"):
    return modal(f"检测到当前出价{label}疑似异常过高，是否确认出价？")


@pytest.mark.parametrize("width", [960, 1280, 1920])
@pytest.mark.parametrize("color", [(141, 72, 246), (214, 214, 214)])
def test_high_bid_button_needs_two_matching_flanks_and_edges(width, color):
    # The 2,146,302 prompt was white before input; 2,082,004 was pink after it.
    pixels = np.zeros((1080, 1920, 3), dtype=np.uint8)
    pixels[685:739, 999:1321] = color
    pixels[698:728, 1130:1190] = 255 if color[0] == 141 else 35
    height = width * 9 // 16
    f = SimpleNamespace(width=width, height=height, pixels=cv2.resize(pixels, (width, height)))
    assert task.warning_button_visible(f)
    f.pixels = cv2.resize(np.roll(pixels, -21, axis=0), (width, height))
    assert not task.warning_button_visible(f)
    f.pixels = np.full_like(f.pixels, color)
    assert not task.warning_button_visible(f)
    pixels[685:739, 1195:] = (214, 214, 214) if color[0] == 141 else (141, 72, 246)
    f.pixels = cv2.resize(pixels, (width, height))
    assert not task.warning_button_visible(f)
    pixels[:, 1195:] = 255
    f.pixels = cv2.resize(pixels, (width, height))
    assert not task.warning_button_visible(f)


@pytest.mark.parametrize(
    "case, clicks",
    [
        ("cleared", 1),
        ("lost", 2),
        ("lost_twice", 3),
        ("stuck", 3),
        ("mixed", 1),
        ("gone", 1),
        ("changed", 1),
        ("crop", 1),
        ("badge", 1),
        ("revealed", 1),
        ("dim", 1),
        ("stale", 1),
        ("expired", 1),
        ("budget", 1),
        ("no_button", 1),
    ],
)
async def test_high_bid_retries_only_a_continuous_fresh_exact_modal(
    tmp_path, monkeypatch, case, clicks
):
    from cloud_nte.game.modules.auction import controls, session

    now, amount = 100.0, 2_082_004
    clock = SimpleNamespace(monotonic=lambda: now)
    monkeypatch.setattr(session, "time", clock)
    monkeypatch.setattr(controls, "time", clock)
    monkeypatch.setattr(session.asyncio, "sleep", AsyncMock())
    ctx = SimpleNamespace(expected_uid="a", artifact_dir=tmp_path, run_id="test", emit=Mock())
    game = SimpleNamespace(ctx=ctx, checkpoint=AsyncMock(), tap=AsyncMock())
    live = session.AuctionSession(game, AuctionConfig(mode="red", assistant="小吱"))
    live.book = Mock()
    live.log.index = 15
    turn = live.log.rounds[3] = dict(planned=amount, bid=amount, ceiling=amount)
    live.pending = amount
    board = Screen("bidding", "", round_no=3, seat_no=2, assets=13_326_907, field="标准对局")
    bid = dict(round_no=3, bid=amount, verified=False)
    sequence = {
        "cleared": ["ok"],
        "lost": ["ok", "ok"],
        "lost_twice": ["ok"] * 3,
        "stuck": ["ok"] * 6,
        "stale": ["ok", "stale"],
        "expired": ["ok", "expired"],
    }.get(case, ["ok", case, "ok"])
    views = iter(enumerate([*sequence, "end"], start=1))

    async def read(**kwargs):
        nonlocal now
        i, phase = next(views)
        now += {"expired": 11.0, "stale": 3.0}.get(phase, 1.9)
        if phase == "end":
            return Screen("settlement", ""), samples([])
        if phase == "gone":
            return Screen("unknown", ""), samples([])
        if phase == "revealed":
            return replace(board, phase="revealed", displayed_bid=amount), samples([])
        if phase == "budget":
            turn["ceiling"] -= 1
        number = amount + int(phase == "changed")
        hits = high_warning(f"{number:,}")
        hits[-1] = hit("确认", 1159.5 / 1920, 712 / 1080)
        if phase == "badge":
            hits += [hit("2,082,004", 0.907, 0.932)]
        a, b = samples(hits, numbers={"warning": number}, warning_button=True)
        first = now - (2.1 if phase == "stale" else 0.45)
        a = replace(a, video_frames=i * 50, captured_at=first)
        b = replace(b, video_frames=i * 50 + 8, captured_at=first + 0.35)
        if phase == "mixed":
            a = replace(a, hits=[])
        if phase == "no_button":
            b = replace(b, hits=hits[:-1])
        if phase == "dim":
            b = replace(b, warning_button=False)
        if phase == "crop":
            b = replace(b, numbers={"warning": amount + 1})
        live.controls.accept((a, b))
        game.last_video = (now, b.video_frames + 2)
        return classify_pair(a, b), (a, b)

    live.read = read
    assert await live.next_board(board, bid, now + 25) is None
    assert bid["verified"] == (case == "revealed")
    live.book.action.assert_called_once_with(15, "high_bid_3", board.assets, amount)
    live.book.reserve.assert_not_called()
    assert game.tap.await_count == turn["high_bid_clicks"] == clicks
    assert all(c.args == (1159.5 / 1920, 712 / 1080) for c in game.tap.await_args_list)


@pytest.mark.parametrize(
    "first,score,result,reads",
    [
        ("2,077，,671", 0.95, 2077671, 2),
        ("2,077,671", 0.82, 2077671, 2),
        ("2,077,672", 0.80, 2077672, 3),
        ("2,077,671", 0.99, 2077671, 1),
    ],
)
def test_high_warning_crop_needs_two_matches_after_conflict(
    monkeypatch, first, score, result, reads
):
    def line(value):
        return f"检测到当前出价{value}疑似异常过高，是否确认出价？"

    crop = Mock(side_effect=[(line(first), score), (line("2,077,671"), 0.96), ("", 0.0)])
    monkeypatch.setattr(task, "read_crop", crop)
    assert task.warning_number(frame(), Mock(), 2077671) == result
    assert crop.call_count == reads


def test_abnormal_price_warning_requires_exact_body_and_two_independent_totals():
    a, b = samples(high_warning(), numbers={"warning": 3481977})
    assert classify_pair(a, b).phase == "bid_warning"
    uid = hit("UID:123456789012", 0.048, 0.989)
    stamped = replace(b, hits=[*b.hits, uid])
    assert classify_pair(a, stamped).phase == "bid_warning"
    assert classify_pair(a, replace(stamped, numbers=None)).phase != "bid_warning"
    assert classify_pair(a, replace(b, hits=[*b.hits, replace(uid, y=0.5)])).phase == "bid_warning"
    assert (
        classify_pair(a, replace(b, hits=[*b.hits, replace(uid, x=0.5, y=0.5)])).phase
        != "bid_warning"
    )
    for hits in (
        high_warning("3,481,978"),
        high_warning("3,48,1977"),
        high_warning("348.1977万"),
        high_warning()[:-1],
        [*high_warning(), hit("竞拍结束", 0.10, 0.15)],
        [*high_warning(), hit("确认购买", 0.10, 0.15)],
        [replace(h, score=0.82) for h in high_warning()],
    ):
        assert classify_pair(a, replace(b, hits=hits)).phase != "bid_warning"
    for changed in (replace(b, numbers=None), replace(b, numbers={"warning": 3481978}), a):
        assert classify_pair(a, changed).phase != "bid_warning"


@pytest.mark.parametrize(
    "reason", ["", "changed", "not_paid", "late", "delayed", "sixth", "seventh", "budget"]
)
async def test_high_price_warning_only_for_the_reserved_bid_once(reason, tmp_path):
    from cloud_nte.game.modules.auction.session import AuctionSession

    value = 3_481_977
    ctx = SimpleNamespace(expected_uid="a", run_id="auction_live_1", artifact_dir=tmp_path)
    conf = AuctionConfig(mode="profit", spend_limit=3_000_000 if reason == "budget" else 5_000_000)
    session = AuctionSession(SimpleNamespace(ctx=ctx), conf)
    session.controls = AsyncMock()
    session.book = Mock()
    session.log = Mock(index=2, rounds={3: {"planned": value, "ceiling": value}})
    session.controls.last_input = 0
    session.paid = reason != "not_paid"
    session.pending = value
    bid = {"round_no": 3, "bid": value, "verified": False}
    now = time.monotonic()
    deadline = now - 1 if reason == "late" else now + 16
    current = Screen("bidding", "", round_no=3, assets=10_000_000)
    pair = samples(high_warning(), numbers={"warning": value}, warning_button=True)
    view = classify_pair(*pair)
    if reason == "changed":
        view = replace(view, entered=value + 1)
    waiting = [(Screen("unknown", ""), pair)] * {"delayed": 1, "sixth": 5, "seventh": 6}.get(
        reason, 0
    )
    # A replay of the same frames can never trigger another click.
    session.read = AsyncMock(
        side_effect=[*waiting, (view, pair), (view, pair), (Screen("settlement", ""), pair)]
    )
    session.report = Mock()
    await session.next_board(current, bid, deadline)
    sent = reason in {"", "delayed", "sixth", "seventh"}
    labels = [call.args[2] for call in session.controls.button.await_args_list]
    assert labels == (["确认"] if sent else ["取消"] if reason == "budget" else [])
    assert session.book.action.call_count == int(sent)
    assert bool(session.log.rounds[3].get("high_bid_sent")) == sent
    assert bid["verified"] is False


@pytest.mark.parametrize("case", ["slow", "expired", "conflict", "stuck", "unclear"])
async def test_round_five_high_warning_with_slow_ocr(monkeypatch, tmp_path, case):
    from cloud_nte.game.modules.auction import session as module

    now = time.monotonic()
    clock = SimpleNamespace(monotonic=Mock(side_effect=lambda: now))
    monkeypatch.setattr(module, "time", clock)
    value = 2_077_671
    ctx = SimpleNamespace(expected_uid="a", run_id="test", artifact_dir=tmp_path)
    session = module.AuctionSession(SimpleNamespace(ctx=ctx), AuctionConfig(mode="red"))
    session.controls, session.book, session.report = AsyncMock(), Mock(), Mock()
    session.log = Mock(index=4, rounds={5: {"planned": value, "ceiling": 2_308_400}})
    session.pending = value
    bid = {"round_no": 5, "bid": value, "verified": False}
    board = Screen("bidding", "", round_no=5, assets=20_323_693)
    pair = samples(high_warning("2,077,671"), numbers={"warning": value}, warning_button=True)
    good = classify_pair(*pair), pair
    bad = (
        pair[0],
        replace(pair[1], numbers={"warning": value + 1 if case == "conflict" else None}),
    )
    uncertain = classify_pair(*bad), bad
    views = [uncertain, good, (Screen("settlement", ""), pair)]
    if case == "stuck":
        views = [good] * 4
    if case == "unclear":
        views = [uncertain] * 9

    async def read(**kwargs):
        nonlocal now
        now += 3.1
        return views.pop(0)

    session.read = read
    deadline = now + (7 if case == "expired" else 16)
    assert await session.next_board(board, bid, deadline) is None
    sent = case in {"slow", "stuck"}
    assert session.controls.button.await_count == session.book.action.call_count == int(sent)
    if sent:
        session.book.action.assert_called_once_with(4, "high_bid_5", board.assets, value)
        assert session.controls.button.await_args.kwargs["deadline"] <= deadline
    assert not bid["verified"]


async def test_missing_amber_own_number_falls_back_to_full_ocr(monkeypatch):
    game = SimpleNamespace(vision=Mock())
    game.vision.text.return_value = notice_ocr()
    monkeypatch.setattr(task, "board_lines", Mock(return_value=None))
    monkeypatch.setattr(task, "reveal_lines", Mock(return_value=board(button="1.14M")))
    monkeypatch.setattr(task, "hud", lambda f, h: (h, {}))
    monkeypatch.setattr(task, "highlighted_seat", lambda f: 1)
    f = frame()
    assert await task.board_texts(game, f, None, "reveal")
    f.pixels[130:137, 140:181] = (90, 185, 238)
    # The amber pixels are a reason to scan the whole screen, never proof of price.
    assert await task.board_texts(game, f, None, "reveal") is None


def test_ambiguous_amber_seat_digits_need_both_segmentations(monkeypatch):
    import cv2

    from cloud_nte.game.modules.auction import templates

    # Two adjacent slanted sevens touch at the normal threshold on this real reveal.
    crop = load_template(Path(__file__).parent / "fixtures/auction/seat-777779.png")
    f = frame()
    f.pixels[198:228, 89:222] = crop
    plane = cv2.cvtColor(f.pixels, cv2.COLOR_BGR2GRAY)
    assert templates.seat_numbers(f, plane) == {"seat_2": 777779}

    original = templates.glyphs
    monkeypatch.setattr(
        templates,
        "glyphs",
        lambda *a, **kw: [] if kw.get("threshold") == 155 else original(*a, **kw),
    )
    assert templates.seat_numbers(f, plane) == {}


@pytest.mark.parametrize(
    "value,complete,seconds,changed,scrolls",
    [
        (1_299_999, False, 54, False, 0),
        (1_300_000, True, 54, False, 0),
        (1_300_000, False, 28, False, 0),
        (1_300_000, False, 54, False, 1),
        (1_300_000, False, 54, True, 1),
    ],
)
async def test_inspect_loss_scroll_is_bounded_to_same_live_card(
    value, complete, seconds, changed, scrolls
):
    from cloud_nte.game.modules.auction.sale import inspect_loss

    hits = final_card(value=value)
    hits[-1] = replace(hits[-1], text=f"退出({seconds}s)")
    end = classify(hits)
    follow = replace(end, actual_value=value + 1) if changed else end
    pair = samples(hits, full_grid=complete)
    last = samples(hits, full_grid=True)
    session = SimpleNamespace(
        game=SimpleNamespace(current=frame(), scroll=AsyncMock()),
        controls=SimpleNamespace(leave_card=AsyncMock(), button=AsyncMock()),
        read=AsyncMock(return_value=(follow, last)),
    )
    result = await inspect_loss(session, end, pair)
    assert result == (last if scrolls else pair)
    assert session.game.scroll.await_count == scrolls
    session.controls.button.assert_not_called()


def test_inspection_only_archives_paired_board_grids(tmp_path, monkeypatch):
    from cloud_nte.game.modules.auction.evidence import AuctionLog, board_grid

    monkeypatch.setattr(cv2, "imwrite", lambda *args: False)
    ctx = SimpleNamespace(expected_uid="a", run_id="auction_live_1", artifact_dir=tmp_path)
    log = AuctionLog(ctx, AuctionConfig())
    log.begin_match(3)
    root = tmp_path / "诊断 录像" / "grids"
    pair = samples([])
    grids = [board_grid(frame()), board_grid(frame())]
    board = Screen("bidding", "", round_no=2)
    log.save_grids(root, Screen("settlement", ""), pair, grids)
    log.save_grids(root, Screen("lobby", ""), pair, grids)
    log.save_grids(root, board, pair, grids[:1])
    assert not root.exists()
    log.save_grids(root, board, pair, grids)
    paths = sorted(root.glob("0003-bidding-2-2-*.png"))
    assert len(paths) == 2
    assert all(load_template(path).shape == (281, 282, 3) for path in paths)
    log.save_grids(root, board, pair, [None, None])
    assert json.loads(log.path.read_text("utf-8").splitlines()[-1])["event"] == "grid_capture_failed"


def test_diagnostic_timings_are_bounded_to_one_match(tmp_path):
    from cloud_nte.game.modules.auction.evidence import AuctionLog

    log = AuctionLog(
        SimpleNamespace(
            expected_uid="a", run_id="auction_live", artifact_dir=tmp_path / "artifacts"
        ),
        AuctionConfig(),
    )
    log.begin_match(1)
    for seconds in (0.5, 1.0, 1.5):
        log.timing("keypad", Screen("unknown", "键盘未出现"), samples([], cropped=True), seconds)
    log.timing("instrument", Screen("unknown", "工具面板"), samples([], tool_row=1), 0.6)
    summary = log.timing_summary()
    assert summary["uncertain"] == {"keypad/键盘未出现": 3}
    assert summary["reads"]["keypad/crop"] == {
        "pairs": 3,
        "median_ms": 1000,
        "p95_ms": 1500,
        "max_ms": 1500,
    }
    assert not log.root.exists()
    log.begin_match(2)
    assert log.timing_summary() == {"reads": {}, "uncertain": {}}


async def test_normal_session_retains_receipts_without_debug_files(tmp_path, monkeypatch):
    game = sea_game(tmp_path, monkeypatch, hall(), FREE, board(), PASS, final_card(), hall())
    game.ctx.diagnostics = {}
    out = await run_session(game, AuctionConfig(mode="dividend"))
    assert out.details["matches"] == 1
    assert "receipts" not in out.details and "history_file" not in out.details
    assert not (tmp_path / "auction-history").exists()
    assert SessionBook(game.ctx).recent()[0]["rounds"][0]["planned"] == 0


def test_explanation_and_descriptive_card_text_do_not_change_fixed_offer():
    def decide(extra):
        pair = samples(board(number=3) + extra)
        screen = classify_pair(*pair)
        return fixed_offer(
            AuctionConfig(mode="red"),
            screen,
            history=[],
            reds=0,
            gold=0,
            starting=1200000,
            spent=20000,
        )

    assert decide([]) == decide(
        [
            hit("本局内所有藏品的总数量为43件。", 0.47, 0.33),
            hit("本局内所有红色品质藏品的总价为999,999。", 0.47, 0.43),
        ]
    )
    assert decide([]).reason != "红品优先"


def test_ordinary_replay_ignores_rival_prices_and_future_settlement():
    row = dict(
        version=VERSION,
        venue="真珠场",
        field="标准对局",
        lot="古典的保险箱",
        ended=11,
        assistant="小吱",
        mode="red",
        defense_bid=510_000,  # Explicit old settings must still replay unchanged.
        actual_value=1362422,
        rounds=[
            {
                "round_no": 1,
                "estimate": 400790,
                "visible_red": 3,
                "visible_gold": 1,
                "instrument_cost": 10000,
                "planned": 480000,
                "available": 41046601,
                "rivals": {"3": 666666, "2": 789, "4": 0},
                "bid": 480000,
                "verified": True,
            },
            {
                "round_no": 2,
                "estimate": 453064,
                "visible_red": 3,
                "visible_gold": 3,
                "instrument_cost": 20000,
                "planned": 480200,
                "available": 41046601,
                "bid": 480200,
                "verified": True,
            },
        ],
    )
    missing = dict(row, rounds=[dict(row["rounds"][0], estimate=None)])
    assert replay_receipts([missing])["incomplete_prefixes"] == 1
    report = replay_receipts([row])
    assert report["changed_matches"] == report["over_budget"] == 0
    assert [t["replay_plan"] for t in report["rounds"]] == [480000, 480200]
    modified = dict(
        row,
        actual_value=100,
        ended=12,
        rounds=[dict(row["rounds"][0], rivals={"3": 900001, "2": 789, "4": 0}), row["rounds"][1]],
    )
    turns = replay_receipts([modified, row])["rounds"]
    assert turns[:2] == report["rounds"] and turns[2]["replay_plan"] == 480000
    assert turns[3]["replay_plan"] == 480200
    changed = dict(row, rounds=[dict(row["rounds"][0], available=50000), row["rounds"][1]])
    report = replay_receipts([changed])
    assert report["changed_matches"] == report["evaluated_rounds"] == 1
    assert report["rounds"][0]["replay_plan"] == 50000 and report["over_budget"] == 0


def test_summary_does_not_mix_unbid_dividends_with_bidding_win_rate():
    row = dict(
        mode="profit",
        venue="珊瑚场",
        rounds=[],
        won=False,
        cash_change=-5000,
        net_income=-5000,
        duration=60,
        red_acquired=0,
        ticket=5000,
        inventory_value=0,
        paid=0,
        sold=0,
        instrument_cost=0,
        reward=0,
        assistant="小吱",
        instrument_policy="off",
    )
    free = dict(
        row,
        mode="dividend",
        venue="海贝场",
        cash_change=10000,
        net_income=10000,
        reward=10000,
        ticket=0,
    )
    s = analysis([free, row], unassigned=20000)["summary"]
    groups = analysis([row, dict(row, ruleset="fixed-2")])["groups"]
    assert [(g["ruleset"], g["matches"]) for g in groups] == [(None, 1), ("fixed-2", 1)]
    assert s["matches"] == 2 and s["bidding_matches"] == 1 and s["win_rate"] == 0
    confirmed = dict(row, rounds=[dict(round_no=1, verified=True, bid=10000)], sale_price=20000)
    advanced = dict(confirmed, rounds=[dict(confirmed["rounds"][0], late_verified=True)])
    mixed = analysis([confirmed, advanced])
    assert mixed["summary"]["active"] == 1
    first = mixed["rounds"][0]
    assert (first["sent"], first["bids"], first["late_bids"]) == (2, 1, 1)
    assert mixed["recent"][1]["rounds"][0]["late_verified"]
    summary = analysis(
        [dict(confirmed, actual_value=v) for v in (15000, 17500, 20000, 22000, None)]
        + [dict(row, actual_value=99999, sale_price=1000), free]
    )["summary"]
    assert (summary["active"], summary["below_value"], summary["above_value"]) == (5, 1, 2)
    assert (
        s["cash"] == -15000 and s["net"] == 5000 and s["payoff"] == 2 and s["worst_decile"] == -5000
    )


def test_report_splits_cash_from_retained_reds_and_compares_profit_versions():
    won = dict(
        mode="profit",
        venue="真珠场",
        ruleset="pearl-2",
        assistant="小吱",
        instrument_policy="off",
        rounds=[dict(round_no=3, bid=900_000, verified=True, visible_red=4)],
        duration=180,
        won=True,
        winning_round=3,
        paid=900_000,
        sold=600_000,
        ticket=20_000,
        reward=0,
        instrument_cost=0,
        red_acquired=5,
        inventory_value=1_000_000,
        cash_change=-320_000,
        net_income=680_000,
    )
    lost = dict(
        won,
        rounds=[dict(round_no=3, bid=460_000, verified=False)],
        won=False,
        paid=0,
        winning_round=None,
        sold=0,
        inventory_value=0,
        red_acquired=0,
        reward=100_000,
        cash_change=80_000,
        net_income=80_000,
        ruleset="pearl-1",
        history_verified=True,
    )
    data = analysis([won, lost])
    total = data["summary"]
    assert total["cash"] == -240_000 and total["cash_hour"] == -2_400_000
    assert total["cash_payoff"] == 0.25 and total["payoff"] is None
    assert total["positive_wins"] == 0 and total["win_cash"] == -320_000
    assert total["red_value"] == 1_000_000 and total["net"] == 760_000
    assert data["rounds"][0]["sent"] == 2 and data["rounds"][0]["bids"] == 1
    assert data["recent"][1]["history_verified"] is True
    assert [g["cash_hour"] for g in data["groups"]] == [-6_400_000, 1_600_000]
    old = analysis([dict(won, mode="bargain", red_acquired=0)])["summary"]
    assert old["inventory"] == 1_000_000 and old["red_value"] == 0


def test_review_requires_a_provable_closing_round_and_never_changes_actual_profit():
    turn = dict(round_no=3, bid=460_000, verified=True, rivals={"1": 600_000, "3": 0, "4": 0})
    row = dict(
        mode="profit",
        venue="真珠场",
        assistant="小吱",
        instrument_policy="off",
        rounds=[turn],
        won=False,
        sale_price=600_000,
        actual_value=667_525,
        ticket=20_000,
        instrument_cost=0,
        cash_change=-20_000,
        net_income=-20_000,
        duration=140,
        red_acquired=0,
        inventory_value=0,
        paid=0,
        sold=0,
        reward=0,
    )
    result = analysis([row, dict(row, actual_value=825_000, instrument_cost=10_000)])
    assert result["summary"]["reviewed"] == 2
    assert result["summary"]["positive_margin"] == 1
    assert result["summary"]["net"] == -40_000
    assert result["recent"][0]["closing"] == dict(round=3, minimum=780_001, margin=-132_476)
    assert result["recent"][1]["closing"]["margin"] == 14_999
    assert "closing" not in row
    for invalid in (
        dict(turn, round_no=6),
        dict(turn, verified=False),
        dict(turn, late_verified=True),
        dict(turn, bid=0),
        dict(turn, bid=470_000),  # No third-round winner at the displayed prices.
        dict(turn, rivals={"1": 600_000, "3": 0}),
        dict(turn, rivals={"1": 600_000, "3": 0, "4": None}),
        dict(turn, rivals={"1": 610_000, "3": 0, "4": 0}),
        dict(turn, round_no=5, rivals={"1": 600_000, "3": 0, "4": 600_000}),
    ):
        assert closing_review(dict(row, rounds=[invalid])) is None
    assert closing_review(dict(row, field="天黑了")) is None
    assert closing_review(dict(row, won=True)) is None
    assert closing_review(dict(row, rounds=[dict(turn, round_no=5)]))["minimum"] == 600_001


def test_real_heart_hidden_in_round_five_then_revealed_on_lost_settlement():
    from cloud_nte.game.modules.auction.evidence import confirmed_targets
    from cloud_nte.game.modules.auction.items import candidate_tiles
    from cloud_nte.game.modules.auction.templates import target_icons

    # Same cell on two bidding and two settlement frames of match 87.
    # It is red in all four. The diamond appears only after the auction.
    strips = load_template(Path(__file__).parent / "fixtures/auction/heart-reveal.png")
    grids = []
    for strip in np.vsplit(strips, 4):
        grid = np.zeros((281, 282, 3), dtype=np.uint8)
        grid[83:115, 251:282] = strip
        grids.append(grid)
    assert candidate_tiles(grids[:2]) == (((9, 3),), set())
    assert candidate_tiles(grids[2:]) == (((9, 3),), {(9, 3)})
    early, late = samples(board())
    revealed = tuple(replace(s, icons=target_icons(g)) for s, g in zip((early, late), grids[2:]))
    assert not any(target_icons(g) for g in grids[:2])
    assert not confirmed_targets((early, revealed[1]), 12_418_627)
    assert not confirmed_targets(revealed, 567_547)
    assert confirmed_targets(revealed, 12_418_627) == ("永恒之心",)


def test_calibrated_heart_and_three_real_decoys_on_normalized_grid():
    from cloud_nte.game.modules.auction.evidence import confirmed_targets
    from cloud_nte.game.modules.auction.templates import target_icons

    # A fresh 960p-wide live preview plus three real auction cells, independent
    # of the original 1920p-wide source crop. No account labels or panel edges.
    tiles = load_template(Path(__file__).parent / "fixtures/auction/heart-and-decoys.png")
    assert tiles.shape == (28, 112, 3)
    grid = np.zeros((281, 282, 3), dtype=np.uint8)
    grid[113:141, 85:197] = tiles
    first = target_icons(grid)
    assert first == (("永恒之心", 3, 4),)
    grid[113:141, 84:196] = tiles
    assert target_icons(grid) == first
    a, b = samples(board(), icons=first)
    assert confirmed_targets((a, b), 1_314_520) == ("永恒之心",)
    assert not confirmed_targets((a, b), 1_299_999)
    grid[113:141, 84:112] = 0
    assert target_icons(grid) == ()
    assert not confirmed_targets((a, replace(b, icons=target_icons(grid))), 1_314_520)
    # A verified stitched settlement can have the same icon below row 10.
    joined = np.zeros((564, 282, 3), dtype=np.uint8)
    joined[338:366, 85:197] = tiles
    assert target_icons(joined) == (("永恒之心", 3, 12),)


def test_right_edge_heart_rechecks_softened_facets_without_relaxing_price_or_pair():
    from cloud_nte.game.modules.auction.evidence import confirmed_targets
    from cloud_nte.game.modules.auction.templates import target_icons, target_templates

    # At (9, 1) the live diamond scored 0.925 on both bidding and sale cards.
    # Shift an independent fixture by half a pixel to exercise the same soft peak.
    tile = load_template(Path(__file__).parent / "fixtures/auction/heart-and-decoys.png")[:, :28]
    shift = np.float32([[1, 0, -0.5], [0, 1, 0.5]])
    grid = np.zeros((281, 282, 3), dtype=np.uint8)
    grid[28:56, 254:] = cv2.warpAffine(tile, shift, (28, 28), flags=cv2.INTER_CUBIC)
    gray = cv2.cvtColor(grid, cv2.COLOR_BGR2GRAY)
    score = cv2.matchTemplate(gray, target_templates()["永恒之心"], cv2.TM_CCOEFF_NORMED)
    assert 0.90 <= score.max() < 0.94
    icons = target_icons(grid)
    assert icons == (("永恒之心", 9, 1),)
    a, b = samples(board(), icons=icons)
    assert confirmed_targets((a, b), 1_449_617) == ("永恒之心",)
    assert not confirmed_targets((a, b), 1_299_999)
    # Same luminance and correlation, no blue facets.
    other = target_icons(cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR))
    assert not other
    assert not confirmed_targets((a, replace(b, icons=other)), 1_449_617)


@pytest.mark.parametrize(
    "name,side,minimum", [("永恒之心", 28, 1300000), ("碧波天垂", 56, 11000000)]
)
def test_targets_need_same_real_icon_and_estimate(tmp_path, monkeypatch, name, side, minimum):
    from cloud_nte.game.modules.auction import templates
    from cloud_nte.game.modules.auction.evidence import confirmed_targets

    tmp_path = tmp_path / "中文名" / "AppData" / "Local" / "CloudNTE" / "runtime" / "app"
    tmp_path.mkdir(parents=True)
    monkeypatch.setattr(cv2, "imread", lambda *args: None)
    monkeypatch.setattr(templates, "__file__", str(tmp_path / "templates.py"))
    templates.target_templates.cache_clear()
    try:
        grid = np.zeros((281, 282, 3), dtype=np.uint8)
        grid[:, :, :] = (33, 33, 180)
        assert templates.target_icons(grid) == ()
        path = tmp_path / templates.TARGETS[name][0]
        tile = np.random.default_rng(7).integers(0, 255, (side, side, 3), dtype=np.uint8)
        assert try_write_png(path, tile)
        templates.target_templates.cache_clear()
        assert templates.target_icons(grid) == ()
        grid[56 : 56 + side, 85 : 85 + side] = tile
        icons = templates.target_icons(grid)
        assert icons == ((name, 3, 2),)
        a, b = samples(board(), icons=icons)
        assert confirmed_targets((a, b), minimum) == (name,)
        assert not confirmed_targets((a, b), minimum - 1)
        assert not confirmed_targets((a, replace(b, icons=((name, 4, 2),))), minimum)
        assert not confirmed_targets((a, replace(b, icons=())), minimum)
        assert not confirmed_targets(samples(board(), red_origins=((3, 2),)), minimum)
    finally:
        templates.target_templates.cache_clear()


@pytest.mark.parametrize(
    "hint, ok",
    [("可输入范国0~32,860,286", True), ("可输入范围0~32,860,285", False), ("32,860,286", False)],
)
def test_weak_empty_keypad_recrops_before_full_screen_fallback(monkeypatch, hint, ok):
    from cloud_nte.game.modules.auction import templates

    # Round two of match 96. The primary crop was too weak even to
    # try the range template. A filled amount must never take this path.
    cue = ("可输入范国0~32,860,286", 0.784)
    crop = Mock(side_effect=[cue, (hint, 0.895)])
    monkeypatch.setattr(templates, "read_crop", crop)
    hits = templates.fixed_lines(frame(), Mock(), (), (templates.KEYPAD_LINES[-1],))
    if ok:
        assert hits[0].text == hint and hits[0].score == 0.895
        # This weak hint alone cannot certify a clear keypad.
        keys = keypad()
        keys[1] = replace(keys[1], text="32,860,286")
        keys[11] = hits[0]
        assert classify(keys, seat_no=1).phase == "unknown"
    else:
        assert hits is None
    crop.side_effect = [("1,126,403", 0.78)]
    assert templates.fixed_lines(frame(), Mock(), (), (templates.KEYPAD_LINES[-1],)) is None


@pytest.mark.parametrize("extra,accepted", [("45,903", True), ("45,902", False), ("4,590", False)])
def test_weak_estimate_needs_a_matching_taller_crop(monkeypatch, extra, accepted):
    from cloud_nte.game.modules.auction import templates

    crop = Mock(side_effect=[("45,903", 0.87), (extra, 0.965)])
    monkeypatch.setattr(templates, "read_crop", crop)
    hits = templates.fixed_lines(frame(), Mock(), (), (templates.BOARD_HEADER[5],))
    assert hits[0].text == "45,903"
    assert crop.call_args.kwargs == {"zoom": True}
    assert (hits[0].score >= 0.94) is accepted


@pytest.mark.parametrize("amount,expected", [(1040112, True), (1040111, False), (1040000, False)])
async def test_keyboard_tail_must_match_every_digit(monkeypatch, amount, expected):
    game = SimpleNamespace(vision=Mock())
    game.vision.text.return_value = notice_ocr()
    monkeypatch.setattr(task, "keypad_lines", lambda *args: keypad("1,040,112"))
    monkeypatch.setattr(task, "hud", lambda f, h: (h, {"amount": amount}))
    assert bool(await task.keypad_texts(game, frame(), None)) is expected


@pytest.mark.parametrize(
    "change", ["none", "badge", "wallet", "seat", "round", "age", "digits", "keypad"]
)
def test_reveal_transition_can_only_start_read_only_observation(change):
    first = board(number=2, seconds=15, button="1.21M")
    second = [*board(number=2, seconds=12, button="1.21M"), hit("1,211,146", 0.16, 0.398)]
    if change == "badge":
        first[-1] = hit("1.2M", 0.907, 0.933)
    elif change == "wallet":
        first[1] = hit("1,300,000", 0.92, 0.06)
    elif change == "round":
        first[2] = hit("竞拍第1回合", 0.485, 0.17)
    elif change == "keypad":
        first.append(hit("确认出价", 0.687, 0.885))
    a, b = samples(first, numbers={"seat_1": 1_091_999})
    if change == "digits":
        a = replace(a, numbers={"seat_2": 1_211_147})
    if change == "seat":
        a = replace(a, seat_no=3)
    b = replace(
        b,
        hits=second,
        video_frames=1 if change == "age" else 2,
        numbers={"seat_1": 1_091_999, "seat_2": 1_211_146, "seat_3": 0, "seat_4": 850_000},
    )
    seen = classify_pair(a, b)
    assert seen.phase == ("waiting" if change == "none" else "unknown")
    assert seen.displayed_bid is None


@pytest.mark.parametrize("conflict", [False, True])
async def test_capture_amber_frames_before_slow_ocr_without_reusing_latest(monkeypatch, conflict):
    from cloud_nte.game.common.visual import GameFrame

    order = []
    frames = [
        GameFrame(np.full((540, 960, 3), i, np.uint8), bytes([i]), 960, 540, i, video_frames=i)
        for i in (1, 2)
    ]
    game = SimpleNamespace(vision=Mock())

    async def capture(fresh):
        assert fresh
        game.current = frames.pop(0)
        order.append("capture")
        return game.current

    game.frame = capture

    def hits(i):
        value = "486,112" if conflict and i == 2 else "486,111"
        return [*board(number=2, seconds=25 - i, button="486.11K"), hit(value, 0.16, 0.398)]

    async def crop(game, frame, first, scene):
        order.append(f"read {frame.video_frames}")
        return None if frame.video_frames == 1 else hits(2)

    game.texts = AsyncMock(return_value=hits(1))
    monkeypatch.setattr(task, "amber_rows", lambda frame: {2: (213, False)})
    monkeypatch.setattr(task, "highlighted_seat", lambda frame: 2)
    monkeypatch.setattr(task, "board_texts", crop)
    monkeypatch.setattr(task, "hud", lambda f, h: (h, {}))
    monkeypatch.setattr(task.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(
        task,
        "captured_lines",
        lambda frame, vision: hits(frame.video_frames),
        raising=False,
    )
    screen, pair, _ = await task.read_pair(game, scene="reveal")
    assert order == ["capture", "capture", "read 1", "read 2"]
    game.texts.assert_not_awaited()
    assert [s.video_frames for s in pair] == [1, 2] and game.current.video_frames == 2
    assert screen.displayed_bid == (None if conflict else 486_111)


def test_tool_receipt_needs_full_name_and_confidence():
    from cloud_nte.game.modules.auction.templates import first_tool_receipt

    v = Mock()
    for text, score, ok in [
        ("超级鉴定仪器", 0.96, True),
        ("超级品鉴仪器", 1, False),
        ("超级鉴定仪器", 0.91, False),
        ("鉴定仪器", 1, False),
    ]:
        v.text_line.return_value = (text, score)
        assert bool(first_tool_receipt(frame(), v)) is ok


@pytest.mark.parametrize("problem", ["none", "slow", "full", "long", "late", "short_echo"])
async def test_short_clock_budget_includes_digits_and_both_reads(monkeypatch, problem):
    from cloud_nte.game.modules.auction import controls as keys

    now = 100.0
    monkeypatch.setattr(keys, "time", SimpleNamespace(monotonic=lambda: now))

    def pair(i, hits, delay, age, cropped=True):
        return tuple(
            Sample(j, now - d, str(j), hits, 1, cropped=cropped)
            for j, d in ((i, delay), (i + 1, age))
        )

    # Timings from the two-CPU short-round opener. Its complete 12s panel
    # still has 11.3 seconds on the clock after OCR of the second frame.
    initial = pair(
        1,
        board(seconds=12),
        2.5 if problem == "slow" else 1.568,
        1.3 if problem == "late" else 0.693,
        problem != "full",
    )
    start = classify_pair(*initial)
    price = 1_123_456 if problem == "long" else 490_000
    assert keys.paid_bid_budget(start, initial, price, now) == 16
    start = replace(start, field="紧迫危机")
    controls = SimpleNamespace(last_sample=initial[-1], tap=AsyncMock(), button=AsyncMock())

    async def read():
        nonlocal now
        if controls.tap.await_count == 0:
            now += 2.9
            samples = pair(3, keypad(seconds=9), 1.3, 0.4)
        else:
            now += 2.9
            text = "49,000" if problem == "short_echo" else "490,000"
            samples = pair(5, keypad(text, seconds=6), 1.3, 0.4)
        controls.last_sample = samples[-1]
        return classify_pair(*samples), samples

    action = keys.fill_price(controls, read, start, initial, price, compact=True)
    if problem in ("none", "short_echo"):
        if problem == "none":
            echo, _, deadline = await action
            assert echo.entered == price and deadline > now + 2
        else:
            with pytest.raises(TaskError, match="输入金额"):
                await action
        controls.button.assert_awaited_once()
        assert controls.tap.await_count == 3
    else:
        with pytest.raises(TaskError, match="短回合剩余时间不足"):
            await action
        controls.button.assert_not_awaited()
        controls.tap.assert_not_awaited()


@pytest.mark.parametrize("case", ["normal", "other", "blocked", "intro", "stuck"])
async def test_short_opening_waits_only_for_first_round_and_checks_notices(monkeypatch, case):
    first, second, third = frame(), frame(), frame()
    game = SimpleNamespace(
        frame=AsyncMock(side_effect=[second, third]), texts=AsyncMock(), vision=Mock()
    )
    monkeypatch.setattr(task.asyncio, "sleep", AsyncMock())
    notice = AsyncMock(return_value=case != "blocked")
    monkeypatch.setattr(task, "check_notice", notice)
    monkeypatch.setattr(
        task,
        "read_crop",
        lambda f, v, box: (
            ("标准对局" if case == "normal" else "紧迫危机", 0.99)
            if box == task.LOT_LINES[0]
            else ("竞拍第2回合" if case == "other" else "竞拍第1回合", 0.99)
        ),
    )
    fresh = board(seconds=12) if case == "intro" else None
    monkeypatch.setattr(task, "board_texts", AsyncMock(side_effect=[None, fresh]))
    current, hits = await task._short_opening(game, first)
    assert current is (third if case in ("intro", "stuck") else first)
    assert hits is fresh
    assert notice.await_count == {"intro": 2, "stuck": 2, "blocked": 1}.get(case, 0)
    game.texts.assert_not_awaited()


@pytest.mark.parametrize(
    "amount,age,seconds,ok",
    [
        ("430,000", 5.75, 8, True),
        ("430,000", 5.75, 7, False),
        ("430,001", 0.1, 20, False),
        ("430,000", 10.01, 20, False),
    ],
)
async def test_one_paired_echo_without_key_labels_or_refresh(amount, age, seconds, ok):
    from cloud_nte.game.modules.auction.controls import fill_price

    now = time.monotonic()

    def state(i, hits, delay):
        pair = tuple(
            Sample(n, now - delay + (n - i - 1) / 100, str(n), hits, 1) for n in (i, i + 1)
        )
        return classify_pair(*pair), pair

    start, pair = state(1, board(seconds=40), 1)
    empty = state(3, keypad(seconds=30)[:-3], 0.5)
    echo = state(5, keypad(amount, seconds=seconds)[:-3], age)
    controls = SimpleNamespace(button=AsyncMock(), tap=AsyncMock(), last_sample=pair[-1])
    read = AsyncMock(side_effect=[empty, echo])
    action = fill_price(controls, read, start, pair, 430_000, compact=True)
    if ok:
        assert (await action)[0].entered == 430_000
    else:
        with pytest.raises(TaskError, match="输入金额"):
            await action
    assert read.await_count == 2
    controls.button.assert_awaited_once()
    assert controls.tap.await_count == 3
    assert all(call.kwargs["digit"] for call in controls.tap.await_args_list)


@pytest.mark.parametrize(
    "change",
    ["retry", "delayed", "price", "round", "time", "reversed", "still_closed", "uncertain"],
)
async def test_open_keypad_again_only_after_two_unchanged_boards(change):
    from cloud_nte.game.modules.auction.controls import fill_price

    now = time.monotonic()
    start = classify(board(), seat_no=1)
    pair = (Sample(1, now - 8, "1", board(), 1), Sample(2, now - 7, "2", board(), 1))
    controls = SimpleNamespace(button=AsyncMock(), tap=AsyncMock(), last_sample=pair[-1])
    second = board(seconds=32)
    if change == "price":
        second[5] = replace(second[5], text="32,000")
    if change == "round":
        second = board(number=2, seconds=32)
    if change == "time":
        second = board(seconds=10)
    if change == "reversed":
        second = board(seconds=38)
    if change == "uncertain":
        second = []
    readings = [board(seconds=35), second]
    if change == "delayed":
        readings[1] = keypad(seconds=32)
    elif change == "retry":
        readings.append(keypad(seconds=29))
    elif change == "still_closed":
        readings.append(board(seconds=29))
    if change in {"delayed", "retry"}:
        readings.append(keypad("430,000", seconds=24))

    async def read():
        hits = readings.pop(0)
        i = controls.last_sample.video_frames + 1
        pair = tuple(Sample(j, now - 1 + j / 20, str(j), hits, 1) for j in (i, i + 1))
        controls.last_sample = pair[-1]
        return classify_pair(*pair), pair

    action = fill_price(controls, read, start, pair, 430_000, compact=True)
    if change in {"retry", "delayed"}:
        echo, _, _ = await action
        assert echo.entered == 430_000
        assert controls.tap.await_count == 3
    else:
        with pytest.raises(TaskError):
            await action
        controls.tap.assert_not_awaited()
    assert controls.button.await_count == (2 if change in {"retry", "still_closed"} else 1)
    assert all(c.args[2] == "出价" for c in controls.button.await_args_list)
    assert not readings


@pytest.mark.parametrize("bad", ["", "seat", "wallet", "lot", "round", "price", "late", "twice"])
async def test_missed_open_uses_one_sustained_board_pair_without_repeating_digits(bad):
    from cloud_nte.game.modules.auction.controls import fill_price

    # Match 99. The first two confirmed captures already spanned multiple
    # seconds. A redundant 9.8 s whole-screen pass used to exhaust the round.
    now = time.monotonic()

    def panel(i, hits, age, seat=1):
        hits[5] = replace(hits[5], text="330,061")
        pair = tuple(Sample(n, now - age - (i + 1 - n) * 2, str(n), hits, seat) for n in (i, i + 1))
        return classify_pair(*pair), pair

    start, pair = panel(1, board(number=4, seconds=31), 10)
    missed, samples = panel(3, board(number=4, seconds=25), 3.324)
    changes = {
        "seat": dict(seat_no=3),
        "wallet": dict(assets=start.assets + 1),
        "lot": dict(lot="其他"),
        "round": dict(round_no=5),
        "price": dict(estimate=330062),
        "late": dict(seconds=15),
    }
    readings = [(replace(missed, **changes.get(bad, {})), samples)]
    if bad == "twice":
        readings.append(panel(5, board(number=4, seconds=19), 0.9))
    if not bad:
        readings.extend(
            [
                panel(5, keypad(number=4, seconds=18), 0.8),
                panel(7, keypad("1,100,112", number=4, seconds=11), 0.2),
            ]
        )
    controls = SimpleNamespace(button=AsyncMock(), tap=AsyncMock(), last_sample=pair[-1])

    async def read():
        view, fresh = readings.pop(0)
        controls.last_sample = fresh[-1]
        return view, fresh

    action = fill_price(controls, read, start, pair, 1_100_112, compact=True)
    if bad:
        with pytest.raises(TaskError):
            await action
        controls.tap.assert_not_awaited()
    else:
        echo, _, _ = await action
        assert echo.entered == 1_100_112 and controls.tap.await_count == 6
    assert controls.button.await_count == (2 if bad in ("", "twice") else 1)
    assert all(c.args[2] == "出价" for c in controls.button.await_args_list)
    assert not readings


async def test_missing_keypad_only_uses_the_recognized_board_without_a_notice(monkeypatch):
    game = SimpleNamespace(vision=Mock())
    monkeypatch.setattr(task, "keypad_lines", lambda *args: None)
    monkeypatch.setattr(task, "board_lines", lambda *args: board(number=4, seconds=25))
    game.vision.text.return_value = notice_ocr("拍卖师公开情报")
    hits = await task.keypad_texts(game, frame(), None)
    assert classify(hits, seat_no=1).phase == "bidding"
    game.vision.text.return_value = notice_ocr("确认购买")
    assert await task.keypad_texts(game, frame(), None) is None


@pytest.mark.parametrize("label", ["请输入示例", "清空", "上轮出价", "确认出价"])
def test_left_nameplate_is_not_a_keyboard_prompt(label):
    for seat in range(4):
        nameplate = hit(label, 0.13, 0.188 + seat * 0.148)
        assert classify([*board(), nameplate], seat_no=2).phase == "bidding"
        assert classify([*keypad("430,000"), nameplate], seat_no=2).entered == 430000
    assert classify([*board(), hit(label, 0.685, 0.58)], seat_no=2).phase == "unknown"
    assert classify([*board(), hit("确认购买", 0.13, 0.632)], seat_no=2).phase == "blocked"


@pytest.mark.parametrize(
    "first,second,expected",
    [
        ("898,.000", ("898,000", 0.98), "898,000"),
        ("898,.000", ("898,000", 0.91), "898,.000"),
        ("898,.000", ("898,001", 0.99), "898,.000"),
        ("898,.000", ("898.000", 0.99), "898,.000"),
        ("898.000", ("898,000", 0.99), "898.000"),
        ("1,098,.000", ("1,098,000", 0.99), "1,098,000"),
        ("898,.00", ("898,000", 0.99), "898,.00"),
    ],
)
def test_duplicate_comma_requires_a_full_clean_reread(first, second, expected):
    import numpy as np

    from cloud_nte.game.modules.auction import templates

    f = SimpleNamespace(width=1920, height=1080, pixels=np.zeros((1080, 1920, 3), np.uint8))
    vision = Mock()
    vision.text_line.side_effect = [(first, 0.902), second]
    hits = templates.fixed_lines(f, vision, (), templates.KEYPAD_LINES[-1:])
    assert hits[0].text == expected
    if expected != first:
        assert [c.args[0].shape[:2] for c in vision.text_line.call_args_list] == [
            (50, 334),
            (25, 167),
        ]


def test_joined_keypad_fours_need_two_complete_readings(monkeypatch):
    import numpy as np

    from cloud_nte.game.modules.auction import templates

    plane = np.zeros((540, 960), dtype=np.uint8)
    x, y, right, bottom = box = templates.BOXES_NUM["amount"]
    crop = Path(__file__).parent / "fixtures/auction/keypad-971440.png"
    plane[y:bottom, x:right] = load_template(crop, grayscale=True)
    assert not templates.glyphs(plane, box, True)
    assert not templates.glyphs(plane, box, True, tilt=0.26, threshold=142)
    assert templates.read_digits(plane, "amount") == 971_440

    digits = templates.glyphs(plane, box, True, tilt=0.22, threshold=158)
    assert len(digits) == 6
    for other in ([], digits[:-1], digits[::-1]):
        monkeypatch.setattr(
            templates, "glyphs", Mock(side_effect=[[], [], [], [], [], digits, other, []])
        )
        assert templates.read_digits(plane, "amount") is None


@pytest.mark.parametrize("number", [480000, 961440, 677034, 449972, 1447550])
def test_italic_keypad_digit_pairs_on_compressed_captures(number):
    import numpy as np

    from cloud_nte.game.modules.auction import templates

    plane = np.zeros((540, 960), dtype=np.uint8)
    x, y, right, bottom = templates.BOXES_NUM["amount"]
    crop = Path(__file__).parent / f"fixtures/auction/keypad-{number}.png"
    plane[y:bottom, x:right] = load_template(crop, grayscale=True)
    assert templates.read_digits(plane, "amount") == number


@pytest.mark.parametrize(
    "native,expected",
    [((None, None), 1447550), ((None, 1447550), None), ((1447550, 1447551), None)],
)
def test_joined_keypad_amount_only_retries_two_missing_native_reads(monkeypatch, native, expected):
    import numpy as np

    from cloud_nte.game.modules.auction import templates

    plane = np.zeros((540, 960), dtype=np.uint8)
    x, y, right, bottom = templates.BOXES_NUM["amount"]
    crop = Path(__file__).parent / "fixtures/auction/keypad-1447550.png"
    plane[y:bottom, x:right] = load_template(crop, grayscale=True)
    f = SimpleNamespace(width=1920, height=1080)
    monkeypatch.setattr(templates, "_native_amount", lambda frame, name: native)
    assert templates.read_digits(plane, "amount", frame=f) == expected
    monkeypatch.setattr(templates, "_amount_pair", lambda *args: (1447550, 1447551))
    assert templates.read_digits(plane, "amount", frame=f) is None


def test_native_keypad_fallback_rejects_one_good_segmentation(monkeypatch):
    from cloud_nte.game.modules.auction import templates

    reference = descriptors()["italic"]
    digits = [reference[int(d), 0].reshape(14, 10) for d in "1447550"]
    monkeypatch.setattr(templates, "_native_amount", lambda frame, name: (None, None))
    monkeypatch.setattr(templates, "glyphs", Mock(side_effect=[[], digits] + [[]] * 6))
    native = SimpleNamespace(width=1920, height=1080)
    assert templates.read_digits(None, "amount", frame=native) is None


def test_alternative_segmentation_is_limited_to_joined_keyboard_glyphs(monkeypatch):
    from cloud_nte.game.modules.auction import templates

    reference = descriptors()["italic"]
    digits = [reference[int(d), 0].reshape(14, 10) for d in "1434348"]
    split = Mock(side_effect=[[], digits, digits[:2], []])
    monkeypatch.setattr(templates, "glyphs", split)
    assert templates.read_digits(None, "amount") == 1434348
    assert split.call_args.kwargs == {"tilt": 0.26, "threshold": 142}
    assert templates.read_digits(None, "amount") == 14
    assert templates.read_digits(None, "wallet") is None
    assert split.call_count == 4


def test_weak_upside_down_price_needs_label_close_timer_and_four_reads(monkeypatch):
    from cloud_nte.game.modules.auction import templates

    f = frame()
    label = hit("最终成交价", 0.095, 0.445)
    timer = hit("退出（43s）", 0.91, 0.928)
    weak = hit("6666697", 0.105, 0.505, 0.81)
    card = [label, weak, timer]
    vision = Mock()
    vision.text_line.return_value = ("2,599,999", 0.99)
    digits = Mock(return_value=2599999)
    monkeypatch.setattr(templates, "read_digits", digits)
    assert templates.card_numbers(f, vision, card, {})[1].text == "2,599,999"
    assert digits.call_count == 2
    assert templates.card_numbers(f, vision, card, {"price": 259999}) == card
    for bad in [card[1:], card[:-1], card + [weak], [label, replace(weak, score=0.97), timer]]:
        assert templates.card_numbers(f, vision, bad, {}) == bad
    digits.side_effect = [2599999, 259999]
    assert templates.card_numbers(f, vision, card, {}) == card
    vision.text_line.side_effect = [("2,599,999", 0.99), ("2,599,998", 0.98)]
    assert templates.card_numbers(f, vision, card, {"price": 2599999}) == card


@pytest.mark.parametrize("event", ["later", "stale", "modal", "round", "different", "absent"])
async def test_early_seats_do_not_consume_the_full_ocr_window(monkeypatch, event):
    from cloud_nte.game.common.visual import GameFrame

    def frame_at(i):
        pixels = np.zeros((540, 960, 3), np.uint8)
        if i == 2 and event == "modal":
            pixels[235:282, 370:520] = 255
        if i == 2 and event == "round":
            pixels[85:94, 455:476] = 255
        return GameFrame(
            pixels, bytes([i]), 960, 540, i * 0.22, video_frames=(1 if event == "stale" else i)
        )

    game = SimpleNamespace(frame=AsyncMock(side_effect=[frame_at(i) for i in range(2, 16)]))
    monkeypatch.setattr(task.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(
        task,
        "highlighted_seat",
        lambda fr: 2 if event == "different" and fr.video_frames == 2 else 3,
    )
    monkeypatch.setattr(
        task,
        "amber_rows",
        lambda fr: (
            {1: True, 2: True}
            if event == "absent" or fr.video_frames < 4
            else {1: True, 2: True, 3: True}
        ),
    )
    first, second = await task._prime_reveal(game, frame_at(1))
    if event == "later":
        assert (first.video_frames, second.video_frames) == (4, 5)
    elif event == "absent":
        assert second is None and game.frame.await_count <= 11
    else:
        assert first.video_frames == 1 and game.frame.await_count == 1
        assert second.data == bytes([2])


@pytest.mark.parametrize("outcome", ["recover", "mismatch", "board"])
async def test_ambiguous_list_can_be_closed_safely_without_consuming(monkeypatch, outcome):
    from cloud_nte.game.modules.auction.loadout import use_tool

    name = "超级鉴定仪器"
    panel = Screen("bidding", "", round_no=1, assets=1_200_000, seconds=39)
    origin = replace(samples(board())[0], captured_at=time.monotonic() - 7)
    hits = [
        *board(),
        hit("仪器列表", 0.07, 0.151),
        hit("使用", 0.20, 0.89),
        hit(name, 0.16, 338 / 540),
    ]
    first, second = samples(hits, tool_row=0)
    ambiguous = [first, replace(second, hits=board())]
    newer = replace(panel, seconds=26)
    visible = (newer, samples(board()))
    stable = (None, samples(hits, tool_row=3))
    if outcome == "mismatch":
        stable = (None, ambiguous)
    session = SimpleNamespace(
        controls=AsyncMock(),
        book=Mock(),
        log=Mock(),
        available={name},
        consumed=[],
        pending_tool=None,
        report=Mock(),
        read=AsyncMock(
            side_effect=[(None, ambiguous), visible if outcome == "board" else stable, visible]
        ),
    )
    result = await use_tool(session, 1, panel, (origin, origin), name)
    assert result == (None if outcome == "mismatch" else visible)
    assert session.controls.button.await_count == 1
    assert session.controls.tap.await_count == int(outcome == "recover")
    assert session.consumed == []
    session.book.action.assert_not_called()


@pytest.mark.parametrize("reading", ["000'966", "000966"])
@pytest.mark.parametrize("fault", ["", "suffix", "changed", "crop", "glyph", "strong", "timer"])
def test_tilted_final_price_can_have_a_high_confidence_inverted_comma(fault, reading):
    from cloud_nte.game.modules.auction import templates

    f = frame()
    x, y, r, b = templates.BOXES_NUM["price"]
    tile = load_template(Path(__file__).parent / "fixtures/auction/settlement-996000.png")
    f.pixels[y:b, x:r] = tile
    if fault == "glyph":
        f.pixels[y:b, x:r] = 0
    label = hit("最终成交价", 0.095, 0.445)
    timer = hit("退出（41s）", 0.91, 0.928)
    text = {"suffix": reading + "万", "strong": "996,001"}.get(fault, reading)
    card = [label, hit(text, 0.1, 0.505, 0.981)]
    if fault != "timer":
        card.append(timer)
    vision = Mock()
    vision.text_line.side_effect = [
        ("996,000", 0.997),
        ("996,001" if fault == "crop" else "996,000", 0.996),
    ]
    numbers = {"price": 996001} if fault == "changed" else {}
    checked = templates.card_numbers(f, vision, card, numbers)
    if fault:
        assert checked == card
    else:
        assert checked[1].text == "996,000" and checked[1].score >= 0.97
        assert vision.text_line.call_count == 2


@pytest.mark.parametrize("number", [844000, 1255440, 996000])
def test_full_resolution_keypad_keeps_touching_fours_separate(number):
    import numpy as np

    from cloud_nte.game.modules.auction import templates

    f = SimpleNamespace(width=1920, height=1080, pixels=np.zeros((1080, 1920, 3), np.uint8))
    f.pixels[748:804, 1132:1506] = load_template(
        Path(__file__).parent / f"fixtures/auction/keypad-{number}.png"
    )
    plain = cv2.cvtColor(f.pixels, cv2.COLOR_BGR2GRAY)
    plane = cv2.resize(plain, (960, 540), interpolation=cv2.INTER_AREA)
    assert templates.read_digits(plane, "amount", frame=f) == number
    ocr = Mock()
    ocr.text_line.return_value = (f"{number:,}", 0.99)
    result = templates.fixed_lines(f, ocr, (), templates.KEYPAD_LINES[-1:])
    assert result[0].text == f"{number:,}"
    ocr.text_line.assert_called_once()
    strip = ocr.text_line.call_args.args[0]
    assert strip.shape[1] < 334 and int((strip > 140).sum()) == int((f.pixels > 140).sum())


@pytest.mark.parametrize("bad", ["996,000 1", "996,0001", "996,001", "996,000.1"])
def test_bad_keypad_line_never_trims_a_suspect_digit(bad):
    import numpy as np

    from cloud_nte.game.modules.auction import templates

    f = SimpleNamespace(width=1920, height=1080, pixels=np.zeros((1080, 1920, 3), np.uint8))
    f.pixels[748:804, 1132:1506] = load_template(
        Path(__file__).parent / "fixtures/auction/keypad-996000.png"
    )
    ocr = Mock()
    ocr.text_line.return_value = (bad, 0.873)
    result = templates.fixed_lines(f, ocr, (), templates.KEYPAD_LINES[-1:])
    assert result[0].text == bad
    ocr.text_line.assert_called_once()


def test_full_resolution_estimate_read_requires_same_value():
    import numpy as np

    from cloud_nte.game.modules.auction import templates

    f = SimpleNamespace(width=1920, height=1080, pixels=np.zeros((1080, 1920, 3), np.uint8))
    for other in ("30,170", "30,171"):
        ocr = Mock()
        ocr.text_line.side_effect = [("30,170 ", 0.87), ("30,170 U", 0.90), (other, 0.96)]
        checked = templates.fixed_lines(f, ocr, (), (templates.BOARD_HEADER[5],))
        assert (checked[0].score >= 0.94) == (other == "30,170")


def test_replay_restores_only_complete_confirmed_rivals_for_an_interrupted_win():
    base = dict(mode="red", match_index=1, version=VERSION)
    panel = dict(
        base,
        event="panel",
        phase="revealed",
        round_no=3,
        estimate=141580,
        seat_no=1,
        displayed_bid=683871,
        rival_bids={"2": 0, "3": 0, "4": 666666},
    )
    both = dict(seat_1=683871, seat_2=0, seat_3=0, seat_4=666666)
    check = dict(
        base, event="paired_read", phase="revealed", stage="reveal", round_no=3, digits=[both, both]
    )
    turn = dict(round_no=3, bid=683871, verified=True, estimate=141580)

    def enrich(events, *, original=turn, reconciled=True, high=666666):
        stored = dict(original)
        enrich_turns(
            dict(base, reconciled=reconciled, rounds=[stored, dict(round_no=4, rival=high)]), events
        )
        return stored.get("rivals")

    assert enrich([panel, check]) == panel["rival_bids"]
    assert enrich([panel, check], original=dict(turn, rivals={})) == {}
    assert enrich([panel, check], original=dict(turn, verified=False)) is None
    assert enrich([panel, check], reconciled=False) is None
    assert enrich([panel, check], high=666667) is None
    for wrong in [
        dict(check, round_no=4),
        dict(check, match_index=2),
        dict(check, digits=[both]),
        dict(check, digits=[both, dict(both, seat_2=3)]),
        dict(check, digits=[both, dict(both, seat_1=1)]),
    ]:
        assert enrich([panel, wrong]) is None
    assert enrich([dict(base, event="stopped"), panel, check]) is None
    assert enrich([dict(panel, displayed_bid=20), check]) is None
    assert enrich([dict(panel, seat_no=2), check]) is None


@pytest.mark.parametrize("fault", ["", "time", "label", "score", "duplicate", "good"])
def test_faint_exit_timer_requires_identical_independent_crop(fault):
    from cloud_nte.game.modules.auction import templates

    timer = hit("退出（24s）", 0.909, 0.929, 0.95 if fault == "good" else 0.8983)
    card = [timer]
    if fault == "duplicate":
        card.append(timer)
    vision = Mock()
    vision.text_line.return_value = (
        {"time": "退出（23s）", "label": "返回（24s）"}.get(fault, "退出（24s）"),
        0.89 if fault == "score" else 0.931,
    )
    result = templates.card_numbers(frame(), vision, card, {})
    if fault:
        assert result == card
    else:
        assert result[0].score == 0.931 and result[0].text == timer.text
    assert vision.text_line.call_count == int(fault not in ("duplicate", "good"))


@pytest.mark.parametrize(
    "fault", ["", "glyph", "crop", "weak", "value", "overlay", "partial", "control"]
)
def test_inverted_animation_price_requires_agreement_before_skip(fault):
    from cloud_nte.game.modules.auction.templates import card_numbers
    from cloud_nte.game.modules.auction.vision import can_skip_animation

    # WebUI game 27. The animation has no exit timer yet. OCR sees 666'666
    # at 1080p, but the independent price glyphs read 999,999.
    hits = [*final_card(price=999999, value=788669)[:-2], hit("跳过动画", 0.755, 0.928)]
    price = next(h for h in hits if h.text == "999,999")
    hits[hits.index(price)] = replace(price, text="666'666", score=0.977)
    if fault == "overlay":
        hits.append(hit("出售价值", 0.72, 0.81))
    if fault == "partial":
        hits.remove(next(h for h in hits if h.text == "实际价值"))
    if fault == "control":
        hits.pop()
    vision = Mock()
    vision.text_line.return_value = (
        "999,990" if fault == "crop" else "999,999",
        0.80 if fault == "weak" else 0.99,
    )
    numbers = {"price": 999990 if fault == "glyph" else 999999}
    if fault == "value":
        numbers = {"value": 999999}
    checked = card_numbers(frame(), vision, hits, numbers)
    pair = samples(checked, numbers=numbers)
    assert can_skip_animation(pair) == (not fault)
    assert classify_pair(*pair).sale_price is None
    assert classify_pair(*pair).actual_value is None
    if fault:
        assert checked == hits
    else:
        assert sum(h.text == "999,999" for h in checked) == 1
        assert not any(h.text == "666'666" for h in checked)
        assert not can_skip_animation([pair[0], replace(pair[1], numbers={"price": 666666})])


@pytest.mark.parametrize("issue", ["", "glyph", "price", "overlay", "number", "confidence"])
def test_long_inverted_animation_needs_two_masks_and_upright_crops(issue):
    from cloud_nte.game.modules.auction.templates import card_numbers
    from cloud_nte.game.modules.auction.vision import can_skip_animation

    f = SimpleNamespace(width=1920, height=1080, pixels=np.zeros((1080, 1920, 3), np.uint8))
    if issue != "glyph":
        tile = Path(__file__).parent / "fixtures/auction/animation-long-price.png"
        f.pixels[510:580, 92:408] = load_template(tile)
    hits = [*final_card(price=8899999)[:-2], hit("跳过动画", 0.755, 0.928)]
    price = next(h for h in hits if h.text == "8,899,999")
    hits[hits.index(price)] = replace(price, text="666668'8", score=0.878)
    if issue == "overlay":
        hits.append(hit("出售价值", 0.72, 0.81))
    vision = Mock()
    vision.text_line.side_effect = [
        ("8,899,999", 0.999),
        (
            "8,899,990" if issue == "price" else "8,899,999",
            0.95 if issue == "confidence" else 0.998,
        ),
    ]
    numbers = {"price": 8899990} if issue == "number" else {}
    checked = card_numbers(f, vision, hits, numbers)
    pair = samples(checked, numbers=numbers)
    assert can_skip_animation(pair) == (not issue)
    assert classify_pair(*pair).sale_price is None


@pytest.mark.parametrize("repeat", [("1.21M", 0.989), ("1.27M", 0.99), ("1.21M", 0.93)])
def test_reveal_badge_needs_equal_strong_crop(repeat):
    from cloud_nte.game.modules.auction.templates import fixed_lines

    vision = Mock()
    vision.text_line.side_effect = [("1.21M", 0.918), repeat]
    (badge,) = fixed_lines(frame(), vision, (), ((838, 493, 902, 514),))
    assert (badge.score >= 0.94) == (repeat == ("1.21M", 0.989))
    assert badge.text == "1.21M"


async def test_fourth_seat_waits_for_late_full_reveal(monkeypatch):
    from cloud_nte.game.common.visual import GameFrame

    def frame_at(i):
        return GameFrame(
            np.zeros((540, 960, 3), np.uint8), bytes([i]), 960, 540, i * 0.21, video_frames=i
        )

    game = SimpleNamespace(frame=AsyncMock(side_effect=[frame_at(i) for i in range(2, 20)]))
    monkeypatch.setattr(task.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(task, "highlighted_seat", lambda fr: 4)
    monkeypatch.setattr(
        task, "amber_rows", lambda fr: dict.fromkeys(range(1, 5 if fr.video_frames >= 15 else 4))
    )
    first, second = await task._prime_reveal(game, frame_at(1))
    assert first.video_frames == 15 and second.video_frames == 16


@pytest.mark.parametrize("repeat", ["29,222,379", "29,222,319"])
def test_weak_wallet_needs_complete_identical_tall_crop(repeat):
    from cloud_nte.game.modules.auction.templates import BOARD_HEADER, fixed_lines

    vision = Mock()
    vision.text_line.side_effect = [("29,222,379", 0.87), ("29,222,379", 0.86), (repeat, 0.972)]
    (asset,) = fixed_lines(frame(), vision, (), (BOARD_HEADER[2],))
    assert (asset.score >= 0.94) == (repeat == "29,222,379")
    assert asset.text == "29,222,379"


@pytest.mark.parametrize("miss", ["price", "stock", "button", "changed", "conflict", "missing"])
async def test_kit_rereads_once_without_input_and_never_ignores_conflict(miss):
    lobby = samples([hit(KIT, 0.68, 0.731)])
    used = ["超级鉴定仪器"]
    good = kit(used, 6000000)
    first = list(good)
    if miss == "price":
        first.pop(-2)
    elif miss in ("stock", "changed", "missing"):
        first.pop(-3)
    elif miss == "button":
        first.pop()
    else:
        first[-2] = replace(first[-2], text="20,000")
    controls = AsyncMock()
    second = first if miss == "missing" else kit(used, 5990000 if miss == "changed" else 6000000)
    session = SimpleNamespace(
        controls=controls,
        read=AsyncMock(side_effect=[(None, samples(first)), (None, samples(second))]),
    )
    action = read_kit(session, SimpleNamespace(assets=6000000), lobby)
    if miss in ("changed", "conflict", "missing"):
        with pytest.raises(TaskError):
            await action
    else:
        _, info = await action
        assert info == (tuple(used), 10000, 6000000)
    assert session.read.await_count == (1 if miss == "conflict" else 2)
    controls.tap.assert_awaited_once_with(0.732, 0.778, settle=1.1)
    controls.button.assert_not_awaited()


@pytest.mark.parametrize(
    "issue", ["row", "wallet", "weak", "price", "repeat", "change", "extra", "stock", "quote"]
)
async def test_incomplete_kit_needs_one_new_full_pair_before_any_refill(issue):
    lobby = samples([hit(KIT, 0.68, 0.731)])
    used = ("超级鉴定仪器",)
    good = kit(used, 19554601)
    partial = good.copy()
    if issue == "wallet":
        partial.pop(2)
    elif issue == "price":
        partial.pop(-2)
    elif issue == "weak":
        partial[2] = replace(partial[2], score=0.82)
    else:
        partial.pop(3)
    if issue == "extra":
        partial.append(hit("19,544,601", 0.20, 0.06, 0.82))
    if issue == "stock":
        partial.pop(-3)
    if issue == "quote":
        partial[-2] = replace(partial[-2], text="20,000")
    a, b = samples(good)
    first = (a, replace(b, hits=partial))
    second = samples(kit(("超级品鉴仪器",), 19554601)) if issue == "change" else (a, b)
    controls = AsyncMock()
    session = SimpleNamespace(
        controls=controls,
        report=Mock(),
        read=AsyncMock(side_effect=[(None, first), (None, first if issue == "repeat" else second)]),
    )
    action = read_kit(session, SimpleNamespace(assets=19554601), lobby)
    if issue in ("row", "wallet", "weak", "price"):
        assert await action == (second, (used, 10000, 19554601))
    else:
        with pytest.raises(TaskError):
            await action
    assert session.read.await_count == (1 if issue in ("extra", "stock", "quote") else 2)
    controls.tap.assert_awaited_once_with(0.732, 0.778, settle=1.1)
    controls.button.assert_not_awaited()


def test_eight_digit_empty_range_keeps_the_last_group_and_checks_punctuation():
    from cloud_nte.game.modules.auction.templates import empty_range

    f = SimpleNamespace(width=1920, height=1080, pixels=np.zeros((1080, 1920, 3), np.uint8))
    path = Path(__file__).parent / "fixtures/auction/keypad-compressed-range.png"
    f.pixels[750:804, 1144:1490] = load_template(path)
    hits = [hit("可输入范围0~29，255275", 0.685, 0.72, 0.92757)]
    vision = Mock()
    vision.text_line.side_effect = [
        ("可输入范围0~", 0.987),
        ("29,255,275", 0.953),
        ("29,255,275", 0.970),
    ]
    assert empty_range(f, hits, vision)[0].text == "可输入范围0~29,255,275"
    assert np.array_equal(vision.text_line.call_args.args[0], f.pixels[758:798, 1318:1476])
    vision.text_line.side_effect = [
        ("可输入范围0~", 0.987),
        ("29,255,275", 0.953),
        ("29,255,215", 0.999),
    ]
    assert empty_range(f, hits, vision) == hits


@pytest.mark.parametrize("issue", ["", "weak_price", "cost", "buy", "used"])
async def test_full_kit_with_undetected_zero_can_only_exit_without_purchase(issue):
    controls = AsyncMock()
    lobby = samples([hit(KIT, 0.68, 0.731)])
    full = kit([], 6000000)
    full.pop(-2)
    if issue == "weak_price":
        full.append(hit("10,000", 0.24, 0.893, 0.81))
    if issue == "cost":
        full.append(hit("10,000", 0.24, 0.893))
    if issue == "buy":
        full[-1] = hit("购买并使用", 0.38, 0.893)
    if issue == "used":
        full.append(hit("已使用", 0.531, 0.658))
    session = SimpleNamespace(
        controls=controls,
        read=AsyncMock(return_value=(None, samples(full))),
        settings=AuctionConfig(mode="red", instruments="refill"),
        game=SimpleNamespace(press=AsyncMock()),
        lobby=AsyncMock(return_value=(None, [])),
    )
    action = prepare_kit(session, SimpleNamespace(assets=6000000, venue="真珠场"), lobby, 1)
    if issue:
        with pytest.raises(TaskError):
            await action
        session.game.press.assert_not_awaited()
    else:
        await action
        assert session.refill == 0 and session.available == set(TOOLS)
        session.game.press.assert_awaited_once_with("Escape", settle=0.55)
        session.lobby.assert_awaited_once_with(venue="真珠场", assets=6000000)
    controls.button.assert_not_awaited()


def test_showcase_dual_target_grid_and_warehouse_veto():
    from cloud_nte.game.modules.auction.evidence import confirmed_targets
    from cloud_nte.game.modules.auction.items import candidate_tiles
    from cloud_nte.game.modules.auction.templates import target_icons

    # Anonymous 15x8 exhibit, source [392:757,166:851] resized to 28.2 px pitch.
    grid = load_template(Path(__file__).parent / "fixtures/auction/showcase.png")
    waves = {(7, 0), (5, 1), (7, 2), (7, 4), (5, 6), (7, 6), (9, 6)}
    covered = {(x + i, y + j) for x, y in waves for i in range(2) for j in range(2)}
    hearts = {(x, y) for x in range(15) for y in range(8)} - covered
    icons = target_icons(grid)
    assert len(icons) == 99
    assert {(x, y) for n, x, y in icons if n == "碧波天垂"} == waves
    assert {(x, y) for n, x, y in icons if n == "永恒之心"} == hearts
    a, b = samples(board(), icons=icons)
    assert confirmed_targets((a, b), 11_000_000) == ("永恒之心", "碧波天垂")
    assert confirmed_targets((a, b), 10_999_999) == ("永恒之心",)
    # Use a standard ten-column viewport containing both kinds of icon.
    stock = grid[:, :282]
    _, blocked = candidate_tiles((stock, stock.copy()))
    assert {(0, 0), (7, 0), (7, 1), (8, 0), (8, 1)} <= blocked


@pytest.mark.parametrize(
    "fault", ["", "low", "mismatch", "missing", "glyph", "notice", "dim", "partial"]
)
async def test_echo_uses_only_one_local_pair(monkeypatch, fault):
    frames = [frame(), frame()]
    for i, f in enumerate(frames, 1):
        f.video_frames = f.captured_at = i
        f.data = bytes([i])
    game = SimpleNamespace(vision=Mock(), frame=AsyncMock(side_effect=frames), texts=AsyncMock())
    monkeypatch.setattr(task.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(task, "check_notice", AsyncMock(return_value=fault != "notice"))
    monkeypatch.setattr(task, "highlighted_seat", lambda _: 2)

    def lines(f, vision):
        if fault == "missing" and f is frames[1]:
            return None
        text = "8,001" if fault == "mismatch" and f is frames[1] else "8,000"
        rows = keypad(text)[:-3]
        for i in (1, 5, 11):
            rows[i] = replace(rows[i], score=0.88)
        if fault == "low" and f is frames[1]:
            rows[11] = replace(rows[11], score=0.87)
        for i in (6, 9, 10):
            rows[i] = replace(rows[i], score=0.85)
        if fault == "dim" or (fault == "partial" and f is frames[1]):
            del rows[4:6]
        return rows

    monkeypatch.setattr(task, "keypad_lines", lines)
    monkeypatch.setattr(task, "hud", lambda f, h: (h, {} if fault == "glyph" else {"amount": 8000}))
    view, pair, _ = await task.read_pair(game, keypad=True, scene="echo")
    assert (view.entered == 8000) == (fault in {"", "dim", "partial"})
    assert game.frame.await_count == 2 and all(s.cropped for s in pair)
    game.texts.assert_not_awaited()


@pytest.mark.parametrize(
    "fault", ["", "one", "twice", "stale", "wallet", "estimate", "partial", "changed", "round"]
)
async def test_missing_local_echo_only_rereads_one_fresh_glyph_pair(fault):
    from cloud_nte.game.modules.auction.controls import fill_price
    from cloud_nte.game.modules.auction.session import AuctionSession

    # Pearl match 5, R1. The fast path discarded the two echoes when
    # independent glyphs for 449,972 were missing. Both HUD values survived.
    now = time.monotonic()
    digits = {"wallet": 1_200_000, "estimate": 31_000}

    def panel(i, hits, amount=None):
        values = dict(digits)
        if amount:
            values["amount"] = amount
        return Sample(i, now - 1 + i / 10, str(i), hits, 2, numbers=values, cropped=True)

    start = [panel(i, board(seconds=24)) for i in (1, 2)]
    cleared = [panel(i, keypad(seconds=22)) for i in (3, 4)]
    empty = [panel(i, []) for i in (5, 6)]
    if fault in ("one", "partial"):
        value = 449_971 if fault == "partial" else 449_972
        empty[0] = panel(5, keypad(f"{value:,}", seconds=19), value)
    if fault in ("wallet", "estimate"):
        empty[1].numbers[fault] += 1
    value = 449_971 if fault == "changed" else 449_972
    hits = keypad(f"{value:,}", seconds=18, number=2 if fault == "round" else 1)
    fresh = [panel(i, hits, value) for i in (7, 8)]
    if fault == "twice":
        fresh = [panel(i, []) for i in (7, 8)]
    if fault == "stale":
        fresh[0] = replace(fresh[0], video_frames=6)
    states = iter((cleared, empty, fresh))
    controls = SimpleNamespace(button=AsyncMock(), tap=AsyncMock(), last_sample=start[-1])
    session = SimpleNamespace(last_phase="bidding", log=Mock())

    async def read(*, keypad, scene):
        pair = next(states)
        assert keypad and scene == (None if pair is cleared else "echo")
        controls.last_sample = pair[-1]
        screen = classify_pair(*pair)
        session.last_phase = screen.phase
        return screen, pair

    session.read = AsyncMock(side_effect=read)
    edit = fill_price(
        controls,
        lambda: AuctionSession.read_keypad(session),
        classify_pair(*start),
        start,
        449_972,
        compact=True,
    )
    if fault in ("", "one"):
        assert (await edit)[0].entered == 449_972
    else:
        with pytest.raises(TaskError):
            await edit
    assert session.read.await_count == 3
    assert controls.tap.await_count == 6
    controls.button.assert_awaited_once()
    session.log.write.assert_called_once_with("keypad_echo_recheck", frames=[5, 6])


def test_bundled_wave_template_retains_protected_identity():
    from cloud_nte.game.modules.auction import templates

    wave = load_template(Path(templates.__file__).with_name("wave.png"))
    assert wave.shape == (56, 56, 3)
    grid = np.zeros((281, 282, 3), np.uint8)
    grid[56:112, 85:141] = wave
    assert ("碧波天垂", 3, 2) in templates.target_icons(grid)


@pytest.mark.parametrize("fault", ["", "seat", "round", "amount", "notice", "assets", "button"])
async def test_dim_keypad_uses_verified_board_without_relaxing_input_checks(fault):
    from cloud_nte.game.modules.auction.controls import fill_price

    now = time.monotonic()

    def panel(i, hits, seat=1):
        pair = tuple(Sample(n, now - 1 + n / 100, str(n), hits, seat) for n in (i, i + 1))
        return classify_pair(*pair), pair

    start, pair = panel(1, board(number=3))
    empty = keypad(number=3, seconds=30)
    echo = keypad(
        "1,040,113" if fault == "amount" else "1,040,112",
        number=4 if fault == "round" else 3,
        seconds=20,
    )
    if fault == "notice":
        echo.append(replace(echo[0], text="网络断开"))
    if fault == "assets":
        echo[1] = replace(echo[1], text="1,300,000")
    if fault == "button":
        del echo[9]
    del empty[4:6], echo[4:6]
    cleared = panel(3, empty)
    assert cleared[0].phase == "cleared" and cleared[0].estimate is None
    read = AsyncMock(side_effect=[cleared, panel(5, echo, 2 if fault == "seat" else 1)])
    controls = SimpleNamespace(button=AsyncMock(), tap=AsyncMock(), last_sample=pair[-1])
    action = fill_price(controls, read, start, pair, 1_040_112, compact=True)
    if fault:
        with pytest.raises(TaskError):
            await action
    else:
        result, _, _ = await action
        assert result.entered == 1_040_112 and result.estimate is None
        assert controls.tap.await_count == 7


@pytest.mark.parametrize(
    "fault", ["missing", "twice", "conflict", "notice", "purchase", "duplicate", "weak", "changed"]
)
async def test_sale_popup_bounded_passive_reads_without_clicking(fault):
    from cloud_nte.game.modules.auction.sale import verify_sale_popup

    title = hit("获得物品", 0.5, 0.435)
    digits = hit("1047884", 0.5, 0.581)
    close = hit("点击空白区域关闭", 0.5, 0.887)
    a, b = samples([title, digits, close])
    extra = {
        "conflict": [replace(digits, text="1047885", score=0.6)],
        "notice": [hit("网络断开", 0.2, 0.5)],
        "purchase": [hit("确认购买", 0.3, 0.4)],
        "duplicate": [digits, digits],
        "weak": [replace(digits, score=0.7)],
    }
    first = (replace(a, hits=[title, close, *extra.get(fault, [])]), b)
    second = (a, b)
    if fault == "twice":
        second = (a, replace(b, hits=[digits, close]))
    if fault == "changed":
        second = (a, replace(b, hits=[title, replace(digits, text="99"), close]))
    view = SimpleNamespace(phase="unknown")
    session = SimpleNamespace(
        read=AsyncMock(side_effect=[(view, first)] + [(view, second)] * 4), report=Mock()
    )
    if fault in ("missing", "weak"):
        await verify_sale_popup(session, 1047884)
    else:
        with pytest.raises(TaskError, match="禁止重复出售"):
            await verify_sale_popup(session, 1047884)
    assert session.read.await_count == (
        5 if fault == "twice" else 2 if fault in ("missing", "weak", "changed") else 1
    )
