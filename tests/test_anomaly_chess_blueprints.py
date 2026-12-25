"""Unit tests for dual-archetype blueprints (BV1tNSbzKEKt) & OCR item resolution."""

from __future__ import annotations

from cloud_nte.game.modules.anomaly_chess.blueprints import (
    ARCHETYPES,
    ITEMS,
    get_blueprint,
    item_priority_score,
    item_role,
    resolve_item,
    should_upgrade,
    stage_for_round,
)
from cloud_nte.game.modules.anomaly_chess.strategy import BACKPACK_COLS, BACKPACK_ROWS


def test_stage_for_round_mapping():
    assert stage_for_round(1, "regular") == "early_1_4"
    assert stage_for_round(4, "regular") == "early_1_4"
    assert stage_for_round(5, "regular") == "mid_4_8"
    assert stage_for_round(8, "regular") == "mid_4_8"
    assert stage_for_round(9, "regular") == "challenge"
    assert stage_for_round(1, "challenge") == "challenge"


def test_item_resolution_exact_alias_and_fuzzy():
    assert resolve_item("薄荷饭").name == "薄荷料理"
    assert resolve_item("薄荷料理").name == "薄荷料理"
    assert resolve_item("竹本Vitamin").name == "竹本！Vitamin！"
    assert resolve_item("竹本！Vitamin！").name == "竹本！Vitamin！"
    assert resolve_item("冰点冷翠").name == "冰点冷萃"
    assert resolve_item("腐蚀新击").name == "腐蚀斩击"
    assert resolve_item("完全不存在的随机垃圾文本XYZ") is None


def test_decomposer_blueprint_stages_and_keep_base_only_rules():
    bp = get_blueprint("decomposer")
    assert bp.character_name == "分解者"

    # 1-4 priority & secondary
    for name in ("腐蚀斩击", "怀表", "火腿", "垃圾袋"):
        assert item_role(bp, "early_1_4", ITEMS[name]) == "priority"
        assert should_upgrade(bp, "early_1_4", ITEMS[name]) is True
    for name in ("分解射线", "托盘", "腐朽护符", "大肉包", "冰点冷萃"):
        assert item_role(bp, "early_1_4", ITEMS[name]) == "secondary"

    # 4-8 priority & secondary (including any food via tag)
    for name in ("腐蚀斩击", "怀表", "火腿", "垃圾袋", "腐朽护符", "冰点冷萃"):
        assert item_role(bp, "mid_4_8", ITEMS[name]) == "priority"
    for name in ("原木书桌", "锈迹护腕", "剑士肩甲", "治疗宝石", "营养餐", "能量饮料"):
        assert item_role(bp, "mid_4_8", ITEMS[name]) == "secondary"

    # Challenge: max_out (including food & medicine) vs keep_base_only
    for name in (
        "腐蚀斩击",
        "怀表",
        "火腿",
        "垃圾袋",
        "腐朽护符",
        "原木书桌",
        "冰点冷萃",
        "大肉包",
        "急救包",
        "特效药",
    ):
        assert item_role(bp, "challenge", ITEMS[name]) == "max_out"
        assert should_upgrade(bp, "challenge", ITEMS[name]) is True

    # Explicit keep_base_only overrides food/medicine tags (e.g. 柠檬水, 治疗宝石)
    for name in ("分解射线", "治疗宝石", "动感冰川", "锈迹护腕", "剑士肩甲", "托盘", "柠檬水"):
        assert item_role(bp, "challenge", ITEMS[name]) == "keep_base_only"
        assert should_upgrade(bp, "challenge", ITEMS[name]) is False
        # First copy is desired, second copy (already owned) is skipped!
        assert item_priority_score(bp, "challenge", ITEMS[name], is_owned=False, is_upgrade=False) is not None
        assert item_priority_score(bp, "challenge", ITEMS[name], is_owned=True, is_upgrade=True) is None


def test_cotton_fluff_blueprint_stages_and_keep_base_only_rules():
    bp = get_blueprint("cotton_fluff")
    assert bp.character_name == "棉绒绒"

    # 4-8 priority & secondary
    for name in ("薄荷料理", "鲁莽挥击", "武器架", "学识宝石", "盾纹徽章"):
        assert item_role(bp, "mid_4_8", ITEMS[name]) == "priority"
    for name in ("碎甲风暴", "大摆钟", "原木书桌", "竹本！Vitamin！", "陨铁"):
        assert item_role(bp, "mid_4_8", ITEMS[name]) == "secondary"

    # Challenge max_out vs keep_base_only
    for name in ("鲁莽挥击", "怀表", "大摆钟", "原木书桌", "武器架", "绵绵护符"):
        assert item_role(bp, "challenge", ITEMS[name]) == "max_out"
        assert should_upgrade(bp, "challenge", ITEMS[name]) is True

    for name in ("薄荷料理", "竹本！Vitamin！", "学识宝石", "盾纹徽章", "肌肉信仰", "陨铁", "托盘"):
        assert item_role(bp, "challenge", ITEMS[name]) == "keep_base_only"
        assert should_upgrade(bp, "challenge", ITEMS[name]) is False
        assert item_priority_score(bp, "challenge", ITEMS[name], is_owned=False, is_upgrade=False) is not None
        assert item_priority_score(bp, "challenge", ITEMS[name], is_owned=True, is_upgrade=True) is None


def test_all_archetype_anchors_fit_in_8x5_without_overlap():
    for archetype_id, bp in ARCHETYPES.items():
        occupied: dict[tuple[int, int], str] = {}
        assert bp.anchors, f"{archetype_id} must define recommended anchors"
        for spec in bp.anchors:
            meta = ITEMS[spec.item_name]
            w, h = meta.effective_size(spec.rotation)
            assert 0 <= spec.row and spec.row + h <= BACKPACK_ROWS, f"{archetype_id}:{spec.item_name} row OOB"
            assert 0 <= spec.col and spec.col + w <= BACKPACK_COLS, f"{archetype_id}:{spec.item_name} col OOB"
            for dr in range(h):
                for dc in range(w):
                    cell = (spec.row + dr, spec.col + dc)
                    assert cell not in occupied, (
                        f"{archetype_id}: {spec.item_name} overlaps {occupied[cell]} at {cell}"
                    )
                    occupied[cell] = spec.item_name
