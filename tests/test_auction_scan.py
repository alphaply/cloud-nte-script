"""A bid scroll cannot cross turns, double count seams or leave the keyboard scrolled."""

import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from cloud_nte.game.modules.auction.evidence import confirmed_targets, visible_red
from cloud_nte.game.modules.auction.scan import BidTiming, inspect_bid, reset_grid, thumb
from cloud_nte.game.modules.auction.vision import Sample, Screen

np = pytest.importorskip("numpy")
cv2 = pytest.importorskip("cv2")


def frame(y):
    image = np.zeros((540, 960, 3), np.uint8)
    image[106 + y : 106 + y + 110, 942:945] = 214
    return SimpleNamespace(width=960, height=540, pixels=image)


def test_scroll_recovers_after_transient_slow_reveal_but_retains_slow_submit():
    timing = BidTiming()
    timing.observe_board(7.52)
    assert timing.need(.81) == pytest.approx(31.02)
    timing.observe_step(5)
    for delay in (1.2, 1.6, .8):
        timing.observe_board(delay)
    assert timing.need(.81) > 29.75
    timing.observe_board(.85)
    assert timing.need(.81) == 26.5
    timing.submit = 23
    for _ in range(5):
        timing.observe_board(.85)
    assert timing.need(.81) == 34.5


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
        "recovered_tool",
        "nas",
        "lag",
        "stale",
    ],
)
async def test_scroll_only_uses_verified_extensions(problem, monkeypatch):
    grid = np.random.default_rng(89).integers(5, 64, (445, 282, 3), dtype=np.uint8)
    strips = cv2.imread(str(Path(__file__).parent / "fixtures/auction/heart-reveal.png"))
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
        for elapsed in (7.52, .96, .86, 1.38, .85):
            session.bid_timing.observe_board(elapsed)
        samples = [replace(s, captured_at=now - age) for s, age in zip(samples, (.81, .25))]
    if problem == "stale":
        samples = [replace(s, captured_at=now - 2.9) for s in samples]
        board = replace(board, seconds=36)

    async def peek(*args):
        game.current = frame(29 if problem == "shift" else 72)
        session.bid_timing.step = 14
        return (grid[164:], grid[163:444] if problem == "conflict" else grid[164:])

    async def read(*, scene):
        assert scene == "board"
        new = replace(board, seconds=20)
        game.current = frame(8 if problem in ("reset", "conflict", "shift") else 72)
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
    if problem in ("late", "slow", "short", "post_tool", "nas", "lag", "stale"):
        game.scroll.assert_not_awaited()
        assert result == (board, samples)
    elif problem in ("reset", "round"):
        assert result is None
    else:
        fallback = problem in ("conflict", "shift")
        assert [r.args[0] for r in game.scroll.await_args_list] == (
            [1320, -1440] if fallback else [1320]
        )
        assert session.bid_scroll == int(not fallback)
        view, pair = result
        assert view.seconds == 20
        if problem in ("fast_tool", "recovered_tool"):
            assert visible_red(pair) == 1 and not confirmed_targets(pair, view.estimate)
            assert session.log.rounds[2]["scanned_rows"] == 15
        elif problem:
            assert not confirmed_targets(pair, view.estimate)
        else:
            assert visible_red(pair) == 1 and confirmed_targets(pair, view.estimate) == (
                "永恒之心",
            )
            assert session.log.rounds[2]["scanned_rows"] == 15


async def test_recheck_buttons_at_bottom_after_three_verified_scrolls(monkeypatch):
    from cloud_nte.game.modules.auction import scan
    from tests.test_auction_live import hit

    grid = np.random.default_rng(37).integers(5, 64, (674, 282, 3), dtype=np.uint8)
    heart = cv2.imread(str(Path(__file__).parent / "fixtures/auction/heart-reveal.png"))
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

    async def peek(*args):
        y, offset = next(windows)
        game.current = frame(y)
        game.current.pixels[106:387, 657:939] = grid[offset : offset + 281]
        return (grid[offset : offset + 281],) * 2

    async def capture(*, fresh):
        assert fresh and thumb(game.current)[0] == 162
        f = frame(162)
        f.pixels[106:387, 657:939] = grid[-281:]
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
    assert confirmed_targets(verified, view.estimate) == ("永恒之心",)
    assert session.log.rounds[2] == {"scanned_rows": 24, "in_place": True}
    session.read.assert_not_awaited()


@pytest.mark.parametrize(
    "case", ["top", "new_round", "different_round", "settlement", "different_price"]
)
async def test_realign_only_an_inherited_offset_on_the_next_panel(case):
    card = case in ("settlement", "different_price")
    view = (
        Screen("settlement", "", sale_price=520000)
        if card
        else Screen("bidding", "", round_no=2, seconds=46, assets=15000000)
    )
    game = SimpleNamespace(current=frame(8 if case == "top" else 72), scroll=AsyncMock())

    async def reread(**kwargs):
        assert kwargs == ({"settling": True} if card else {"scene": "board"})
        game.current = frame(8)
        if case == "different_round":
            return replace(view, round_no=3), []
        if case == "different_price":
            return replace(view, sale_price=510000), []
        return view, []

    session = SimpleNamespace(
        game=game,
        controls=AsyncMock(),
        log=Mock(),
        report=Mock(),
        bid_scroll=1,
        read=AsyncMock(side_effect=reread),
    )
    result = await reset_grid(session, view, [])
    assert result == (None if case.startswith("different") else (view, []))
    assert session.bid_scroll == 0
    assert game.scroll.await_count == session.read.await_count == int(case != "top")
    session.controls.button.assert_not_awaited()


def test_one_pixel_compression_jitter_requires_both_views_to_be_stationary():
    from cloud_nte.game.modules.auction.sale import paired_stitch, stitch

    # Real top/down pairs from round 2 of match 90. Only anonymous 5-bit
    # luminance, no HUD. Their best seams are one pixel apart.
    strip = cv2.imread(str(Path(__file__).parent / "fixtures/auction/scroll-seam.png"))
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
