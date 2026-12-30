"""A bid scroll cannot cross turns, double count seams or leave the keyboard scrolled."""

import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from cloud_nte.game.common.visual import load_template
from cloud_nte.game.modules.auction.evidence import confirmed_targets, visible_red
from cloud_nte.game.modules.auction.scan import BidTiming, inspect_bid, reset_grid, thumb
from cloud_nte.game.modules.auction.vision import Sample, Screen

np = pytest.importorskip("numpy")
cv2 = pytest.importorskip("cv2")


def frame(y):
    image = np.zeros((540, 960, 3), np.uint8)
    image[106 + y : 106 + y + 110, 942:945] = 214
    return SimpleNamespace(width=960, height=540, pixels=image)


def test_full_read_is_budgeted_once_until_it_repeats():
    timing = BidTiming()
    for delay in (0.97, 1.1, 1.2, 5.065):
        timing.observe_board(delay)
    # Keep the slow read for the board refresh, not for the swipe and keyboard.
    assert timing.need(5.019) == pytest.approx(28.565)
    timing.observe_board(5.4)
    assert timing.need(5.4) > 45


def test_scroll_after_two_tools_keeps_time_for_the_longest_submission():
    timing = BidTiming(submit=7.591)
    for delay in (0.858, 3.203, 1.658, 1.854):
        timing.observe_board(delay)
    assert timing.need(1.81) > 27.18
    timing.tools.extend((10.07, 12.021))
    assert timing.need(1.81) == pytest.approx(25.24)
    timing.submit = 19
    assert timing.need(1.81) == pytest.approx(31.24)


def test_scroll_recovers_after_transient_slow_reveal_but_retains_slow_submit():
    timing = BidTiming()
    timing.observe_board(7.52)
    assert timing.need(0.81) == pytest.approx(31.02)
    timing.observe_step(5)
    for delay in (1.2, 1.6, 0.8):
        timing.observe_board(delay)
    assert timing.need(0.81) > 29.75
    timing.observe_board(0.85)
    assert timing.need(0.81) == 26.5
    timing.submit = 23
    for _ in range(5):
        timing.observe_board(0.85)
    assert timing.need(0.81) == 34.5


