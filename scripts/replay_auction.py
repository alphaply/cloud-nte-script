"""Read local auction observations without a browser, profile or game connection."""

import argparse
import json
from dataclasses import asdict
from pathlib import Path
from statistics import mean, median
from types import SimpleNamespace

from cloud_nte.game.common.visual import TextHit
from cloud_nte.game.modules.auction.config import (
    LIVE_MODES,
    STRATEGY_FIELDS,
    VERSION,
    AuctionConfig,
)
from cloud_nte.game.modules.auction.policy import fixed_offer, ruleset_for
from cloud_nte.game.modules.auction.rules import net_result, resolve
from cloud_nte.game.modules.auction.strategy import Funds, History, Match, Snapshot, decide
from cloud_nte.game.modules.auction.vision import Sample, classify_pair


def replay_trace(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, list) or len(data) != 2:
        raise ValueError("请提供一次 auction_observe 保存的双帧 OCR 记录")
    samples = [
        Sample(
            row["video_frames"],
            row["captured_at"],
            row["digest"],
            [TextHit(**hit) for hit in row["hits"]],
            row.get("seat_no"),
            row.get("red_origins"),
            row.get("numbers"),
        )
        for row in data
    ]
    return asdict(classify_pair(*samples))


PATHS = {
    "A": (200000, 320000, 520000, 748000, 900000),
    "B": (800000, 850000, 900000, 950000, 1000000),
}
POLICIES = (80, 90, 95, "base", "shadow")


def scenarios():
    for initial in range(20, 101, 5):
        for changes in (
            (0,) * 5,
            (0, 5, 10, 15, 20),
            (0, -5, -10, -15, -20),
            (0, 10, 0, 10, 0),
            (0, -10, 0, -10, 0),
        ):
            yield [min(100, max(20, initial + x)) for x in changes]


