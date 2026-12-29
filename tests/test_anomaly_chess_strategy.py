"""Unit tests for ShadowBoard 2D packing, rotation, link scoring, warehouse staging & refresh budget."""

from __future__ import annotations

import time

import pytest

from cloud_nte.game.modules.anomaly_chess.blueprints import get_blueprint
from cloud_nte.game.modules.anomaly_chess.config import AnomalyChessConfig
from cloud_nte.game.modules.anomaly_chess.strategy import (
    BuyAndMergeAction,
    BuyAndPlaceAction,
    MoveItemAction,
    PrepDecisionEngine,
    RefreshShopAction,
    SellItemAction,
    ShadowBoard,
    StartBattleAction,
)
from cloud_nte.game.modules.anomaly_chess.vision import BoardObservation, GameState, ShopSlotView


def _slot(
    index: int,
    item_name: str | None,
    price: int = 3,
    *,
    has_up: bool = False,
    sold_out: bool = False,
) -> ShopSlotView:
    return ShopSlotView(
        index=index,
        raw_name=item_name or "",
        item_name=item_name,
        price=price,
        has_up_badge=has_up,
        locked=False,
        sold_out=sold_out,
        center=(0.1 + index * 0.05, 0.3),
    )


def test_shadow_board_rotation_and_collision_detection():
    # Only a 1-col x 2-row vertical slit is unlocked at col=0, rows 1..2.
    mask = [[False] * 7 for _ in range(5)]
    mask[1][0] = True
    mask[2][0] = True
    board = ShadowBoard(backpack_unlocked=mask)
    bp = get_blueprint("decomposer")

    # 腐蚀斩击 is 2x1 horizontally; unrotated cannot fit, rotated (1x2) CAN fit!
    assert board.can_place("backpack", "腐蚀斩击", 1, 0, rotation=0) is False
    assert board.can_place("backpack", "腐蚀斩击", 1, 0, rotation=1) is True

    cand = board.find_best_placement("腐蚀斩击", bp, "early_1_4", zone="backpack")
    assert cand is not None
    assert (cand.row, cand.col, cand.rotation) == (1, 0, 1)

    placed = board.place("backpack", "腐蚀斩击", cand.row, cand.col, cand.rotation)
    assert placed.cells() == [(1, 0), (2, 0)]
    # Collision check prevents placing another item on occupied cells.
    assert board.can_place("backpack", "怀表", 1, 0, rotation=0) is False
    with pytest.raises(ValueError):
        board.place("backpack", "怀表", 1, 0, rotation=0)


def test_anchor_preference_and_link_weighted_selection():
    bp = get_blueprint("decomposer")
    full_board = ShadowBoard.full_unlocked()

    # Orientation matters: the stars surround the blade's tip.
    cand = full_board.find_best_placement("腐蚀斩击", bp, "early_1_4")
    assert cand is not None
    assert cand.anchor_matched is True
    assert (cand.row, cand.col, cand.rotation) == (0, 3, 1)

    # Now lock 怀表's anchor (0,2) and test pure link-synergy placement:
    # Place 腐蚀斩击 at (1, 4) on a sparse board with (1, 6) and (4, 6) free.
    mask = [[False] * 7 for _ in range(5)]
    mask[1][4] = True
    mask[1][5] = True
    mask[1][6] = True  # Adjacent to 腐蚀斩击!
    mask[4][6] = True  # Isolated corner far away.
    board = ShadowBoard(backpack_unlocked=mask)
    board.place("backpack", "腐蚀斩击", 1, 4, rotation=0)

    watch_cand = board.find_best_placement("怀表", bp, "early_1_4")
    assert watch_cand is not None
    assert (watch_cand.row, watch_cand.col) == (1, 6)
    assert watch_cand.link_score > 0