@pytest.mark.parametrize(
    "problem",
    [
        "",
        "late",
        "slow",
        "conflict",
        "reset",
        "round",
        "short",
        "different",
        "shift",
        "post_tool",
        "fast_tool",
        "settles",
        "still_moving",
        "account_on_reread",
        "recovered_tool",
        "nas",
        "lag",
        "stale",
    ],
)
async def test_scroll_only_uses_verified_extensions(problem, monkeypatch):
    grid = np.random.default_rng(89).integers(5, 64, (445, 282, 3), dtype=np.uint8)
    strips = load_template(Path(__file__).parent / "fixtures/auction/heart-reveal.png")
    grid[336:368, 251:282] = strips[64:96]
    game = SimpleNamespace(current=frame(8), scroll=AsyncMock())
    settings = SimpleNamespace(mode="red")
    board = Screen(
        "bidding",
        "",
        round_no=2,
        seconds=37,
        seat_no=2,
        lot="拍品",
        field="标准对局",
        assets=10_000_000,
        estimate=1_314_520,
    )
    if problem == "short":
        board = replace(board, field="紧迫危机")
    if problem == "late":
        board = replace(board, seconds=21)
    if problem == "post_tool":
        board = replace(board, seconds=27)
    if problem == "fast_tool":
        board = replace(board, seconds=31, estimate=260000)
    if problem == "recovered_tool":
        board = replace(board, seconds=30, estimate=178743)
    top = (grid[:281], grid[:281])
    session = SimpleNamespace(
        game=game,
        settings=settings,
        bid_grids=top,
        bid_timing=BidTiming()
        if problem in ("fast_tool", "post_tool")
        else BidTiming(
            board=14 if problem == "nas" else 8.5, submit=23 if problem == "lag" else 15
        ),
        bid_scroll=0,
        controls=AsyncMock(),
        log=Mock(rounds={2: {}}),
        report=Mock(),
    )
    now = time.monotonic()
    samples = [
        Sample(i, now - (8 if problem == "slow" else 0), str(i), [], seat_no=2) for i in (1, 2)
    ]
    if problem == "recovered_tool":
        for elapsed in (7.52, 0.96, 0.86, 1.38, 0.85):
            session.bid_timing.observe_board(elapsed)
        samples = [replace(s, captured_at=now - age) for s, age in zip(samples, (0.81, 0.25))]
    if problem == "stale":
        samples = [replace(s, captured_at=now - 2.9) for s in samples]
        board = replace(board, seconds=36)

    reads = 0

    async def peek(*args):
        nonlocal reads
        reads += 1
        game.current = frame(29 if problem == "shift" else 72)
        if problem in ("settles", "still_moving", "account_on_reread"):
            if reads == 1 or problem == "still_moving":
                return grid[164:], grid[163:444]
            if problem == "account_on_reread":
                return None
        session.bid_timing.step = 14
        return (grid[164:], grid[163:444] if problem == "conflict" else grid[164:])

    async def read(*, scene):
        assert scene == "board"
        new = replace(board, seconds=20)
        game.current = frame(8 if problem in ("reset", "conflict", "shift", "still_moving") else 72)
        session.bid_grids = top if thumb(game.current)[0] == 8 else (grid[164:],) * 2
        if problem == "round":
            new = replace(new, round_no=3)
        if problem == "different":
            new = replace(new, estimate=1_300_050)
        return new, samples

    monkeypatch.setattr("cloud_nte.game.modules.auction.scan._peek", peek)
    session.read = read
    assert thumb(game.current) == (8, 117)
    result = await inspect_bid(session, board, samples)
    if problem in ("settles", "still_moving", "account_on_reread"):
        assert reads == 2
    elif problem == "conflict":
        assert reads == 1
    if problem in ("late", "slow", "short", "post_tool", "nas", "lag", "stale"):
        game.scroll.assert_not_awaited()
        assert result == (board, samples)
    elif problem in ("reset", "round", "account_on_reread"):
        assert result is None
    else:
        fallback = problem in ("conflict", "shift", "still_moving")
        assert [r.args[0] for r in game.scroll.await_args_list] == (
            [1320, -1440] if fallback else [1320]
        )
        assert session.bid_scroll == int(not fallback)
        view, pair = result
        assert view.seconds == 20
        if problem in ("fast_tool", "recovered_tool"):
            assert visible_red(pair) == 1 and not confirmed_targets(pair, view.estimate)
            assert session.log.rounds[2]["scanned_rows"] == 15
        elif problem and problem != "settles":
            assert not confirmed_targets(pair, view.estimate)
        else:
            assert visible_red(pair) == 1 and confirmed_targets(pair, view.estimate) == (
                "永恒之心",
            )
            assert session.log.rounds[2]["scanned_rows"] == 15


@pytest.mark.parametrize("name", ["烟云盏", "古旧手提箱"])
@pytest.mark.parametrize("case", ["present", "unpaired", "shifted", "unpriced", "disabled"])
async def test_short_round_keepsake_needs_paired_priced_cells(name, case):
    from tests.test_auction_settlement_targets import grid_with

    top = grid_with(name, row=6)
    other = grid_with(name, row=5) if case == "shifted" else top.copy()
    if case == "unpaired":
        other[:] = 0
    session = SimpleNamespace(bid_grids=(top, other))
    board = Screen(
        "bidding",
        "",
        round_no=1,
        seconds=18,
        field="紧迫危机",
        estimate=499_999 if case == "unpriced" else 782_410,
    )
    pair = [Sample(i, time.monotonic(), str(i), [], red_origins=()) for i in (1, 2)]
    view, checked = await inspect_bid(session, board, pair, keepsakes=case != "disabled")
    assert view == board and visible_red(checked) == 0
    assert confirmed_targets(checked, view.estimate) == ()
    expected = (name,) if case == "present" else ()
    assert confirmed_targets(checked, view.estimate, keepsakes=True) == expected