def simulate(estimates, ratios, policy):
    """One complete synthetic tape. Reveal opposing prices only after deciding."""
    match = Match("offline", "synthetic", "lot", 0, "真珠场", "标准对局", "九原", VERSION, "金贝铢")
    funds = Funds(5500000, 2000000, 20000, 5480000)
    previous = history = prior = None
    rounds = []
    for number, estimate in enumerate((*estimates, estimates[-1]), start=1):
        view = Snapshot(
            match,
            number,
            number,
            number,
            20,
            True,
            funds.balance,
            1,
            99999999,
            1,
            0,
            estimate,
            True,
            history=history,
            overtime=number == 6,
        )
        if number == 6 and 0 not in previous.eligible_next:
            offer = None
        else:
            plan = decide(view, funds, now=number, latency=1, previous_value=prior)
            if plan.action == "withdraw" and number == 6:
                offer = 0  # Simulator withdrawal event, never a keyboard value.
            elif plan.action != "bid":
                raise ValueError(f"此合成算例应可报价，得到 {plan}")
            elif number == 6 or policy == "base":
                offer = plan.bid
            elif policy == "shadow":
                offer = plan.shadow or plan.bid
            else:
                offer = min(plan.ceiling, estimate * policy // 100)
        if number <= 5:
            high = estimate * ratios[number - 1] // 100
            rivals = (high, high * 8 // 10, high * 6 // 10)
        else:
            rivals = tuple(
                previous.bids[i] + 1 if i in previous.eligible_next else None for i in (1, 2, 3)
            )
        previous = resolve((offer, *rivals), previous)
        rounds.append(previous)
        if previous.finished:
            break
        prior = estimate
        history = History(
            number,
            offer,
            True,
            rivals,
            complete=True,
            tied_highest=number == 5 and 0 in previous.eligible_next,
            comparable=True,
        )
    net = net_result(
        won=previous.winner == 0,
        value=1000000,
        price=previous.price,
        reward=0,
        fee=20000,
        instruments=0,
    )
    return net, rounds


def metrics(runs):
    profits = [income for income, _ in runs]
    total = peak = drawdown = 0
    for net in profits:
        total += net
        peak = max(peak, total)
        drawdown = max(drawdown, peak - total)
    tail = sorted(profits)[: (len(profits) + 19) // 20]
    return {
        "mean": round(mean(profits)),
        "won": sum(rounds[-1].winner == 0 for _, rounds in runs),
        "unsold": sum(rounds[-1].winner is None for _, rounds in runs),
        "withdrawn": sum(any(r.bids[0] == 0 for r in rounds) for _, rounds in runs),
        "losses": sum(p < 0 for p in profits),
        "worst": min(profits),
        "worst_5pct_mean": round(mean(tail)),
        "max_drawdown_in_generation_order": drawdown,
    }


def simulate_live(estimates, ratios, settings):
    history, rounds = [], []
    previous = None
    for rd, estimate in enumerate((*estimates, estimates[-1]), 1):
        board = SimpleNamespace(round_no=rd, estimate=estimate, field="标准对局", assets=5_480_000)
        offer = fixed_offer(
            settings, board, starting=5_500_000, spent=20_000, history=history, reds=0, gold=0
        )
        if not 0 <= offer.amount <= offer.ceiling <= 1_980_000:
            raise ValueError("合成路径报价越界")
        if rd == 6:
            bids = tuple(
                (offer.amount if i == 0 else previous.bids[i] + 1)
                if i in previous.eligible_next
                else None
                for i in range(4)
            )
        else:
            high = estimate * ratios[rd - 1] // 100
            bids = (offer.amount, high, high * 8 // 10, high * 6 // 10)
        previous = resolve(bids, previous)
        rounds.append(previous)
        if previous.finished:
            break
        history.append(
            dict(
                round_no=rd,
                estimate=estimate,
                bid=offer.amount,
                verified=True,
                rivals=dict(enumerate(bids[1:], 1)),
            )
        )
    return net_result(
        won=previous.winner == 0,
        value=1_000_000,
        price=previous.price,
        reward=0,
        fee=20_000,
        instruments=0,
    ), rounds


def benchmark():
    report = {}
    settings = [
        AuctionConfig(mode=mode, assistant=helper, instruments="off", spend_limit=2_000_000)
        for mode, helper in (("profit", "小吱"), ("red", "哈尼娅"), ("red", "小吱"))
    ]
    for label, path in PATHS.items():
        results = {
            policy: [simulate(path, ratios, policy) for ratios in scenarios()]
            for policy in POLICIES
        }
        delta = [b[0] - a[0] for a, b in zip(results[90], results["shadow"])]
        report[label] = {
            "synthetic": True,
            "paths": len(delta),
            "policies": {str(p): metrics(runs) for p, runs in results.items()},
            "shadow_vs_90": {
                "better": sum(d > 0 for d in delta),
                "equal": delta.count(0),
                "worse": sum(d < 0 for d in delta),
                "mean_delta": round(mean(delta)),
                "decreasing_opponents": round(mean(delta[2::5])),
            },
        }
        for config in settings:
            report[label][ruleset_for(config)] = {
                config.mode: metrics([simulate_live(path, ratios, config) for ratios in scenarios()])
            }
    return report


def replay_offer(row, turn, bids):
    settings = AuctionConfig(
        mode=row["mode"],
        venue=row["venue"],
        assistant=row["assistant"],
        **{key: row[key] for key in STRATEGY_FIELDS if key in row},
    )
    board = SimpleNamespace(
        round_no=turn["round_no"],
        estimate=turn["estimate"],
        field=row["field"],
        assets=turn["available"],
    )
    return fixed_offer(
        settings,
        board,
        reds=turn.get("visible_red"),
        gold=turn.get("visible_gold"),
        scanned_rows=turn.get("scanned_rows"),
        reference=turn.get("unseen_reference"),
        history=bids,
        instruments=turn.get("instrument_cost", 0),
        starting=board.assets,
        spent=0,
        targets=turn.get("targets", ()),
    )


def compare_snapshots(rows):
    """Price each historical panel separately, never simulate a changed path or a win."""
    prices = []
    for row in rows:
        if row.get("aborted"):
            continue
        for i, turn in enumerate(row["rounds"]):
            if (
                turn.get("planned") is None
                or turn.get("available") is None
                or turn.get("estimate") is None
                or turn["round_no"] != i + 1
            ):
                continue
            offer = replay_offer(row, turn, row["rounds"][:i])
            prices.append(
                (
                    turn["round_no"],
                    turn["planned"],
                    offer.amount,
                    0 <= offer.amount <= offer.ceiling <= turn["available"],
                )
            )
    late = [(old, new) for rd, old, new, _ in prices if 3 <= rd <= 5]
    return {
        "panels": len(prices),
        "over_budget": sum(not ok for *_, ok in prices),
        "late_panels": len(late),
        "late_original_median": median(a for a, _ in late) if late else None,
        "late_repriced_median": median(b for _, b in late) if late else None,
        "late_original_1m_to_1_5m": sum(1_000_000 <= a <= 1_500_000 for a, _ in late),
        "late_repriced_1m_to_1_5m": sum(1_000_000 <= b <= 1_500_000 for _, b in late),
    }


def replay_receipts(rows: list[dict]) -> dict:
    """Evaluate an observed prefix only. Never synthesize a win from a changed offer."""
    paid = [r for r in rows if r.get("mode") in LIVE_MODES and r.get("version") == VERSION]
    errors, turns = [], []
    changed = incomplete = 0
    for index, row in enumerate(sorted(rows, key=lambda r: r["ended"]), 1):
        if row.get("mode") not in LIVE_MODES or row.get("version") != VERSION or row.get("aborted"):
            continue
        settings = AuctionConfig(mode=row["mode"], venue=row["venue"], assistant=row["assistant"])
        bids = []
        for turn in row["rounds"]:
            number = turn["round_no"]
            if (
                turn.get("planned") is None
                or turn.get("available") is None
                or turn.get("estimate") is None
                or number != len(bids) + 1
            ):
                incomplete += 1
                break
            # The effective cap already includes the wallet, ticket, refill,
            # previous gross charges and cash floor as observed before input.
            offer = replay_offer(row, turn, bids)
            turns.append(
                {
                    "match": index,
                    "ruleset": ruleset_for(settings),
                    "round": number,
                    "observed_plan": turn["planned"],
                    "replay_plan": offer.amount,
                    "estimate": offer.value,
                    "rival": offer.rival,
                    "target": offer.target,
                    "ceiling": offer.ceiling,
                    "within_budget": 0 <= offer.amount <= offer.ceiling <= turn["available"],
                }
            )
            # Use the outcome only for scoring. Opposing bids only become
            # visible to the next decision after this round is reproduced.
            if row.get("actual_value") is not None:
                errors.append(abs(offer.value - row["actual_value"]))
            if offer.amount != turn["planned"]:
                changed += 1
                break
            if not offer.amount or not turn.get("verified") or turn.get("bid") != offer.amount:
                break
            bids.append(turn)
    return {
        "paid_matches": len(paid),
        "aborted": sum(bool(r.get("aborted")) for r in paid),
        "matches_with_priced_prefix": len({t["match"] for t in turns}),
        "pearl_independent_panels": compare_snapshots([r for r in paid if r["venue"] == "真珠场"]),
        "rulesets": sorted({t["ruleset"] for t in turns}),
        "evaluated_rounds": len(turns),
        "changed_matches": changed,
        "incomplete_prefixes": incomplete,
        "over_budget": sum(not t["within_budget"] for t in turns),
        "mean_absolute_error": round(mean(errors)) if errors else None,
        "rounds": turns,
    }


def _recovered_rivals(turns, panel, proof):
    """A recovered receipt can omit a full reveal preserved by the diagnostic pair."""
    number = panel.get("round_no")
    turn = turns.get(number)
    seat = panel.get("seat_no")
    rivals = panel.get("rival_bids")
    digits = proof.get("digits")
    if (
        not turn
        or not turn.get("verified")
        or not turn.get("bid")
        or "rivals" in turn
        or seat not in (1, 2, 3, 4)
        or panel.get("event") != "panel"
        or panel.get("phase") != "revealed"
        or panel.get("estimate") != turn.get("estimate")
        or panel.get("displayed_bid") != turn["bid"]
        or proof.get("event") != "paired_read"
        or proof.get("stage") != "reveal"
        or proof.get("phase") != "revealed"
        or proof.get("round_no") != number
        or not isinstance(rivals, dict)
        or set(rivals) != {"1", "2", "3", "4"} - {str(seat)}
        or any(type(v) is not int or v < 0 for v in rivals.values())
        or turns.get(number + 1, {}).get("rival") != max(rivals.values())
        or not isinstance(digits, list)
        or len(digits) != 2
    ):
        return
    expected = {**rivals, str(seat): turn["bid"]}
    if all(
        isinstance(s, dict) and all(s.get(f"seat_{i}") == v for i, v in expected.items())
        for s in digits
    ):
        turn["rivals"] = dict(rivals)


def enrich_turns(row, events):
    """Use the original pre-submit cap, never infer it from a post-match wallet."""
    from cloud_nte.game.modules.auction.loadout import TOOLS

    if any(
        e.get("match_index") != row["match_index"]
        or e.get("mode") != row["mode"]
        or e.get("version") != row["version"]
        for e in events
    ):
        return
    decisions, instruments = {}, {}
    turns = {t["round_no"]: t for t in row["rounds"]}
    for i, event in enumerate(events):
        kind = event["event"]
        if kind in {"closed", "stopped"}:
            break
        number = event.get("round_no")
        if number not in turns:
            continue
        turn = turns[number]
        if row.get("reconciled") and kind == "panel" and i + 1 < len(events):
            _recovered_rivals(turns, event, events[i + 1])
        if kind == "instrument_intent" and number not in decisions:
            if event["name"] not in TOOLS:
                return
            instruments[number] = TOOLS[event["name"]]
        if (
            kind == "decision"
            and event["estimate"] == turn.get("estimate")
            and event["amount"] == turn.get("planned")
        ):
            decisions[number] = sum(instruments.values())
        if (
            kind == "bid_intent"
            and number in decisions
            and event["estimate"] == turn.get("estimate")
            and event["bid"] == turn.get("planned")
            and event.get("remaining", 0) >= event["bid"]
        ):
            turn.setdefault("available", event["remaining"])
            turn.setdefault("instrument_cost", decisions[number])


def replay_ledger(path, uid, history=None):
    import hashlib
    import sqlite3
    from contextlib import closing

    rows = []
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        if not uid:
            accounts = db.execute(
                "SELECT DISTINCT account FROM sea_games WHERE receipt IS NOT NULL LIMIT 2"
            ).fetchall()
            if len(accounts) != 1:
                raise ValueError("账本未唯一对应一个账号，请指定 --uid")
            uid = accounts[0][0]
        for run, index, raw in db.execute(
            "SELECT run_id,ordinal,receipt FROM sea_games WHERE account=? AND receipt IS NOT NULL",
            (uid,),
        ):
            row = json.loads(raw)
            if not row.get("ended"):
                continue
            if (
                history
                and row["mode"] in LIVE_MODES
                and (
                    row.get("reconciled") or any(t.get("available") is None for t in row["rounds"])
                )
            ):
                key = hashlib.sha256(f"{uid}/{run}".encode()).hexdigest()[:24]
                log = history / f"{key}-{index:04d}.jsonl"
                if log.is_file() and row["match_index"] == index:
                    enrich_turns(row, [json.loads(line) for line in log.read_text().splitlines()])
            rows.append(row)
    return replay_receipts(rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--synthetic", action="store_true", help="复算两组各 85 条合成路径")
    source.add_argument("--trace", type=Path, help="诊断台保存的本地双帧 OCR JSON")
    source.add_argument("--ledger", type=Path, help="按时间回放已核账局，报价变化后不推算后续回合")
    parser.add_argument("--uid", help="账本有多个账号时指定其中一个")
    parser.add_argument(
        "--history", type=Path, help="可选诊断目录，补读报价前可用金额及中断后缺失的四席揭价"
    )
    args = parser.parse_args()
    if args.history and not args.ledger:
        parser.error("--history 需与 --ledger 一起使用")
    if args.ledger:
        result = replay_ledger(args.ledger, args.uid, args.history)
    else:
        result = benchmark() if args.synthetic else replay_trace(args.trace)
    print(
        json.dumps(
            result,
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
