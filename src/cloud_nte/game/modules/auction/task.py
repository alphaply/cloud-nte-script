"""Read-only observation and the separate, explicitly admitted execution path."""

import asyncio
import hashlib
import json
import re
import time
from contextlib import nullcontext
from dataclasses import asdict

from cloud_nte.game.common.account_guard import NOTICE_REGION, stop_if_account_in_use
from cloud_nte.game.common.results import complete, skip
from cloud_nte.game.common.visual import (
    FULL,
    REWARD_CLOSE_REGION,
    REWARD_TITLE_REGION,
    REWARD_TITLES,
    TextHit,
    VisualGame,
    normalized_text,
    pixel_roi,
)
from cloud_nte.game.modules.auction.config import HALLS, AuctionConfig
from cloud_nte.game.modules.auction.evidence import (
    board_grid,
    empty_bottom,
    quality_corners,
    red_corners,
)
from cloud_nte.game.modules.auction.ledger import Entry, Ledger, require
from cloud_nte.game.modules.auction.loadout import KIT_ASSETS, TOOLS, kit_info, selected_tool_row
from cloud_nte.game.modules.auction.sale import filters
from cloud_nte.game.modules.auction.strategy import Decision, base_price
from cloud_nte.game.modules.auction.submission import BidIO, Executor, Permission
from cloud_nte.game.modules.auction.templates import (
    BOARD_HEADER,
    LOT_LINES,
    amber_rows,
    board_lines,
    card_numbers,
    empty_range,
    first_tool_receipt,
    history_numbers,
    history_slashes,
    hud,
    keypad_lines,
    read_crop,
    reveal_lines,
    seat_numbers,
    target_icons,
    tool_lines,
)
from cloud_nte.game.modules.auction.vision import (
    BLOCKED,
    HIGH_BID,
    MONEY_SCORE,
    Sample,
    _in,
    amount,
    classify,
    classify_pair,
    high_bid_amount,
    highlighted_seat,
    keypad_visible,
    labelled_amount,
    matching_badge,
)
from cloud_nte.game.modules.daily.leisure import open_leisure
from cloud_nte.game.modules.daily.pearls import REWARD_ICONS, TITLE
from cloud_nte.runtime.browser import TaskError


def _permit_candidate(frame):
    """Cheap prefilter only. The light ticket and outlined footer never authorize input."""

    def patch(region):
        x, y, w, h = pixel_roi(region, frame.width, frame.height)
        return frame.pixels[y : y + h : 4, x : x + w : 4]

    ticket = patch((0.42, 0.61, 0.16, 0.065))
    if not ticket.size or (ticket > 165).mean() < 0.80:
        return False
    footer = patch((0.43, 0.87, 0.14, 0.06))
    return footer.size and (footer > 175).mean() > 0.04 and (footer < 80).mean() > 0.12


async def _handle_reset(game, *, force_check=False):
    """Handle only the daily permit and its immediate receipt, never an auction action."""
    if game.current.stale or not (force_check or _permit_candidate(game.current)):
        return False

    async def clear_of_notices():
        hits = await game.texts()
        await stop_if_account_in_use(game, hits)
        return not any(
            BLOCKED.search(h.text) or re.search("购买|确认|取消|兑换|出售|重连|下线", h.text)
            for h in hits
        )

    # The common handler requires the exact title AND today's claim hint on
    # one frame. A normal reward, a preview or a purchase must not enter here.
    if not await clear_of_notices() or not await game.dismiss_mining_pass():
        return False
    game._notice_clean_frame = None
    dismissed = None
    for attempt in range(4):
        if attempt and dismissed is None:
            await asyncio.sleep(0.3)
            await game.frame(fresh=True)
        if game.current.stale or not await clear_of_notices():
            break
        title = await game.find(REWARD_TITLES, REWARD_TITLE_REGION, score=0.9)
        hint = title and await game.find("点击空白区域关闭", REWARD_CLOSE_REGION, score=0.9)
        if not hint:
            if dismissed is not None:
                break
            continue
        # A sale or exhibition receipt underneath needs its own balance check.
        # Avoid Escape and repeated taps across stacked identical reward titles.
        if await game.markers("pearl_currency", REWARD_ICONS) or (
            dismissed is not None and not unchanged(game.current, dismissed, REWARD_ICONS)
        ):
            break
        retry = dismissed is not None
        dismissed = game.current
        await game.tap(0.36, hint.y - 0.06, settle=0.65)
        game.ctx.log("已点按异晶开采凭证领奖回执空白处，重新读取当前拍卖画面")
        await game.frame(fresh=True)
        if retry:
            break
    return True


