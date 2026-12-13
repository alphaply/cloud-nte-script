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
from cloud_nte.game.modules.auction.policy import fixed_offer, plan_offer, spendable, stop_reason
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
        config = paid(run_by="goal", **{key: next(iter(after.values()))})
        assert not reason(config, matches=15)
        assert reason(config, **after)
    assert reason(paid(), remaining=90)
    assert reason(paid(), assets=999_999)
    assert reason(paid(balance_floor=1_995_000))
    assert spendable(paid(balance_floor=1_800_000), 2_000_000, 5000) == 200_000
    assert spendable(paid(spend_limit=500_000), 3_000_000, 410_000) == 90_000


def offer(n, history=(), reds=0, mode="profit", estimate=1_200_000, field="标准对局", **options):
    b = SimpleNamespace(round_no=n, estimate=estimate, assets=7_000_000, field=field)
    return plan_offer(
        paid(mode=mode, venue="真珠场"),
        b,
        starting=7_020_000,
        spent=20_000,
        history=list(history),
        reds=reds,
        **options,
    )


@pytest.mark.parametrize(("rd", "ratio"), [(2, 16), (3, 13), (4, 11), (5, 10)])
def test_strict_threshold_and_previous_prices_only(rd, ratio):
    prior = [{"rivals": {"1": 500000, "3": 0, "4": 70000}, "round_no": rd - 1, "verified": True}]
    result = offer(rd, prior)
    assert result.amount == 50000 * ratio + 1
    assert result.ceiling == 1_060_000
    assert offer(rd, prior, step=1000).amount == 50000 * ratio + 1000
    assert offer(rd, prior, field="天黑了").rival is None
    assert offer(rd, [dict(prior[0], verified=False)]).rival is None
    assert offer(rd, [dict(prior[0], round_no=rd - 2)]).rival is None
    assert offer(rd, [dict(prior[0], rivals={"3": 260921})]).rival is None


def test_red_premium_is_limited_and_ties_require_evidence():
    assert offer(3, reds=1, mode="red").ceiling == 1_240_000
    assert offer(3, reds=3, mode="red", estimate=8_000_000).amount == 7_000_000
    assert offer(3, reds=2, nonred=600000).ceiling == 520000
    assert offer(3, reds=0, mode="red").ceiling == offer(3).ceiling
    assert offer(6).amount == 0
    fifth = {
        "bid": 820000,
        "rivals": {"1": 820000, "3": 0, "4": 1},
        "round_no": 5,
        "verified": True,
    }
    assert offer(6, [fifth]).amount == 820001
    assert offer(6, [{**fifth, "verified": False}]).amount == 0
    assert offer(6, [{**fifth, "rivals": {"2": 821000}}]).amount == 0
    assert offer(6, [fifth], estimate=830000).amount == 0


def test_fixed_policy_uses_only_last_revealed_rivals_and_cannot_chase_above_cap():
    current = [{"rivals": {"1": 1100000, "2": 0, "3": 1}, "round_no": 3, "verified": True}]
    board = SimpleNamespace(round_no=4, estimate=666422, assets=40580117, field="标准对局")

    def decide(before):
        return fixed_offer(
            AuctionConfig(mode="red"),
            board,
            history=[before, *current],
            starting=40610117,
            spent=30000,
            reds=1,
            gold=3,
            instruments=20000,
        )

    first = decide({"rivals": {"1": 1000000}})
    assert first == decide({"rivals": {"1": 9000}})
    assert (first.amount, first.ceiling, first.rival) == (1211000, 1247000, 1100000)
    current[0]["rivals"]["1"] = 4000000
    assert decide({}).amount == first.ceiling
    board.field = "天黑了"
    assert decide({}).rival is None


def pearl(
    rd=1, *, mode="red", reds=0, gold=1, estimate=12_000, history=(), field="标准对局", **limits
):
    current = SimpleNamespace(round_no=rd, estimate=estimate, assets=7_000_000, field=field)
    return fixed_offer(
        AuctionConfig(mode=mode, venue="真珠场", **limits),
        current,
        starting=7_020_000,
        spent=20_000,
        history=list(history),
        reds=reds,
        gold=gold,
        instruments=10_000,
    )


@pytest.mark.parametrize("rd,reference", [(1, 56), (2, 73), (3, 85), (4, 88), (5, 90)])
def test_pearl_uses_room_and_round_before_red_is_visible(rd, reference):
    result = pearl(rd)
    assert result.amount == result.ceiling == reference * 10_000 - 30_000
    assert result.reason == "真珠场未见红档"
    assert pearl(rd, estimate=0, reds=0, gold=0).amount == 0
    assert pearl(rd, reds=None).amount < result.amount


def test_pearl_collecting_tiers_and_liquid_reference_diverge():
    assert [pearl(4, reds=k).amount for k in (0, 1, 2, 3, 5)] == [
        850000,
        1090000,
        1230000,
        1300000,
        1300000,
    ]
    assert pearl(4, reds=2, gold=9).amount == 1_290_000
    assert pearl(4, reds=2, mode="profit", estimate=4_000_000).amount == 470000
    assert pearl(4, reds=2, mode="profit", estimate=12_000).amount == 470000
    earlier = dict(round_no=1, verified=True, visible_red=2, estimate=5_000)
    assert pearl(2, reds=1, history=[earlier]).amount == pearl(2, reds=2).amount
    assert (
        pearl(2, reds=1, history=[dict(earlier, verified=False)]).amount == pearl(2, reds=1).amount
    )


