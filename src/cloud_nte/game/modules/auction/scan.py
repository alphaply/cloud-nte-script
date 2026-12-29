"""Bounded read-only scrolling with fresh bid controls at the verified position."""

import asyncio
import hashlib
import time
from collections import deque
from dataclasses import dataclass, field, replace

from cloud_nte.game.common.account_guard import NOTICE_REGION
from cloud_nte.game.common.visual import normalized_text
from cloud_nte.game.modules.auction.evidence import board_grid, quality_corners, red_corners
from cloud_nte.game.modules.auction.sale import STITCH_MIN_TEXTURE, grid_motion, paired_stitch
from cloud_nte.game.modules.auction.templates import (
    BOARD_HEADER,
    BOXES,
    KEEPSAKE_TARGETS,
    KEYPAD_LINES,
    LOT_LINES,
    TARGETS,
    fixed_lines,
    priced_targets,
    protected_icons,
    read_digits,
    target_icons,
)
from cloud_nte.game.modules.auction.vision import (
    MONEY_SCORE,
    Sample,
    highlighted_seat,
    same_turn,
    unique_hit,
)


@dataclass
class BidTiming:
    # Keep the slowest submission for the whole session. A transient reveal
    # delay must not price every future scroll as another full-screen read.
    board: float = 4
    submit: float = 0
    step: float = 3.5
    recent: deque[tuple[float, float]] = field(default_factory=lambda: deque(maxlen=4))
    tools: deque[float] = field(default_factory=lambda: deque(maxlen=4))

    def observe_board(self, elapsed):
        self.recent.append((elapsed, 0.0))
        warmed = len(self.recent) == self.recent.maxlen
        self.board = max(3 if warmed else 4, max(b for b, _ in self.recent))
        self.step = max(3.5, max(s for _, s in self.recent))

    def observe_step(self, elapsed):
        self.step = max(self.step, elapsed)
        if self.recent:
            board, previous = self.recent[-1]
            self.recent[-1] = board, max(previous, elapsed)

    def expected_read(self, delay):
        # A single full-frame fallback has already used the clock. Budget
        # another slow read for every step only when it repeats.
        if len(self.recent) < self.recent.maxlen:
            return delay
        return min(delay, sorted(b for b, _ in self.recent)[-2])

    def reserve(self, delay=0):
        # Lower only the default, never the observed slowest submission.
        warmed = len(self.tools) >= 2 and self.submit and len(self.recent) == self.recent.maxlen
        return max(18 if warmed else 20, self.submit + 5, 11 + 3 * delay)

    def tool_need(self, delay):
        delay = self.expected_read(delay)
        return self.reserve(delay) + max(15, max(self.tools, default=0) + 2, 9 + 3 * delay)

    def need(self, delay):
        # One descent and a fresh panel at that position. Keep the full bid reserve.
        delay = self.expected_read(delay)
        return self.reserve(delay) + max(self.board, 2 * delay) + max(self.step, 2 * delay)


def thumb(frame, *, warehouse=False):
    """Return the ends of the single light scroll thumb, in 960-wide coordinates."""
    import cv2
    import numpy as np

    if (
        not frame
        or frame.pixels is None
        or frame.width < 960
        or frame.width * 9 != frame.height * 16
    ):
        return None
    x, y = (918, 133) if warehouse else (943, 106)
    image = cv2.resize(frame.pixels, (960, 540), interpolation=cv2.INTER_AREA)
    line = image[y : y + 281, x - 1 : x + 2].min(axis=2)
    marks = np.flatnonzero((line > 150).sum(axis=1) >= 2)
    if not 36 <= len(marks) <= 162 or marks[-1] - marks[0] > len(marks) + 1:
        return None
    return int(marks[0]), int(marks[-1])


async def _move(session, steps):
    for _ in range(abs(steps)):
        await session.game.scroll(
            1320 if steps > 0 else -1440,
            x=0.97,
            y=0.36,
            settle=0.05,
            hover_settle=0.12,
            notch_interval=0.055,
        )
    await session.controls.leave_card()