def kit_assets_line(frame, vision, hits):
    """The full-frame detector can miss the entire balance on the kit page."""
    if any(_in(h, KIT_ASSETS) for h in hits) or not kit_info(hits):
        return hits
    text, score = read_crop(frame, vision, (147, 20, 248, 43))
    if score < 0.94 or amount(text, exact_digits=True) is None:
        return hits
    return [*hits, TextHit(text, score, 197.5 / 960, 31.5 / 540, 101 / 960, 23 / 540)]


async def read_reward_line(game, frame, hits):
    """Confirm the complete reward line when the original read is ambiguous."""
    words = [normalized_text(h.text) for h in hits]
    if "竞拍结束" not in words or not getattr(game, "vision", None):
        return hits
    line = sorted(
        (
            h
            for h in hits
            if 0.36 < h.x < 0.64
            and 0.90 < h.y < 0.97
            and ("奖励金获取" in h.text or any(c.isdigit() for c in h.text))
        ),
        key=lambda h: h.x,
    )
    if not 1 <= len(line) <= 2 or classify(hits).reward is not None:
        return hits
    original = re.fullmatch(
        r"奖励金获取::?([0-9,]*)", "".join(normalized_text(h.text) for h in line)
    )
    if len(line) == 2 and normalized_text(line[0].text) == "奖励金获取:!":
        # A stray mark after the colon is not a digit. Only the separate
        # amount can be a candidate, still subject to the full-line reread.
        original = re.fullmatch(
            r"([1-9][0-9]{0,2}(?:,[0-9]{3}){1,2})", normalized_text(line[1].text)
        )
    # A lone zero is often weak. Re-read the *whole* line, including the
    # label, and still require the exact same amount on both frames.
    weak_zero = (
        len(line) == 2
        and normalized_text(line[0].text) == "奖励金获取:"
        and line[0].score >= 0.94
        and line[1].text == "0"
    )
    if not original or (min(h.score for h in line) < 0.85 and not weak_zero):
        return hits
    expected = amount(original[1] or "0", exact_digits=True)
    if expected is None:
        return hits
    region = (800 / 1920, 991 / 1080, 312 / 1920, 43 / 1080)
    x, y, w, h = pixel_roi(region, frame.width, frame.height)
    text, score = await asyncio.to_thread(game.vision.text_line, frame.pixels[y : y + h, x : x + w])
    if normalized_text(text) != f"奖励金获取:{expected:,}":
        return hits
    if 0.90 <= score < 0.94 and 10_000 <= expected < 100_000:
        # The dim label can drag down an otherwise clear five-digit dividend.
        # This crop fits that width only. Both full lines must already agree.
        digits, score = await asyncio.to_thread(read_crop, frame, game.vision, (491, 495, 553, 517))
        if score < 0.96 or normalized_text(digits) != f"{expected:,}":
            return hits
    elif 0.90 <= score < 0.94:
        # Keep the label for other widths, especially a faint trailing zero.
        text, score = await asyncio.to_thread(read_crop, frame, game.vision, (402, 495, 558, 518))
        if normalized_text(text) != f"奖励金获取:{expected:,}":
            return hits
    if score < 0.94:
        return hits
    return [h for h in hits if h not in line] + [
        TextHit(text, score, 0.5, 0.9375, region[2], region[3])
    ]


async def read_estimate(game, frame, hits):
    """Repair a weak combined label only with an independent exact digit crop."""
    if not getattr(game, "vision", None) or not any("竞拍第" in h.text for h in hits):
        return hits
    region = [h for h in hits if 0.77 < h.x < 0.97 and 0.13 < h.y < 0.185]
    if len(region) != 1 or labelled_amount(region, "当前估价") is not None:
        return hits
    hit = region[0]
    match = re.fullmatch(r"当前估价:([1-9]\d{0,2}(?:[,.]\d{3}){1,2})", normalized_text(hit.text))
    if not match or hit.score < 0.82:
        return hits
    x, y, w, h = pixel_roi((0.847, 0.138, 0.107, 0.038), frame.width, frame.height)
    raw, score = await asyncio.to_thread(game.vision.text_line, frame.pixels[y : y + h, x : x + w])
    exact = amount(raw, exact_digits=True)
    if not exact or score < 0.90 or f"{exact:,}" != match[1].replace(".", ","):
        return hits
    corrected = TextHit(f"当前估价:{exact:,}", 0.94, hit.x, hit.y, hit.width, hit.height)
    return [corrected if h is hit else h for h in hits]