@pytest.mark.parametrize("current", [0, 1, None])
def test_profit_keeps_red_value_out_of_cash_if_visibility_changes(current):
    before = dict(round_no=1, verified=True, visible_red=0, estimate=700_000)
    seen = dict(round_no=2, verified=True, visible_red=1, estimate=1_400_000)
    hidden = dict(round_no=3, verified=True, visible_red=0, estimate=2_000_000)
    result = pearl(
        4, mode="profit", reds=current, estimate=3_000_000, history=[before, seen, hidden]
    )
    assert result.ceiling == 600_000  # 90% of 700k less admission and one instrument.
    assert (
        pearl(4, mode="profit", reds=current, estimate=3_000_000, history=[seen]).ceiling <= 470_000
    )


def test_unknown_red_count_does_not_make_the_entire_estimate_liquid():
    assert pearl(3, mode="profit", reds=None, estimate=3_000_000).ceiling == 206_000
    assert pearl(3, mode="profit", reds=0, estimate=3_000_000).ceiling > 2_000_000
    coral_board = SimpleNamespace(round_no=1, estimate=31_000, assets=1_195_000, field="标准对局")
    assert not fixed_offer(
        paid(), coral_board, starting=1_200_000, spent=5000, history=[], reds=None, gold=None
    ).amount


def test_pearl_guardrails_remain_above_every_reference_price():
    assert pearl(3, reds=3, spend_limit=86_028).amount == 66000
    assert pearl(3, reds=3, balance_floor=6_999_500).amount == 0
    assert pearl(4, reds=3, balance_floor=6_500_000, spend_limit=351_100).amount == 331000
    rivals = dict(round_no=2, verified=True, rivals={"1": 720000, "2": 0, "4": 100000})
    assert pearl(3, history=[rivals], reds=2).amount == 937000
    assert pearl(3, history=[dict(rivals, rivals={"1": 720000})], reds=2).amount == 1120000
    assert pearl(3, history=[dict(rivals, rank=4)], reds=2, field="天黑了").amount == 1160000
    assert pearl(6, reds=3).amount == 0
    tie = dict(rivals, round_no=5, bid=720000)
    assert pearl(6, reds=2, history=[tie]).amount == 720001


def test_stock_policy_obeys_coverage_time_and_explicit_mode():
    b = SimpleNamespace(field="标准对局", round_no=1, seconds=38, estimate=50000)
    kit = {"超级品鉴仪器", "超级鉴定仪器"}
    assert choose_tool(paid(), b, 0, kit) is None
    assert choose_tool(paid(instruments="stock"), b, 0, kit) == "超级鉴定仪器"
    assert choose_tool(paid(instruments="refill", mode="red"), b, 0, kit) == "超级品鉴仪器"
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
    assert offer.value == 31000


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
        *coral_steps(3750),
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


async def test_paid_red_settlement_matches_only_local_sale_and_stops(tmp_path, monkeypatch):
    name = "哈尼娅"
    price, nonred, red_value = 174550, 7000, 184000
    opening = 1195000 - price

    def card(selected):
        return [
            *final_card(assets=opening, price=price, value=nonred + red_value),
            hit("出售价值", 0.721, 0.812),
            hit("7,000" if selected else "0", 0.836, 0.812),
            hit("一键出售", 0.896, 0.849),
        ]

    flags = [(True,) * i + (False,) * (6 - i) for i in range(6) for _ in range(2)]
    flags.extend([(False,) * 6] * 2)
    monkeypatch.setattr(task, "filters", lambda frame: flags.pop(0))
    monkeypatch.setattr(task, "empty_bottom", lambda grid: True)
    monkeypatch.setattr(task, "red_corners", lambda grid: ((0, 0), (1, 2)))
    game = sea_game(
        tmp_path,
        monkeypatch,
        coral(1200000, name),
        *coral_steps(price),
        *[card(i > 0) for i in range(6)],
        [hit("获得物品", 0.5, 0.435), hit("7000", 0.5, 0.581), hit("点击空白区域关闭", 0.5, 0.887)],
        [
            *final_card(assets=opening + nonred, price=price, value=nonred + red_value),
            hit("出售价值", 0.721, 0.812),
        ],
        coral(opening + nonred, name),
    )
    result = await run_session(game, paid(mode="red", run_by="goal", red_target=2))
    assert result.details["matches"] == 1 and result.details["red_acquired"] == 2
    assert result.details["won_matches"] == 1
    assert result.details["inventory_value"] == red_value
    assert result.details["cash_change"] == nonred - price - 5000
    assert result.details["net_income"] == nonred - price - 5000 + red_value
    assert not any(abs(a.args[0] - 918 / 960) < 0.001 for a in game.tap.await_args_list)
    stats = analysis(settled(tmp_path / "auction.sqlite3", "account", 0, time.time() + 5))
    assert stats["summary"]["win_rate"] == 100 and stats["summary"]["reds"] == 2
    assert stats["summary"]["active_win_rate"] == 100
    assert (
        account_analysis(tmp_path / "auction.sqlite3", "account", 0, time.time() + 5, "profit")[
            "summary"
        ]["matches"]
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
        *coral_steps(17175),
        final_card(assets=1195000 - 17175, price=17175),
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
