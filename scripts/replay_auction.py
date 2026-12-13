"""Read local auction observations without a browser, profile or game connection."""

import argparse
import json
from dataclasses import asdict
from pathlib import Path
from statistics import mean

from cloud_nte.game.common.visual import TextHit
from cloud_nte.game.modules.auction.config import VERSION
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


def benchmark():
    report = {}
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
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--synthetic", action="store_true", help="复算两组各 85 条合成路径")
    source.add_argument("--trace", type=Path, help="诊断台保存的本地双帧 OCR JSON")
    args = parser.parse_args()
    print(
        json.dumps(
            benchmark() if args.synthetic else replay_trace(args.trace),
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
