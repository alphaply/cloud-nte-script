"""Controls shared by supervised inspection and CN auction sessions."""

import asyncio
import time
from dataclasses import replace

from cloud_nte.game.common.visual import VisualGame
from cloud_nte.game.modules.auction.config import DIVIDEND_BID
from cloud_nte.game.modules.auction.ledger import require
from cloud_nte.game.modules.auction.vision import MIN_SCORE, classify, unique_hit
from cloud_nte.runtime.browser import TaskError

MAX_FRAME_AGE = 10
STATIC_FRAME_AGE = 18
PAID_BID_MARGIN = 2


def fresh_pair(previous, pair, *, after_input=0):
    """A second click needs two new video frames after the first input."""
    a, b = pair
    return (
        max(previous[-1].video_frames, after_input) < a.video_frames < b.video_frames
        and previous[-1].captured_at < a.captured_at < b.captured_at
        and 0 <= time.monotonic() - b.captured_at < 3
    )


def paired_button(pair, region, label, *, minimum=MIN_SCORE, allow_motion=False):
    a, b = (unique_hit(sample.hits, region, label, minimum=minimum) for sample in pair)
    require(a and b, f"未确认稳定的「{label}」入口")
    require(0 <= time.monotonic() - pair[-1].captured_at < STATIC_FRAME_AGE, "控件画面过期")
    stable = abs(a.x - b.x) < 0.01 and abs(a.y - b.y) < 0.01
    if allow_motion and not stable:
        return None
    require(stable, f"未确认稳定的「{label}」入口")
    return b


def digit_center(digit: str) -> tuple[float, float]:
    # Only the left three columns. Use single digits, never 2x or a previous bid.
    row, column = divmod(int(digit) - 1, 3) if digit != "0" else (3, 0)
    return (0.240, 0.327, 0.414)[column], (0.535, 0.654, 0.773, 0.891)[row]


class Controls:
    """Inputs expire with the captured panel. A timeout never retries an input."""

    def __init__(self, game):
        self.game = game
        self.last_input = 0
        self.frame_rechecks = 0
        self.static_scan = False
        self.last_sample = None

    def stalled(self, pair, discarded=0):
        """A duplicated frame may be sampled again. A stream reset is a hard stop."""
        a, b = pair
        previous = self.last_sample
        floor = max(discarded, self.last_input, previous.video_frames if previous else 0)
        return bool(
            a.video_frames
            and b.video_frames
            and floor <= a.video_frames <= b.video_frames
            and (a.video_frames == floor or a.video_frames == b.video_frames)
            and (not previous or a.captured_at >= previous.captured_at)
        )

    def accept(self, pair):
        a, b = pair
        previous = self.last_sample
        require(
            type(a.video_frames) is int
            and type(b.video_frames) is int
            and 0 < a.video_frames <= b.video_frames
            and self.last_input <= a.video_frames
            and a.captured_at < b.captured_at
            and (
                not previous
                or (
                    a.video_frames >= previous.video_frames and a.captured_at > previous.captured_at
                )
            ),
            "视频未连续推进，停止操作",
        )
        self.last_sample = b
        self.static_scan = False

    def accept_static_scan(self, pair):
        """Only for a read-only warehouse view with a verified static pair."""
        a, b = pair
        previous = self.last_sample
        require(
            self.last_input < a.video_frames == b.video_frames
            and a.digest == b.digest
            and a.captured_at < b.captured_at
            and (
                not previous
                or (
                    previous.captured_at < a.captured_at
                    and (
                        previous.video_frames < a.video_frames
                        or (previous.video_frames == a.video_frames and previous.digest == a.digest)
                    )
                )
            ),
            "仓库静态视频帧未核实",
        )
        self.last_sample = b
        self.static_scan = True

    async def tap(
        self,
        x,
        y,
        *,
        deadline=None,
        settle=0.8,
        deliberate=False,
        digit=False,
        press_ms=160,
        hover=0.32,
    ):
        last = self.last_sample
        # Include cursor travel and the full button hold before the cutoff.
        input_time = hover + press_ms / 1000 + 0.07 if deliberate else 0.2
        cutoff = last.captured_at + (STATIC_FRAME_AGE if deadline is None else MAX_FRAME_AGE)
        if deadline is not None:
            cutoff = min(cutoff, deadline)
        now = time.monotonic()
        require(last.captured_at <= now < cutoff, "控件已过期或倒计时不足")
        try:
            async with asyncio.timeout(cutoff - now):
                floor = max(last.video_frames, self.last_input)
                await self.game.checkpoint()
                video = self.game.last_video
                # A fast control read can finish within the same video frame.
                # Poll only an equal counter, before the single input. A reset,
                # expired panel or failed account check must never be retried.
                delays = (0.06, 0.10, 0.16, 0.22)
                if self.static_scan:
                    delays += (0.4, 0.6, 0.8, 1.0)
                for delay in delays:
                    if digit or not video or video[1] != floor:
                        break
                    if time.monotonic() + delay + input_time >= cutoff:
                        break
                    await asyncio.sleep(delay)
                    self.frame_rechecks += 1
                    await self.game.checkpoint()
                    video = self.game.last_video
                require(
                    video
                    and video[1] >= floor > 0
                    and (deadline is None or time.monotonic() + input_time < cutoff)
                    and time.monotonic() < cutoff,
                    "输入前视频未推进或画面已过期，停止操作",
                )
                self.last_input = video[1]
                # Allow the cloud cursor to settle before a consequential click.
                # Never repeat an uncertain charge or price confirmation.
                # Virtual keypad digits sit on an already focused modal and are
                # independently verified by a fresh paired echo + glyph read.
                if deliberate:
                    options = {"hover_settle": hover, "press_ms": press_ms}
                elif digit:
                    options = {"hover_settle": 0.12, "press_ms": 90, "focus_game": False}
                else:
                    options = {}
                if isinstance(self.game, VisualGame):
                    options["checked"] = True
                await self.game.tap(x, y, settle=0, **options)
        except TimeoutError as exc:
            raise TaskError("auction_unconfirmed", "输入超时，不重试") from exc
        # The deadline limits input. A passive animation (e.g. the 4.5s
        # instrument reveal) can finish after the clicked panel expires.
        await asyncio.sleep(settle)

    async def button(self, pair, region, label, *, minimum=MIN_SCORE, **options):
        button = paired_button(pair, region, label, minimum=minimum)
        await self.tap(button.x, button.y, **options)

    async def leave_card(self):
        """Reset the hover state after Escape, without clicking a second control."""
        await self.game.checkpoint()
        page = self.game.browser.page
        bounds = await page.locator("#gameVideo video").bounding_box()
        require(bounds, "游戏画面不可见，停止操作")
        await page.mouse.move(
            bounds["x"] + bounds["width"] * 0.5, bounds["y"] + bounds["height"] * 0.5
        )
        await asyncio.sleep(0.25)