def unchanged(frame, first, region):
    import cv2

    if (frame.width, frame.height) != (first.width, first.height):
        return False
    x, y, w, h = pixel_roi(region, frame.width, frame.height)
    changed = cv2.absdiff(first.pixels[y : y + h, x : x + w], frame.pixels[y : y + h, x : x + w])
    return (changed.max(axis=2) > 32).mean() <= 0.008


async def _seat_frames(game, seat, own_bid, waiting):
    """Stay on the same seat, round and badge between paired full reads."""
    first = getattr(game, "current", None)
    if (
        first is None
        or first.width < 960
        or first.width * 9 != first.height * 16
        or first.pixels is None
    ):
        return
    if waiting is not None and (
        len(waiting) != 2
        or first.video_frames != waiting[-1].video_frames
        or first.captured_at != waiting[-1].captured_at
        or any(
            s.seat_no != seat
            or not matching_badge(s.hits, own_bid)
            or (s.numbers or {}).get(f"seat_{seat}", own_bid) != own_bid
            for s in waiting
        )
    ):
        return
    last = first
    for _ in range(8 if waiting is not None else 5):
        await asyncio.sleep(0.16)
        frame = await game.frame(fresh=True)
        if (
            not frame.video_frames
            or frame.video_frames <= last.video_frames
            or frame.captured_at <= last.captured_at
            or frame.captured_at - first.captured_at > 5.5
            or not unchanged(frame, first, NOTICE_REGION)
            or not unchanged(frame, first, (0.432, 0.152, 0.105, 0.045))
            or (waiting is not None and not unchanged(frame, first, (0.872, 0.910, 0.07, 0.043)))
            or highlighted_seat(frame) != seat
        ):
            break
        yield frame
        last = frame


async def watch_dark_rank(game, seat, own_bid, waiting, round_no):
    """A short ranking animation can fit between two full-screen reads."""
    previous = None
    async for frame in _seat_frames(game, seat, own_bid, waiting):
        if seat not in amber_rows(frame):
            previous = None
            continue
        hits = await asyncio.to_thread(reveal_lines, frame, game.vision, dark_seat=seat)
        if not hits:
            previous = None
            continue
        hits, numbers = hud(frame, hits)
        sample = Sample(
            frame.video_frames,
            frame.captured_at,
            hashlib.sha256(frame.data).hexdigest(),
            hits,
            seat,
            numbers=numbers,
        )
        if previous is not None:
            result = classify_pair(previous, sample)
            if (
                result.phase == "ranked"
                and result.round_no == round_no
                and result.seat_no == seat
                and result.displayed_bid == own_bid
            ):
                return result.rank
        previous = sample
    return None


async def watch_reveal(game, seat, own_bid, *, waiting=None):
    """Sample full amber rows between heavier reads. Never issue an input."""
    import cv2

    previous = last = None
    async for frame in _seat_frames(game, seat, own_bid, waiting):
        plane = cv2.resize(
            cv2.cvtColor(frame.pixels, cv2.COLOR_BGR2GRAY), (960, 540), interpolation=cv2.INTER_AREA
        )
        values = seat_numbers(frame, plane)
        if waiting is not None and f"seat_{seat}" not in values:
            last, previous = frame, None
            continue
        if values.get(f"seat_{seat}") != own_bid:
            break
        if len(values) == 4 and values == previous and frame.data != last.data:
            return {k.removeprefix("seat_"): v for k, v in values.items() if k != f"seat_{seat}"}
        last, previous = frame, values
    return {}


