"""Estimate the unseen part of a Pearl lot from this account's closed 小吱 games."""

from collections import defaultdict, deque
from dataclasses import dataclass
from statistics import median

from cloud_nte.game.modules.auction.config import VERSION


def deep_lot(shown, reds, gold, rows):
    return shown >= 500_000 and (reds or 0) >= 2 and (gold or 0) >= 4 and (rows or 0) >= 21


@dataclass(frozen=True)
class _View:
    shown: int
    growth: int | None
    reds: int | None
    gold: int | None
    rows: int | None
    tools: int

    @property
    def deep(self):
        return deep_lot(self.shown, self.reds, self.gold, self.rows)

    def distance(self, other):
        # Differences expressed on a common price scale. A missing colour
        # count or a partial scan gives no evidence of an empty lot.
        gap = abs(self.shown - other.shown) + 8 * abs(self.tools - other.tools)
        for a, b, unit in (
            (self.growth, other.growth, 1),
            (self.reds, other.reds, 100_000),
            (self.gold, other.gold, 40_000),
            (self.rows, other.rows, 25_000),
        ):
            if a is not None and b is not None:
                gap += abs(a - b) * unit
        return gap


def _view(turn, previous):
    shown = turn["estimate"]
    prior = previous.get("estimate") if previous.get("verified") else None
    return _View(
        shown,
        shown - prior if prior is not None else None,
        turn.get("visible_red"),
        turn.get("visible_gold"),
        turn.get("scanned_rows"),
        turn.get("instrument_cost", 0),
    )


class XiaozhiMarket:
    """Only closed receipts enter the reference set. No bids, ranks or player identifiers."""

    def __init__(self, receipts=()):
        self.rounds = defaultdict(lambda: deque(maxlen=250))
        for receipt in receipts:
            self.observe(receipt)

    def observe(self, receipt):
        value = receipt.get("actual_value")
        if (
            receipt.get("version") != VERSION
            or receipt.get("venue") != "真珠场"
            or receipt.get("assistant") != "小吱"
            or receipt.get("aborted")
            or receipt.get("reconciled")
            or not value
        ):
            return
        previous = {}
        for turn in receipt.get("rounds", ()):
            rd, shown = turn["round_no"], turn.get("estimate")
            if not turn.get("verified") or shown is None or not 0 <= shown <= value:
                previous = {}
                continue
            if previous.get("round_no") != rd - 1:
                previous = {}
            self.rounds[rd].append((_view(turn, previous), value - shown))
            previous = turn

    def reference(self, turn, previous):
        current = _view(turn, previous)
        # Stable sort on distance alone. Ties must not favour a high or low outcome.
        scored = [
            (current.distance(v), rest)
            for v, rest in self.rounds[turn["round_no"]]
            if current.deep == v.deep
        ]
        nearby = sorted((s for s in scored if s[0] <= 600_000), key=lambda s: s[0])[:24]
        if len(nearby) < 12:
            return None
        values = sorted(rest for _, rest in nearby)
        return dict(
            count=len(values), lower=values[(len(values) - 1) // 4], median=int(median(values))
        )