def test_upgrade_merge_and_keep_base_only_filtering():
    engine = PrepDecisionEngine()
    cfg = AnomalyChessConfig(archetype="decomposer", mode="challenge")
    board = ShadowBoard.full_unlocked()
    slash = board.place("backpack", "腐蚀斩击", 0, 3, rotation=1, level=1)
    board.place("backpack", "托盘", 2, 5, rotation=0, level=1)

    obs = BoardObservation(
        state=GameState.PREP_SHOP,
        gold=10,
        round_no=10,
        refresh_cost=2,
        shop_slots=[
            _slot(0, "托盘", price=3, has_up=True),  # keep_base_only & owned -> MUST SKIP!
            _slot(1, "腐蚀斩击", price=4, has_up=True),  # max_out & owned -> MUST MERGE!
            _slot(2, "柠檬水", price=2, has_up=False),  # keep_base_only & NOT owned -> buy once!
            _slot(3, None, sold_out=True),
        ],
    )
    actions = engine.plan_shop_view(obs, board, cfg)
    assert isinstance(actions[0], BuyAndMergeAction)
    assert actions[0].item_name == "腐蚀斩击"
    assert actions[0].target_instance_id == slash.instance_id
    # Second buy should be 柠檬水 (first copy), NOT 托盘!
    bought_names = [
        a.item_name for a in actions if isinstance(a, (BuyAndMergeAction, BuyAndPlaceAction))
    ]
    assert "腐蚀斩击" in bought_names
    assert "柠檬水" in bought_names
    assert "托盘" not in bought_names


def test_warehouse_staging_and_promotion_after_expansion():
    engine = PrepDecisionEngine()
    cfg = AnomalyChessConfig(archetype="decomposer", mode="regular", allow_paid_refresh=False)

    # Backpack has only 2x1 unlocked and is occupied by a core piece (腐蚀斩击, cannot sell).
    mask = [[False] * 7 for _ in range(5)]
    mask[1][1] = True
    mask[1][2] = True
    board = ShadowBoard(backpack_unlocked=mask)
    board.place("backpack", "腐蚀斩击", 1, 1, rotation=0)

    obs = BoardObservation(
        state=GameState.PREP_SHOP,
        gold=5,
        round_no=2,
        refresh_cost=2,
        shop_slots=[_slot(0, "怀表", price=4), _slot(1, None, sold_out=True)],
    )
    action = engine.next_action(obs, board, cfg)
    assert isinstance(action, BuyAndPlaceAction)
    assert action.item_name == "怀表"
    assert action.zone == "warehouse"
    engine.apply_action(board, action)
    assert len(board.items_in("warehouse")) == 1

    # Now expand backpack at (0, 2): next action should promote 怀表 from warehouse -> backpack!
    board.unlock_cell(0, 2)
    empty_shop = BoardObservation(
        state=GameState.PREP_SHOP,
        gold=1,
        round_no=3,
        refresh_cost=2,
        shop_slots=[_slot(0, None, sold_out=True)],
    )
    promote = engine.next_action(empty_shop, board, cfg)
    assert isinstance(promote, MoveItemAction)
    assert promote.from_zone == "warehouse"
    assert promote.to_zone == "backpack"
    assert (promote.to_row, promote.to_col) == (0, 2)


def test_sell_transitional_item_for_high_priority_core():
    engine = PrepDecisionEngine()
    cfg = AnomalyChessConfig(archetype="decomposer", mode="regular")

    # Backpack has only 2 cells unlocked, filled with two secondary transitional items.
    mask = [[False] * 7 for _ in range(5)]
    mask[1][0] = True
    mask[2][0] = True
    board = ShadowBoard(backpack_unlocked=mask)
    board.place("backpack", "大肉包", 1, 0)
    board.place("backpack", "冰点冷萃", 2, 0)

    obs = BoardObservation(
        state=GameState.PREP_SHOP,
        gold=6,
        round_no=2,
        refresh_cost=2,
        shop_slots=[_slot(0, "怀表", price=4)],
    )
    actions = engine.plan_shop_view(obs, board, cfg)
    assert isinstance(actions[0], SellItemAction)
    assert isinstance(actions[1], BuyAndPlaceAction)
    assert actions[1].item_name == "怀表"
    assert actions[1].zone == "backpack"