def notice_lines(frame, vision):
    """Keep the original pixels. Avoid scaling a narrow prompt to ~4000px wide."""
    import cv2

    from cloud_nte.runtime.vision import Vision

    x, y, w, h = pixel_roi(NOTICE_REGION, frame.width, frame.height)
    strip = frame.pixels[y : y + h, x : x + w]
    if isinstance(vision, Vision):
        return _text_hits(frame, vision.text_strip(strip), x, y)
    # RapidOCR scales the short edge up to the detector limit. Pad only the
    # bottom so coordinates remain identical to the original notice crop.
    padded = cv2.copyMakeBorder(strip, 0, max(0, min(736, w) - h), 0, 0, cv2.BORDER_CONSTANT)
    return _text_hits(frame, vision.text(padded), x, y)


def captured_lines(frame, vision):
    """Read the earlier capture even after game.current has advanced."""
    return _text_hits(frame, vision.text(frame.pixels, pixel_roi(FULL, frame.width, frame.height)))


def _text_hits(frame, result, x=0, y=0):
    lines = []
    for text, score, box in zip(result["texts"], result["scores"], result["boxes"]):
        xs, ys = zip(*box)
        lines.append(
            TextHit(
                text,
                score,
                (x + sum(xs) / len(xs)) / frame.width,
                (y + sum(ys) / len(ys)) / frame.height,
                (max(xs) - min(xs)) / frame.width,
                (max(ys) - min(ys)) / frame.height,
            )
        )
    return lines


NOTICE_ANCHOR_TTL = 6.0


async def check_notice(game, frame, first):
    """Never skip the account/transaction guard when narrowing the search area."""
    if first is not None and unchanged(frame, first, NOTICE_REGION):
        return True
    # Only anchor on a real frame that directly passed notice_lines within a
    # short TTL. Never chain anchors across frames to avoid gradual drift.
    anchor = getattr(game, "_notice_clean_frame", None) if first is None else None
    if (
        anchor is not None
        and frame is not anchor
        and type(getattr(frame, "video_frames", None)) is int
        and type(getattr(anchor, "video_frames", None)) is int
        and frame.video_frames > anchor.video_frames
        and 0 < frame.captured_at - anchor.captured_at <= NOTICE_ANCHOR_TTL
        and unchanged(frame, anchor, NOTICE_REGION)
    ):
        return True
    # The dealer/helper animation can move under the prompt. Give a changed
    # strip exactly the same independent guard as the first capture.
    notice = await asyncio.to_thread(notice_lines, frame, game.vision)
    await stop_if_account_in_use(game, notice)
    clean = not any(
        re.search("断开|重连|网络|登录|下线|取消|确认|购买|兑换|出售|结算|超时|放弃", h.text)
        for h in notice
    )
    try:
        game._notice_clean_frame = frame if clean else None
    except (AttributeError, TypeError):
        pass
    return clean


def can_crop(game, frame, first):
    return (
        getattr(game, "vision", None)
        and frame.pixels is not None
        and (first is None or (frame.width, frame.height) == (first.width, first.height))
    )


async def keypad_texts(game, frame, first):
    """Only trust a cropped filled amount when its independent glyphs agree."""
    if not can_crop(game, frame, first):
        return None
    lines = await asyncio.to_thread(keypad_lines, frame, game.vision)
    if not lines:
        # A missed open leaves the original lot and action bar exposed.
        # Prefer that small, guarded read to another whole-screen pass.
        return await board_texts(game, frame, first)
    lines = await asyncio.to_thread(empty_range, frame, lines, game.vision)
    candidates, numbers = hud(frame, lines)
    seat = highlighted_seat(frame)
    screen = classify(candidates, seat_no=seat)
    if screen.phase != "cleared" and not (
        screen.phase == "editing" and numbers.get("amount") == screen.entered
    ):
        return None
    if not await check_notice(game, frame, first):
        return None
    try:
        frame._hud_cache = (candidates, numbers, seat)
    except (AttributeError, TypeError):
        pass
    return candidates


