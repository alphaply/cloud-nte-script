"""Additional paid-hall scenarios, including settlement and interrupted operations."""

import time
from dataclasses import replace
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from cloud_nte.game.modules.auction import task
from cloud_nte.game.modules.auction.analytics import account_analysis, analysis, settled
from cloud_nte.game.modules.auction.config import AuctionConfig
from cloud_nte.game.modules.auction.ledger import SessionBook
from cloud_nte.game.modules.auction.loadout import choose_tool
from cloud_nte.game.modules.auction.policy import (
    fixed_offer,
    ruleset_for,
    spendable,
    stop_reason,
)
from cloud_nte.game.modules.auction.sale import stitch
from cloud_nte.game.modules.auction.session import run_session
from cloud_nte.game.modules.auction.vision import Sample, classify_pair
from cloud_nte.runtime.browser import TaskError
from tests.test_auction_live import board, final_card, hall, hit, keypad, modal, sea_game, wallet


def paid(**kwargs):
    return AuctionConfig.model_validate({"mode": "profit", "venue": "珊瑚场", **kwargs})


@pytest.mark.parametrize(
    "options",
    [
        dict(mode="dividend", venue="真珠场"),
        dict(mode="dividend", instruments="stock"),
        dict(mode="dividend", red_target=1),
        dict(spend_limit=0),
        dict(spend_limit=5000),
        dict(run_by="goal"),
        dict(venue="海贝场"),
        dict(red_target=True),
        dict(balance_goal=8000, balance_floor=8000),
        dict(minutes=421),
        dict(max_matches=1000),
    ],
)
def test_reject_unsafe_config(options):
    with pytest.raises(ValidationError):
        paid(**options)


def test_modes_and_stopping():
    assert paid().spend_limit is None and paid().helper == "小吱"
    assert AuctionConfig(mode="red").helper == "哈尼娅"
    assert AuctionConfig(spend_limit=5000000).mode == "observe"
    info = dict(matches=0, elapsed=0, reds=0, assets=2_000_000, spent=0)

    def reason(config, **after):
        return stop_reason(config, **{**info, **after})

    assert not reason(paid())
    assert reason(paid(), matches=1)
    assert not reason(paid(run_by="time"), matches=1, elapsed=1799)
    assert reason(paid(run_by="time"), matches=1, elapsed=1800)
    for key, after in [
        ("red_target", {"reds": 3}),
        ("balance_goal", {"assets": 3_000_000}),
        ("balance_floor", {"assets": 1_000_000}),
    ]:
        config = paid(
            mode="red" if key == "red_target" else "profit",
            run_by="goal",
            **{key: next(iter(after.values()))},
        )
        assert not reason(config, matches=15)
        assert reason(config, **after)
    assert "全卖" in reason(paid(red_target=1))
    assert reason(paid(), remaining=90)
    assert reason(paid(), assets=999_999)
    assert reason(paid(balance_floor=1_995_000))
    assert spendable(paid(balance_floor=1_800_000), 2_000_000, 5000) == 200_000
    assert spendable(paid(spend_limit=500_000), 3_000_000, 410_000) == 90_000


def pearl(
    rd=1,
    *,
    mode="profit",
    reds=0,
    gold=0,
    estimate=12_000,
    history=(),
    field="标准对局",
    targets=(),
    instruments=0,
    venue="真珠场",
    **limits,
):
    current = SimpleNamespace(round_no=rd, estimate=estimate, assets=40_000_000, field=field)
    return fixed_offer(
        AuctionConfig(mode=mode, venue=venue, **limits),
        current,
        starting=40_020_000,
        spent=20_000,
        history=list(history),
        reds=reds,
        gold=gold,
        instruments=instruments,
        targets=targets,
    )


def previous(rd, rival, **extra):
    return dict(round_no=rd - 1, verified=True, rivals={"1": rival, "3": 0, "4": 1}, **extra)


