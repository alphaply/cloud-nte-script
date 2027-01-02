"""Local, anonymous auction observations. No names, chat, raw OCR or click targets."""

import hashlib
import json
import math
import os
import time
from collections import Counter
from statistics import median

from cloud_nte.game.modules.auction.config import VERSION
from cloud_nte.game.modules.auction.templates import (
    KEEPSAKE_TARGETS,
    TARGETS,
    keepsake_icons,
    priced_targets,
)
from cloud_nte.game.modules.auction.vision import revealed_rivals
from cloud_nte.runtime.browser import TaskError
from cloud_nte.runtime.vision import try_write_png

TARGET_PRICES = {name: spec[2] for name, spec in (TARGETS | KEEPSAKE_TARGETS).items()}


def visible_red_origins(frame):
    """Count red top-left corners in the visible 10x10 window, never red pixels in icons."""
    pixels = getattr(frame, "pixels", None)
    width = getattr(frame, "width", 0)
    height = getattr(frame, "height", 0)
    if pixels is None or width < 960 or width * 9 != height * 16:
        return None
    # Normalize the observed CN grid. Only use it on confirmed boards and final cards.
    grid = board_grid(frame)
    if grid is None:
        return None
    return red_corners(grid)


def board_grid(frame):
    pixels = getattr(frame, "pixels", None)
    width = getattr(frame, "width", 0)
    height = getattr(frame, "height", 0)
    if pixels is None or width < 960 or width * 9 != height * 16:
        return None
    import cv2

    scale = width / 960
    pixels = pixels[
        round(106 * scale) : round(387 * scale), round(657 * scale) : round(939 * scale)
    ]
    return cv2.resize(pixels, (282, 281), interpolation=cv2.INTER_AREA) if pixels.size else None


def empty_bottom(grid):
    return grid is not None and bool((grid[-24:-5].max(axis=2) > 55).mean() < 0.01)


def red_corners(grid):
    return quality_corners(grid, "红")


def quality_corners(grid, quality):
    if grid is None:
        return None
    import cv2

    hue, saturation, value = cv2.split(cv2.cvtColor(grid, cv2.COLOR_BGR2HSV))
    if value.max() < 100:
        return None
    if quality == "红":
        mask = ((hue >= 167) | (hue <= 5)) & (saturation > 140) & (value >= 88) & (value <= 192)
    elif quality == "金":
        mask = (hue > 6) & (hue <= 25) & (saturation > 105) & (value >= 62) & (value < 236)
    elif quality == "非红":
        # Warehouse backgrounds run from grey through gold. Exclude the
        # dark empty grid and the red/pink boundary even on compressed video.
        mask = nonred_background(hue, saturation, value) & (value < 200)
    else:
        raise ValueError("未标定的品质")
    origins = []
    for row in range(round(grid.shape[0] / 28.2)):
        if round(28.2 * row) + 22 > grid.shape[0]:
            break
        for col in range(10):
            x, y = round(28.2 * col), round(28.2 * row)
            if (
                mask[y + 2 : y + 6, x + 5 : x + 22].mean() < 0.70
                or mask[y + 5 : y + 22, x + 2 : x + 6].mean() < 0.70
            ):
                continue
            # A boundary on BOTH axes separates adjacent tiles, including stacked reds.
            top = value[max(0, y - 2) : y + 2, x + 4 : x + 23].mean(axis=1).min()
            left = value[y + 4 : y + 23, max(0, x - 2) : x + 2].mean(axis=0).min()
            if top < 88 and left < 88:
                origins.append((col, row))
    return tuple(origins)


def nonred_background(hue, saturation, value):
    grey = (saturation < 45) & (value >= 75)
    coloured = (hue >= 9) & (hue <= 155) & (saturation > 85) & (value >= 60)
    return grey | coloured


def confirmed_targets(pair, estimate, *, keepsakes=False):
    """Caller has verified the panel and amount on two fresh video frames."""
    a, b = pair
    shared = set(a.icons).intersection(b.icons)
    return priced_targets({name for name, _, _ in shared}, estimate, keepsakes=keepsakes)


def settlement_targets(pair, grids, value):
    """Return names on the aligned first card, or None for an unavailable observation."""
    if value is None:
        return None
    names = ()
    try:
        names = confirmed_targets(pair, value)
        if value < min(TARGET_PRICES.values()):
            return names
        if len(grids) != 2 or any(grid is None for grid in grids):
            return names or None
        # Sample already includes the bidding icons. Only match the two extra
        # keepsakes at identical cells, without another capture or scroll.
        first, second = map(keepsake_icons, grids)
        shared = {name for name, _, _ in set(first).intersection(second)}
    except Exception:
        # Optional telemetry cannot interrupt settlement. Sale protection
        # independently checks every frame, even a single unpaired match.
        return names or None
    return names + tuple(
        name for name in KEEPSAKE_TARGETS if name in shared and value >= TARGET_PRICES[name]
    )


def visible_red(pair):
    first, second = (s.red_origins for s in pair)
    if first is None or first != second:
        return None
    return len(first)


def visible_gold(pair):
    first, second = (s.gold_origins for s in pair)
    return len(first) if first is not None and first == second else None


def auction_log_code(uid, run_id):
    return hashlib.sha256(f"{uid}/{run_id}".encode()).hexdigest()[:24]