async def reset_grid(session, view, pair):
    """Only a new round or settlement that inherited the old offset needs a rewind."""
    steps = session.bid_scroll
    session.bid_scroll = 0
    if not steps:
        return view, pair
    marker = thumb(session.game.current)
    if not marker or marker[0] <= 10:
        return view, pair
    await _move(session, -steps)
    session.report("新盘面沿用上轮滚动位置，已上滚，重新核对首屏")
    if view.phase == "settlement":
        current, fresh = await session.read(settling=True)
        same = current == view
    else:
        current, fresh = await session.read(scene="board")
        same = same_turn(current, view)
    marker = thumb(session.game.current)
    # During a stream hitch the header can recover before the scroll thumb.
    # Share one in-place reread with a changing reveal, never scroll again.
    if view.phase == "bidding" and (
        current.phase == "unknown" or (same and (not marker or marker[0] > 10))
    ):
        session.report(f"第 {view.round_no} 轮 · 回顶时盘面未稳定，原位复读首屏")
        previous = current if same else view
        current, fresh = await session.read(scene="board")
        same = same_turn(current, previous)
        marker = thumb(session.game.current)
    if not same or not marker or marker[0] > 10:
        if view.phase == "bidding":
            session.report("回顶后未核实原轮首屏，本局停止出价，等待结算")
        return None
    return current, fresh


def _same_anchors(frame, first, *, keypad=False):
    # Compare to the actual verified board, never an inferred round or an OCR
    # result from an intermediate scroll. Exclude the live clock.
    from cloud_nte.game.modules.auction.task import unchanged

    lines = KEYPAD_LINES[1:] if keypad else BOARD_HEADER[1:] + LOT_LINES
    return all(
        unchanged(frame, first, (x / 960, y / 540, (r - x) / 960, (b - y) / 540))
        for x, y, r, b in (*lines, BOXES["出价"])
    )


async def _peek(session, board, first):
    """Read only the grid while away. No full OCR, retries or actionable controls."""
    from cloud_nte.game.modules.auction.task import check_notice, unchanged

    samples = []
    grids = []
    anchored = True
    while len(samples) < 2:
        if samples:
            await asyncio.sleep(0.22)
        frame = await session.game.frame(fresh=True)
        if getattr(frame, "after_interruption", False):
            grids.clear()
            samples.clear()
            anchored = True
        if not unchanged(frame, first, NOTICE_REGION) and not await check_notice(
            session.game, frame, None
        ):
            return None
        if highlighted_seat(frame) != board.seat_no:
            return None
        anchored &= _same_anchors(frame, first)
        grids.append(board_grid(frame))
        samples.append(
            Sample(
                frame.video_frames, frame.captured_at, hashlib.sha256(frame.data).hexdigest(), []
            )
        )
    session.controls.accept(samples)
    # A stationary grid can be pixel-identical on successive video frames.
    if (
        not anchored
        or samples[0].video_frames == samples[1].video_frames
        or any(g is None for g in grids)
    ):
        return ()
    if session.grid_dir is not None:
        session.log.save_grids(session.grid_dir, board, samples, grids)
    return tuple(grids)