def test_refresh_budget_free_vs_paid_vs_reserve():
    engine = PrepDecisionEngine()
    bp = get_blueprint("decomposer")
    board = ShadowBoard.full_unlocked()
    empty_slots = [_slot(i, None, sold_out=True) for i in range(4)]

    # 1. Free refresh is ALWAYS taken even with 0 gold.
    cfg_no_paid = AnomalyChessConfig(allow_paid_refresh=False, refresh_reserve_gold=5)
    assert engine.should_refresh(0, 0, empty_slots, board, bp, "early_1_4", cfg_no_paid) is True
    free_obs = BoardObservation(
        state=GameState.PREP_SHOP, gold=0, round_no=2, refresh_cost=0, shop_slots=empty_slots
    )
    assert isinstance(engine.next_action(free_obs, board, cfg_no_paid), RefreshShopAction)

    # 2. Paid refresh blocked when allow_paid_refresh=False.
    assert engine.should_refresh(20, 2, empty_slots, board, bp, "early_1_4", cfg_no_paid) is False

    # 3. Paid refresh blocked when remaining gold drops below reserve or min buy gold.
    cfg_paid = AnomalyChessConfig(allow_paid_refresh=True, refresh_reserve_gold=4)
    assert engine.should_refresh(5, 2, empty_slots, board, bp, "early_1_4", cfg_paid) is False
    # With 8 gold and cost 2 -> remaining 6 >= reserve 4 & >= min buy 3, and core deficit is high -> refresh!
    assert engine.should_refresh(8, 2, empty_slots, board, bp, "early_1_4", cfg_paid) is True

    # 4. If all early_1_4 core items are already level 3, deficit is 0 -> save gold, start battle!
    for name, (r, c) in (
        ("腐蚀斩击", (1, 1)),
        ("怀表", (2, 2)),
        ("火腿", (3, 3)),
        ("垃圾袋", (3, 1)),
    ):
        board.place("backpack", name, r, c, level=5)
    assert engine.should_refresh(10, 2, empty_slots, board, bp, "early_1_4", cfg_paid) is False
    obs = BoardObservation(
        state=GameState.PREP_SHOP,
        gold=10,
        round_no=3,
        refresh_cost=2,
        shop_slots=empty_slots,
    )
    assert isinstance(engine.next_action(obs, board, cfg_paid), StartBattleAction)


def test_expand_cell_selection_prefers_core_anchors():
    bp = get_blueprint("decomposer")
    board = ShadowBoard()  # default center rows 1..3, cols 2..5
    # (1, 1) is 腐蚀斩击 anchor & adjacent to unlocked (1, 2); (0, 6) is a distant corner.
    chosen = board.choose_expand_cells([(0, 6), (4, 6), (1, 1), (2, 1)], count=2, blueprint=bp)
    assert set(chosen) == {(1, 1), (2, 1)}


def test_solver_runs_within_millisecond_budget():
    engine = PrepDecisionEngine()
    cfg = AnomalyChessConfig(archetype="cotton_fluff", mode="challenge")
    board = ShadowBoard.full_unlocked()
    obs = BoardObservation(
        state=GameState.PREP_SHOP,
        gold=20,
        round_no=10,
        refresh_cost=2,
        shop_slots=[
            _slot(0, "鲁莽挥击", 4),
            _slot(1, "武器架", 5),
            _slot(2, "大摆钟", 5),
            _slot(3, "怀表", 4),
        ],
    )
    started = time.perf_counter()
    actions = engine.plan_shop_view(obs, board, cfg)
    elapsed_ms = (time.perf_counter() - started) * 1000
    assert len(actions) >= 4
    assert elapsed_ms < 100.0


def test_real_stars_and_graduation_layout_stay_connected_through_expansion():
    board = ShadowBoard()
    bp = get_blueprint("decomposer")
    engine = PrepDecisionEngine()
    cfg = AnomalyChessConfig()
    board.place("backpack", "腐蚀斩击", 0, 1)
    first = BoardObservation(state=GameState.PREP_SHOP, round_no=1, gold=15)
    move = engine.next_action(first, board, cfg)
    assert isinstance(move, MoveItemAction)
    assert (move.to_row, move.to_col, move.rotation) == (0, 3, 1)
    engine.apply_action(board, move)
    for spec in bp.anchors[1:]:
        if spec.item_name == "原木书桌":
            board.sync_unlocked_mask(
                "backpack", [[r < 4 and c < 6 for c in range(7)] for r in range(5)]
            )
        if spec.item_name == "托盘":
            board.sync_unlocked_mask("backpack", [[True] * 7 for _ in range(5)])
        pos = board.find_best_placement(spec.item_name, bp, "early_1_4")
        assert pos is not None and pos.anchor_matched
        board.place("backpack", spec.item_name, pos.row, pos.col, pos.rotation)
    pieces = {it.item_name: it for it in board.items.values()}
    for name, dest in (
        ("腐蚀斩击", "火腿"),
        ("腐蚀斩击", "冰点冷萃"),
        ("垃圾袋", "火腿"),
        ("怀表", "垃圾袋"),
        ("怀表", "腐蚀斩击"),
        ("腐朽护符", "腐蚀斩击"),
        ("原木书桌", "火腿"),
        ("原木书桌", "冰点冷萃"),
    ):
        assert pieces[name].links_to(pieces[dest])
    assert not pieces["怀表"].links_to(pieces["火腿"])
    pieces["腐朽护符"].rotation = 0
    assert not pieces["腐朽护符"].links_to(pieces["腐蚀斩击"])
    bun = board.place("backpack", "大肉包", 1, 5)
    assert pieces["托盘"].links_to(bun)
    assert not pieces["托盘"].links_to(pieces["冰点冷萃"])
    assert len(pieces["原木书桌"].cells()) == 6
    assert board.can_place("backpack", "双效针", 3, 2)


