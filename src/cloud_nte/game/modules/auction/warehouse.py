"""Opt-in, single-item relief for a capacity-checked CN auction warehouse."""

import asyncio
import hashlib
import re
from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path

from cloud_nte.game.common.account_guard import stop_if_account_in_use
from cloud_nte.game.common.visual import load_template, normalized_text
from cloud_nte.game.modules.auction.config import HALLS
from cloud_nte.game.modules.auction.controls import fresh_pair, paired_button
from cloud_nte.game.modules.auction.items import (
    PROTECTED_NAMES,
    candidate_tiles,
    item_detail,
    item_name,
    low_price,
    ordinary_item,
    protected_name,
    tile_size,
    viewport,
)
from cloud_nte.game.modules.auction.ledger import require
from cloud_nte.game.modules.auction.sale import (
    grid_motion,
    paired_stitch,
    receipt_conflict,
    return_credit,
)
from cloud_nte.game.modules.auction.scan import thumb
from cloud_nte.game.modules.auction.templates import TARGETS, read_crop, target_templates
from cloud_nte.game.modules.auction.vision import (
    BLOCKED,
    WAREHOUSE_ASSETS,
    Sample,
    amount,
    unique_hit,
)
from cloud_nte.game.modules.auction.vision import WAREHOUSE_LABELS as LABELS
from cloud_nte.runtime.browser import TaskError
from cloud_nte.runtime.vision import try_write_png

# The adjacent toolbar sale is bulk. Never use it for residual non-red stock
# without independent warehouse filter, preview and receipt verification.
ORGANIZE_LABEL = (814, 486, 860, 505)
ORGANIZE_ICON = (837 / 960, 475 / 540)
CLOSE_WAREHOUSE = (917 / 960, 31 / 540)
MAX_CLOSE_RETRIES = 2
DETAIL_SELL = (0.465, 0.63, 0.075, 0.07)
COLUMNS, ROWS, PITCH = 10, 60, 28.2
# Warehouse-only vetoes. These do not affect bidding or settlement.
PROTECTED = PROTECTED_NAMES
KEEPSAKES = {
    "古旧手提箱": ("suitcase.png", 3, 2, 577777),
    "烟云盏": ("bowl.png", 1, 1, 500000),
}
# Eight notches leave about 161 px in common. Position still comes from the grid.
SCROLL_DELTA = 8 * 120
MAX_PAGES = 16
THUMB_TOLERANCE = 2  # Endpoints in the 960x540 reference frame, not grid coordinates.
TOTALS = (
    (WAREHOUSE_ASSETS, (772, 24, 870, 46)),
    ((0.805, 0.158, 0.12, 0.075), (778, 94, 877, 117)),
    ((0.198, 0.84, 0.12, 0.08), (203, 465, 292, 487)),
)


@dataclass(frozen=True)
class Stock:
    assets: int
    stock: int
    exhibit: int


@dataclass(frozen=True)
class Page:
    totals: Stock | None
    marker: tuple[int, int]
    grids: tuple
    counters: tuple = ()
    rechecked: bool = False


@dataclass(frozen=True)
class Selection:
    origin: tuple[int, int]
    size: tuple[int, int]
    detail: tuple[str, int]
    before: Page
    offset: int


def _picture(frame):
    import cv2

    require(
        frame.width >= 960 and frame.width * 9 == frame.height * 16 and frame.pixels is not None,
        "仓库分辨率或画幅不符",
    )
    return cv2.resize(frame.pixels, (960, 540), interpolation=cv2.INTER_AREA)


def _unexpected(hits):
    return any(
        BLOCKED.search(h.text)
        or re.search("确认|取消|获得物品|离线|重连|断开|断线|异常|登录|下线", h.text)
        for h in hits
    )


def _snapshot(hits):
    return not _unexpected(hits) and all(
        unique_hit(hits, region, label) for region, label in LABELS[:2]
    )


def _stock_zero(frame, vision):
    """The detector can miss a lone zero. Require one closed glyph in the full value cell."""
    import cv2

    cell = _picture(frame)[94:117, 778:877]
    mask = (cell[:, :, 2] > 85).astype("uint8")
    x, y, w, h = cv2.boundingRect(mask)
    if not (7 <= x <= 9 and 3 <= y <= 5 and 7 <= w <= 9 and 10 <= h <= 12):
        return False
    if cv2.connectedComponents(mask)[0] != 2 or cv2.connectedComponents(1 - mask)[0] != 3:
        return False
    digit = cv2.resize(cell[4:15, 8:16], (45, 62), interpolation=cv2.INTER_CUBIC)
    text, score = vision.text_line(digit)
    return text == "0" and score >= 0.92


def _totals(frame, hits, vision):
    if not all(unique_hit(hits, region, label) for region, label in LABELS[2:]):
        return None
    values = []
    for region, box in TOTALS:
        stock = box == TOTALS[1][1]
        hit = unique_hit(hits, region, r"[0-9,]+", minimum=0.85 if stock else 0.90)
        if box == TOTALS[1][1] and (not hit or hit.text == "0"):
            x, y, w, h = region
            if any(s is not hit and x <= s.x <= x + w and y <= s.y <= y + h for s in hits):
                return None
            text, _ = read_crop(frame, vision, box)
            if re.search(r"[1-9]", text) or not _stock_zero(frame, vision):
                return None
            values.append(0)
            continue
        if not hit:
            return None
        value = amount(hit.text, exact_digits=True)
        text, score = read_crop(frame, vision, box)
        local = amount(text, exact_digits=True)
        if stock and local and (value is None or hit.score < 0.90):
            # The detector can lose one digit and leave an invalid group
            # ("19,732,51"). Only two complete crops can supply the number.
            # A valid but different amount must still veto this frame.
            full = f"{local:,}"
            partial = normalized_text(hit.text)
            if score < 0.92 or (value is not None and value != local):
                return None
            if value is None and not any(
                digit.isdigit() and full[:i] + full[i + 1 :] == partial
                for i, digit in enumerate(full)
            ):
                return None
            narrow, confidence = read_crop(frame, vision, (*box[:3], box[3] - 3))
            if confidence < 0.92 or amount(narrow, exact_digits=True) != local:
                return None
            value = local
        if value is None or local != value:
            return None
        # The blank baseline can lower stock OCR confidence even when both
        # reads agree. Trim it once on this frame, never resolve a disagreement.
        if box == TOTALS[1][1] and score < 0.89:
            text, score = read_crop(frame, vision, (*box[:3], box[3] - 3))
            if amount(text, exact_digits=True) != value:
                return None
        if score < 0.89 or max(hit.score, score) < 0.92:
            return None
        values.append(value)
    return Stock(*values)


def _detail(frame, hits, vision, diagnostic=None, nonred=False):
    """Double-read the exact detail, excluding locks, other actions and grey buttons."""

    def reject(field):
        if diagnostic is not None:
            diagnostic["rejected"] = field
        return None

    if _unexpected(hits):
        return reject("异常或确认提示")
    for hit in hits:
        if match := re.search("锁|解锁|展柜|上架|取下|移出|批量|已售", hit.text):
            return reject(f"详情含{match[0]}，位置 ({hit.x:.3f}, {hit.y:.3f})")
    sell = unique_hit(hits, DETAIL_SELL, "出售", minimum=0.88)
    if not sell:
        return reject("出售按钮")
    if any(
        0.35 < h.x < 0.65 and 0.63 < h.y < 0.73 and normalized_text(h.text) != "出售" for h in hits
    ):
        return reject("按钮区域额外文字")
    # The 1.6 card moved the button further than the title and price.
    compact = sell.y < 0.663
    x, y = (470, 349) if compact else (480, 367)
    button, confidence = read_crop(frame, vision, (x - 19, y - 12, x + 20, y + 12))
    image = _picture(frame)
    strip = image[y - 11 : y + 9]
    if (
        confidence < 0.88
        or normalized_text(button) != "出售"
        or (strip[:, x - 59 : x - 27].min(axis=2) > 175).mean() < 0.9
        or (strip[:, x + 27 : x + 59].min(axis=2) > 175).mean() < 0.9
    ):
        return reject("按钮复读或底色")
    title = unique_hit(hits, (0.465, 0.34 if compact else 0.36, 0.16, 0.06), ".+", minimum=0)
    if not title:
        return reject("名称缺失或冲突")
    label = item_name(title.text)
    if diagnostic is not None:
        diagnostic.update(name=title.text, name_score=title.score)
    weak = title.score < 0.88
    if weak and label == normalized_text(title.text):
        return reject("名称置信度")
    detail = item_detail(
        frame, vision, nonred, weak, diagnostic, compact, label if title.score >= 0.94 else None
    )
    if not detail or not detail[1]:
        return None
    name, price = detail
    if diagnostic is not None:
        diagnostic.update(card_name=name, price=price)
    if label != name:
        return reject("名称缺失或冲突")
    return name, price