@pytest.mark.parametrize("case", ["blank", "short", "texture", "target"])
async def test_no_repeated_swipe_after_an_unusable_empty_overlap(monkeypatch, case):
    from cloud_nte.game.modules.auction import scan

    grid = np.random.default_rng(14).integers(5, 105, (446, 282, 3), dtype=np.uint8)
    grid[165:281] = 18
    top = (grid[:281].copy(), grid[:281].copy())
    if case == "texture":
        top[1][-68:-53, 50:90] = 240
    window = (grid[165:],) * 2
    game = SimpleNamespace(current=frame(8), scroll=AsyncMock())
    board = Screen(
        "bidding",
        "",
        round_no=3,
        seconds=42,
        seat_no=1,
        field="标准对局",
        lot="拍品",
        assets=10_000_000,
        estimate=1_314_520 if case == "target" else 536_901,
    )
    now = time.monotonic()
    pair = [Sample(i, now - 0.1 * (2 - i), str(i), [], seat_no=1) for i in (1, 2)]
    session = SimpleNamespace(
        game=game,
        bid_grids=top,
        bid_timing=BidTiming(),
        controls=AsyncMock(),
        log=Mock(rounds={3: {}}),
        bid_scroll=0,
        read=AsyncMock(),
        report=Mock(),
    )

    async def peek(*args):
        if game.scroll.await_count > 1:
            return None
        game.current = frame(32 if case == "short" else 72)
        return window

    async def refresh(*args, **kwargs):
        game.current = frame(8)
        return replace(board, seconds=36), pair

    monkeypatch.setattr(scan, "_peek", peek)
    monkeypatch.setattr(scan, "refresh_panel", refresh)
    result = await inspect_bid(session, board, pair)
    swipes = [a.args[0] for a in game.scroll.await_args_list]
    assert session.log.rounds[3] == {} and session.bid_scroll == 0
    if case == "blank":
        assert swipes == [1320, -1440] and result[0].seconds == 36
        session.log.write.assert_any_call("bid_scroll_empty_overlap", round_no=3)
    else:
        assert swipes == [1320, 1320] and result is None


@pytest.mark.parametrize("case", ["empty", "highlight", "dim_item", "short_gap", "target"])
async def test_six_empty_rows_avoid_one_more_downward_swipe(monkeypatch, case):
    from cloud_nte.game.modules.auction import scan

    # Live 15-row extension. The last six rows contain only dark grid lines.
    grid = np.random.default_rng(17).integers(5, 105, (446, 282, 3), dtype=np.uint8)
    grid[-169:] = 12
    grid[-169::28] = 36
    grid[-169:, ::28] = 36
    top = (grid[:281],) * 2
    second = grid[165:].copy()
    if case == "highlight":
        second[-100, 90] = 120
    if case == "dim_item":
        second[-148:-124, 4:26] = 82
    if case == "short_gap":
        second[-169:-161, 90:110] = 199
    window = (grid[165:], second)
    game = SimpleNamespace(current=frame(8), scroll=AsyncMock())
    board = Screen(
        "bidding",
        "",
        round_no=1,
        seconds=39,
        seat_no=1,
        field="标准对局",
        lot="拍品",
        assets=10_000_000,
        estimate=1_314_520 if case == "target" else 44_865,
    )
    now = time.monotonic()
    pair = [Sample(i, now - 0.1 * (2 - i), str(i), [], seat_no=1) for i in (1, 2)]
    session = SimpleNamespace(
        game=game,
        bid_grids=top,
        bid_timing=BidTiming(),
        controls=AsyncMock(),
        log=Mock(rounds={1: {}}),
        bid_scroll=0,
        read=AsyncMock(),
        report=Mock(),
    )

    async def peek(*args):
        if game.scroll.await_count > 1:
            return None
        game.current = frame(72)
        return window

    refresh = AsyncMock(return_value=(replace(board, seconds=32), pair))
    monkeypatch.setattr(scan, "_peek", peek)
    monkeypatch.setattr(scan, "refresh_panel", refresh)
    result = await inspect_bid(session, board, pair)
    if case == "empty":
        assert result[0].seconds == 32
        game.scroll.assert_awaited_once()
        refresh.assert_awaited_once()
        assert session.bid_scroll == 1
        assert session.log.rounds[1] == {"scanned_rows": 15, "in_place": True}
        session.log.write.assert_any_call("bid_scroll_empty_tail", round_no=1, steps=1)
    else:
        # Any positive evidence in either frame or enough value for a target
        # follows the ordinary next-window checks. An unverified peek must stop.
        assert result is None and game.scroll.await_count == 2
        refresh.assert_not_awaited()