def test_filler_cap_and_upgrade_budget_survive_up_badges_and_resume():
    board = ShadowBoard.full_unlocked()
    engine = PrepDecisionEngine()
    bp = get_blueprint("decomposer")
    offers = BoardObservation(
        state=GameState.PREP_SHOP,
        round_no=4,
        gold=40,
        shop_slots=[
            _slot(0, "坂井蜜瓜包", 2),
            _slot(1, "坂井蜜瓜包", 2),
            _slot(2, "火腿", 6),
            _slot(3, "坂井蜜瓜包", 2),
        ],
    )
    actions = engine.plan_shop_view(offers, board, AnomalyChessConfig())
    purchases = [
        a.item_name for a in actions if isinstance(a, (BuyAndPlaceAction, BuyAndMergeAction))
    ]
    assert purchases == ["火腿", "坂井蜜瓜包"]
    assert (
        engine.score_shop_slot(_slot(0, "大肉包", 2, has_up=True), board, bp, "early_1_4", 20)
        is None
    )
    assert engine.score_shop_slot(_slot(0, "大肉包", 2), board, bp, "early_1_4", 6) is None
    board.place("backpack", "坂井蜜瓜包", 0, 0)
    board.place("backpack", "噗卡好梦棉花糖", 1, 0)
    assert engine.score_shop_slot(_slot(0, "大肉包"), board, bp, "early_1_4", 50) is None
    for stage in ("mid_4_8", "challenge"):
        assert engine.score_shop_slot(_slot(0, "大肉包"), board, bp, stage, 50) is not None
        assert engine.score_shop_slot(_slot(0, "冰点冷萃"), board, bp, stage, 50) is not None


def test_blocked_core_moves_filler_to_warehouse_before_buying():
    engine = PrepDecisionEngine()
    board = ShadowBoard.full_unlocked()
    blocker = board.place("backpack", "大肉包", 1, 1)
    obs = BoardObservation(
        state=GameState.PREP_SHOP, round_no=5, gold=10, shop_slots=[_slot(0, "火腿")]
    )
    action = engine.next_action(obs, board, AnomalyChessConfig())
    assert isinstance(action, MoveItemAction) and action.to_zone == "warehouse"
    assert action.instance_id == blocker.instance_id
    engine.apply_action(board, action)
    actions = engine.plan_shop_view(obs, board, AnomalyChessConfig())
    purchase = next(a for a in actions if isinstance(a, BuyAndPlaceAction))
    assert (purchase.zone, purchase.row, purchase.col) == ("backpack", 1, 1)


def test_expanded_board_accepts_supports_and_spends_on_food_and_medicine_upgrades():
    engine = PrepDecisionEngine()
    config = AnomalyChessConfig(mode="challenge")
    board = ShadowBoard.full_unlocked()
    for spec in get_blueprint("decomposer").anchors:
        board.place("backpack", spec.item_name, spec.row, spec.col, spec.rotation, level=5)
    empty = BoardObservation(state=GameState.PREP_SHOP, round_no=9, gold=250, refresh_cost=2)
    # All seven named pieces are maxed. Free cells still justify searching.
    assert isinstance(engine.next_action(empty, board, config), RefreshShopAction)
    gold = 250
    for name in (
        "分解射线",
        "治疗宝石",
        "动感冰川",
        "锈迹护腕",
        "剑士肩甲",
        "柠檬水",
        "双效针",
        "大肉包",
        "噗卡好梦棉花糖",
        "净化守护含片",
        "解毒丸",
        "清凉凉提神药",
    ):
        obs = BoardObservation(
            state=GameState.PREP_SHOP,
            round_no=9,
            gold=gold,
            refresh_cost=2,
            shop_slots=[_slot(0, name, 12)],
        )
        action = engine.next_action(obs, board, config)
        if isinstance(action, BuyAndPlaceAction):
            engine.apply_action(board, action)
            gold -= action.price
    assert board.unlocked_free_cells("backpack") <= 1
    assert gold < 150
    for name, should_merge in (
        ("托盘", False),
        ("分解射线", False),
        ("大肉包", True),
        ("净化守护含片", True),
    ):
        obs.shop_slots = [_slot(0, name, 12, has_up=True)]
        assert isinstance(engine.next_action(obs, board, config), BuyAndMergeAction) == should_merge
    for item in board.items.values():
        item.level = 5
    for r in range(5):
        for c in range(7):
            if board.can_place("backpack", "大肉包", r, c):
                board.place("backpack", "大肉包", r, c, level=5)
    assert isinstance(engine.next_action(empty, board, config), StartBattleAction)