def _points(value, compact):
    points = []
    digits = str(value)
    while digits:
        if compact and digits.startswith("00"):
            size = 4 if digits.startswith("0000") else 2
            point = (0.414 if size == 4 else 0.327, 0.891)
        else:
            size, point = 1, digit_center(digits[0])
        points.append(point)
        digits = digits[size:]
    return points


def _typing_time(points):
    return 0.45 * len(points) + 0.35


def paid_bid_budget(board, pair, price, now, *, fixed_dividend=False):
    """Short clocks can fit a compact price when both panel reads were fast."""
    delay = now - pair[0].captured_at
    if board.field != "紧迫危机" or not 0 < delay <= 2:
        return 16
    # The fixed sea offer takes exactly two keys (1, 0000). Even a full
    # board pair can arrive in under two seconds after an opening reveal.
    fixed = fixed_dividend and price == DIVIDEND_BID
    if not fixed and not all(s.cropped for s in pair):
        return 16
    # Deliberate open, two paired reads, every individual digit tap and
    # confirmation. The final input still expires two seconds early.
    typing = _typing_time(_points(price, True))
    return max(10 if fixed else 11, PAID_BID_MARGIN + 1.8 + 2 * max(1.5, delay) + typing + 1)


def _keypad_reveal(board, samples):
    """A helper may raise the estimate between two individually valid empty frames."""
    if len(samples) != 2:
        return None
    first, second = (classify(s.hits, seat_no=s.seat_no) for s in samples)
    if (
        first.phase == second.phase == "cleared"
        and (first.round_no, first.assets, first.seat_no, first.estimate)
        == (board.round_no, board.assets, board.seat_no, board.estimate)
        and second.estimate is not None
        and second.estimate > first.estimate
        and 0 < second.seconds <= first.seconds <= board.seconds
        and replace(first, seconds=second.seconds, estimate=second.estimate) == second
        and all(
            (sample.numbers or {}).get("estimate") == panel.estimate
            and sample.numbers.get("wallet", board.assets) == board.assets
            for sample, panel in zip(samples, (first, second), strict=True)
        )
    ):
        return second.estimate
    return None