@pytest.mark.parametrize("scenario", ["normal", "partial", "sharper", "one_clear", "split"])
async def test_recheck_bottom_controls_uses_only_verified_cells(monkeypatch, scenario):
    from cloud_nte.game.modules.auction import scan
    from tests.test_auction_live import hit

    grid = np.random.default_rng(37).integers(5, 64, (674, 282, 3), dtype=np.uint8)
    heart = load_template(Path(__file__).parent / "fixtures/auction/heart-reveal.png")
    grid[336:368, 251:282] = heart[64:96]
    first = frame(8)
    first.pixels[106:387, 657:939] = grid[:281]
    game = SimpleNamespace(current=first, scroll=AsyncMock(), vision=Mock())
    session = SimpleNamespace(
        game=game,
        controls=Mock(leave_card=AsyncMock()),
        log=Mock(rounds={2: {}}),
        bid_timing=BidTiming(),
        bid_grids=(grid[:281],) * 2,
        grid_dir=None,
        report=Mock(),
        read=AsyncMock(),
        bid_scroll=0,
    )
    board = Screen(
        "bidding", "", round_no=2, seconds=36, seat_no=2, field="标准对局", estimate=1314520
    )
    now = time.monotonic()
    pair = [Sample(i, now - 0.1 * (2 - i), str(i), [], seat_no=2) for i in (1, 2)]
    windows = iter([(72, 164), (136, 328), (162, 393)])
    partial = scenario == "partial"
    tail = grid[-281:].copy()
    if partial:
        # A stationary, mostly empty window has no usable overlap.
        # Its extra heart must not be counted as verified evidence.
        tail[:] = 12
        tail[::28, :] = 36
        tail[:, ::28] = 36
        tail[168:200, 167:198] = heart[64:96]

    async def peek(*args):
        y, offset = next(windows)
        game.current = frame(y)
        window = tail if y == 162 else grid[offset : offset + 281]
        game.current.pixels[106:387, 657:939] = window
        if scenario in ("sharper", "one_clear", "split") and offset in (164, 328):
            # Same heart in the overlap. The earlier frame is below the
            # template threshold and the stitch discards the later copy.
            soft = window.copy()
            soft[336 - offset : 368 - offset, 251:282] = cv2.GaussianBlur(heart[64:96], (9, 9), 1.4)
            if offset == 164:
                return (soft, window) if scenario == "split" else (soft, soft)
            if scenario != "sharper":
                return window, soft
        return (window,) * 2

    async def capture(*, fresh):
        assert fresh and thumb(game.current)[0] == 162
        f = frame(162)
        f.pixels[106:387, 657:939] = tail
        f.video_frames = game.frame.await_count + 2
        f.captured_at, f.data = time.monotonic(), bytes([f.video_frames])
        game.current = f
        return f

    def buttons(f, vision, names, lines):
        assert names == ("出价", "放弃")
        return [hit("00:26", 0.5, 0.075), hit("出价", 0.91, 0.93), hit("放弃", 0.75, 0.93)]

    game.frame = AsyncMock(side_effect=capture)
    monkeypatch.setattr(scan, "_peek", peek)
    monkeypatch.setattr(scan, "fixed_lines", buttons)
    monkeypatch.setattr(scan, "highlighted_seat", lambda _: 2)
    monkeypatch.setattr(scan.asyncio, "sleep", AsyncMock())
    view, verified = await inspect_bid(session, board, pair)
    assert view.seconds == 26 and verified[-1].video_frames == 4
    assert [v.args[0] for v in game.scroll.await_args_list] == [1320] * 3
    expected = () if scenario in ("one_clear", "split") else ("永恒之心",)
    assert confirmed_targets(verified, view.estimate) == expected
    recovered = [
        c.kwargs["cells"]
        for c in session.log.write.call_args_list
        if c.args[0] == "bid_overlap_target"
    ]
    assert recovered == ([[("永恒之心", 9, 12)]] if scenario == "sharper" else [])
    assert session.log.rounds[2] == {"scanned_rows": 21 if partial else 24, "in_place": True}
    if expected:
        assert all(s.icons == (("永恒之心", 9, 12),) for s in verified)
    assert session.bid_scroll == 3
    session.read.assert_not_awaited()