async def board_texts(game, frame, first, scene="board"):
    """Limit recognition to controls and state needed at this step of the round."""
    if not can_crop(game, frame, first):
        return None
    if scene == "effect" and selected_tool_row(frame) is not None:
        # A missed Use leaves the selected row visible over the bidding HUD.
        scene = "instrument"
    if scene == "instrument":
        if selected_tool_row(frame) is None:
            return None
        lines = await asyncio.to_thread(tool_lines, frame, game.vision)
        if not lines or any(h.text not in TOOLS for h in lines[7:]):
            return None
    else:
        if scene == "effect":
            lines = await asyncio.to_thread(board_lines, frame, game.vision, used=True)
        else:
            lines = await asyncio.to_thread(board_lines, frame, game.vision)
        if not lines and scene == "reveal":
            lines = await asyncio.to_thread(reveal_lines, frame, game.vision)
        if not lines and scene == "dark":
            seat = highlighted_seat(frame)
            if seat is None:
                return None
            lines = await asyncio.to_thread(reveal_lines, frame, game.vision, dark_seat=seat)
        if not lines:
            return None
        lines, numbers = hud(frame, lines)
        seat = highlighted_seat(frame)
        screen = classify(lines, seat_no=seat)
        # A waiting row with no full amount cannot verify a bid. If the
        # highlighted row is already amber, try full OCR for the receipt.
        if screen.phase == "waiting" and (
            numbers.get(f"seat_{screen.seat_no}")
            or (scene == "reveal" and screen.seat_no in amber_rows(frame))
        ):
            return None
        if screen.phase != "bidding" and not (
            (scene == "reveal" and screen.phase in {"revealed", "waiting"})
            or (scene == "dark" and screen.phase in {"ranked", "waiting"})
        ):
            return None
    if not await check_notice(game, frame, first):
        return None
    if scene == "effect":
        # The post-use receipt is in the central list. Never infer consumption
        # from a changed estimate or from the click itself.
        # On R2 the old receipt can still occupy that slot. Read the central
        # list so use_tool can verify the new instrument by name.
        receipt = (
            await asyncio.to_thread(first_tool_receipt, frame, game.vision)
            if screen.round_no == 1
            else None
        )
        lines += receipt or await game.texts((0.335, 0.218, 0.322, 0.604))
    elif scene != "instrument":
        try:
            frame._hud_cache = (lines, numbers, seat)
        except (AttributeError, TypeError):
            pass
    return lines


async def _prime_reveal(game, frame):
    """Sample the rolling reveal before running OCR on the earlier seats."""
    seat = highlighted_seat(frame)
    if not seat:
        return frame, None
    first = frame
    # The fourth seat can open three seconds after the first. Wait for it
    # only while earlier amber rows and the original round are still visible.
    for _ in range(20 if seat == 4 else 11):
        rows = amber_rows(frame)
        if seat in rows:
            await asyncio.sleep(0.22)
            return frame, await game.frame(fresh=True)
        if not rows or frame.captured_at - first.captured_at >= (3.6 if seat == 4 else 2.6):
            break
        await asyncio.sleep(0.16)
        fresh = await game.frame(fresh=True)
        if (
            not frame.video_frames
            or not fresh.video_frames
            or fresh.video_frames <= frame.video_frames
            or fresh.captured_at <= frame.captured_at
            or highlighted_seat(fresh) != seat
            or not unchanged(fresh, first, NOTICE_REGION)
            or not unchanged(fresh, first, (0.432, 0.152, 0.105, 0.045))
        ):
            return frame, fresh
        frame = fresh
    return frame, None


async def _short_opening(game, frame):
    """Discard up to two unready intro frames. Neither frame can authorize a bid."""
    for _ in range(2):
        field, score = await asyncio.to_thread(read_crop, frame, game.vision, LOT_LINES[0])
        if score < 0.94 or normalized_text(field) != "紧迫危机":
            break
        heading, score = await asyncio.to_thread(read_crop, frame, game.vision, BOARD_HEADER[3])
        if score < 0.94 or normalized_text(heading) != "竞拍第1回合":
            break
        if not await check_notice(game, frame, None):
            break
        await asyncio.sleep(0.22)
        frame = await game.frame(fresh=True)
        hits = await board_texts(game, frame, None)
        if hits is not None:
            return frame, hits
    return frame, None


def warning_number(frame, vision, expected):
    """Cross-check the full-frame OCR, independently of the intended bid."""
    # Wide padding can drop the leading "2," of 2,220,920 even at 99% confidence.
    # After a conflict require two complete corroborating reads. Never restore
    # a prefix from the planned price or accept a suffix match.
    conflict = None
    matches = 0
    for box in ((254, 257, 705, 284), (269, 255, 691, 290), (237, 253, 716, 289)):
        label, score = read_crop(frame, vision, box)
        if match := HIGH_BID.fullmatch(normalized_text(label)):
            value = amount(match[1], exact_digits=True)
            if value is not None and value != expected:
                conflict = value
            elif value == expected and score >= MONEY_SCORE:
                matches += 1
                if conflict is None or matches == 2:
                    return value
    return conflict


