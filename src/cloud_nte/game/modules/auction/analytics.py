"""Read-only account statistics, derived from reconciled per-match receipts."""

import json
import math
import sqlite3
from collections import defaultdict
from contextlib import closing
from pathlib import Path
from statistics import median

from cloud_nte.game.modules.auction.items import retained_tier_seven
from cloud_nte.game.modules.auction.ledger import storage_warning
from cloud_nte.game.modules.auction.rules import winning_threshold


def _snapshot(path: Path, uid: str | None, start: float, end: float):
    """Read receipts and the current charge in one transaction, even during settlement."""
    if not uid or not path.is_file():
        return [], 0, None, None, []
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
        db.execute("BEGIN")
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "sea_games" not in tables:
            return [], 0, None, None, []
        rows = [
            json.loads(row[0])
            for row in db.execute(
                """
            SELECT receipt FROM sea_games WHERE account=? AND receipt IS NOT NULL
            AND json_extract(receipt,'$.ended') >= ? AND json_extract(receipt,'$.ended') < ?
            ORDER BY json_extract(receipt,'$.ended') DESC, rowid DESC""",
                (uid, start, end),
            )
        ]
        warning = storage_warning(db, uid)
        if "auction_actions" not in tables:
            return rows, 0, None, warning, []
        unassigned = db.execute(
            """SELECT coalesce(sum(amount),0) FROM auction_actions
            WHERE account=? AND action='refill_verified' AND created>=? AND created<?""",
            (uid, start, end),
        ).fetchone()[0]
        pending = None
        if {"auction_pending", "sea_turns"} <= tables:
            current = db.execute(
                """SELECT p.run_id, p.ordinal, p.phase, a.created, a.amount
                FROM auction_pending p JOIN auction_actions a USING(account, run_id, ordinal)
                WHERE p.account=? AND p.phase=a.action""",
                (uid,),
            ).fetchone()
            if current:
                run, index, phase, created, amount = current
                last = db.execute(
                    """SELECT turn, amount FROM sea_turns WHERE account=? AND run_id=?
                    AND ordinal=? AND amount>0 ORDER BY turn DESC LIMIT 1""",
                    (uid, run, index),
                ).fetchone()
                pending = dict(
                    phase=phase,
                    created=created,
                    amount=amount,
                    bid_round=last[0] if last else None,
                    bid=last[1] if last else None,
                )
        sales = []
        if "auction_warehouse_sales" in tables:
            sales = [
                dict(mode=mode, ended=when, price=price, name=name)
                for mode, when, price, name in db.execute(
                    """SELECT mode, created, price, name FROM auction_warehouse_sales
                    WHERE account=? AND created>=? AND created<? ORDER BY created DESC""",
                    (uid, start, end),
                )
            ]
        return rows, unassigned, pending, warning, sales


def settled(path: Path, uid: str | None, start: float, end: float):
    return _snapshot(path, uid, start, end)[0]


def standalone_refills(path: Path, uid: str | None, start: float, end: float) -> int:
    """An interrupted refill may have a confirmed debit but no admission or match."""
    return _snapshot(path, uid, start, end)[1]


def account_analysis(path: Path, uid: str | None, start: float, end: float, mode=None):
    rows, unassigned, pending, warning, sales = _snapshot(path, uid, start, end)
    if mode:
        rows = [r for r in rows if r.get("mode") == mode]
        sales = [s for s in sales if s["mode"] == mode]
        unassigned = 0  # No match or mode was recorded against this debit.
    return {
        **analysis(rows, unassigned=unassigned),
        "pending": pending,
        "storage_warning": warning,
        "warehouse_sales": {
            "count": len(sales),
            "credit": sum(s["price"] for s in sales),
            "recent": sales[:30],
        },
    }


def ratio(n, d):
    return round(n / d, 2) if d else None


def _confirmed_bid(turn):
    """A later round confirms continuity of the lot, not the amount accepted."""
    return bool(
        turn.get("verified") and not turn.get("late_verified") and (turn.get("bid") or 0) > 0
    )


def closing_review(row):
    """Review one fully revealed loss. Never infer the closing round from the sale alone."""
    if (
        row["mode"] not in ("profit", "red")
        or row["won"]
        or row.get("aborted")
        or row.get("field") == "天黑了"
        or not row.get("sale_price")
        or row.get("actual_value") is None
        or not row["rounds"]
    ):
        return None
    last = row["rounds"][-1]
    number = last["round_no"]
    own = last.get("bid")
    rivals = last.get("rivals") or {}
    if (
        not _confirmed_bid(last)
        or not 1 <= number <= 5
        or len(rivals) != 3
        or any(type(n) is not int or n < 0 for n in rivals.values())
    ):
        return None
    high, second, *_ = sorted([own, *rivals.values()], reverse=True)
    if high == own or high != row["sale_price"] or high < winning_threshold(number, second):
        return None
    minimum = winning_threshold(number, high)
    return {
        "round": number,
        "minimum": minimum,
        "margin": row["actual_value"] - minimum - row["ticket"] - row["instrument_cost"],
    }