class _UnsafeScan(TaskError):
    """An unsafe video or dialog must not enter the best-effort exit path."""


class _UnlocatedStock(TaskError):
    """An unreadable viewport. Recover only while scouting, outside sale handling."""


def _same_marker(left, right):
    """Compression can move either edge. A missing thumb never confirms a position."""
    return (
        left is not None
        and right is not None
        and abs(left[0] - right[0]) <= THUMB_TOLERANCE
        and abs(left[1] - right[1]) <= THUMB_TOLERANCE
    )


class WarehouseFrameWait:
    """A shared passive budget for stalled frames during a scan or return."""

    def __init__(self, session, stage):
        self.session = session
        self.stage = stage
        self.floor = 0
        self.attempt = 0
        self.delays = iter((0.4, 0.8, 1.2, 1.2, 1.2))

    def minimum(self):
        controls = self.session.controls
        previous = controls.last_sample
        return max(self.floor, controls.last_input, previous.video_frames if previous else 0)

    def check_lobby(self, pair):
        first, last = (s.video_frames for s in pair)
        minimum = self.minimum()
        require(
            type(first) is int and type(last) is int and 0 < first <= last and first >= minimum,
            f"仓库返厅视频帧计数缺失或倒退，帧 {first} → {last}，下限 {minimum}",
        )
        require(
            not any(_unexpected(s.hits) for s in pair), f"仓库返厅出现异常提示，帧 {first} → {last}"
        )

    async def pause(self, pair, reason):
        counts = [s.video_frames for s in pair]
        minimum = self.minimum()
        message = f"仓库{self.stage}，帧 {counts}，下限 {minimum}，{reason}"
        delay = next(self.delays, None)
        if delay is None:
            raise _UnsafeScan("auction_unconfirmed", f"{message}，视频未连续推进，等待耗尽")
        self.floor = counts[-1]
        self.attempt += 1
        self.session.report(
            f"{message}，仅被动等帧第 {self.attempt} 次",
            warehouse_frames=counts,
            frame_floor=minimum,
            frame_reason=reason,
        )
        await asyncio.sleep(delay)


def _entry_reward_panel(hits):
    return (
        unique_hit(hits, (0.42, 0.40, 0.16, 0.07), "获得物品")
        and unique_hit(hits, (0.38, 0.84, 0.24, 0.09), "点击空白区域关闭")
        and not any(
            BLOCKED.search(h.text)
            or re.search(
                "异常|断开|断线|掉线|离线|重连|登录|下线|失败|确认|取消|确定|购买|兑换|补全|"
                "交易|出售|售出|卖出|回款|支付|扣款|金贝铢|成交|批量|锁定|出价",
                normalized_text(h.text),
            )
            for h in hits
        )
    )


def _entry_rewards(frame, hits, vision):
    # A warehouse entry bonus has two reward cards. A sale receipt has
    # one centred price and must never be dismissed by the entry path.
    if not _entry_reward_panel(hits):
        return None
    values = []
    for left, right in ((0.44, 0.50), (0.51, 0.57)):
        reward = unique_hit(hits, (left, 0.55, right - left, 0.066), r"[0-9,]+")
        if not reward:
            return None
        value = amount(reward.text, exact_digits=True)
        if value is None and re.fullmatch(r"0[0-9]+", reward.text):
            # The full-frame recognizer can read an upside-down number.
            # Read the original card crop; never reverse or repair digits.
            x = round(960 * (reward.x - reward.width / 2))
            end = round(960 * (reward.x + reward.width / 2))
            text, score = read_crop(frame, vision, (x - 4, 304, end + 4, 322))
            value = amount(text, exact_digits=True) if score >= 0.90 else None
        if not value:
            return None
        values.append(value)
    return values


async def _capture(session, *, scan=False, floor=0, entry=False):
    frames = []
    pair = []
    while len(pair) < 2:
        frame = await session.game.frame(fresh=True)
        if getattr(frame, "after_interruption", False):
            frames.clear()
            pair.clear()
        hits = await session.game.texts()
        await stop_if_account_in_use(session.game, hits)
        if scan:
            count = frame.video_frames
            previous = session.controls.last_sample
            minimum = max(
                floor, session.controls.last_input, previous.video_frames if previous else 0
            )
            if frames:
                minimum = frames[0].video_frames
            reason = None
            if _unexpected(hits) and not (entry and _entry_reward_panel(hits)):
                reason = "仓库出现异常提示"
            elif type(count) is not int or count <= 0 or count < minimum:
                reason = "仓库视频帧计数缺失或倒退"
            if reason:
                raise _UnsafeScan("auction_unconfirmed", f"{reason}，帧 {minimum} → {count}")
        frames.append(frame)
        pair.append(
            Sample(
                frame.video_frames, frame.captured_at, hashlib.sha256(frame.data).hexdigest(), hits
            )
        )
    if not scan:
        session.controls.accept(pair)
    return frames, pair


async def _scan_pair(session, *, scroll_marker=None, entry=False):
    wait = WarehouseFrameWait(session, "滚动后" if scroll_marker else "只读扫描")
    while True:
        frames, pair = await _capture(session, scan=True, floor=wait.floor, entry=entry)
        counts = tuple(s.video_frames for s in pair)
        same = counts[0] == counts[1] and pair[0].digest == pair[1].digest
        # An OCR retry still needs its own valid pair. Discard torn frames
        # and any pair straddling the discarded counter, without replaying input.
        if counts[0] <= wait.floor or (counts[0] == counts[1] and not same):
            await wait.pause(pair, "视频帧持平或画面冲突，丢弃本组读数")
            continue
        # A frozen pair can describe a new static page, never prove that a
        # previous input has taken effect. Do not advance the accepted sample.
        if same and counts[0] == wait.minimum():
            await wait.pause(pair, "视频帧持平，未越过上次输入或采样")
            continue
        if same and scroll_marker and _same_marker(thumb(frames[0], warehouse=True), scroll_marker):
            await wait.pause(pair, f"视频帧持平且滑块未移动 {scroll_marker}")
            continue
        if same:
            try:
                session.controls.accept_static_scan(pair)
            except TaskError as error:
                raise _UnsafeScan(error.code, f"{error.message}，帧 {counts}") from error
            session.report(
                f"仓库静态只读，视频帧持平 {counts}，采样间隔 {pair[1].captured_at - pair[0].captured_at:.3f} 秒，复读 {wait.attempt}"
            )
            return frames, pair, bool(wait.attempt)
        if not session.controls.stalled(pair, wait.floor):
            try:
                session.controls.accept(pair)
            except TaskError as error:
                raise _UnsafeScan(error.code, f"{error.message}，仓库帧 {counts}") from error
            return frames, pair, bool(wait.attempt)
        await wait.pause(pair, "视频帧持平，丢弃本组读数")