async def refresh_panel(session, view, *, first=None, top=None):
    """Refresh stable anchors. Re-read the clock and any entered price on both frames."""
    import cv2

    from cloud_nte.game.modules.auction.task import unchanged

    game = session.game
    if not getattr(game, "vision", None):
        return None
    editing = view.phase == "editing"
    keypad = editing or view.phase == "cleared"
    if keypad:
        first = game.current
        last = session.controls.last_sample
        if (
            not first
            or not last
            or (
                editing and (not view.entered or (last.numbers or {}).get("amount") != view.entered)
            )
            or (not editing and view.entered is not None)
            or hashlib.sha256(first.data).hexdigest() != last.digest
            or session.controls.last_input >= last.video_frames
        ):
            return None
    elif view.phase != "bidding" or first is None or top is None:
        return None

    # Never reuse interactive controls, a typed amount or a prior clock.
    # A changing anchor falls back to normal recognition, without a click.
    # The instrument button is disabled after use. Only these controls can follow a scan.
    buttons = ("出价", "确认出价", "清空") if keypad else ("出价", "放弃")
    regions = BOARD_HEADER[:1] + (KEYPAD_LINES[-1:] if editing else ())
    # The notice strip overlaps the scrolling grid. _peek checked that strip
    # on the last window. Keep the original reference for all fixed controls.
    notice = game.current if not keypad and top[0] > 10 else first
    pair, grids = [], []
    seconds = view.seconds
    for index in range(2):
        if index:
            await asyncio.sleep(0.22)
        frame = await game.frame(fresh=True)
        if (
            getattr(frame, "after_interruption", False)
            or not unchanged(frame, notice, NOTICE_REGION)
            or highlighted_seat(frame) != view.seat_no
            or not _same_anchors(frame, first, keypad=keypad)
        ):
            return None
        if not keypad:
            marker = thumb(frame)
            grid = board_grid(frame)
            if (
                not marker
                or abs(marker[0] - top[0]) > 2
                or grid is None
                or cv2.absdiff(grid, session.bid_grids[index]).mean() > 6
            ):
                return None
            grids.append(grid)
        hits = await asyncio.to_thread(fixed_lines, frame, game.vision, buttons, regions)
        timer = hits and unique_hit(hits, (0.465, 0.047, 0.08, 0.05), r"00:[0-5][0-9]")
        if not timer:
            return None
        left = int(normalized_text(timer.text)[-2:])
        if not 0 < left <= seconds:
            return None
        seconds = left
        numbers = None
        if editing:
            # Retain the exact integer and independent digit checks even when
            # the previous read was correct and only its timestamp expired.
            label = unique_hit(
                hits,
                (0.59, 0.695, 0.19, 0.05),
                rf"(?:{view.entered}|{view.entered:,})",
                minimum=MONEY_SCORE,
            )
            plane = cv2.cvtColor(frame.pixels, cv2.COLOR_BGR2GRAY)
            if plane.shape != (540, 960):
                plane = cv2.resize(plane, (960, 540), interpolation=cv2.INTER_AREA)
            digits = read_digits(plane, "amount", frame=frame)
            if not label or digits != view.entered:
                return None
            numbers = {"amount": digits}
        pair.append(
            Sample(
                frame.video_frames,
                frame.captured_at,
                hashlib.sha256(frame.data).hexdigest(),
                hits,
                seat_no=view.seat_no,
                numbers=numbers,
                cropped=True,
            )
        )
    if pair[0].video_frames == pair[1].video_frames:
        return None
    session.controls.accept(pair)
    if not keypad:
        session.bid_grids = tuple(grids)
        if session.grid_dir is not None:
            session.log.save_grids(session.grid_dir, view, pair, grids)
    session.log.write("refresh_panel", phase=view.phase, round_no=view.round_no, seconds=seconds)
    return replace(view, seconds=seconds), pair


def _empty_bid_tail(grids):
    """A verified extension already covers a full six-row swipe of dark cells."""
    for grid in grids:
        # 28.2 px per cell. Exclude the viewport edge, allow grid lines,
        # and veto even a small bright highlight in either frame.
        tail = grid[-169:-3].max(axis=2)
        if tail.max() >= 120 or (tail > 55).mean() >= 0.01:
            return False
    return True