@pytest.mark.parametrize("mode,base,coral", [("profit", 450000, 180000), ("red", 510000, 220000)])
def test_opening_defense_and_verified_hold(mode, base, coral):
    assert ruleset_for(AuctionConfig(mode=mode)) == "pearl-3"
    assert ruleset_for(paid(mode=mode)) == "coral-3"
    options = dict(mode=mode, assistant="小吱")
    assert pearl(**options).amount == base - 20000
    assert pearl(**options, venue="珊瑚场").amount == coral - 5000
    expected = base * 102 // 100 - 20000
    assert pearl(2, **options).amount == expected
    prior = previous(2, 900001)
    assert pearl(2, **options, history=[prior]).amount == 562612
    for bad in [
        dict(prior, verified=False),
        dict(prior, round_no=0),
        dict(prior, rivals={"1": 900001}),
        previous(2, 1100000),
    ]:
        assert pearl(2, **options, history=[bad]).amount == expected
    assert pearl(2, **options, history=[prior], field="天黑了").rival is None
    assert pearl(1, **options, estimate=0).amount == 0
    assert pearl(1, **options, estimate=1_000_000).reason == "估价决胜"
    assert pearl(2, **options, history=[previous(2, 100, estimate=1_200_000)]).reason != "试探防守"
    assert pearl(1, mode=mode, assistant="哈尼娅", reds=1).reason == "估价决胜"
    assert pearl(2, mode=mode, assistant="哈尼娅").reason == "估价决胜"


@pytest.mark.parametrize(
    "estimate,value,low,high",
    [
        (1, 700001, 95, 108),
        (300000, 1000000, 94, 103),
        (1000000, 1000000, 94, 103),
        (2000000, 2000000, 85, 90),
        (5000000, 5000000, 75, 80),
        (10000000, 10000000, 50, 55),
        (20000000, 20000000, 50, 55),
        (20000001, 20000001, 32, 35),
    ],
)
def test_curve_boundaries(estimate, value, low, high):
    for mode, pct in [("profit", low), ("red", high)]:
        result = pearl(3, mode=mode, estimate=estimate, instruments=10_000)
        assert result.value == value
        assert result.ceiling == value * pct * 104 // 10_000 - 30_000
        assert 0 < result.amount <= result.ceiling and result.amount % 1000


