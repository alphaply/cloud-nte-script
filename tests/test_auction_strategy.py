from dataclasses import replace

import pytest

from cloud_nte.game.modules.auction.config import ASSISTANTS, FIELDS, VERSION
from cloud_nte.game.modules.auction.strategy import (
    Fact,
    Funds,
    History,
    Match,
    Snapshot,
    decide,
    proven_value,
)
from scripts.replay_auction import PATHS, benchmark, simulate

MATCH = Match("user", "m", "lot", 0, "真珠场", "标准对局", "小吱", VERSION, "金贝铢")
BANK = Funds(5500000, 500000, 25000, 5475000)
BOARD = Snapshot(MATCH, 1, 1, 42, 20, True, BANK.balance, 1, 1000000, 1, 0, 520000, True)


def quote(view=BOARD, bank=BANK, previous=None):
    return decide(view, bank, now=42.1, latency=0.5, previous_value=previous)


def fact(quality, kind, value, **kwargs):
    return replace(Fact("m", 1, 40, "公开", quality, kind, value), **kwargs)


def test_no_sunk_cost_double_count_or_automatic_income_recycling():
    assert (quote().bid, quote().ceiling) == (468000, 475000)
    assert quote(bank=replace(BANK, committed=10000)).bid == 465000
    assert (
        quote(replace(BOARD, minimum=466000), replace(BANK, committed=10000)).action == "withdraw"
    )
    assert quote(bank=replace(BANK, reserve=5400000)).bid == 75000
    assert quote(replace(BOARD, balance=6250000), replace(BANK, balance=6250000)).ceiling == 475000
    assert quote(replace(BOARD, balance=5474999)).action == "pause"
    assert quote(replace(BOARD, winner_fee=25000)).bid == 450000
    assert quote(bank=replace(BANK, limit=0)).action == "observe"


def test_estimation_merges_counts_means_identity_and_duplicate_calls_without_leakage():
    facts = (
        fact("紫", "count", 4),
        fact("紫", "mean", 20000),
        fact("金", "count", 3),
        fact("金", "mean", 100000),
        fact("金", "item", 120000, position="a", source="小吱"),
        fact("金", "item", 120000, position="a", source="曳尔沐"),
        fact("红", "total", 999999, round_no=3),
        fact("红", "total", 999999, seen_at=100),
        fact("红", "total", 999999, match_id="next"),
        fact("灰", "item", 999999, position="b"),
    )
    view = replace(BOARD, estimate=320000, facts=facts)
    decision = quote(view)
    assert (decision.lower, decision.bid, decision.confidence) == (380000, 342000, "高")
    assert quote(replace(view, estimate=None)).lower == 380000
    assert quote(replace(view, facts=facts + (fact("", "rare_count", 6),))).action == "pause"
    assert (
        quote(replace(view, facts=facts + (fact("金", "item", 1, position="a"),))).action == "pause"
    )
    assert quote(replace(view, facts=facts + (fact("金", "total", 300002),))).lower == 380002
    assert quote(replace(view, facts=facts + (fact("金", "total", 300003),))).action == "pause"


@pytest.mark.parametrize("quality", ["紫", "金"])
def test_bonus_adjusted_once_only(quality):
    match = replace(MATCH, field=quality + "色加倍")
    item = fact(quality, "item", 1000, position="a", basis="catalogue")
    view = replace(
        BOARD, match=match, facts=(item, replace(item, value=2000, basis="adjusted")), estimate=1700
    )
    assert proven_value(view)[0] == 2000
    assert quote(replace(view, facts=(replace(item, basis="unknown"),))).action == "pause"


def test_increment_and_budget_never_round_up_past_cap():
    assert quote(replace(BOARD, minimum=9, step=100, maximum=1000)).bid == 909
    assert quote(replace(BOARD, minimum=470000)).bid == 470000
    assert quote(replace(BOARD, minimum=475001)).action == "withdraw"
    assert (
        quote(replace(BOARD, minimum=1, step=100, estimate=10, winner_fee=9)).action == "withdraw"
    )
    assert quote(replace(BOARD, estimate=0)).action == "withdraw"
    assert quote(replace(BOARD, estimate=None)).action == "pause"