async def inspect_bid(session, board, pair, *, keepsakes=False):
    """Only spend the time remaining after reserving a complete verified bid."""
    import cv2

    original = session.bid_grids
    if len(original) != 2:
        return board, pair
    see_keepsakes = keepsakes and (board.estimate or 0) >= min(
        v[2] for v in KEEPSAKE_TARGETS.values()
    )
    match_icons = protected_icons if see_keepsakes else target_icons
    if see_keepsakes:
        # A 1×1 bowl can obscure its own red border. Keep the icon pair
        # independent of the colour count, even when there is no time to scroll.
        pair = [replace(s, icons=match_icons(g)) for s, g in zip(pair, original)]
    if board.field == "紧迫危机":
        return board, pair
    first = session.game.current
    top = thumb(first)
    if top is None or top[0] > 10:
        return board, pair
    extent = original
    deadline = pair[-1].captured_at + board.seconds
    start = time.monotonic()
    delay = start - pair[0].captured_at
    timing = session.bid_timing
    steps = 0
    reference = original
    position = top
    positioned = 0
    reread = False
    overlap_icons = set()
    can_identify_target = see_keepsakes or bool(priced_targets(TARGETS, board.estimate))
    retryable_seam = False
    for attempt in range(3):
        now = time.monotonic()
        need = timing.need(delay)
        if deadline - now < need:
            if not steps:
                session.log.write(
                    "bid_scroll_skipped",
                    round_no=board.round_no,
                    left=round(deadline - now, 2),
                    need=round(need, 2),
                    delay=round(delay, 2),
                )
                session.report(
                    f"第 {board.round_no} 轮 · 剩余 {max(0, deadline - now):.1f} 秒，"
                    f"滚动和报价需 {need:.1f} 秒，跳过滚动，优先报价"
                )
            break
        await _move(session, 1)
        steps += 1
        grids = await _peek(session, board, first)
        details = {}
        joined = paired_stitch(extent, grids, details) if grids else ()
        # A reveal may still animate on the first lower window. Retry only
        # the read at that offset, once per turn, never the scroll or use.
        if (
            grids
            and not joined
            and not reread
            and deadline - time.monotonic() >= timing.need(delay)
            and grid_motion(*grids)
        ):
            reread = True
            session.log.write("bid_scroll_reread", round_no=board.round_no, steps=steps)
            grids = await _peek(session, board, first)
            joined = paired_stitch(extent, grids, details) if grids else ()
        timing.observe_step(time.monotonic() - now)
        if grids is None:
            return None
        marker = thumb(session.game.current)
        if not grids or not marker or marker[0] <= position[0]:
            reason = "画面或滚动位置未确认"
            break
        # A thumb can veto further scrolling, never establish a seam.
        expected = (marker[0] - position[0]) * 281 / (marker[1] - marker[0] + 1)
        if not joined:
            reason = details.get("reason", "下方网格未拼接")
            # A stationary trailing window can anchor controls without
            # contributing any cells to the already verified extension.
            if positioned and reason == "单帧重叠未核实" and not grid_motion(*grids):
                reference, position, positioned = grids, marker, steps
                session.log.write("bid_scroll_partial", round_no=board.round_no, reason=reason)
                break
            # A full swipe on both sides of an empty overlap cannot restore
            # that overlap. Rewind once and recheck the top before pricing.
            if (
                steps == 1
                and not can_identify_target
                and expected > 281 / 2
                and len(details.get("frames", ())) == 2
                and all(f.get("reason") == "重叠区纹理不足" for f in details["frames"])
                and all(g[-105:-6, 5:-5].std() < STITCH_MIN_TEXTURE for g in original)
                and not grid_motion(*grids)
            ):
                session.log.write("bid_scroll_empty_overlap", round_no=board.round_no)
                break
            # A clean seam can be lost for one compressed-video pair. Try the
            # next bounded window while keeping the verified extension as the
            # only source for pricing. We never infer the skipped cells.
            if (
                reason == "单帧重叠未核实"
                and marker[1] < 270
                and attempt < 2
                and deadline - time.monotonic() >= timing.need(delay)
            ):
                retryable_seam = True
                session.log.write(
                    "bid_scroll_retry", round_no=board.round_no, steps=steps, reason=reason
                )
                continue
            break
        if abs(len(joined[0]) - len(extent[0]) - expected) > 12:
            reason = "拼接距离和滑块不符"
            break
        # Stitch keeps the earlier copy of an overlap. A sharper icon in
        # the later copy must independently agree on both frames and cell.
        if can_identify_target:
            offset = len(joined[0]) - len(grids[0])
            a, b = (set(match_icons(g, offset_y=offset)) for g in grids)
            overlap_icons.update(a & b)
        extent = joined
        reference, position, positioned = grids, marker, steps
        if marker[1] >= 270:
            break
        # Do not scroll another empty window and then rewind it next round.
        # This does not add rows or certify the lot as complete for a sale.
        if attempt < 2 and not can_identify_target and _empty_bid_tail(grids):
            session.log.write("bid_scroll_empty_tail", round_no=board.round_no, steps=steps)
            break
    if not steps:
        return board, pair
    if positioned != steps:
        # Without a stationary, validated viewport, recheck from the top.
        session.log.write("bid_scroll_rewind", round_no=board.round_no, steps=steps, reason=reason)
        await _move(session, -steps)
        reference, position = original, top
    else:
        session.bid_scroll = steps
        session.bid_grids = reference
    refreshed = await refresh_panel(session, board, first=first, top=position)
    view, fresh = refreshed or await session.read(scene="board")
    if refreshed:
        view = replace(view, seconds=min(view.seconds, int(deadline - fresh[-1].captured_at)))
    if (
        view.phase == "unknown"
        and deadline - time.monotonic() >= timing.reserve(delay) + timing.board
    ):
        view, fresh = await session.read(scene="board")
    session.log.write(
        "bid_scroll_timing",
        fast_return=bool(refreshed),
        in_place=positioned == steps,
        round_no=board.round_no,
        steps=steps,
        elapsed_ms=round((time.monotonic() - start) * 1000),
        left=round(deadline - time.monotonic(), 2),
        retryable_seam=retryable_seam,
    )
    marker = thumb(session.game.current)
    if not same_turn(view, board) or marker is None or abs(marker[0] - position[0]) > 2:
        return None
    if (
        len(session.bid_grids) != 2
        or view.estimate != board.estimate
        or (
            not refreshed
            and any(cv2.absdiff(a, b).mean() > 6 for a, b in zip(reference, session.bid_grids))
        )
    ):
        session.log.write("bid_scroll_discarded", round_no=view.round_no, steps=steps)
        if position[0] > 10:
            # A partial bottom view is not aligned to cell (0, 0).
            fresh = [replace(s, red_origins=None, gold_origins=None, icons=()) for s in fresh]
        return view, fresh
    grids = session.bid_grids if extent is original else extent
    stitched_icons = [set(match_icons(g)) for g in grids]
    recovered = overlap_icons - set.intersection(*stitched_icons)
    if recovered:
        session.log.write("bid_overlap_target", round_no=view.round_no, cells=sorted(recovered))
    checked = [
        replace(
            s,
            red_origins=red_corners(g),
            gold_origins=quality_corners(g, "金"),
            icons=tuple(sorted(overlap_icons | icons)),
        )
        for s, g, icons in zip(fresh, grids, stitched_icons)
    ]
    if extent is original:
        session.log.write("bid_scroll_discarded", round_no=view.round_no, steps=steps)
        session.report(f"第 {view.round_no} 轮 · 下方网格未拼接，按已核实首屏报价")
        return view, checked
    rows = int((len(extent[0]) + 5) / 28.2)
    session.log.write("bid_scroll", round_no=view.round_no, steps=steps, rows=rows)
    session.log.rounds[view.round_no]["scanned_rows"] = rows
    session.log.rounds[view.round_no]["in_place"] = positioned == steps
    action = "原位报价" if positioned == steps else "已返回首屏"
    session.report(f"第 {view.round_no} 轮 · 已滚动核对 {rows} 行，{action}")
    return view, checked
