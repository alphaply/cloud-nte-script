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
    # Only a 1-col x 2-row vertical slit is unlocked at col=3, rows 1..2.
    mask = [[False] * 7 for _ in range(5)]
    mask[1][3] = True
    mask[2][3] = True
    board = ShadowBoard(backpack_unlocked=mask)
    bp = get_blueprint("decomposer")

    # 腐蚀斩击 is 2x1 horizontally; unrotated cannot fit, rotated (1x2) CAN fit!
    assert board.can_place("backpack", "腐蚀斩击", 1, 3, rotation=0) is False
    assert board.can_place("backpack", "腐蚀斩击", 1, 3, rotation=1) is True

    cand = board.find_best_placement("腐蚀斩击", bp, "early_1_4", zone="backpack")
    assert cand is not None
    assert (cand.row, cand.col, cand.rotation) == (1, 3, 1)

    placed = board.place("backpack", "腐蚀斩击", cand.row, cand.col, cand.rotation)
    assert placed.cells() == [(1, 3), (2, 3)]
    # Collision check prevents placing another item on occupied cells.
    assert board.can_place("backpack", "怀表", 1, 3, rotation=0) is False
    with pytest.raises(ValueError):
        board.place("backpack", "怀表", 1, 3, rotation=0)


def test_anchor_preference_and_link_weighted_selection():
    bp = get_blueprint("decomposer")
    full_board = ShadowBoard.full_unlocked()

    # When anchor cells are free, 腐蚀斩击 picks its blueprint anchor (row=1, col=1, rot=0).
    cand = full_board.find_best_placement("腐蚀斩击", bp, "early_1_4")
    assert cand is not None
    assert cand.anchor_matched is True
    assert (cand.row, cand.col) == (1, 1)

    # Now lock 怀表's anchor (2,2) and test pure link-synergy placement:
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
    slash = board.place("backpack", "腐蚀斩击", 1, 1, rotation=0, level=1)
    board.place("backpack", "托盘", 4, 3, rotation=0, level=1)

    obs = BoardObservation(
        state=GameState.PREP_SHOP,
        gold=10,
        round_no=10,
        refresh_cost=2,
        shop_slots=[
            _slot(0, "托盘", price=3, has_up=True),       # keep_base_only & owned -> MUST SKIP!
            _slot(1, "腐蚀斩击", price=4, has_up=True),   # max_out & owned -> MUST MERGE!
            _slot(2, "柠檬水", price=2, has_up=False),    # keep_base_only & NOT owned -> buy once!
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

    # Now expand backpack at (2, 2): next action should promote 怀表 from warehouse -> backpack!
    board.unlock_cell(2, 2)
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
    assert (promote.to_row, promote.to_col) == (2, 2)


def test_sell_transitional_item_for_high_priority_core():
    engine = PrepDecisionEngine()
    cfg = AnomalyChessConfig(archetype="decomposer", mode="regular")

    # Backpack has only 2 cells unlocked, filled with two secondary transitional items.
    mask = [[False] * 7 for _ in range(5)]
    mask[1][1] = True
    mask[1][2] = True
    board = ShadowBoard(backpack_unlocked=mask)
    board.place("backpack", "大肉包", 1, 1)
    board.place("backpack", "冰点冷萃", 1, 2)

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