@pytest.mark.parametrize("rd,ratio", [(2, 16), (3, 13), (4, 11), (5, 10)])
def test_strict_threshold_and_previous_prices_only(rd, ratio):
    rival = {2: 600000, 3: 800000, 4: 1000000, 5: 1100000}[rd]
    prior = previous(rd, rival)
    result = pearl(rd, estimate=1200000, history=[prior])
    assert result.target == (rival * ratio // 10 if rd != 5 else rival * 104 // 100) + 1
    assert result.amount == result.target + (111 if rd >= 3 else 0)
    assert pearl(rd, history=[prior], field="天黑了").rival is None
    assert pearl(rd, history=[dict(prior, verified=False)]).rival is None
    assert pearl(rd, history=[dict(prior, round_no=rd - 2)]).rival is None
    assert pearl(rd, history=[dict(prior, rivals={"3": 260921})]).rival is None


def test_compensation_and_visibility_do_not_replace_evidence():
    assert pearl(3, estimate=1, reds=3, gold=5).value == 1100000
    assert pearl(3, estimate=907065, reds=4, gold=3).value == 1607065
    assert pearl(3, estimate=1, venue="珊瑚场").value == 280001
    assert pearl(3, estimate=1300000, reds=1) == pearl(3, estimate=1300000, reds=None)
    assert (
        pearl(3, estimate=1300000, reds=1).ceiling
        < pearl(3, estimate=1300000, targets=("永恒之心",)).ceiling
    )


def test_hold_final_buffer_and_ties_require_evidence():
    assert pearl(3, estimate=80000, history=[previous(3, 900000)]).amount == 692308 + 111
    assert pearl(4, history=[previous(4, 9000000)]).amount == pearl(4).amount
    assert pearl(5, history=[previous(5, 900000)]).amount == pearl(5).amount
    assert pearl(6).amount == 0
    fifth = previous(6, 700000, bid=700000)
    assert pearl(6, history=[fifth]).amount == 700001
    assert pearl(6, history=[dict(fifth, verified=False)]).amount == 0
    assert pearl(6, history=[dict(fifth, bid=600000)]).amount == 0
    assert pearl(6, history=[fifth], spend_limit=720000).amount == 0


@pytest.mark.parametrize("mode,heart,wave", [("profit", 150000, 600000), ("red", 250000, 990000)])
def test_premium_budget_and_conditions(mode, heart, wave):
    for target, estimate, premium in [("永恒之心", 1300000, heart), ("碧波天垂", 11000000, wave)]:
        opts = dict(mode=mode, estimate=estimate)
        base = pearl(**opts)
        with_target = pearl(**opts, targets=(target,))
        assert with_target.ceiling == base.ceiling + premium
        assert pearl(**opts, targets=(target,), field="福利多多") == with_target
        assert pearl(**opts, targets=(target,), spend_limit=350111).amount == 330111
        assert pearl(**opts, targets=(target,), balance_floor=39999990).amount == 10
        assert (
            pearl(**opts, targets=(target,), instruments=10000).amount == with_target.amount - 10000
        )
        assert pearl(mode=mode, estimate=estimate - 1, targets=(target,)) == pearl(
            mode=mode, estimate=estimate - 1
        )
        seen = dict(round_no=1, verified=True, targets=(target,), estimate=estimate)
        assert pearl(3, **opts, history=[dict(seen, estimate=estimate - 1)]) == pearl(3, **opts)
        assert pearl(3, **opts, targets=(target,), history=[seen]) == pearl(
            3, **opts, history=[seen]
        )
    assert pearl(field="福利多多", mode=mode).amount < pearl(mode=mode).amount
    assert pearl(field="福利多多", mode=mode, estimate=5000000) == pearl(
        mode=mode, estimate=5000000
    )
    assert pearl(field="加倍!!!", mode=mode).amount == pearl(mode=mode).amount + 450000
    assert (
        pearl(field="金色加倍", venue="珊瑚场", mode=mode).amount
        == pearl(venue="珊瑚场", mode=mode).amount + 250000
    )
    assert pearl(field="加倍!", mode=mode) == pearl(mode=mode)
    rank = previous(3, 999999, rank=3)
    dark = dict(mode=mode, field="天黑了", estimate=2000000)
    high = pearl(3, history=[rank], **dark)
    assert (
        high.rival is None and high.amount % 10000 == 0 and high.ceiling > pearl(3, **dark).ceiling
    )
    assert pearl(3, history=[dict(rank, verified=False)], **dark) == pearl(3, **dark)


def test_tails_respect_small_headroom_and_dark_badge_precision():
    from cloud_nte.game.modules.auction.policy import price_with_tail

    assert price_with_tail(820_889, 900_000, 3, False) == 820_999
    assert price_with_tail(820_000, 820_001, 4, False) == 820_001
    assert price_with_tail(820_000, 820_000, 5, True) == 819_990
    assert price_with_tail(1_004_920, 1_004_920, 5, True) == 1_000_000


def test_stock_policy_obeys_coverage_time_and_explicit_mode():
    b = SimpleNamespace(field="标准对局", round_no=1, seconds=38, estimate=50000)
    kit = {"超级品鉴仪器", "超级鉴定仪器"}
    assert choose_tool(paid(), b, 0, kit) is None
    assert choose_tool(paid(instruments="stock"), b, 0, kit) == "超级鉴定仪器"
    assert choose_tool(paid(instruments="refill", mode="red"), b, 0, kit) == "超级鉴定仪器"
    assert choose_tool(paid(mode="red"), b, 0, {"超级品鉴仪器"}) is None
    assert (
        choose_tool(paid(mode="red"), SimpleNamespace(**{**vars(b), "estimate": 1000000}), 0, kit)
        is None
    )
    b.round_no = 2
    assert choose_tool(paid(instruments="stock", mode="red"), b, 2, kit) is None
    assert choose_tool(paid(instruments="stock", mode="red"), b, None, kit) is None
    b.seconds = 18
    assert choose_tool(paid(instruments="stock"), b, 0, kit) is None


def test_numeric_template_conflict_cannot_submit():
    a = Sample(1, 1, "a", keypad("1,100,000"), 2, numbers={"amount": 110000})
    other = replace(a, digest="b", video_frames=2, captured_at=2)
    assert classify_pair(a, other).phase == "unknown"


def test_live_third_round_clue_does_not_replace_round_heading():
    first = Sample(
        1,
        1,
        "a",
        [
            *board(number=3),
            hit("显示第一回合展示的8件藏品", 0.46, 0.736),
            hit("本局内所有金色品质藏品的平均价值为128，453。", 0.51, 0.32),
        ],
        2,
    )
    second = replace(first, video_frames=2, captured_at=2, digest="b")
    scene = classify_pair(first, second)
    assert scene.phase == "bidding" and scene.round_no == 3
    assert scene.estimate == 31000
    assert classify_pair(first, replace(second, numbers={"estimate": 310000})).phase == "unknown"


def test_rounded_badge_is_only_corroboration_for_full_reveal():
    first = Sample(1, 1, "a", [*board(button="666.67K"), hit("666,666", 0.16, 0.398)], 2)
    second = replace(first, video_frames=2, captured_at=2, digest="b")
    assert classify_pair(first, second).displayed_bid == 666666
    assert classify_pair(first, replace(second, hits=board(button="666.67K"))).displayed_bid is None
    assert classify_pair(first, replace(second, seat_no=1)).displayed_bid is None
    short = replace(first, hits=[*board(button="78.1K"), hit("78,096", 0.16, 0.398)])
    assert classify_pair(short, replace(second, hits=short.hits)).displayed_bid == 78096
    wrong = replace(short, hits=[*board(button="78.1K"), hit("78,060", 0.16, 0.398)])
    assert classify_pair(wrong, replace(second, hits=wrong.hits)).displayed_bid is None


def test_dark_rank_requires_own_highlight_badge_and_hall():
    hits = [replace(h, text="天黑了") if h.text == "加倍！" else h for h in board(button="18.75K")]
    a = Sample(1, 1, "a", hits + [hit("第3名", 0.164, 0.247)], 1)
    b = replace(a, digest="b", video_frames=2, captured_at=2)
    result = classify_pair(a, b)
    assert (result.phase, result.rank, result.displayed_bid) == ("ranked", 3, 18750)
    for h in (hits, [*board(button="18.75K"), a.hits[-1]], [*hits, hit("第2名", 0.16, 0.398)]):
        assert classify_pair(a, replace(b, hits=h)).rank is None


def test_cell_count_is_not_an_item_count_or_a_guaranteed_price():
    a = Sample(1, 1, "a", board() + [hit("本局内所有金色品质藏品的所占格数为33。", 0.48, 0.31)], 2)
    b = replace(a, digest="b", video_frames=2, captured_at=2)
    info = classify_pair(a, b)
    offer = fixed_offer(paid(), info, starting=1200000, spent=5000, history=[], reds=0, gold=0)
    assert offer.value == 311000


def test_stitch_exact_offset_and_reject_black_rows():
    np = pytest.importorskip("numpy")
    pixels = np.random.default_rng(19).integers(0, 200, (361, 282, 3), dtype=np.uint8)
    assert np.array_equal(stitch(pixels[:281], pixels[80:]), pixels)
    assert stitch(pixels[:281], np.zeros_like(pixels[:281])) is None


def coral(balance, name="小吱"):
    return [
        *(
            replace(h, text="当前：珊瑚场") if h.text.startswith("当前") else h
            for h in wallet(hall(), balance)
        ),
        hit(name, 0.903, 0.835),
    ]


TICKET = modal("匹配成功后将扣除入场费5,000，是否继续？")


def coral_steps(amount):
    return [
        TICKET,
        wallet(board(), 1195000),
        wallet(keypad("可输入范围0~1,195,000", seconds=33), 1195000),
        wallet(keypad(f"{amount:,}", seconds=26), 1195000),
    ]


async def test_paid_loss_is_not_a_win_and_rewards_never_restore_spend_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(task, "red_corners", lambda grid: ())
    game = sea_game(
        tmp_path,
        monkeypatch,
        coral(1200000),
        *coral_steps(5000),
        final_card(assets=1196000, reward=1000, price=50000, value=40000),
        coral(1196000),
    )
    result = await run_session(game, paid(max_matches=10, spend_limit=10000))
    assert result.details["won_matches"] == 0 and result.details["matches"] == 1
    assert result.details["cash_change"] == result.details["net_income"] == -4000
    assert result.details["spent"] == 5000 and "额度" in result.details["stop_reason"]
    rows = settled(tmp_path / "auction.sqlite3", "account", 0, time.time() + 5)
    assert len(rows) == 1 and rows[0]["paid"] == 0 and rows[0]["sold"] == 0
    assert not settled(tmp_path / "auction.sqlite3", "other", 0, time.time() + 5)
    assert analysis(rows)["summary"]["reward"] == 1000


async def test_interruption_freezes_ticket_before_another_run(tmp_path, monkeypatch):
    game = sea_game(tmp_path, monkeypatch, coral(1200000), TICKET, board())
    with pytest.raises(TaskError, match="资产"):
        await run_session(game, paid())
    book = SessionBook(game.ctx)
    report = account_analysis(book.path, "account", 0, time.time() + 5)
    assert report["pending"]["phase"] == "admission"
    assert report["pending"]["amount"] == 5000
    assert report["summary"]["cash"] == report["summary"]["matches"] == 0
    assert account_analysis(book.path, "other", 0, time.time() + 5)["pending"] is None
    book.reserve(1, 1, 60000)
    pending = account_analysis(book.path, "account", 0, 1)["pending"]
    assert pending["bid"] == 60000 and pending["bid_round"] == 1
    assert "run_id" not in pending and "account" not in pending
    game.ctx.run_id = "second"
    with pytest.raises(TaskError, match="未核对"):
        SessionBook(game.ctx).begin()


@pytest.mark.parametrize(
    "mode,red_value,wrong,protected",
    [
        ("red", 500000, False, False),
        ("red", 499999, False, False),
        ("red", 499999, True, False),
        ("red", 499999, False, True),
        ("profit", 900000, False, False),
        ("profit", 900000, False, True),
    ],
)
async def test_paid_red_settlement_matches_only_local_sale_and_stops(
    tmp_path, monkeypatch, mode, red_value, wrong, protected
):
    name = "哈尼娅" if mode == "red" else "小吱"
    price, nonred = (405400 if mode == "red" else 175000), 7000
    sell_all = mode == "profit" or (red_value < 500000 and not protected)
    if protected:
        monkeypatch.setattr(task, "target_icons", lambda grid: (("永恒之心", 1, 2),))
    sold = nonred + red_value if sell_all else nonred
    retained = 0 if sell_all else 2
    opening = 1195000 - price

    def card(amount):
        return [
            *final_card(assets=opening, price=price, value=nonred + red_value),
            hit("出售价值", 0.721, 0.812),
            hit(f"{amount:,}", 0.836, 0.812),
            hit("一键出售", 0.896, 0.849),
        ]

    flags = [(True,) * i + (False,) * (6 - i) for i in range(6) for _ in range(2)]
    if sell_all:
        flags.extend([(True,) * 6] * 2)
    flags.extend([(False,) * 6] * 2)
    monkeypatch.setattr(task, "filters", lambda frame: flags.pop(0))
    monkeypatch.setattr(task, "empty_bottom", lambda grid: True)
    monkeypatch.setattr(task, "red_corners", lambda grid: ((0, 0), (1, 2)))
    game = sea_game(
        tmp_path,
        monkeypatch,
        coral(1200000, name),
        *coral_steps(price),
        *[card(nonred if i else 0) for i in range(6)],
        *([card(sold - int(wrong))] if sell_all else []),
        [
            hit("获得物品", 0.5, 0.435),
            hit(f"{sold:,}", 0.5, 0.581),
            hit("点击空白区域关闭", 0.5, 0.887),
        ],
        [
            *final_card(assets=opening + sold, price=price, value=nonred + red_value),
            hit("出售价值", 0.721, 0.812),
        ],
        coral(opening + sold, name),
    )
    settings = paid(mode=mode, red_target=2 if mode == "red" else None)
    if wrong:
        with pytest.raises(TaskError, match="含红全卖"):
            await run_session(game, settings)
        assert not any(c.args == (860 / 960, 440 / 540) for c in game.tap.await_args_list)
        return
    result = await run_session(game, settings)
    assert result.details["matches"] == 1 and result.details["red_acquired"] == retained
    assert result.details["won_matches"] == 1
    assert result.details["inventory_value"] == (0 if sell_all else red_value)
    assert result.details["cash_change"] == sold - price - 5000
    assert result.details["net_income"] == nonred - price - 5000 + red_value
    assert sum(abs(a.args[0] - 918 / 960) < 0.001 for a in game.tap.await_args_list) == int(
        sell_all
    )
    stats = analysis(settled(tmp_path / "auction.sqlite3", "account", 0, time.time() + 5))
    assert stats["summary"]["win_rate"] == 100 and stats["summary"]["reds"] == retained
    assert stats["summary"]["sold_with_red"] == int(sell_all)
    assert stats["recent"][0]["sale_policy"] == ("sell_all" if sell_all else "keep_red")
    assert stats["recent"][0]["red_value"] == red_value
    assert stats["recent"][0]["red_total"] == 2
    assert stats["summary"]["active_win_rate"] == 100
    assert (
        account_analysis(
            tmp_path / "auction.sqlite3",
            "account",
            0,
            time.time() + 5,
            "profit" if mode == "red" else "red",
        )["summary"]["matches"]
        == 0
    )
    assert (
        account_analysis(tmp_path / "auction.sqlite3", "account", 0, time.time() + 5, "red")[
            "pending"
        ]
        is None
    )
    assert any(a.args == (860 / 960, 440 / 540) for a in game.tap.await_args_list)
    assert stats["rounds"][0]["wins"] == 1


async def test_unverified_filters_cannot_sell_or_retry(tmp_path, monkeypatch):
    monkeypatch.setattr(task, "red_corners", lambda grid: ())
    game = sea_game(
        tmp_path,
        monkeypatch,
        coral(1200000),
        *coral_steps(175000),
        final_card(assets=1195000 - 175000, price=175000),
    )
    with pytest.raises(TaskError, match="红品"):
        await run_session(game, paid())
    assert game.tap.await_args_list[-1].args == (0.687, 0.885)
    game.ctx.run_id = "retry"
    with pytest.raises(TaskError):
        SessionBook(game.ctx).begin()


def test_statistics_empty_range_and_ownership(client, account):
    path = f"/api/v1/accounts/{account['id']}/auction-analysis"
    assert client.get(path + "?start=0&end=1").json()["summary"]["matches"] == 0
    assert client.get(path + "?start=3&end=1").status_code == 422
    assert client.get(path + "?start=0&end=1&mode=unknown").status_code == 422
    assert client.get(path.replace(account["id"], "0" * 32) + "?start=0&end=1").status_code == 404


def test_weekly_history_respects_settlement_time_even_after_late_reconciliation(tmp_path):
    ctx = SimpleNamespace(expected_uid="a", run_id="test", artifact_dir=tmp_path / "artifacts")
    book = SessionBook(ctx)
    book.begin()
    with book.write() as db:
        db.executemany(
            "INSERT INTO sea_games(account,run_id,ordinal,receipt) VALUES (?, 'test', ?, ?)",
            [
                ("a", 1, '{"ended":30}'),
                ("a", 2, '{"ended":10}'),
                ("a", 3, '{"ended":20}'),
                ("a", 4, None),
                ("b", 1, '{"ended":22}'),
            ],
        )
    assert settled(book.path, "a", 10, 30) == [{"ended": 20}, {"ended": 10}]
    assert settled(book.path, "a", 30, 40) == [{"ended": 30}]