def warning_button_visible(frame):
    """The CN button is white at rest and can turn pink under the cursor."""
    pixels = getattr(frame, "pixels", None)
    if pixels is None or pixels.ndim != 3 or pixels.shape[2] != 3:
        return False
    # Both styles center on (1160, 712) at 1920x1080. Require matching
    # flanks away from the text and dark space above and below the button.
    pink = white = True
    for x in (0.54, 0.63):
        left, top, w, h = pixel_roi((x, 0.644, 0.039, 0.030), frame.width, frame.height)
        patch = pixels[top : top + h, left : left + w]
        if not patch.size:
            return False
        b, g, r = patch.transpose(2, 0, 1)
        pink &= ((r > 185) & (g < 155) & (b > 75) & (b < 215)).mean() >= 0.8
        white &= ((patch >= 194) & (patch <= 235)).all(axis=2).mean() >= 0.8
        for y in (0.620, 0.694):
            left, top, w, h = pixel_roi((x, y, 0.039, 0.006), frame.width, frame.height)
            edge = pixels[top : top + h, left : left + w]
            if not edge.size or (edge < 120).all(axis=2).mean() < 0.8:
                return False
    return bool(pink or white)


async def read_pair(game, *, save_trace=False, keypad=False, scene=None, grids=None):
    """Keep each OCR result with the exact capture used by the observer and replay."""
    samples = []
    first_frame = None
    trace = []
    stamp = time.time_ns()
    second = None
    while len(samples) < 2:
        index = len(samples)
        if index and second is not None:
            frame = second
        else:
            if index:
                await asyncio.sleep(max(0.05, 0.35 - (time.monotonic() - samples[-1].captured_at)))
            frame = await game.frame(fresh=True)
        if index and getattr(frame, "after_interruption", False):
            # Never combine controls, grid crops or a keypad echo from opposite
            # sides of a reset. Resume with a new pair, not a new match.
            samples.clear()
            trace.clear()
            if grids is not None:
                grids.clear()
            first_frame = second = None
            index = 0
        # The full revealed number may last less than one OCR call. Amber
        # affects capture timing only. Both frames still pass the same checks.
        if not index and scene in {"reveal", "dark"} and can_crop(game, frame, None):
            frame, second = await _prime_reveal(game, frame)
        hits = None
        set_prior = index == 1 and first_frame is not None and samples and samples[0].cropped
        if set_prior:
            try:
                frame._prior_cropped = (first_frame, samples[0].hits)
            except (AttributeError, TypeError):
                set_prior = False
        try:
            if scene == "echo" and can_crop(game, frame, first_frame):
                # Read each amount crop once. Never replace a failed local read
                # with a second guess from the whole screen.
                hits = []
                if await check_notice(game, frame, first_frame):
                    hits = await asyncio.to_thread(keypad_lines, frame, game.vision) or []
            elif keypad:
                hits = await keypad_texts(game, frame, first_frame)
            elif scene in {"board", "instrument", "effect", "reveal", "dark"}:
                hits = await board_texts(game, frame, first_frame, scene)
                if scene == "board" and not index and hits is None and can_crop(game, frame, None):
                    frame, hits = await _short_opening(game, frame)
        finally:
            if set_prior:
                try:
                    delattr(frame, "_prior_cropped")
                except AttributeError:
                    pass
        cropped = hits is not None
        if hits is None:
            try:
                game._notice_clean_frame = None
            except (AttributeError, TypeError):
                pass
            if not index and second is not None:
                hits = await asyncio.to_thread(captured_lines, frame, game.vision)
            else:
                hits = await game.texts()
            if keypad and getattr(game, "vision", None):
                hits = await asyncio.to_thread(empty_range, frame, hits, game.vision)
        await stop_if_account_in_use(game, hits)
        hits = history_slashes(frame, hits)
        if getattr(game, "vision", None) and any(h.text == "仪器组合" for h in hits):
            hits = await asyncio.to_thread(kit_assets_line, frame, game.vision, hits)
        if getattr(game, "vision", None) and any(h.text == "最高出价" for h in hits):
            hits = await asyncio.to_thread(history_numbers, frame, game.vision, hits)
        hits = await read_reward_line(game, frame, hits)
        hits = await read_estimate(game, frame, hits)
        hud_cache = getattr(frame, "_hud_cache", None)
        cached_seat = None
        if hud_cache is not None and hud_cache[0] is hits:
            numbers, cached_seat = hud_cache[1], hud_cache[2]
        else:
            hits, numbers = hud(frame, hits)
        if hud_cache is not None:
            try:
                delattr(frame, "_hud_cache")
            except AttributeError:
                pass
        if scene == "echo" and cropped and not numbers.get("amount"):
            hits = []  # Independent glyphs are required on both frames.
        if (warned := high_bid_amount(hits)) and getattr(game, "vision", None):
            numbers["warning"] = await asyncio.to_thread(warning_number, frame, game.vision, warned)
        on_board = any("竞拍第" in h.text for h in hits)
        card = any("竞拍结束" in h.text for h in hits)
        if card and getattr(game, "vision", None):
            hits = await asyncio.to_thread(card_numbers, frame, game.vision, hits, numbers)
        covered = keypad_visible(hits)
        grid = board_grid(frame) if (card or on_board) and not covered else None
        if grids is not None and grid is not None:
            grids.append(grid)
        sample = Sample(
            frame.video_frames,
            frame.captured_at,
            hashlib.sha256(frame.data).hexdigest(),
            hits,
            (cached_seat if cached_seat is not None else highlighted_seat(frame))
            if on_board
            else None,
            red_corners(grid),
            numbers,
            filters(frame) if any("出售价值" in h.text for h in hits) else None,
            empty_bottom(grid) if card else False,
            quality_corners(grid, "金") if on_board else None,
            selected_tool_row(frame) if any("仪器列表" in h.text for h in hits) else None,
            cropped=cropped,
            icons=target_icons(grid),
            warning_button=bool(warned and warning_button_visible(frame)),
        )
        samples.append(sample)
        if not index:
            first_frame = frame
        if save_trace:
            filename = await game.capture_evidence(
                f"auction_{stamp}_{index}", required=True, frame=frame
            )
            trace.append(
                {
                    **asdict(sample),
                    "width": frame.width,
                    "height": frame.height,
                    "image": filename,
                }
            )
    path = None
    if save_trace:
        path = game.ctx.artifact_dir / f"auction_{stamp}.json"
        path.write_text(json.dumps(trace, ensure_ascii=False), encoding="utf-8")
    return classify_pair(*samples), samples, path