@pytest.mark.parametrize(
    "change",
    [
        {"eligible": False},
        {"verified": False},
        {"seconds": 1},
        {"round_no": 7},
        {"estimate": -1},
        {"step": 0},
        {"balance": None},
        {"phase": "settlement"},
        {"minimum": 0},
        {"winner_fee": None},
        {"captured_at": 50},
        {"captured_at": None},
        {"seconds": None},
        {"captured_at": 38},
        {"seconds": float("nan")},
        {"match": replace(MATCH, version="other")},
        {"match": replace(MATCH, field="加倍!!!")},
        {"match": replace(MATCH, assistant="新角色")},
        {"match": replace(MATCH, currency="珍珠贝")},
        {"match": replace(MATCH, lot="")},
    ],
)
def test_unconfirmed_inputs_never_quote(change):
    assert quote(replace(BOARD, **change)).action == "pause"


def test_shadow_is_never_executed_and_dark_prices_are_ignored():
    h = History(2, 288000, True, (224000, 100000, 150000), True, comparable=True)
    snap = replace(BOARD, round_no=3, history=h, ev=999999999)
    plan = quote(snap, previous=320000)
    assert plan.bid == 468000 and plan.shadow == 473201 and plan.ceiling == 475000
    for field in FIELDS:
        result = quote(replace(snap, match=replace(MATCH, field=field)), previous=320000)
        assert result.bid == 468000
        if field in {"天黑了", "紧迫危机"}:
            assert result.shadow is None
    for assistant in ASSISTANTS:
        assert quote(replace(BOARD, match=replace(MATCH, assistant=assistant))).bid == 468000
    assert quote(replace(snap, history=replace(h, complete=False)), previous=320000).shadow is None
    assert quote(replace(snap, history=replace(h, round_no=3)), previous=320000).action == "pause"
    assert quote(snap, previous=5200000).action == "pause"
    assert quote(snap, previous=52000).action == "pause"


def test_overtime_requires_tie_and_one_more_legal_step():
    history = History(5, 470001, True, tied_highest=True)
    overtime = replace(BOARD, round_no=6, history=history, overtime=True, step=1000)
    assert quote(overtime).bid == 471001
    assert quote(replace(overtime, overtime=False)).action == "pause"
    conflict = replace(history, complete=True, rivals=(1, 2, 3))
    assert quote(replace(overtime, history=conflict)).action == "pause"
    assert quote(replace(overtime, history=replace(history, tied_highest=False))).action == "pause"
    assert quote(replace(overtime, history=replace(history, own=474001))).action == "withdraw"


def test_paired_synthetic_reproduction_and_counterexample():
    report = benchmark()
    for case, expected in {
        "A": [435247, 478259, 494953, 478259, 483410],
        "B": [194118, 157647, 132500, 157647, 158391],
    }.items():
        assert report[case]["paths"] == 85 and report[case]["synthetic"]
        assert set(report[case]["pearl-17"]) == {"profit"}
        assert set(report[case]["pearl-18"]) == {"red"}
        assert set(report[case]["pearl-19"]) == {"red"}
        assert [r["mean"] for r in report[case]["policies"].values()] == expected
        assert [report[case]["shadow_vs_90"][key] for key in ("better", "equal", "worse")] == [
            3,
            77,
            5,
        ]
    assert report["A"]["shadow_vs_90"]["decreasing_opponents"] == -1846
    for ratios, delta in (([70] * 5, 199999), ([95, 90, 85, 80, 75], -26181)):
        base, actual = simulate(PATHS["A"], ratios, "base")
        candidate, _ = simulate(PATHS["A"], ratios, "shadow")
        assert candidate - base == delta
        assert actual[2].bids[0] == 468000


@pytest.mark.parametrize("own,rival", [(200001, 100000), (100000, 200001)])
def test_revealed_early_hammer_vetoes_contradictory_new_board(own, rival):
    history = History(1, own, True, (rival, 99999, 1), True)
    assert quote(replace(BOARD, round_no=2, history=history)).action == "pause"