@pytest.mark.parametrize(
    "case",
    [
        "top",
        "new_round",
        "different_round",
        "settlement",
        "different_price",
        "moving",
        "unclear",
        "wallet",
    ],
)
async def test_realign_only_an_inherited_offset_on_the_next_panel(case):
    card = case in ("settlement", "different_price")
    view = (
        Screen("settlement", "", sale_price=520000)
        if card
        else Screen("bidding", "", round_no=2, seconds=46, assets=15000000)
    )
    game = SimpleNamespace(current=frame(8 if case == "top" else 72), scroll=AsyncMock())
    moving = case in ("moving", "unclear", "wallet")
    stable = replace(view, estimate=611188, seconds=41) if moving else view

    async def reread(**kwargs):
        assert kwargs == ({"settling": True} if card else {"scene": "board"})
        game.current = frame(8)
        if moving and (session.read.await_count == 1 or case == "unclear"):
            return Screen("unknown", "数字模板与文字识别读数不一致"), []
        if case == "wallet":
            return replace(stable, assets=1), []
        if case == "different_round":
            return replace(view, round_no=3), []
        if case == "different_price":
            return replace(view, sale_price=510000), []
        return stable, []

    session = SimpleNamespace(
        game=game,
        controls=AsyncMock(),
        log=Mock(),
        report=Mock(),
        bid_scroll=1,
        read=AsyncMock(side_effect=reread),
    )
    result = await reset_grid(session, view, [])
    failed = case.startswith("different") or case in ("unclear", "wallet")
    assert result == (None if failed else (stable, []))
    assert session.bid_scroll == 0
    assert game.scroll.await_count == int(case != "top")
    assert session.read.await_count == game.scroll.await_count + int(moving)
    session.controls.button.assert_not_awaited()