def summarize(rows, *, unassigned=0):
    matches = len(rows)
    bids = [r for r in rows if r["mode"] != "dividend" or r.get("dividend_bid")]
    wins = [r for r in bids if r["won"]]
    participated = [row for row in bids if any(_confirmed_bid(t) for t in row["rounds"])]
    active = len(participated)
    reviews = [row["closing"] for row in participated if row.get("closing")]
    # Count the winner's observed spread, not a hypothetical profit for us.
    lost_spreads = [
        row["actual_value"] - row["sale_price"]
        for row in participated
        if not row["won"] and row.get("actual_value") is not None and row.get("sale_price")
    ]
    cash = sum(r["cash_change"] for r in rows) - unassigned
    win_cash = sum(r["cash_change"] for r in wins)
    cash_gains = [r["cash_change"] for r in rows if r["cash_change"] > 0]
    cash_losses = [-r["cash_change"] for r in rows if r["cash_change"] < 0]
    seconds = sum(r["duration"] for r in rows)
    net = [r["net_income"] for r in rows]
    profit = [n for n in net if n > 0]
    loss = [-n for n in net if n < 0]
    reds = sum(
        r["red_acquired"] if r["red_acquired"] is not None else r.get("red_minimum", 0)
        for r in wins
    )
    unresolved = sum(r["red_acquired"] is None for r in wins)
    cost = sum(
        r["paid"] + r["instrument_cost"] + r["ticket"] - r["sold"]
        for r in wins
        if r["red_acquired"]
    )
    return {
        "matches": matches,
        "aborted": sum(bool(r.get("aborted")) for r in rows),
        "bidding_matches": len(bids),
        "active": active,
        "reviewed": len(reviews),
        "positive_margin": sum(r["margin"] > 0 for r in reviews),
        "below_value": sum(n > 0 for n in lost_spreads),
        "above_value": sum(n < 0 for n in lost_spreads),
        "active_win_rate": ratio(len(wins) * 100, active),
        "wins": len(wins),
        "individual_red_count": sum(len(r.get("red_sold_values", [])) for r in wins),
        "individual_red_amount": sum(sum(r.get("red_sold_values", [])) for r in wins),
        "sold_with_red": sum(r.get("sale_policy") == "sell_all" for r in wins),
        "kept_red": sum(
            bool(r["red_acquired"]) or r.get("sale_policy") in ("keep_red", "partial_red")
            for r in wins
        ),
        "unknown_red_counts": unresolved,
        "return_credit": sum(r.get("return_credit", 0) for r in wins),
        "win_rate": ratio(len(wins) * 100, len(bids)),
        "active_rate": ratio(active * 100, len(bids)),
        "net": sum(net),
        "net_hour": ratio(sum(net) * 3600, seconds),
        "worst_decile": ratio(sum(sorted(net)[: (matches + 9) // 10]), (matches + 9) // 10),
        "unassigned_refill": unassigned,
        "refill": sum(r.get("refill", 0) for r in rows) + unassigned,
        "paid": sum(r["paid"] for r in rows),
        "zero_reward": sum(r["reward"] == 0 and not r["won"] for r in rows),
        "duration_mean": ratio(seconds, matches),
        "cash": cash,
        "win_cash": win_cash,
        "positive_wins": sum(r["cash_change"] > 0 for r in wins),
        "cash_payoff": ratio(
            sum(cash_gains) * len(cash_losses), sum(cash_losses) * len(cash_gains)
        ),
        "inventory": sum(r["inventory_value"] for r in rows),
        # Old sea hall receipts can have unsold inventory of mixed quality.
        # Include fixed dividends only when a win has verified non-red proceeds.
        "red_value": sum(
            r["inventory_value"]
            for r in wins
            if (r["mode"] in ("profit", "red") or r.get("dividend_bid"))
            and (r["red_acquired"] or r.get("sale_policy") in ("keep_red", "partial_red"))
            and r["sold"]
        ),
        "cash_hour": ratio(cash * 3600, seconds),
        "red_hour": None if unresolved else ratio(reds * 3600, seconds),
        "reds": reds,
        "red_cost": None if unresolved else ratio(cost, reds),
        "seconds": round(seconds),
        "payoff": ratio(sum(profit) * len(loss), sum(loss) * len(profit)),
        "gain": ratio(sum(profit), len(profit)),
        "loss": ratio(sum(loss), len(loss)),
        "tickets": sum(r["ticket"] for r in rows),
        "instruments": sum(r["instrument_cost"] for r in rows),
        "sold": sum(r["sold"] for r in rows),
        "reward": sum(r["reward"] for r in rows),
        "missed_red": sum(
            not r["won"] and (r.get("red_total") or r.get("visible_red") or 0) > 0 for r in bids
        ),
    }


def _round_timing(turns):
    """Only compare timed submissions. Report expired attempts separately."""
    times, margins = [], []
    unsent = 0
    for t in turns:
        timing = t.get("timing_ms")
        if not isinstance(timing, dict):
            continue
        if not t.get("bid"):
            unsent += int(bool(t.get("planned")))
            continue
        elapsed, left = timing.get("to_send"), timing.get("sent_left")
        if type(elapsed) is int and type(left) is int and min(elapsed, left) >= 0:
            times.append(elapsed)
            margins.append(left)
    if not times and not unsent:
        return None
    times.sort()
    return {
        "sent": len(times),
        "unsent": unsent,
        "median_ms": round(median(times)) if times else None,
        "p95_ms": times[math.ceil(len(times) * 0.95) - 1] if times else None,
        "min_left_ms": min(margins, default=None),
    }


def analysis(rows, *, unassigned=0):
    rows = [dict(row, closing=closing_review(row)) for row in rows]
    groups = defaultdict(list)
    rounds = defaultdict(list)
    for row in rows:
        # Include below-fold targets in older reports, without rewriting the ledger.
        if row.get("won") and (kept := retained_tier_seven(row)):
            row["retained_tier_seven"] = list(kept)
        active = row["mode"] in ("red", "profit") or row.get("dividend_bid")
        ruleset = row.get("ruleset") if active else None
        groups[
            (
                row["venue"],
                row["mode"],
                row["assistant"],
                row["instrument_policy"],
                ruleset,
                row.get("red_policy"),
                row.get("red_sell_below")
                if row.get("red_policy") == "by_item" or row.get("clean_full_warehouse")
                else None,
                (row.get("warehouse_min_free") or 1) if row.get("clean_full_warehouse") else None,
                bool(row.get("warehouse_on_demand")),
                row.get("direct_sale_limit"),
                bool(row.get("warehouse_clean_at_end")),
            )
        ].append(row)
        if row["mode"] != "dividend" or row.get("dividend_bid"):
            for t in row["rounds"]:
                rounds[t["round_no"]].append((t, row))
    detail = []
    for number, items in sorted(rounds.items()):
        seen = [t["visible_red"] for t, _ in items if t.get("visible_red") is not None]
        detail.append(
            {
                "round": number,
                "timing": _round_timing(t for t, _ in items),
                "observed": len(items),
                "red_samples": len(seen),
                "has_red": sum(n > 0 for n in seen),
                "visible": ratio(sum(seen), len(seen)),
                "sent": sum(bool(t.get("bid")) for t, _ in items),
                "bids": sum(_confirmed_bid(t) for t, _ in items),
                "late_bids": sum(bool(t.get("bid") and t.get("late_verified")) for t, _ in items),
                "wins": sum(
                    r["won"] and t.get("bid") == r["paid"] and number == r["winning_round"]
                    for t, r in items
                ),
            }
        )
    return {
        "summary": summarize(rows, unassigned=unassigned),
        "groups": [
            {
                "venue": venue,
                "mode": mode,
                "assistant": assistant,
                "tools": tools,
                "red_policy": red_policy,
                "red_sell_below": threshold,
                "warehouse_min_free": reserve,
                "warehouse_on_demand": on_demand,
                "direct_sale_limit": direct_limit,
                "warehouse_clean_at_end": finish,
                "ruleset": ruleset,
                **summarize(items),
            }
            for (
                venue,
                mode,
                assistant,
                tools,
                ruleset,
                red_policy,
                threshold,
                reserve,
                on_demand,
                direct_limit,
                finish,
            ), items in groups.items()
        ],
        "rounds": detail,
        "recent": [
            {
                k: r.get(k)
                for k in (
                    "ended",
                    "venue",
                    "mode",
                    "ruleset",
                    "dividend_bid",
                    "collect_showcase",
                    "assistant",
                    "lot",
                    "field",
                    "won",
                    "sale_price",
                    "closing",
                    "actual_value",
                    "paid",
                    "sold",
                    "return_credit",
                    "cash_change",
                    "red_acquired",
                    "retained_tier_seven",
                    "red_minimum",
                    "visible_red",
                    "red_total",
                    "red_policy",
                    "clean_full_warehouse",
                    "warehouse_min_free",
                    "warehouse_on_demand",
                    "direct_sale_limit",
                    "warehouse_clean_at_start",
                    "warehouse_clean_at_end",
                    "red_sell_below",
                    "red_sold_values",
                    "red_checked_values",
                    "red_check",
                    "sale_policy",
                    "protected",
                    "red_value",
                    "rounds",
                    "ticket",
                    "reward",
                    "instruments",
                    "instrument_policy",
                    "instrument_cost",
                    "duration",
                    "skip_sent",
                    "manual_sale",
                    "reconciled",
                    "history_verified",
                    "aborted",
                    "refill",
                    "net_income",
                    "inventory_value",
                )
            }
            for r in rows[:30]
        ],
    }