class AuctionLog:
    """Append before the next action so interrupted and losing games remain available."""

    def __init__(self, ctx, settings):
        code = auction_log_code(ctx.expected_uid, ctx.run_id)
        self.root = ctx.artifact_dir.parent / "auction-history"
        self.code = code
        self.path = self.root / f"{code}.jsonl"
        self.debug = ctx.run_id.startswith("auction_live") or bool(
            (getattr(ctx, "diagnostics", None) or {}).get("auction")
        )
        self.mode = settings.mode
        self.index = 0
        self.last = None
        self.field = None
        self.rounds = {}
        self.latencies = {}
        self.misses = Counter()
        if self.root.is_dir():
            self.prune()

    def prune(self):
        # Only files created by this logger. Unresolved charges live in SQLite.
        try:
            files = sorted(self.root.glob("*.jsonl"), key=os.path.getmtime, reverse=True)
            cutoff = time.time() - 7 * 86400
            for i, path in enumerate(files):
                if (i >= 200 or path.stat().st_mtime < cutoff) and len(
                    path.stem.split("-")[0]
                ) == 24:
                    path.unlink(missing_ok=True)
        except OSError:
            pass

    def begin_match(self, index):
        self.index, self.field, self.last, self.rounds = index, None, None, {}
        self.latencies.clear()
        self.misses.clear()
        if self.debug:
            self.path = self.root / f"{self.code}-{index:04d}.jsonl"

    def timing(self, stage, screen, pair, elapsed):
        if not self.debug or not self.index:
            return
        # Instrument selection is validated separately by tool_choice().
        tool_menu = stage == "instrument" and all(s.tool_row is not None for s in pair)
        if screen.phase == "unknown" and not tool_menu:
            self.misses[f"{stage}/{screen.reason}"] += 1
        elif stage in {"board", "reveal"}:
            stage = screen.phase
        path = ("full", "mixed", "crop")[sum(s.cropped for s in pair)]
        self.latencies.setdefault(f"{stage}/{path}", []).append(round(elapsed * 1000))

    def timing_summary(self):
        groups = {}
        for key, values in self.latencies.items():
            ordered = sorted(values)
            groups[key] = {
                "pairs": len(values),
                "median_ms": round(median(values)),
                "p95_ms": ordered[math.ceil(0.95 * len(values)) - 1],
                "max_ms": ordered[-1],
            }
        return {"reads": groups, "uncertain": dict(self.misses)}

    def write(self, event, **values):
        if not self.debug:
            return
        if event in {"closed", "stopped"} and self.latencies:
            values["timing"] = self.timing_summary()
        row = dict(
            event=event,
            match_index=self.index,
            mode=self.mode,
            version=VERSION,
            recorded_at=time.time(),
            **values,
        )
        try:
            self.path.parent.mkdir(mode=0o700, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as output:
                output.write(json.dumps(row, ensure_ascii=False) + "\n")
        except OSError as exc:
            raise TaskError("auction_log_failed", "无法保存竞拍记录，停止后续操作") from exc

    def save_grids(self, directory, screen, pair, grids):
        """Only the normalized grid of a fresh pair, in an opt-in live inspection."""
        if not self.debug or not self.index or len(grids) != 2:
            return
        if screen.phase not in {"bidding", "revealed", "waiting", "settlement"}:
            return
        if screen.phase == "settlement" and screen.sale_price is None:
            return
        stem = f"{self.index:04d}-{screen.phase}-{screen.round_no or 0}-{pair[-1].video_frames}"
        try:
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            for i, grid in enumerate(grids):
                if not try_write_png(directory / f"{stem}-{i}.png", grid):
                    raise OSError("PNG encoding failed")
        except OSError:
            # A missing diagnostic must never interrupt a paid settlement.
            self.write("grid_capture_failed", phase=screen.phase, round_no=screen.round_no)

    def panel(self, screen, pair):
        if not self.index or screen.phase not in {"bidding", "revealed", "waiting", "settlement"}:
            return
        if screen.phase == "settlement" and screen.sale_price is None:
            return
        if screen.field:
            self.field = screen.field
        reds = visible_red(pair)
        rivals = None
        if self.field and self.field != "天黑了" and screen.phase in {"revealed", "waiting"}:
            rivals = revealed_rivals(pair, screen.seat_no) or None
        if screen.round_no:
            observed = self.rounds.setdefault(screen.round_no, {"round_no": screen.round_no})
            if (
                screen.phase == "bidding" and "planned" not in observed
            ) or "estimate" not in observed:
                observed.update(
                    estimate=screen.estimate, visible_red=reds, visible_gold=visible_gold(pair)
                )
            if rivals and "planned" not in observed:
                observed["rivals"] = rivals
            # Only next_board can verify the submitted amount against our seat.
            # A number read while waiting is not a receipt.
        row = dict(
            phase=screen.phase,
            round_no=screen.round_no,
            estimate=screen.estimate,
            field=self.field,
            rival_bids=rivals,
            lot=screen.lot,
            seat_no=screen.seat_no,
            displayed_bid=screen.displayed_bid,
            assets=screen.assets,
            visible_red=reds,
            red_origins=pair[-1].red_origins if reds is not None else None,
            visible_gold=visible_gold(pair),
            sale_price=screen.sale_price,
            actual_value=screen.actual_value,
            reward=screen.reward,
        )
        if row != self.last:
            self.write("panel", seconds=screen.seconds, **row)
            self.last = row