@pytest.mark.parametrize(
    "case", ["late", "missing", "stuck", "timer", "changed", "wrong_round", "mixed"]
)
async def test_rewind_rechecks_a_late_scroll_thumb_once_on_the_same_turn(case):
    view = Screen(
        "bidding",
        "",
        round_no=4,
        seconds=48,
        estimate=722_329,
        assets=7_295_375,
        seat_no=1,
        field="标准对局",
        lot="完整的保险箱",
    )
    game = SimpleNamespace(current=frame(92), scroll=AsyncMock())
    latest = replace(view, seconds=41)

    async def reread(*, scene):
        assert scene == "board"
        if session.read.await_count == 1:
            game.current = frame(281 if case == "missing" else 48)
            if case == "mixed":
                return Screen("unknown", "两帧状态或金额不一致"), []
            return replace(view, seconds=42, round_no=5 if case == "wrong_round" else 4), []
        game.current = frame(42 if case in ("stuck", "mixed") else 8)
        if case == "timer":
            return replace(latest, seconds=44), []
        if case == "changed":
            return replace(latest, assets=7_295_374), []
        return latest, ["new pair"]

    session = SimpleNamespace(
        game=game,
        controls=AsyncMock(),
        report=Mock(),
        bid_scroll=2,
        read=AsyncMock(side_effect=reread),
    )
    result = await reset_grid(session, view, [])
    assert result == ((latest, ["new pair"]) if case in ("late", "missing") else None)
    assert session.read.await_count == (1 if case == "wrong_round" else 2)
    assert game.scroll.await_count == 2 and session.bid_scroll == 0
    session.controls.button.assert_not_awaited()


def test_one_pixel_compression_jitter_requires_both_views_to_be_stationary():
    from cloud_nte.game.modules.auction.sale import paired_stitch, stitch

    # Real top/down pairs from round 2 of match 90. Only anonymous 5-bit
    # luminance, no HUD. Their best seams are one pixel apart.
    strip = load_template(Path(__file__).parent / "fixtures/auction/scroll-seam.png")
    a, b, u, v = np.vsplit(strip, 4)
    assert [len(stitch(g, w)) for g, w in ((a, u), (b, v))] == [447, 446]
    joined = paired_stitch((a, b), (u, v))
    assert len(joined) == 2 and joined[0].shape == joined[1].shape
    assert not paired_stitch((a, b), (u, np.roll(v, 1, axis=0)))
    assert not paired_stitch((a, b), (u, np.zeros_like(v)))


@pytest.mark.parametrize("failure", ["", "anchor", "same", "frozen", "account", "seat"])
async def test_scanning_cannot_start_a_full_ocr_or_accept_changed_anchors(monkeypatch, failure):
    from cloud_nte.game.modules.auction import scan, task

    first = frame(8)
    frames = [frame(72), frame(72)]
    for i, f in enumerate(frames, 3):
        f.video_frames = i
        f.captured_at = i
        f.data = b"same" if failure == "same" else bytes([i])
    if failure == "frozen":
        frames[1].video_frames = frames[0].video_frames
    if failure == "anchor":
        frames[-1].pixels[78:90, 845:859] = 255
    if failure == "account":
        frames[0].pixels[234:273, 400:630] = 255
    game = SimpleNamespace(frame=AsyncMock(side_effect=frames), texts=AsyncMock())
    session = SimpleNamespace(game=game, controls=Mock(), grid_dir=None)
    monkeypatch.setattr(scan, "highlighted_seat", lambda f: 1 if failure == "seat" else 2)
    monkeypatch.setattr(scan.asyncio, "sleep", AsyncMock())
    notice = AsyncMock(return_value=False)
    monkeypatch.setattr(task, "check_notice", notice)
    result = await scan._peek(session, SimpleNamespace(seat_no=2), first)
    game.texts.assert_not_awaited()
    if failure in ("account", "seat"):
        assert result is None
        session.controls.accept.assert_not_called()
        if failure == "account":
            notice.assert_awaited_once()
    elif failure in ("anchor", "frozen"):
        assert result == ()
    else:
        assert len(result) == 2
        session.controls.accept.assert_called_once()