async def _after_detail_pair(session):
    """Wait only for missing home labels after the single dismissal click."""
    for attempt in range(3):
        frames, pair, rechecked = await _scan_pair(session)
        labels = []
        for sample in pair:
            require(not _unexpected(sample.hits), "关闭详情后仓库出现异常提示")
            labels.append(
                {
                    "frame": sample.video_frames,
                    "missing": [
                        label
                        for region, label in LABELS[:2]
                        if not unique_hit(sample.hits, region, label)
                    ],
                }
            )
        if not any(item["missing"] for item in labels):
            return frames, pair, rechecked or bool(attempt)
        reason = f"关闭详情后仓库标签缺读，{labels}"
        if attempt == 2:
            raise _UnlocatedStock("auction_unconfirmed", f"{reason}，原位复读耗尽")
        session.report(f"{reason}，原位被动复读第 {attempt + 1} 次", warehouse_labels=labels)
        await asyncio.sleep(0.6)


async def _page(
    session,
    expected=None,
    captured=None,
    *,
    scan=False,
    check_organize=False,
    retry=True,
    after_detail=False,
    scroll_marker=None,
    entry_assets=None,
    totals_only=False,
):
    rechecked = False
    for attempt in range(2 if retry else 1):
        if scan or totals_only:
            if after_detail and not attempt:
                frames, pair, rechecked = await _after_detail_pair(session)
            else:
                frames, pair, rechecked = await _scan_pair(
                    session,
                    scroll_marker=scroll_marker,
                    entry=entry_assets is not None,
                )
                if entry_assets is not None and any(_unexpected(s.hits) for s in pair):
                    rewards = [
                        await asyncio.to_thread(_entry_rewards, f, s.hits, session.game.vision)
                        for f, s in zip(frames, pair, strict=True)
                    ]
                    if not rewards[0] or rewards[0] != rewards[1]:
                        raise _UnsafeScan("auction_unconfirmed", "未核实进仓奖励，停止操作")
                    try:
                        await session.controls.tap(0.5, 0.88, deliberate=True, settle=1.25)
                        fresh, samples, _ = await _scan_pair(session)
                        home = await _page(
                            session,
                            captured=(fresh, samples),
                            check_organize=check_organize,
                            retry=False,
                        )
                        require(home.totals.assets == entry_assets, "进仓奖励关闭后与大厅余额不符")
                    except TaskError as error:
                        raise _UnsafeScan(error.code, error.message) from error
                    session.report(f"已关闭进仓奖励 {rewards[0]}，仓库与大厅余额一致")
                    return home
        else:
            frames, pair = captured or await _capture(session)
        captured = None
        home = _plain_home if totals_only else _snapshot
        if not all(home(s.hits) for s in pair):
            if scan:
                reason = "页面标题或资产标签缺失"
            continue
        totals = None
        if not scan:
            a, b = [
                await asyncio.to_thread(_totals, f, s.hits, session.game.vision)
                for f, s in zip(frames, pair)
            ]
            if a and b and a != b and retry and not attempt and expected in (a, b):
                session.report("仓库单帧金额不符，原位复读，不发送输入")
                continue
            if (a and b and a != b) or (expected and any(t and t != expected for t in (a, b))):
                require(False, "仓库、展柜或余额发生变化，暂停匹配")
            if not a or not b:
                continue
            totals = a
            if totals_only:
                # Leaving a verified home page needs no item coordinates.
                return totals
        marks = [thumb(f, warehouse=True) for f in frames]
        if scan:
            reason = f"滑块 {marks}，画面重复 {pair[0].digest == pair[1].digest}"
        if _same_marker(*marks):
            if check_organize:
                label, score = await asyncio.to_thread(
                    read_crop, frames[-1], session.game.vision, ORGANIZE_LABEL, canonical=True
                )
                if normalized_text(label) != "一键整理" or score < 0.82:
                    if retry and not attempt:
                        continue
                    raise _UnlocatedStock("auction_unconfirmed", "未确认一键整理")
            return Page(
                totals,
                marks[-1],
                tuple(_picture(f)[132:413, 632:914].copy() for f in frames),
                tuple(s.video_frames for s in pair),
                rechecked or bool(attempt),
            )
    if scan:
        counts = tuple(s.video_frames for s in pair)
        raise _UnlocatedStock(
            "auction_unconfirmed", f"未核实仓库页面或滚动位置，帧 {counts}，{reason}"
        )
    raise _UnlocatedStock("auction_unconfirmed", "未核实仓库金额、展柜或滚动位置，暂停匹配")


def _cells(grid, *, threshold=55):
    # Only count interiors of complete cells aligned to the verified top edge.
    import numpy as np

    v = grid.max(axis=2)
    return np.asarray(
        [
            [
                (v[y + 6 : y + 22, x + 6 : x + 22] > threshold).mean()
                for x in (round(i * PITCH) for i in range(COLUMNS))
            ]
            for y in (round(i * PITCH) for i in range(ROWS))
            if y + 22 <= len(grid)
        ]
    )


def space_range(grids, *, rows=ROWS):
    """Count known empty cells and an upper bound including every uncertain cell."""
    a, b = (_cells(grid)[:rows] for grid in grids)
    require(a.shape == b.shape and a.size, "仓库格数未对齐")
    empty = (a < 0.02) & (b < 0.02)
    occupied = (a > 0.65) & (b > 0.65)
    return int(empty.sum()), int(a.size - occupied.sum())


def _verified_free(layout, totals):
    free, _ = space_range(layout)
    require((free == ROWS * COLUMNS) == (totals.stock == 0), "仓库价值与空仓格数不符")
    return free


def has_gap(grids):
    a, b = map(_cells, grids)
    return bool(a.shape == b.shape and ((a < 0.02) & (b < 0.02)).any())


def _complete_layout(grids, marker):
    return (
        len(grids) == 2
        and 268 <= marker[1] <= 280
        and 40 <= marker[1] - marker[0] + 1 <= 56
        and grids[0].shape == grids[1].shape
        and grids[0].shape[1:] == (282, 3)
        and round(len(grids[0]) / PITCH) == ROWS
        and len(grids[0]) >= round((ROWS - 1) * PITCH) + 22
    )


def full_layout(grids, marker):
    return _complete_layout(grids, marker) and space_range(grids)[1] == 0


async def _scroll(session, page, direction, *, delta=SCROLL_DELTA):
    await session.game.scroll(
        delta * direction,
        x=0.94,
        y=0.52,
        settle=0.08,
        hover_settle=0.12,
        notch_interval=0.055,
    )
    await session.controls.leave_card()
    after = await _page(session, scan=True, scroll_marker=page.marker)
    if _same_marker(after.marker, page.marker):
        # Video can advance before the client consumes the wheel burst.
        # Sending another burst here can jump over the next overlap.
        session.report("仓库滑块尚未移动，原位复读，不重复滚动")
        await asyncio.sleep(0.45)
        after = await _page(session, scan=True, scroll_marker=page.marker)
    if (after.marker[0] - page.marker[0]) * direction <= THUMB_TOLERANCE:
        raise _UnlocatedStock("auction_unconfirmed", "未核对仓库滚动方向")
    return after


async def _top(session, page):
    for _ in range(MAX_PAGES):
        if page.marker[0] <= 9:
            return page
        # Return-only travel has no seams to stitch. Use the client's 12-notch
        # limit until the last screen, then verify the top as usual.
        delta = 12 * 120 if page.marker[0] > 35 else SCROLL_DELTA
        page = await _scroll(session, page, -1, delta=delta)
    require(False, "未能核实仓库首屏")


