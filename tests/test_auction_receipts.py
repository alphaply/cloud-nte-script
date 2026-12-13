"""Regression tests for the CN keyboard, instrument kit and actual won-card flow."""

import time
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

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


async def test_verified_refill_auto_returns_to_lobby_and_does_not_press_escape():
    used = ("超级品鉴仪器", "超级鉴定仪器")
    assert kit_info(kit(used, 6000000)) == (used, 20000, 6000000)
    pair = samples([hit(KIT, 0.68, 0.731)])
    h = Screen("lobby", "", venue="真珠场", assets=6000000)
    session = SimpleNamespace(
        game=SimpleNamespace(press=AsyncMock()),
        log=Mock(),
        controls=AsyncMock(),
        read=AsyncMock(
            side_effect=[
                (None, samples(kit(used, h.assets))),
                (None, samples(modal("是否消耗20,000金贝铢一键补全？"))),
            ]
        ),
        settings=AuctionConfig(mode="red", instruments="refill"),
        spent=0,
        lobby=AsyncMock(return_value=(replace(h, assets=5980000), pair)),
        book=Mock(),
        report=Mock(),
    )
    returned, _ = await prepare_kit(session, h, pair, 1)
    assert returned.assets == 5980000 and session.available == set(TOOLS)
    assert session.spent == session.refill == 20000
    session.game.press.assert_not_awaited()
    session.book.action.assert_called_once_with(1, "refill", 6000000, 20000, items=used)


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


async def test_changed_notice_always_falls_back_to_full_frame():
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


def test_only_earlier_bids_and_settled_receipts_affect_replay():
    row = dict(
        version=VERSION,
        venue="真珠场",
        field="标准对局",
        lot="古典的保险箱",
        ended=11,
        assistant="小吱",
        mode="red",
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
    assert turns[3]["replay_plan"] == 562612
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


@pytest.mark.parametrize(
    "name,side,minimum", [("永恒之心", 28, 1300000), ("碧波天垂", 56, 11000000)]
)
def test_targets_need_same_real_icon_and_estimate(tmp_path, monkeypatch, name, side, minimum):
    from cloud_nte.game.modules.auction import templates
    from cloud_nte.game.modules.auction.evidence import confirmed_targets

    monkeypatch.setattr(templates, "__file__", str(tmp_path / "templates.py"))
    templates.target_templates.cache_clear()
    try:
        grid = np.zeros((281, 282, 3), dtype=np.uint8)
        grid[:, :, :] = (33, 33, 180)
        assert templates.target_icons(grid) == ()
        path = tmp_path / templates.TARGETS[name][0]
        tile = np.random.default_rng(7).integers(0, 255, (side, side, 3), dtype=np.uint8)
        assert cv2.imwrite(str(path), tile)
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


@pytest.mark.parametrize("extra,accepted", [("45,903", True), ("45,902", False), ("4,590", False)])
def test_weak_estimate_needs_a_matching_taller_crop(monkeypatch, extra, accepted):
    from cloud_nte.game.modules.auction import templates

    crop = Mock(side_effect=[("45,903", 0.928), (extra, 0.965)])
    monkeypatch.setattr(templates, "read_crop", crop)
    hits = templates.fixed_lines(frame(), Mock(), (), (templates.BOARD_HEADER[5],))
    assert hits[0].text == "45,903"
    assert (hits[0].score >= 0.94) is accepted


@pytest.mark.parametrize("amount,expected", [(1040112, True), (1040111, False), (1040000, False)])
async def test_keyboard_tail_must_match_every_digit(monkeypatch, amount, expected):
    game = SimpleNamespace(vision=Mock())
    game.vision.text.return_value = notice_ocr()
    monkeypatch.setattr(task, "keypad_lines", lambda *args: keypad("1,040,112"))
    monkeypatch.setattr(task, "hud", lambda f, h: (h, {"amount": amount}))
    assert bool(await task.keypad_texts(game, frame(), None)) is expected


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


@pytest.mark.parametrize("next_amount", [430_000, 430_001, None])
async def test_nearly_expired_echo_requires_a_new_read_not_more_input(next_amount):
    from cloud_nte.game.modules.auction.controls import fill_price

    now = time.monotonic()

    def sample(index, age, hits):
        return Sample(index, now - age, str(index), hits, 1)

    start = classify(board(), seat_no=1)
    pair = (sample(1, 11, board()), sample(2, 10, board()))
    controls = SimpleNamespace(button=AsyncMock(), tap=AsyncMock(), last_sample=pair[-1])
    readings = [(keypad(seconds=35), 8), (keypad("430,000", seconds=30), 5.75)]
    if next_amount is not None:
        readings.append((keypad(f"{next_amount:,}", seconds=22), 0.1))
    else:
        readings.append((keypad("430,000", seconds=22), 4.5))

    async def read():
        hits, age = readings.pop(0)
        index = controls.last_sample.video_frames + 1
        samples = (sample(index, age + 0.2, hits), sample(index + 1, age, hits))
        controls.last_sample = samples[-1]
        return classify_pair(*samples), samples

    action = fill_price(controls, read, start, pair, 430_000, compact=True)
    if next_amount == 430_000:
        echo, _, _ = await action
        assert echo.entered == 430_000
    else:
        with pytest.raises(TaskError, match="剩余时间"):
            await action
    assert not readings
    controls.button.assert_awaited_once()
    assert controls.tap.await_count == 3  # 4, 3, 0000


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