@pytest.mark.parametrize(
    "problem",
    [
        "board",
        "empty",
        "typed",
        "echo",
        "digit_mismatch",
        "text_mismatch",
        "echo_changed",
        "changed",
        "stale",
        "seat",
        "round",
        "wallet",
        "clock",
        "button",
        "grid",
        "notice",
        "empty_after_input",
        "repeated",
        "frozen",
    ],
)
async def test_refresh_reuses_only_unchanged_fields_and_live_controls(monkeypatch, problem):
    import hashlib

    from cloud_nte.game.modules.auction import scan
    from cloud_nte.game.modules.auction.controls import Controls
    from tests.test_auction_live import hit

    first = frame(8)
    first.data = b"prior"
    empty = problem not in ("board", "grid")
    view = Screen(
        "cleared" if empty else "bidding",
        "",
        round_no=4,
        seconds=24,
        seat_no=1,
        estimate=79591,
        assets=32_836_274,
    )
    fresh = [frame(8), frame(8)]
    for i, f in enumerate(fresh, 2):
        f.video_frames = f.captured_at = i
        f.data = b"same" if problem == "repeated" else bytes([i])
    if problem == "frozen":
        fresh[1].video_frames = fresh[0].video_frames
    if problem in ("changed", "echo_changed"):
        fresh[1].pixels[382:395, 590:723] = 245
    echo = problem in ("echo", "digit_mismatch", "text_mismatch", "echo_changed")
    if problem == "typed" or echo:
        view = replace(view, phase="editing", entered=1_100_112)
    if problem == "round":
        fresh[1].pixels[86:96, 443:467] = 255
    if problem == "wallet":
        fresh[1].pixels[26:40, 866:893] = 255
    if problem == "notice":
        fresh[0].pixels[241:283, 400:513] = 255
    if problem == "grid":
        fresh[0].pixels[180:280, 710:830] = 255
    game = SimpleNamespace(
        vision=Mock(), current=first, frame=AsyncMock(side_effect=fresh), texts=AsyncMock()
    )
    controls = Controls(game)
    controls.last_input = int(problem == "empty_after_input")
    controls.last_sample = Sample(
        1,
        1,
        "stale" if problem == "stale" else hashlib.sha256(first.data).hexdigest(),
        [],
        numbers={"amount": 1_100_112} if echo else None,
    )
    session = SimpleNamespace(
        game=game,
        controls=controls,
        log=Mock(),
        grid_dir=None,
        bid_grids=[scan.board_grid(first)] * 2,
    )
    monkeypatch.setattr(scan, "highlighted_seat", lambda f: 2 if problem == "seat" else 1)
    monkeypatch.setattr(scan.asyncio, "sleep", AsyncMock())

    digits = Mock(side_effect=[1_100_112, 1_100_111 if problem == "digit_mismatch" else 1_100_112])
    monkeypatch.setattr(scan, "read_digits", digits)

    def fixed(f, vision, buttons, lines):
        assert lines == scan.BOARD_HEADER[:1] + (scan.KEYPAD_LINES[-1:] if echo else ())
        assert ("确认出价" in buttons) == empty
        if problem == "button":
            return None
        return [
            hit("00:25" if problem == "clock" else "00:19", 0.5, 0.075),
            hit("出价", 0.91, 0.93),
        ] + (
            [
                hit(
                    "1,100.112" if f is fresh[1] and problem == "text_mismatch" else "1,100,112",
                    0.68,
                    0.718,
                )
            ]
            if echo
            else []
        )

    monkeypatch.setattr(scan, "fixed_lines", fixed)
    result = await scan.refresh_panel(
        session, view, **({} if empty else dict(first=first, top=(8, 117)))
    )
    game.texts.assert_not_awaited()
    if problem in ("board", "empty", "echo", "repeated"):
        current, pair = result
        assert current == replace(view, seconds=19)
        assert pair[-1].video_frames == controls.last_sample.video_frames == 3
        assert all(s.cropped for s in pair)
        if echo:
            assert digits.call_count == 2
            assert all(s.numbers == {"amount": 1_100_112} for s in pair)
    else:
        assert result is None
        assert controls.last_sample.video_frames == 1