def _empty_overlap(layout, page):
    """Align empty cell borders when no item artwork spans the seam.

    The 220 px thumb travel bounds the search to less than one cell.
    Both images must locate the same seam. Never infer a click position
    or fill unseen cells from the scrollbar.
    """
    import cv2
    import numpy as np

    if not all(w.shape == (281, 282, 3) for w in page.grids):
        return ()
    estimate = round((page.marker[0] - 7) * (ROWS * PITCH - 281) / 220)
    low, high = (
        max(len(layout[0]) - 281 + 8, estimate - 11),
        # Eight notches normally move 120 px. Keep more than four rows
        # in common to exclude an extra period on a repeated empty grid.
        min(len(layout[0]) - 130, estimate + 11),
    )
    if low > high:
        return ()

    def borders(band):
        # Use the horizontal strokes, not the stationary background gradient.
        profile = np.median(band, axis=(1, 2))
        contrast = profile.max() - np.median(profile)
        if contrast < 6:
            return np.array([])
        bright = np.flatnonzero(profile >= np.median(profile) + 0.5 * contrast)
        return np.array(
            [
                part.mean()
                for part in np.split(bright, np.flatnonzero(np.diff(bright) > 1) + 1)
                if 1 <= len(part) <= 4
            ]
        )

    # A sliver of artwork can enter the overlap before it has enough
    # texture for template matching. Measure row phase only in columns
    # that are empty in both views, then compare the entire overlap below.
    empty = np.ones(282 - 10, dtype=bool)
    for grid, window in zip(layout, page.grids, strict=True):
        empty &= window[5:93, 5:-5].max(axis=(0, 2)) < 88
        empty &= grid[high + 5 : low + 93, 5:-5].max(axis=(0, 2)) < 88
    if empty.sum() < round(PITCH):
        return ()

    offsets = []
    for grid, window in zip(layout, page.grids, strict=True):
        lines = borders(window[5:93, 5:-5][:, empty]) + 5
        if len(lines) < 3 or np.any(abs(np.diff(lines) - PITCH) > 2):
            return ()
        prior = borders(grid[low + 5 : high + 93, 5:-5][:, empty]) + low + 5
        if not len(prior):
            return ()
        # The scrollbar interval is narrower than a row. Require each visible
        # border to have exactly one counterpart in that interval.
        shifts = []
        for line in lines:
            matches = prior[(prior >= line + low - 1) & (prior <= line + high + 1)]
            if len(matches) != 1:
                return ()
            shifts.append(matches[0] - line)
        if max(shifts) - min(shifts) > 2:
            return ()
        offsets.append(round(float(np.median(shifts))))
    if abs(offsets[0] - offsets[1]) > 1:
        return ()
    pos = offsets[1]
    if not low <= pos <= high:
        return ()
    for grid, window in zip(layout, page.grids, strict=True):
        previous = grid[pos + 5 : -6, 5:-5]
        current = window[5 : len(grid) - pos - 6, 5:-5]
        # Check the whole overlap, including partial items below the empty band.
        difference = cv2.absdiff(previous, current)
        if difference.mean() > 7:
            return ()
        # A changed item corner must not disappear into a mostly dark mean.
        if cv2.blur(difference, (11, 11)).max() > 70:
            return ()
    if grid_motion(*page.grids) and any(w.max() >= 88 for w in page.grids):
        return ()
    return tuple(
        np.concatenate((grid[: pos + 5], window[5:]))
        for grid, window in zip(layout, page.grids, strict=True)
    )


def _join_page(session, layout, page):
    diagnostics = {}
    joined = paired_stitch(layout, page.grids, diagnostics)
    if not joined and (joined := _empty_overlap(layout, page)):
        diagnostics["reason"] = "空格边线和滑块双帧核实"
    detail = "" if joined else f"，匹配 {diagnostics.get('frames')}"
    session.report(
        f"仓库拼接，帧 {page.counters}，滑块 {page.marker}，{diagnostics.get('reason', '通过')}{detail}",
        warehouse_stitch=diagnostics,
    )
    return joined