def test_free_refresh_compares_only_known_offers_in_same_slots():
    from dataclasses import replace

    from cloud_nte.game.modules.anomaly_chess.task import _refresh_confirmed

    card = _slot(0, "怀表")
    before = BoardObservation(state=GameState.PREP_SHOP, gold=12, refresh_cost=0, shop_slots=[card])
    noisy = replace(card, raw_name="OCR", price=None, has_up_badge=True)
    for slots in ([], [noisy], [_slot(0, None)], [_slot(1, "武器架")], [replace(card, sold_out=True)]):
        assert not _refresh_confirmed(before, replace(before, gold=None, refresh_cost=None, shop_slots=slots), 0)
    assert _refresh_confirmed(before, replace(before, refresh_cost=2), 0)
    assert _refresh_confirmed(before, replace(before, shop_slots=[_slot(0, "武器架")]), 0)


@pytest.mark.asyncio
async def test_paid_refresh_after_ignored_purchase_never_counts_ocr_noise_or_retries(monkeypatch):
    from dataclasses import replace
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock

    from cloud_nte.game.modules.anomaly_chess import task

    initial = BoardObservation(state=GameState.PREP_SHOP, gold=20, refresh_cost=2,
                               shop_slots=[_slot(i, "怀表") for i in range(4)])
    after = replace(initial, shop_slots=list(initial.shop_slots))
    decision = Mock()
    decision.refresh_limit.return_value = 5
    decision.next_action.side_effect = [
        BuyAndPlaceAction(0, "怀表", "backpack", 0, 0, 0, 3),
        RefreshShopAction(2), RefreshShopAction(2),
    ]
    read = AsyncMock(side_effect=[after, replace(after, gold=None), replace(after, gold=19),
                                 replace(after, refresh_cost=0)])
    monkeypatch.setattr(task, "observe_board", read)
    monkeypatch.setattr(task, "execute_prep_action", AsyncMock())
    monkeypatch.setattr(task.asyncio, "sleep", AsyncMock())
    result = await task.run_prep_shop_phase(
        SimpleNamespace(), ShadowBoard.full_unlocked(), AnomalyChessConfig(), initial=initial, engine=decision
    )
    assert result["actions"] == ["BuyAndPlaceAction", "RefreshShopAction", "StartBattleAction"]
    assert result["bought"] == result["refreshes"] == 0
    assert result["stop_reason"] == "未确认刷新结果"
    assert len(after.shop_slots) == 4
    assert len(decision.next_action.call_args_list[1].args[0].shop_slots) == 3


@pytest.mark.asyncio
async def test_first_challenge_fade_reloads_four_slots_and_refreshes_until_low_balance(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from cloud_nte.game.modules.anomaly_chess import task

    def panel(gold):
        return BoardObservation(
            state=GameState.PREP_SHOP,
            round_no=9,
            gold=gold,
            refresh_cost=10,
            shop_slots=[_slot(i, "武器架", 24) for i in range(4)],
        )

    retry = AsyncMock(side_effect=[panel(g) for g in range(250, 0, -10)])
    monkeypatch.setattr(task, "observe_board", retry)
    monkeypatch.setattr(task, "execute_prep_action", AsyncMock())
    monkeypatch.setattr(task.asyncio, "sleep", AsyncMock())
    config = AnomalyChessConfig(mode="challenge")
    initial = BoardObservation(state=GameState.PREP_SHOP, round_no=9)
    result = await task.run_prep_shop_phase(
        SimpleNamespace(), ShadowBoard.full_unlocked(), config, initial=initial
    )
    assert result["refreshes"] == 24 and result["gold_end"] == 10
    assert result["actions"][-1] == "StartBattleAction"
    assert PrepDecisionEngine.refresh_limit(AnomalyChessConfig(), 25) == 10
    assert PrepDecisionEngine.refresh_limit(config, 250) == 28
    result = await task.run_prep_shop_phase(
        SimpleNamespace(), ShadowBoard.full_unlocked(), config, initial=panel(250), prep_timeout=0
    )
    assert result["refreshes"] == 0 and result["stop_reason"] == "备战时限"