async def observe(game, settings: AuctionConfig, *, save_trace=False) -> dict:
    """Sample the current panel in place. Optional traces are local to inspection."""
    screen, _, path = await read_pair(game, save_trace=save_trace)
    limit = settings.spend_limit or 0
    details = {
        "observed_only": True,
        "spend_limit": limit,
        "matches": 0,
        "submitted": False,
        "observation": asdict(screen),
    }
    if screen.venue:
        details["entry_fee"] = HALLS[screen.venue].entry_fee
    if (
        screen.phase == "bidding"
        and screen.estimate is not None
        and screen.round_no != 6
        and screen.seconds > 2
    ):
        # This is a non-actionable preview. No verified seat, price grid or live fee ledger yet.
        base = base_price(screen.estimate)
        if screen.balance is not None:
            base = min(base, screen.balance)
        if screen.assets is not None:
            base = min(base, screen.assets)
        if base:
            details["suggested_bid"] = min(base, limit) if limit else base
        details["reason"] = "仅按可见估价试算，资格、费用及合法价格区间尚未标定，不提交"
    if path:
        details["trace"] = path.name
    game.ctx.emit(
        {
            "type": "task_phase",
            "message": details.get("reason", screen.reason),
            "details": {"phase": "auction_observe", "step": "auction", **details},
        }
    )
    return details