async def fill_price(
    controls, read, board, pair, value, *, compact=False, reprice=None, fixed_dividend=False
):
    """Read back the integer on a fresh pair. This function cannot submit it."""
    require(
        board.phase == "bidding"
        and board.lot
        and board.field
        and board.seat_no
        and board.estimate is not None
        and board.assets
        and 0 < value <= board.assets,
        "未核对拍品、席位或报价",
    )
    safety = PAID_BID_MARGIN if compact else 4
    deadline = pair[-1].captured_at + board.seconds - safety
    short = compact and board.field == "紧迫危机"
    if short:
        now = time.monotonic()
        needed = paid_bid_budget(board, pair, value, now, fixed_dividend=fixed_dividend)
        require(
            deadline + safety - now >= needed,
            "短回合剩余时间不足，未打开键盘",
        )
    previous = board
    repriced = False

    async def check(phase, *, opening=False):
        nonlocal previous, deadline, board, value, repriced
        before = controls.last_sample
        screen, samples = await read()
        changing = None
        if (
            compact
            and phase == "cleared"
            and reprice is not None
            and screen.phase == "unknown"
            and screen.reason == "数字模板与文字识别读数不一致"
        ):
            changing = _keypad_reveal(board, samples)
        if (
            compact
            and phase == "cleared"
            and (not opening or previous is board)
            and screen.phase == "unknown"
            and (
                changing is not None
                or screen.reason
                not in {"数字模板与文字识别读数不一致", "视频帧未更新，无法交叉确认", "倒计时回跳"}
            )
            and time.monotonic() + 6 < deadline
        ):
            # A keyboard transition can straddle the first pair. Re-sample
            # without re-opening, typing, or confirming anything.
            screen, samples = await read()
            if changing is not None:
                require(
                    screen.estimate == changing
                    or (fixed_dividend and (screen.estimate or 0) > changing),
                    "空键盘新估价复读不符，未输入报价",
                )
            opening = False  # A transition is not an unchanged board.
        # A helper reveal can land while the first open tap misses. Only
        # the fixed 10k quote survives a higher estimate. Compare every
        # other board field below and use the new estimate as the floor.
        if (
            opening
            and fixed_dividend
            and value == DIVIDEND_BID
            and screen.phase == "bidding"
            and (screen.estimate or 0) > board.estimate
        ):
            board = replace(board, estimate=screen.estimate)
        unchanged_board = (
            opening
            and screen.phase == "bidding"
            and screen.seconds < previous.seconds
            and replace(screen, seconds=board.seconds) == board
        )
        require(
            (screen.phase == phase or unchanged_board)
            and samples[0].digest != before.digest
            and 0 < screen.seconds <= previous.seconds
            and (screen.round_no, screen.assets, screen.seat_no)
            == (board.round_no, board.assets, board.seat_no),
            f"竞价键盘、席位或回合未核对。{screen.reason}",
        )
        # Another reveal can arrive between clearing and typing. Only a
        # pre-authorized fixed bid is independent of the new valuation.
        fixed_echo = (
            fixed_dividend
            and screen.phase == phase == "editing"
            and screen.entered == value == DIVIDEND_BID
            and (screen.estimate or 0) > board.estimate
        )
        if not fixed_echo and screen.estimate is not None and screen.estimate != board.estimate:
            # A helper may reveal more while opening the empty keypad. The
            # verified pair already includes the new estimate. No reopening,
            # retyping or submission is needed to update an uncommitted quote.
            require(
                compact
                and reprice is not None
                and not repriced
                and screen.phase == phase == "cleared"
                and screen.entered is None
                and screen.estimate > board.estimate,
                "估价在输入期间变化，未提交旧报价",
            )
            board = replace(board, estimate=screen.estimate)
            value = reprice(board)
            require(0 < value <= board.assets, "新估价对应报价不可用")
            repriced = True
        previous = screen
        deadline = min(deadline, samples[-1].captured_at + screen.seconds - safety)
        return screen, samples

    async def open_keypad(current):
        await controls.button(
            current,
            (0.85, 0.90, 0.12, 0.065),
            "出价",
            deadline=deadline - (7 if compact else 16),
            settle=0.75 if compact else 0.7,
            deliberate=compact,
        )

    await open_keypad(pair)
    screen, pair = await check("cleared", opening=compact)
    # The click already settled for a second. If two fresh observations
    # span a further 600 ms on the exact same board, no second OCR pair is
    # needed. Only short samples can still straddle a delayed overlay.
    if screen.phase == "bidding" and pair[-1].captured_at - pair[0].captured_at < 0.6:
        screen, pair = await check("cleared", opening=True)
    if screen.phase == "bidding":
        require(time.monotonic() + 14 < deadline, "剩余时间不足以再次打开键盘")
        await open_keypad(pair)
        _, pair = await check("cleared")
    points = _points(value, compact)
    # Digit taps skip passive waits. Account checks,
    # stream resets and the deadline still apply to every click.
    for index, point in enumerate(points):
        await controls.tap(
            *point,
            digit=True,
            deadline=deadline,
            settle=0.28 if index == len(points) - 1 else 0.10,
        )
    # OCR can catch the keypad while its final digit is still animating. A
    # passive re-read is safe here because no input is sent again. This closes
    # the ambiguity window without ever duplicating a bid amount.
    last_error = None
    for attempt in range(3):
        try:
            echo, pair = await check("editing")
            break
        except TaskError as exc:
            last_error = exc
            # A seat, round, wallet or notice mismatch is a hard veto. Only
            # the known transient amount-read ambiguity may be re-read.
            if not any(
                marker in str(exc)
                for marker in ("输入金额缺失", "金额未核对", "数字模板与文字识别读数不一致")
            ):
                raise
            if attempt == 2 or time.monotonic() + 1.2 >= deadline:
                raise
            await asyncio.sleep(0.18)
    else:  # pragma: no cover - the final attempt always raises or breaks
        raise last_error or TaskError("auction_unconfirmed", "输入金额未核对")
    now = time.monotonic()
    require(
        echo.entered == value
        and 0 <= now - pair[-1].captured_at < MAX_FRAME_AGE
        and now + (1 if short and fixed_dividend else 0) < deadline,
        "输入金额或剩余时间未核对",
    )
    return echo, pair, deadline