async def _inventory(session, page, *, periodic=False, min_rows=0):
    require(page.marker[0] <= 9, "仓库未在首屏，暂停匹配")
    # Once we scroll, re-reading the next page cannot repair a moving first page.
    for attempt in range(3):
        motion = grid_motion(*page.grids)
        if not motion:
            break
        reason = f"仓库首屏{motion}，帧 {page.counters}，滑块 {page.marker}"
        require(attempt < 2, f"{reason}，复读耗尽，未滚动")
        session.report(f"{reason}，原位被动复读第 {attempt + 1} 次")
        await asyncio.sleep(0.6)
        fresh = await _page(session, scan=True, retry=False)
        require(
            _same_marker(fresh.marker, page.marker), f"仓库首屏复读位置变化，帧 {fresh.counters}"
        )
        page = fresh
    reserve = session.settings.warehouse_min_free
    if session.settings.warehouse_on_demand and getattr(session, "storage_notice", False):
        # An empty viewport confirms at most 100 cells. Don't sell from an
        # incomplete layout when the notice requires 200 + the reserve.
        reserve += 200
    layout = page.grids
    for step in range(MAX_PAGES):
        if directory := getattr(session, "grid_dir", None):
            directory.mkdir(parents=True, exist_ok=True)
            for side, grid in enumerate(page.grids):
                path = (
                    directory
                    / f"stock-{step:02d}-{session.controls.last_sample.video_frames}-{side}.png"
                )
                if not await asyncio.to_thread(try_write_png, path, grid):
                    session.report("仓库截图保存失败")
        least, most = space_range(layout)
        if not periodic and least >= reserve:
            session.report(f"已核实至少 {least} 个空格，预留 {reserve} 格，无需出售")
            return None, page
        if page.marker[1] >= 268:
            require(_complete_layout(layout, page.marker), "未核实全部仓位，暂停匹配")
            if periodic:
                session.report(f"清理已核实全部仓位，剩余 {least} 至 {most} 格")
                return layout, page
            require(most < reserve, "仓位识别存在歧义，无法核实是否需要清理")
            session.report(f"已核实全部仓位，剩余 {least} 至 {most} 格，低于预留 {reserve} 格")
            return layout, page
        # After organizing, a whole empty window behind verified items ends
        # the search. Never count unseen rows or stop inside a gap left by a sale.
        if (
            periodic
            and step
            and least >= reserve
            and all(g.max() < 80 for g in page.grids)
            and space_range(page.grids)[0] == 10 * COLUMNS
        ):
            rows = len(_cells(layout[0]))
            if rows >= min_rows and most < rows * COLUMNS:
                session.report(
                    f"已核对前 {rows} 行，藏品下方整屏双帧为空，至少 {least} 个空格，结束下滚",
                    warehouse_rows=rows,
                    warehouse_free_min=least,
                )
                return layout, page
        previous = page.marker[0]
        page = await _scroll(session, page, 1)
        joined = _join_page(session, layout, page)
        # Eight notches normally move the thumb 19 px. A delayed wheel burst
        # can double that distance, leaving too little overlap to stitch.
        for _ in range(2):
            if joined or page.marker[0] - previous < 24:
                break
            session.report(f"仓库跨页 {previous} → {page.marker[0]}，回退四格滚轮重核拼接")
            page = await _scroll(session, page, -1, delta=SCROLL_DELTA // 2)
            require(page.marker[0] > previous, "仓库回退越过上一页，暂停匹配")
            joined = _join_page(session, layout, page)
        for attempt in range(2):
            if joined:
                break
            await asyncio.sleep(0.5)
            session.report(
                f"仓库拼接不一致，帧 {page.counters}，原位 {page.marker} 被动复读第 {attempt + 1} 次"
            )
            fresh = await _page(session, scan=True, retry=False)
            require(
                _same_marker(fresh.marker, page.marker), f"仓库复读位置变化，帧 {fresh.counters}"
            )
            page = fresh
            joined = _join_page(session, layout, page)
        require(joined, f"仓库两帧重叠区域不一致，帧 {page.counters}，暂停匹配")
        layout = joined
    require(False, "未核对仓库末页，暂停匹配")


def _point(origin, offset):
    col, row = origin
    y = round((row + 0.5) * PITCH) - offset
    if not (0 <= col < COLUMNS and 0 <= row < ROWS and 14 <= y <= 267):
        return None
    return (632 + round((col + 0.5) * PITCH)) / 960, (132 + y) / 540


def _position(layout, page):
    a, b = (viewport(grid, page.grids) for grid in layout)
    # Each viewport already requires unique matches for both windows.
    # Allow the same one-pixel peak jitter as the underlying matcher.
    return b if a is not None and b is not None and abs(a - b) <= 1 else None


def _plain_home(hits):
    return _snapshot(hits) and not any(
        re.search("展览收益|锁|移出展柜|取下|上架|批量", h.text) for h in hits
    )


def _opening_home(frame, hits, vision, page, expected):
    """Only the unchanged stock page can precede an opening animation."""
    if not _plain_home(hits) or expected is None:
        return False
    if any(sum(normalized_text(h.text) == label for h in hits) != 1 for _, label in LABELS):
        return False
    if not _same_marker(thumb(frame, warehouse=True), page.marker):
        return False
    if _totals(frame, hits, vision) != expected:
        return False
    grid = _picture(frame)[132:413, 632:914]
    return all(not grid_motion(before, grid) for before in page.grids)


async def _unchanged_home(session, captured, before, layout, expected):
    """A missed inspection is never a reason to click again or dismiss a panel."""
    require(expected is not None, "初查前未核实仓库三项资产")
    offset = _position(layout, before)
    require(offset is not None, "无法核对仓库藏品位置，停止出售")
    for attempt in range(2):
        if attempt:
            await asyncio.sleep(0.6)
            captured = await _capture(session)
        for sample in captured[1]:
            require(
                _plain_home(sample.hits),
                "初查后仓库主页有额外提示，停止操作",
            )
        current = await _page(session, expected, captured, retry=False, check_organize=True)
        require(
            current.totals == expected
            and _same_marker(current.marker, before.marker)
            and _position(layout, current) == offset
            and not grid_motion(*current.grids)
            and all(
                not grid_motion(a, b) for a, b in zip(before.grids, current.grids, strict=True)
            ),
            "初查后仓库主页资产或位置改变，停止操作",
        )
    return current


async def _read_details(session, frames, pair, nonred=False):
    readings = [{}, {}]
    a, b = [
        await asyncio.to_thread(_detail, f, s.hits, session.game.vision, diagnostic, nonred)
        for f, s, diagnostic in zip(frames, pair, readings, strict=True)
    ]
    return a, b, readings


def _faint_detail(readings):
    """Retry only an agreed title with an uncertain local read and no conflicting price."""
    names = {item_name(r.get("name", "")) for r in readings}
    if len(names) != 1:
        return None
    name = names.pop()
    if not name or protected_name(name):
        return None
    if any(
        r.get("rejected") not in (None, "详情名称复读", "单价置信度", "单价缺读")
        or r.get("card_name") != name
        for r in readings
    ):
        return None
    prices = {r["price"] for r in readings if r.get("price")}
    if len(prices) < 2:
        return name, next(iter(prices), None)
    return None


async def _inspect_card(
    session, point=None, *, page=None, layout=None, expected=None, nonred=False
):
    initial = point is not None
    if initial:
        marker = page.marker if page else None
        session.report(
            f"仓库初查坐标 {point}，滑块 {marker}",
            warehouse_point=point,
            warehouse_marker=marker,
        )
        await session.controls.tap(*point, deliberate=True, settle=1.25)
    frames, pair = await _capture(session)
    if initial and page and all(_plain_home(sample.hits) for sample in pair):
        home = await _unchanged_home(session, (frames, pair), page, layout, expected)
        session.report(f"详情未打开，原位复核仓库主页一致，帧 {home.counters}，标记不可售，不重试")
        return home
    a, b, readings = await _read_details(session, frames, pair, nonred)
    if (
        initial
        and page
        and a is None
        and b
        and not protected_name(b[0])
        and await asyncio.to_thread(
            _opening_home, frames[0], pair[0].hits, session.game.vision, page, expected
        )
    ):
        opening = b
        counts = [s.video_frames for s in pair]
        session.report(
            f"初查从仓库主页切至藏品详情，帧 {counts}，仅被动复读一次新双帧，读数 {readings}",
            item_frames=counts,
            item_readings=readings,
            initial=True,
        )
        await asyncio.sleep(0.6)
        frames, pair = await _capture(session)
        a, b, readings = await _read_details(session, frames, pair, nonred)
        if a != opening or b != opening:
            session.report(f"初查过渡复读未核实同一藏品，原详情 {opening}，读数 {readings}")
            a = None
    elif (not a or not b) and (faint := _faint_detail(readings)):
        name, price = faint
        session.report(
            f"{name} 详情读数偏弱，原位复读一次，读数 {readings}", item_readings=readings
        )
        frames, pair = await _capture(session)
        # The full-frame titles stay native. Recheck only the card crops at
        # their reference resolution instead of repeating the same scaling.
        frames = [replace(f, pixels=_picture(f), width=960, height=540) for f in frames]
        a, b, readings = await _read_details(session, frames, pair, nonred)
        if a and (a[0] != name or (price is not None and a[1] != price)):
            a = None
    if a and a == b:
        return a, pair
    skip = initial and not any(_unexpected(s.hits) for s in pair)
    counts = [s.video_frames for s in pair]
    reason = "初查详情未核实，跳过该件" if skip else "未核对单件名称、价值或可出售状态，暂停匹配"
    session.report(
        f"{reason}，帧 {counts}，读数 {readings}",
        item_readings=readings,
        item_frames=counts,
        initial=initial,
        skipped=skip,
    )
    require(skip, reason)
    return None, pair


def eligible(detail, size, threshold):
    name, price = detail
    if not name or type(price) is not int:
        return False
    name = item_name(name)
    return bool(name) and ordinary_item(name, price, size) and low_price(price, threshold, size)


@lru_cache(maxsize=1)
def _keepsake_templates():
    result = {}
    for name, (filename, width, height, _) in KEEPSAKES.items():
        icon = load_template(Path(__file__).with_name(filename), grayscale=True, optional=True)
        require(
            icon is not None
            and icon.shape == (height * 28 - 8, width * 28 - 8)
            and icon.std() >= 18,
            f"仓库保护模板缺失或异常，停止出售 {name}",
        )
        result[name] = icon
    return result


def _keepsake_cells(layout):
    """Veto the full footprint in either frame, independent of red seams and inferred size."""
    import cv2
    import numpy as np

    blocked = set()
    for grid in layout:
        gray = cv2.cvtColor(grid, cv2.COLOR_BGR2GRAY)
        for name, icon in _keepsake_templates().items():
            _, width, height, _ = KEEPSAKES[name]
            scores = cv2.matchTemplate(gray, icon, cv2.TM_CCOEFF_NORMED)
            for y, x in zip(*np.where(scores >= 0.88), strict=True):
                col, row = round((int(x) - 4) / PITCH), round((int(y) - 4) / PITCH)
                if abs(x - 4 - round(col * PITCH)) <= 2 and abs(y - 4 - round(row * PITCH)) <= 2:
                    blocked.update((col + i, row + j) for i in range(width) for j in range(height))
    return blocked


def _time_left(session):
    deadline = getattr(session.game, "session_deadline", None)
    return not deadline or deadline - asyncio.get_running_loop().time() > 120


def _tile_images(layout, origin, size):
    x, y = origin
    w, h = size
    return tuple(
        grid[
            round(y * PITCH) + 3 : round((y + h) * PITCH) - 3,
            round(x * PITCH) + 3 : round((x + w) * PITCH) - 3,
        ].copy()
        for grid in layout
    )


def _same_images(old, new):
    import cv2

    return all(
        a.shape == b.shape and cv2.absdiff(a, b).mean() <= 4 for a, b in zip(old, new, strict=True)
    )


def _sparse(page):
    return all(
        grid.shape == (281, 282, 3) and (grid.std() < 14 or grid[14:267].max() < 88)
        for grid in page.grids
    )


def _sold_in_place(layout, choice, page):
    """Patch only the sold footprint from the receipt's verified warehouse views."""
    import cv2

    before = choice.before
    if not _same_marker(before.marker, page.marker) or not page.totals.stock:
        return None
    col, row = choice.origin
    width, height = choice.size
    left, right = round(col * PITCH), round((col + width) * PITCH)
    start, end = round(row * PITCH), round((row + height) * PITCH)
    top, bottom = start - choice.offset, end - choice.offset
    if top < 0 or bottom > 281 or end > len(layout[0]):
        return None

    cells = slice(col, col + width)
    # There is no earlier screen to scroll back to if the top loses its last landmark.
    if page.marker[0] <= 9 and _sparse(page):
        return None
    updated = []
    for grid, old, new in zip(layout, before.grids, page.grids, strict=True):
        # The item must disappear in full, without another tile moving into its place.
        if not (_cells(new[top:bottom])[:, cells] < 0.02).all():
            return None
        change = cv2.absdiff(old, new)
        # A dark console can cover the middle of one cell. For that cell
        # require a change across its interior, not just a disappearing edge.
        occupied = _cells(old[top:bottom])[:, cells]
        dim = occupied <= 0.65
        if dim.any():
            changed = _cells(change[top:bottom], threshold=32)[:, cells]
            if (occupied[dim] <= 0.35).any() or (changed[dim] < 0.90).any():
                return None
        change[max(0, top - 4) : bottom + 4, max(0, left - 4) : right + 4] = 0
        if cv2.blur(change, (11, 11)).max() > 40:
            return None
        copy = grid.copy()
        copy[start:end, left:right] = new[top:bottom, left:right]
        updated.append(copy)
    return tuple(updated)


async def _inspect_group(session, layout, page, pending, cache, expected, threshold, nonred=False):
    # A new size group can begin in the middle of the stock. Visit visible
    # items, then work from the deepest pending row towards the top.
    deferred = set()
    unlocated = set()
    for _ in range(2 * MAX_PAGES):
        if not pending:
            return page, None
        sparse = _sparse(page)
        offset = None if sparse else _position(layout, page)
        if offset is None:
            # A sale can leave one bright but ambiguous fragment. Scroll only,
            # never infer an item coordinate from the thumb or the last sale.
            if (
                page.marker[0] <= 9
                or any(_same_marker(page.marker, seen) for seen in unlocated)
                or len(unlocated) >= 2
            ):
                raise _UnlocatedStock("auction_unconfirmed", "仓库缺少可定位的藏品，停止出售")
            if not sparse:
                unlocated.add(page.marker)
                session.report(f"仓库双帧未能定位，滑块 {page.marker}，上滚重新定位")
            page = await _scroll(session, page, -1)
            continue

        def clipped(p):
            height = pending[p][0][1]
            return round((p[1] + height) * PITCH) - offset > 281

        for origin in sorted(pending, key=lambda p: (clipped(p), -p[1], p[0])):
            point = _point(origin, offset)
            if not point:
                continue
            # If the lower edge is clipped, the receipt cannot prove all
            # freed cells in place. Try the next viewport once before opening.
            if (
                clipped(origin)
                and round(pending[origin][0][1] * PITCH) <= 281
                and page.marker[1] < 268
                and origin not in deferred
            ):
                deferred.add(origin)
                continue
            require(_time_left(session), "云游戏剩余时间不足，停止仓库核价")
            size, images = pending.pop(origin)
            # A just-verified sale receipt already supplied this page's totals.
            # Scrolls and intervening inputs still need a fresh pair.
            last = session.controls.last_sample
            current = (
                page.totals is not None
                and page.counters
                and last
                and page.counters[-1] == last.video_frames
                and page.counters[0] > session.controls.last_input
            )
            before = page if current else await _page(session, expected)
            require(
                expected is not None and before.totals == expected, "打开详情前仓库资产或位置变化"
            )
            if not _same_marker(before.marker, page.marker) or (
                not current and _position(layout, before) != offset
            ):
                raise _UnlocatedStock("auction_unconfirmed", "打开详情前仓库资产或位置变化")
            page = before
            result = await _inspect_card(
                session, point, page=page, layout=layout, expected=expected, nonred=nonred
            )
            if isinstance(result, Page):
                cache[origin] = size, images, None
                page = result
                continue
            detail, _ = result
            if detail and eligible(detail, size, threshold):
                session.report(
                    f"仓库 {size[0] * size[1]} 格档找到 {detail[0]}，单价 {detail[1]:,}，原位独立复核",
                    warehouse_area=size[0] * size[1],
                    warehouse_size=size,
                    warehouse_origin=origin,
                )
                return page, Selection(origin, size, detail, before, offset)
            if detail:
                session.report(
                    f"仓库保留 {detail[0]}，单价 {detail[1]:,}，占格 {size[0]}×{size[1]}",
                    warehouse_retained=detail,
                    warehouse_size=size,
                    warehouse_origin=origin,
                )
            cache[origin] = size, images, detail
            await session.controls.tap(0.5, 0.807, deliberate=True, settle=1.25)
            page = await _page(session, scan=True, after_detail=True)
            if _position(layout, page) != offset:
                raise _UnlocatedStock("auction_unconfirmed", "查看单品后仓库位置变化")
        if not pending:
            return page, None
        bottom = max(row for _, row in pending)
        direction = -1 if (bottom + 0.5) * PITCH < offset + 14 else 1
        page = await _scroll(session, page, direction)
    raise _UnlocatedStock("auction_unconfirmed", "未核清本档全部候选，停止出售")


async def _first_eligible(
    session, layout, page, threshold, cache, *, periodic=False, expected=None, nonred=False
):
    disputed = set()
    tiles = candidate_tiles(layout, disputed, nonred)
    if tiles is None:
        raise _UnlocatedStock("auction_unconfirmed", "仓库双帧空白或无效，停止出售")
    if disputed:
        session.report(
            f"跳过仅单帧识别的藏品候选 {sorted(disputed)}",
            warehouse_disputed=sorted(disputed),
        )
    if periodic and not tiles[0]:
        return None
    require(tiles[0], "仓位不足但未明确识别可处理的红品，暂停匹配")
    origins, blocked = tiles
    require(target_templates().keys() == TARGETS.keys(), "竞拍目标保护模板缺失，停止出售")
    blocked = blocked | _keepsake_cells(layout)
    # Only unsellable items are cached. No cache hit can authorize a sale.
    groups = {}
    unchecked = {}
    previous = cache.copy()
    cache.clear()
    first, second = (grid.max(axis=2) for grid in layout)
    for origin in set(origins) - blocked:
        size = tile_size(first, origin)
        if size != tile_size(second, origin):
            session.report(f"两帧藏品尺寸不一致，跳过 {origin}")
            continue
        x, y = origin
        if any((x + dx, y + dy) in blocked for dx in range(size[0]) for dy in range(size[1])):
            # A missed seam can make an apparently ordinary tile cover a
            # protected neighbour. The whole footprint must be clear.
            continue
        groups.setdefault(size[0] * size[1], []).append(origin)
        images = _tile_images(layout, origin, size)
        prior = previous.get(origin)
        if prior and prior[0] == size and _same_images(prior[1], images):
            # Compare future frames to the original inspected tile to avoid drift.
            cache[origin] = prior
        else:
            unchecked[origin] = size, images
    for area in sorted(groups, reverse=True):
        group = groups[area]
        pending = {p: unchecked[p] for p in group if p in unchecked}
        if not pending:
            continue
        session.report(
            f"仓库按占位核价，{area} 格档共 {len(group)} 件，需初查 {len(pending)} 件",
            warehouse_area=area,
            warehouse_candidates=len(group),
            warehouse_unchecked=len(pending),
        )
        page, choice = await _inspect_group(
            session, layout, page, pending, cache, expected, threshold, nonred
        )
        if choice:
            return choice
    if periodic:
        return None
    require(False, "未核清所有候选或没有低于门槛的红品，暂停匹配")


def _confirm(pair, name, price):
    """Allow only a single named item at the exact previously opened price."""
    if len(pair) != 2 or pair[0].captured_at >= pair[1].captured_at or not name:
        return False
    item = re.escape(normalized_text(name))
    expected = re.compile(
        rf"(?:是否)?(?:确认)?出售(?:{item}|「{item}」|【{item}】)(?:吗?[?,。:]?)"
        rf"(?:将?获得)?(?:金贝铢)?(?:{price:,}|{price})(?:金贝铢)?[?。]?"
    )
    previous = None
    for sample in pair:
        hits = sample.hits
        if not (
            unique_hit(hits, (0.34, 0.62, 0.12, 0.09), "取消", minimum=0.88)
            and unique_hit(hits, (0.54, 0.62, 0.12, 0.09), "确认", minimum=0.88)
        ):
            return False
        # The exact single-item body may itself contain “确认出售”.
        lines = [h for h in hits if 0.28 < h.x < 0.72 and 0.3 < h.y < 0.6]
        body = "".join(normalized_text(h.text) for h in lines)
        if (
            any(
                BLOCKED.search(h.text.replace("确认出售", "") if h in lines else h.text)
                or re.search(
                    "批量|全部|展柜|异常|断开|重连|离线|断线|锁|购买|兑换|获得物品|获得奖励|已出售",
                    h.text,
                )
                for h in hits
            )
            or any(h.score < 0.88 for h in lines)
            or not expected.fullmatch(body)
            or (previous is not None and previous != body)
        ):
            return False
        previous = body
    return True


def _log_receipt(session, pair, reason):
    raw = [
        {
            "frame": s.video_frames,
            "hits": [
                (
                    re.sub(r"[0-9]{12}", "***", h.text),
                    round(h.x, 4),
                    round(h.y, 4),
                    round(h.score, 3),
                )
                for h in s.hits
            ],
        }
        for s in pair
    ]
    session.report(f"仓库回执{reason}，OCR {raw}", warehouse_receipt=raw)


async def _sale_receipt(session, captured, price):
    """Wait for the reward animation without ever repeating the sale or confirmation."""
    closes = 0
    rereads = 0
    while True:
        pair = captured[1]
        if all(_snapshot(s.hits) for s in pair):
            return captured
        credit = return_credit(pair)
        if credit is not None:
            if credit != price:
                _log_receipt(session, pair, "金额不符")
            require(credit == price, "单件出售回执金额不符，保留待核账")
            require(closes < 2, "单件出售回执仍未关闭，保留待核账")
            if closes:
                # A receipt may ignore clicks even in a different blank area.
                # Escape is only for a fresh pair showing the same exact credit.
                session.report(f"仓库回款 {price:,} 弹窗仍在，按一次 Esc 关闭")
                await session.game.press("Escape", settle=1.0)
            else:
                await session.controls.tap(0.5, 0.88, deliberate=True, settle=1.0)
            closes += 1
            captured = await _capture(session)
            continue
        _log_receipt(session, pair, "未匹配")
        for sample in pair:
            require(
                not receipt_conflict(sample.hits, price), "单件出售回执金额或提示不符，保留待核账"
            )
        if closes:
            return captured  # No paired receipt remains. Only _page can verify the assets.
        counts = [s.video_frames for s in pair]
        require(rereads < 4, f"单件出售回执未核实，帧 {counts}，保留待核账")
        rereads += 1
        session.report(f"等待仓库回款动画，帧 {counts}，仅被动复读第 {rereads} 次")
        await asyncio.sleep(0.6)
        captured = await _capture(session)


async def _unsold_card(session, captured, detail, nonred):
    """The hovered button can be pink. This check can only dismiss the card."""
    frames, pair = captured
    if len(frames) != 2 or len(pair) != 2:
        return False
    for frame, sample in zip(frames, pair, strict=True):
        sell = unique_hit(sample.hits, DETAIL_SELL, "出售", minimum=0.88)
        if not sell or _unexpected(sample.hits) or receipt_conflict(sample.hits, detail[1]):
            return False
        current = await asyncio.to_thread(
            item_detail, frame, session.game.vision, nonred, compact=sell.y < 0.663
        )
        if current != detail:
            return False
    return True


def _sale_limit(settings):
    limit = settings.red_sell_below
    return limit if settings.protect_red_min is None else min(limit, settings.protect_red_min)


async def _sell(session, index, size, detail, before, *, nonred=False):
    # Fresh independent verification on the card still open. Never reopen it.
    current, pair = await _inspect_card(session, nonred=nonred)
    require(current == detail, "原位出售复读不符，未出售")
    limit = _sale_limit(session.settings)
    require(
        eligible(detail, size, limit) and _time_left(session),
        "藏品不符合出售条件或剩余时间不足，未出售",
    )
    name, price = detail
    session.book.reserve_item(
        index,
        session.settings.mode,
        before.assets,
        before.stock,
        before.exhibit,
        name,
        price,
        limit,
    )
    await session.controls.button(pair, DETAIL_SELL, "出售", deliberate=True, settle=1.2)
    captured = await _capture(session)
    if _confirm(captured[1], name, price):
        # The only repeatable input is the same named, priced confirmation.
        # Never reopen an item or replay 出售, even if another copy is in stock.
        for attempt in range(2):
            previous = captured[1]
            if attempt:
                session.report(f"原单件出售提示仍在，{name} {price:,}，补点一次确认")
            await session.controls.button(
                previous, (0.54, 0.62, 0.12, 0.09), "确认", deliberate=True, settle=1.2
            )
            captured = await _capture(session)
            if not _confirm(captured[1], name, price):
                break
            require(
                not attempt
                and fresh_pair(previous, captured[1], after_input=session.controls.last_input)
                and _time_left(session),
                "单件出售确认仍在，保留待核账",
            )
            paired_button(captured[1], (0.34, 0.62, 0.12, 0.09), "取消", minimum=0.88)
    elif any(re.search("确认|取消", h.text) for sample in captured[1] for h in sample.hits):
        _log_receipt(session, captured[1], "确认页不符")
        require(False, "单件出售确认页不符，保留待核账")
    elif await _unsold_card(session, captured, detail, nonred):
        # One passive reread, then only close the unchanged detail. A late
        # credit still follows the normal receipt path.
        # Retain the original 3.6 s grace period on the ambiguous path only.
        await asyncio.sleep(2.4)
        captured = await _capture(session)
        if await _unsold_card(session, captured, detail, nonred):
            await session.controls.tap(0.5, 0.807, deliberate=True, settle=1.25)
            return None
    captured = await _sale_receipt(session, captured, price)
    after = Stock(before.assets + price, before.stock - price, before.exhibit)
    try:
        return await _page(session, after, captured)
    except _UnlocatedStock:
        if not session.settings.warehouse_on_demand:
            raise
        # After a sale, a missing thumb cannot invalidate an exact paired
        # credit. A totals-only receipt permits closing this sale and leaving,
        # never clicking another item or counting additional free cells.
        return await _page(session, after, totals_only=True)


async def ensure_space(
    session, index, hall, pair, *, inspect_only=False, periodic=False, finishing=False
):
    settings = session.settings
    full_cleanup = periodic or finishing
    require(
        settings.clean_full_warehouse
        and (
            not finishing
            or (
                settings.warehouse_clean_at_end
                and not periodic
                and not inspect_only
                and not settings.warehouse_on_demand
                and index > 0
            )
        )
        and (
            not periodic
            or (
                not inspect_only
                and settings.warehouse_clean_every
                and index > 0
                and index % settings.warehouse_clean_every == 0
            )
        )
        and settings.allows_warehouse
        and hall.phase == "lobby",
        "未启用仓位清理",
    )
    notice = not inspect_only and getattr(session, "storage_notice", False)
    demand = settings.warehouse_on_demand and not inspect_only
    cash_goal = settings.warehouse_cash_goal(hall.assets) if demand else 0
    free_goal = settings.warehouse_min_free + (200 if notice and demand else 0)
    if demand:
        if not notice and not cash_goal:
            return hall, pair
        reason = "仓位少于 200 格" if notice else "现金不足"
        session.report(
            f"{reason}，按需腾至 {free_goal} 格" + (f"，回补至 {cash_goal:,}" if cash_goal else "")
        )
    await session.controls.button(
        pair, (0.22, 0.91, 0.12, 0.075), "藏品仓库", deliberate=True, settle=1.25
    )
    nonred = bool(settings.warehouse_nonred_first) and not inspect_only
    # In cash relief only, exhaust the preferred quality before the other.
    # Capacity checks alone never expand the set of items to inspect.
    second_pass = nonred or bool(cash_goal and settings.hall == "真珠场")
    opening_cleanup = (
        (nonred or settings.warehouse_clean_at_start)
        and index == 1
        and not full_cleanup
        and not demand
    )
    try:
        page = await _page(
            session,
            scan=True,
            check_organize=not inspect_only,
            entry_assets=None if inspect_only else hall.assets,
        )
        if not inspect_only:
            await session.controls.tap(*ORGANIZE_ICON, deliberate=True, settle=3.0)
            await session.controls.leave_card()
            page = await _page(session, scan=True)
        page = await _top(session, page)
        if not inspect_only:
            session.report(f"已点击一键整理并核对仓库首屏，滑块 {page.marker}")
        layout, page = await _inventory(
            session, page, periodic=full_cleanup or notice or opening_cleanup or bool(cash_goal)
        )
    except TaskError as error:
        if (
            (notice and not (demand and isinstance(error, _UnlocatedStock)))
            or error.code != "auction_unconfirmed"
            or isinstance(error, _UnsafeScan)
        ):
            raise
        session.report(f"仓位扫描警告，跳过本次清理。{error.message}")
        # Never close an unknown panel or act on stale coordinates.
        _, fresh, _ = await _scan_pair(session)
        require(all(_snapshot(s.hits) for s in fresh), "无法确认仓库退出页面")
        await session.controls.tap(*CLOSE_WAREHOUSE, deliberate=True, settle=1.1)
        return await session.lobby(venue=hall.venue, assets=hall.assets, warehouse_return=True)
    expected = None
    cache = {}
    sequence = 0

    def close_sale(ordinal, detail, totals, freed=0):
        name, price = detail
        session.book.close_item(ordinal, totals.assets, totals.stock, totals.exhibit, name, price)
        session.warehouse_credit = getattr(session, "warehouse_credit", 0) + price
        result = f"原位腾出 {freed} 格" if freed else "已重新清点仓位"
        if freed is None:
            result = "三项资产已对平，仓位未重计，返厅"
        session.report(
            f"仓库已出售 {name} +{price:,}，{result}",
            warehouse_freed_in_place=freed or 0,
            nonred=nonred,
            warehouse_credit=price,
            item=name,
            periodic=periodic,
            finishing=finishing,
            ordinal=-ordinal,
        )

    while layout and not inspect_only:
        require(0 < index <= 999, "仓库清理局号超出范围")
        require(
            _time_left(session),
            "仓位仍然不足或时间不足，停止清理",
        )
        if expected is None:
            if page.totals is None:
                try:
                    page = await _page(session)
                except _UnlocatedStock:
                    if not demand:
                        raise
                    totals = await _page(session, totals_only=True)
                    require(totals.assets == hall.assets, "初查前仓库与大厅余额不符")
                    session.report("仓库定位不稳，已核对余额，跳过本次初查并返厅")
                    break
            expected = page.totals
            require(expected.assets == hall.assets, "初查前仓库与大厅余额不符")
            free = _verified_free(layout, expected)
        if free == ROWS * COLUMNS:
            session.report(
                f"仓库价值为零，已核实全部 {free} 格为空，清理结束，共售出 {sequence} 件"
            )
            break
        if demand and free >= free_goal and expected.assets >= cash_goal:
            session.report(
                f"按需清理达标，至少 {free} 个空格，余额 {expected.assets:,}，已售 {sequence} 件，返厅"
            )
            break
        try:
            choice = await _first_eligible(
                session,
                layout,
                page,
                _sale_limit(settings),
                cache,
                periodic=True,
                expected=expected,
                nonred=nonred,
            )
            if choice is None and second_pass and (nonred or expected.assets < cash_goal):
                second_pass = False
                nonred = not nonred
                kind = "非红品" if nonred else "低价红品"
                session.report(f"仓库首轮核价结束，已售 {sequence} 件，开始核价{kind}")
                cache.clear()
                # Inspecting ineligible items may have moved the viewport.
                page = await _page(session, expected)
                continue
        except _UnlocatedStock as error:
            if not demand or free < settings.warehouse_min_free:
                raise
            # _first_eligible never reserves a sale. Reconcile earlier credits
            # on the stock page and again in the lobby, without another scroll.
            await _page(session, expected, totals_only=True)
            session.report(
                f"仓库初查跳过，{error.message}。三项资产一致，余额 {expected.assets:,}，返厅"
            )
            break
        if choice is None:
            require(
                free >= settings.warehouse_min_free
                or (cash_goal and expected.assets < HALLS[settings.hall].minimum_assets),
                "无可售低价红品且预留空格不足",
            )
            await _page(session, expected, totals_only=True)
            trigger = (
                "收尾"
                if finishing
                else "定期"
                if periodic
                else "开局"
                if opening_cleanup
                else "仓位"
            )
            session.report(
                f"第 {index} 局{trigger}清理结束，共售出 {sequence} 件，回款 {expected.assets - hall.assets:,}",
                warehouse_sales=sequence,
                warehouse_credit=expected.assets - hall.assets,
            )
            break
        require(sequence < ROWS * COLUMNS, "超过仓库格数，停止清理")
        # Disjoint from pre-match cleanup, including when the interval is one.
        sale_index = index + 1000 * (sequence + (ROWS * COLUMNS if full_cleanup else 0))
        page = await _sell(session, sale_index, choice.size, choice.detail, expected, nonred=nonred)
        if page is None:
            page = await _unchanged_home(
                session, await _capture(session), choice.before, layout, expected
            )
            name, price = choice.detail
            session.book.cancel_item(
                sale_index, expected.assets, expected.stock, expected.exhibit, name, price
            )
            session.report(
                f"{name} 出售未生效，原位和三项资产未变，结束本次清理，不重试",
                warehouse_unsold=name,
                ordinal=-sale_index,
                warehouse_credit=0,
            )
            require(free >= settings.warehouse_min_free, "未售出且预留空格不足，暂停匹配")
            break
        sequence += 1
        if isinstance(page, Stock):
            expected = page
            close_sale(sale_index, choice.detail, expected, freed=None)
            require(free >= settings.warehouse_min_free, "已核实回款，预留空格仍不足")
            break
        expected = page.totals
        updated = _sold_in_place(layout, choice, page)
        area = choice.size[0] * choice.size[1]
        if updated and _verified_free(updated, expected) == free + area:
            layout = updated
            free += area
            close_sale(sale_index, choice.detail, expected, area)
            continue

        session.report("原位未能核清整件，重新清点仓位")
        # A longer scan must not turn newly observed empty rows into a sale receipt.
        rows = len(_cells(layout[0]))
        try:
            layout, page = await _inventory(
                session, await _top(session, page), periodic=True, min_rows=rows
            )
            if page.totals is None:
                page = await _page(session, expected)
        except _UnlocatedStock:
            if not demand or free < settings.warehouse_min_free:
                raise
            totals = await _page(session, expected, totals_only=True)
            close_sale(sale_index, choice.detail, totals, freed=None)
            break
        require(page.totals == expected, "清点期间资产发生变化，保留待核账")
        require(
            layout and len(_cells(layout[0])) >= rows and space_range(layout, rows=rows)[0] > free,
            "未核实仓库空位增加，保留待核账",
        )
        free = _verified_free(layout, expected)
        close_sale(sale_index, choice.detail, page.totals)

    await session.controls.tap(*CLOSE_WAREHOUSE, deliberate=True, settle=1.1)
    hall, pair = await session.lobby(
        venue=None if cash_goal else hall.venue,
        assets=expected.assets if expected else hall.assets,
        warehouse_return=True,
    )
    require(hall.assets == (expected.assets if expected else hall.assets), "大厅与仓库余额不符")
    if inspect_only:
        session.report("仓位只读检查结束，未整理或出售库存")
    return hall, pair