async def run_admitted(game, entry: Entry, io: BidIO, permission: Permission):
    """One match, from verified admission through a reconciled closing balance."""
    ctx = game.ctx
    require(
        ctx.expected_uid == entry.match.account and ctx.run_id == entry.run_id and ctx.artifact_dir,
        "账号、运行标识或持久目录不符",
    )
    ledger = Ledger(ctx.artifact_dir.parent / "auction.sqlite3", entry)
    executor = Executor(ledger, io, permission)
    try:
        async with asyncio.timeout(600):
            # A driver waits for meaningful changes, not repeated video refreshes.
            for _ in range(32):
                settled = ledger.state().get("settlement")
                if settled:
                    return complete(
                        "已核对竞拍结算和余额",
                        matches=1,
                        **{k: v for k, v in settled.items() if k != "receipt"},
                    )
                frame = await io.read()
                decision = await executor.handle(frame)
                if isinstance(decision, Decision):
                    ctx.emit(
                        {
                            "type": "task_phase",
                            "message": f"{frame.match.venue} · 第 {frame.round_no} 轮 · {decision.reason}",
                            "details": {
                                "step": "auction",
                                "phase": "auction_decision",
                                "round_no": frame.round_no,
                                "estimate": frame.estimate,
                                "committed": ledger.frozen,
                                "ev": frame.ev,
                                **asdict(decision),
                            },
                        }
                    )
                    if decision.action == "pause":
                        if (
                            ledger.frozen
                            and frame.phase == "bidding"
                            and not frame.history
                            and frame.round_no == ledger.state().get("round", 0) + 1
                        ):
                            # Wait for late own history. Never convert a new button
                            # or a fresh countdown into a positive acknowledgement.
                            continue
                        raise TaskError("auction_paused", decision.reason)
            raise TaskError("auction_unsettled", "未确认结算，停止后续对局")
    except TimeoutError as exc:
        raise TaskError(
            "auction_unsettled", "等待回执超时，不重试", details={"committed": ledger.frozen}
        ) from exc
    except TaskError as exc:
        exc.details.update(committed=ledger.frozen)
        raise
    finally:
        await io.release()


async def auction(game, config, *, entry=None, io=None, permission=Permission()):
    """Live hall sessions, read-only inspection, and the injected offline driver."""
    settings = config.auction
    if entry and io and settings.spend_limit and permission.ready:
        require(entry.limit == settings.spend_limit, "本次累计预算与账本不符")
        return await run_admitted(game, entry, io, permission)
    # The fast opening/reveal probes, warehouse and exhibition all capture
    # through VisualGame, including narrow OCR reads inside shared helpers.
    live = settings.mode != "observe" and isinstance(game, VisualGame)
    with game.handle_frames(_handle_reset) if live else nullcontext():
        return await _auction(game, config)


async def _auction(game, config):
    settings = config.auction
    await game.frame(fresh=True)
    world = await game.map_ready()
    # Mail and coffee can finish inside their menus. Only leave a known page,
    # since an unknown screen could be a bid or settlement already in progress.
    if world or (
        hasattr(game, "find")
        and (
            await game.find("环期赏令", (0.7, 0.2, 0.28, 0.5), score=0.9)
            or await game.find(["邮件", "商铺管理"], (0, 0, 0.35, 0.15), score=0.9)
        )
    ):
        await open_leisure(game, "即刻落槌")
        try:
            await game.wait_text("即刻落槌", TITLE)
        except TaskError as error:
            # The daily reset can overlay the hall between map entry and
            # navigation. Only the existing two-anchor permit handler may act.
            if settings.mode == "observe" or error.code != "game_page_not_recognized":
                raise
            frame = await game.frame(fresh=True)
            if not getattr(frame, "after_interruption", False):
                if isinstance(game, VisualGame):
                    with game.handle_frames(None):
                        if not await _handle_reset(game, force_check=True):
                            raise
                elif not await game.dismiss_mining_pass():
                    raise
            await game.wait_text("即刻落槌", TITLE)
    if settings.mode != "observe":
        from cloud_nte.game.modules.auction.session import run_session

        return await run_session(
            game,
            settings,
            grid_dir=getattr(config, "grid_dir", None),
            inspect_hidden=getattr(config, "inspect_hidden", False),
        )
    details = await observe(game, settings)
    screen = details["observation"]
    if screen["phase"] != "lobby":
        raise TaskError(
            "auction_state_unknown",
            f"未确认安全大厅，停止后续模块。{screen['reason']}",
            details=details,
        )
    return skip("已核对即刻落槌大厅。仅观察，未匹配、未出价", verified=True, **details)
