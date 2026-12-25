"""Data-driven blueprints & item metadata for 「异象竞逐」 (aligned with BV1tNSbzKEKt)."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Literal

from cloud_nte.game.modules.anomaly_chess.config import ArchetypeId

StageKind = Literal["early_1_4", "mid_4_8", "challenge"]
ItemRole = Literal["max_out", "priority", "secondary", "keep_base_only", "ignore"]

_PUNCT_RE = re.compile(r"[\s·•\-—_!！?？:：,，.。'\"“”‘’()（）\[\]【】]+")


def normalize_item_key(raw: str) -> str:
    """Normalize OCR text for resilient Chinese/English item matching."""
    text = unicodedata.normalize("NFKC", raw or "").strip().lower()
    return _PUNCT_RE.sub("", text)


@dataclass(frozen=True)
class ItemMeta:
    """Standard metadata for an 「异象竞逐」 shop/board item.

    Shapes and link offsets use the unrotated item's upper-left cell.
    Prices vary by quality.
    Shop purchases always require a current price read from the live frame.
    """

    id: str
    name: str
    aliases: tuple[str, ...] = ()
    width: int = 1
    height: int = 1
    rotatable: bool = False
    tags: tuple[str, ...] = ()
    link_preferences: dict[str, float] = field(default_factory=dict)
    base_cost: int = 3

    holes: tuple[tuple[int, int], ...] = ()
    stars: tuple[tuple[int, int], ...] = ()
    link_tags: tuple[str, ...] = ()

    def rotated(self, cell: tuple[int, int], rotation: int) -> tuple[int, int]:
        r, c = cell
        w, h = self.width, self.height
        for _ in range(rotation % 4 if self.rotatable else 0):
            r, c, w, h = c, h - r - 1, h, w
        return r, c

    def offsets(self, rotation: int = 0) -> tuple[tuple[int, int], ...]:
        return tuple(
            self.rotated((r, c), rotation)
            for r in range(self.height)
            for c in range(self.width)
            if (r, c) not in self.holes
        )

    def effective_size(self, rotation: int = 0) -> tuple[int, int]:
        turns = rotation % 4
        if self.rotatable and turns % 2 == 1:
            return self.height, self.width
        return self.width, self.height

    def allowed_rotations(self) -> tuple[int, ...]:
        if not self.rotatable or self.width == self.height:
            return (0,)
        return (0, 1)


@dataclass(frozen=True)
class AnchorSpec:
    """Recommended graduation grid placement on the 7x5 backpack."""

    item_name: str
    row: int
    col: int
    rotation: int = 0
    priority: int = 10


@dataclass(frozen=True)
class StageRule:
    """Per-stage draft and upgrade policy for an archetype."""

    stage: StageKind
    priority_items: tuple[str, ...] = ()
    secondary_items: tuple[str, ...] = ()
    max_out_items: tuple[str, ...] = ()
    keep_base_only_items: tuple[str, ...] = ()
    priority_tags: tuple[str, ...] = ()
    secondary_tags: tuple[str, ...] = ()
    max_out_tags: tuple[str, ...] = ()
    keep_base_only_tags: tuple[str, ...] = ()


@dataclass(frozen=True)
class ArchetypeBlueprint:
    """Complete structured build guide for one playable archetype."""

    id: ArchetypeId
    name: str
    subtitle: str
    character_name: str
    stages: dict[StageKind, StageRule]
    anchors: tuple[AnchorSpec, ...]

    def stage_rule(self, stage: StageKind) -> StageRule:
        return self.stages[stage]

    def anchor_for(self, item_name: str) -> AnchorSpec | None:
        for spec in self.anchors:
            if spec.item_name == item_name:
                return spec
        return None


# ---------------------------------------------------------------------------
# Item Catalog
# ---------------------------------------------------------------------------

_ITEM_LIST: tuple[ItemMeta, ...] = (
    # --- Decomposer core & shield / sustain items ---
    ItemMeta(
        id="corrosive_slash",
        stars=((-1, 1), (0, 2), (1, 1)),
        link_tags=("food",),
        name="腐蚀斩击",
        aliases=("腐蚀斩", "蚀斩击", "腐蚀新击"),
        width=2,
        height=1,
        rotatable=True,
        tags=("weapon", "poison", "decomposer_core"),
        link_preferences={"clock": 4.0, "poison": 3.0, "原木书桌": 3.5, "腐朽护符": 4.5},
        base_cost=3,
    ),
    ItemMeta(
        id="pocket_watch",
        stars=((0, -1), (0, 1)),
        name="怀表",
        aliases=("老旧怀表", "怀表表", "老怀表"),
        width=1,
        height=1,
        rotatable=False,
        tags=("clock", "relic", "universal_core"),
        link_preferences={"weapon": 4.0, "poison": 3.0, "burst": 4.0, "原木书桌": 2.5},
        base_cost=2,
    ),
    ItemMeta(
        id="ham",
        stars=((-1, 0), (-1, 1), (0, -1), (0, 2), (1, 0), (1, 1)),
        link_tags=("food",),
        name="火腿",
        aliases=("发霉的火腿", "大火腿", "烤火腿"),
        width=2,
        height=1,
        rotatable=True,
        tags=("food", "sustain", "decomposer_core"),
        link_preferences={"托盘": 4.0, "food": 2.5, "垃圾袋": 2.5, "原木书桌": 3.0},
        base_cost=3,
    ),
    ItemMeta(
        id="trash_bag",
        stars=((-1, 0), (0, -1), (0, 1), (1, 0)),
        link_tags=("food", "weapon"),
        name="垃圾袋",
        aliases=("黑垃圾袋", "垃圾代"),
        width=1,
        height=1,
        rotatable=False,
        tags=("relic", "poison", "decomposer_core"),
        link_preferences={"poison": 3.5, "food": 2.0, "腐朽护符": 4.0, "腐蚀斩击": 3.5},
        base_cost=2,
    ),
    ItemMeta(
        id="decompose_ray",
        name="分解射线",
        aliases=("分解线", "分解射"),
        width=3,
        height=1,
        rotatable=True,
        tags=("weapon", "poison"),
        link_preferences={"clock": 3.0, "poison": 2.5, "腐朽护符": 3.0},
        base_cost=4,
    ),
    ItemMeta(
        id="tray",
        stars=((-1, 0), (-1, 1)),
        link_tags=("food",),
        name="托盘",
        aliases=("餐盘", "银托盘"),
        width=2,
        height=1,
        rotatable=True,
        tags=("tool", "food_support"),
        link_preferences={"food": 4.5, "medicine": 2.5},
        base_cost=3,
    ),
    ItemMeta(
        id="decay_amulet",
        stars=((-1, 0), (1, 0)),
        link_tags=("weapon",),
        name="腐朽护符",
        aliases=("腐朽符", "腐朽护"),
        width=1,
        height=1,
        rotatable=True,
        tags=("amulet", "poison", "decomposer_core"),
        link_preferences={"poison": 4.5, "腐蚀斩击": 5.0, "垃圾袋": 4.0},
        base_cost=5,
    ),
    ItemMeta(
        id="meat_bun",
        stars=((-1, 0), (1, 0), (0, -1), (0, 1)),
        link_tags=("food",),
        name="大肉包",
        aliases=("肉包", "大肉包儿"),
        width=1,
        height=1,
        rotatable=False,
        tags=("food", "sustain"),
        link_preferences={"托盘": 3.5, "food": 2.0, "冰点冷萃": 2.0},
        base_cost=2,
    ),
    ItemMeta(
        id="melon_bun",
        name="坂井蜜瓜包",
        tags=("food",),
        base_cost=2,
    ),
    ItemMeta(
        id="candy",
        name="噗卡好梦棉花糖",
        tags=("food",),
        base_cost=2,
        stars=((-1, 0), (1, 0), (0, -1), (0, 1)),
        link_tags=("food",),
    ),
    ItemMeta(id="lozenge", name="净化守护含片", tags=("medicine",), base_cost=2),
    ItemMeta(id="stimulant", name="清凉凉提神药", tags=("medicine",), base_cost=2),
    ItemMeta(id="antidote", name="解毒丸", tags=("medicine",), base_cost=2),
    ItemMeta(id="dual_injection", name="双效针", width=2, rotatable=True, tags=("medicine",)),
    ItemMeta(id="defense", name="大防御家！", tags=("medicine",), base_cost=2),
    ItemMeta(
        id="iced_cold_brew",
        name="冰点冷萃",
        aliases=("冷萃", "冰点冷", "冰点冷翠"),
        width=1,
        height=1,
        rotatable=False,
        tags=("food", "drink", "medicine", "decomposer_core"),
        link_preferences={"food": 2.5, "medicine": 2.5, "原木书桌": 3.5, "托盘": 3.0},
        base_cost=4,
    ),
    ItemMeta(
        id="wooden_desk",
        stars=((-1, 0), (-1, 1), (-1, 2), (-1, 3)),
        link_tags=("food",),
        name="原木书桌",
        aliases=("书桌", "原木桌", "原木书"),
        width=4,
        height=2,
        rotatable=False,
        holes=((1, 1), (1, 2)),
        tags=("furniture", "support", "universal_core"),
        link_preferences={
            "weapon": 3.0,
            "food": 3.0,
            "clock": 3.5,
            "medicine": 3.0,
            "relic": 2.5,
        },
        base_cost=5,
    ),
    ItemMeta(
        id="rusty_bracer",
        name="锈迹护腕",
        aliases=("锈迹腕", "护腕"),
        width=1,
        height=2,
        rotatable=True,
        tags=("armor", "shield"),
        link_preferences={"armor": 2.5, "原木书桌": 2.0},
        base_cost=4,
    ),
    ItemMeta(
        id="swordsman_pauldron",
        name="剑士肩甲",
        aliases=("肩甲", "剑士肩"),
        width=1,
        height=2,
        rotatable=True,
        tags=("armor", "shield"),
        link_preferences={"weapon": 2.5, "armor": 2.5, "原木书桌": 2.5},
        base_cost=4,
    ),
    ItemMeta(
        id="healing_gem",
        name="治疗宝石",
        aliases=("治愈宝石", "治疗石"),
        width=2,
        height=1,
        rotatable=True,
        tags=("gem", "medicine", "sustain"),
        link_preferences={"food": 2.0, "medicine": 2.5, "armor": 2.0},
        base_cost=4,
    ),
    ItemMeta(
        id="dynamic_glacier",
        name="动感冰川",
        aliases=("劲爽「冰川」", "冰川", "动感冰"),
        width=1,
        height=2,
        rotatable=True,
        tags=("relic", "ice"),
        link_preferences={"drink": 2.5, "冰点冷萃": 3.0, "原木书桌": 2.0},
        base_cost=4,
    ),
    ItemMeta(
        id="lemonade",
        name="柠檬水",
        aliases=("柠檬气泡水", "冰柠檬水", "柠檬"),
        width=1,
        height=2,
        rotatable=True,
        tags=("food", "drink"),
        link_preferences={"托盘": 3.0, "food": 2.0},
        base_cost=2,
    ),
    # --- Cotton Fluff core & burst items ---
    ItemMeta(
        id="mint_dish",
        name="薄荷料理",
        aliases=("薄荷饭", "薄荷料", "薄荷餐"),
        width=2,
        height=1,
        rotatable=True,
        tags=("food", "cotton_core"),
        link_preferences={"托盘": 4.0, "food": 2.5, "原木书桌": 3.0, "鲁莽挥击": 2.5},
        base_cost=3,
    ),
    ItemMeta(
        id="reckless_strike",
        name="鲁莽挥击",
        aliases=("鲁莽击", "鲁莽挥"),
        width=2,
        height=1,
        rotatable=True,
        tags=("weapon", "burst", "cotton_core"),
        link_preferences={"武器架": 5.0, "clock": 4.5, "绵绵护符": 4.5, "原木书桌": 3.5},
        base_cost=4,
    ),
    ItemMeta(
        id="weapon_rack",
        name="武器架",
        aliases=("兵器架", "武器架子"),
        width=2,
        height=2,
        rotatable=False,
        tags=("furniture", "weapon_support", "cotton_core"),
        link_preferences={"weapon": 5.0, "burst": 4.0, "鲁莽挥击": 5.5, "碎甲风暴": 4.0},
        base_cost=5,
    ),
    ItemMeta(
        id="knowledge_gem",
        name="学识宝石",
        aliases=("知识宝石", "学识石"),
        width=2,
        height=1,
        rotatable=True,
        tags=("gem", "support"),
        link_preferences={"原木书桌": 3.0, "clock": 2.5, "relic": 2.0},
        base_cost=4,
    ),
    ItemMeta(
        id="shield_emblem",
        name="盾纹徽章",
        aliases=("盾徽章", "盾纹徽"),
        width=2,
        height=1,
        rotatable=True,
        tags=("armor", "relic"),
        link_preferences={"armor": 2.5, "原木书桌": 2.5, "武器架": 2.0},
        base_cost=3,
    ),
    ItemMeta(
        id="armor_shatter_storm",
        name="碎甲风暴",
        aliases=("碎甲风", "碎甲"),
        width=2,
        height=1,
        rotatable=True,
        tags=("weapon", "burst"),
        link_preferences={"武器架": 4.5, "clock": 3.5, "陨铁": 3.0},
        base_cost=4,
    ),
    ItemMeta(
        id="pendulum_clock",
        name="大摆钟",
        aliases=("摆钟", "大摆"),
        width=1,
        height=2,
        rotatable=True,
        tags=("clock", "relic", "cotton_core"),
        link_preferences={"weapon": 4.5, "武器架": 4.0, "原木书桌": 3.5, "burst": 4.0},
        base_cost=5,
    ),
    ItemMeta(
        id="takemoto_vitamin",
        name="竹本！Vitamin！",
        aliases=("竹本Vitamin", "竹本维他命", "竹本", "Vitamin"),
        width=1,
        height=1,
        rotatable=False,
        tags=("medicine", "drink", "support"),
        link_preferences={"weapon": 2.5, "burst": 2.5, "原木书桌": 2.5},
        base_cost=3,
    ),
    ItemMeta(
        id="meteoric_iron",
        name="陨铁",
        aliases=("天外陨铁", "陨铁块"),
        width=1,
        height=1,
        rotatable=False,
        tags=("material", "weapon_support"),
        link_preferences={"weapon": 3.5, "武器架": 3.0, "鲁莽挥击": 3.5},
        base_cost=3,
    ),
    ItemMeta(
        id="fluffy_amulet",
        name="绵绵护符",
        aliases=("绵绵符", "棉绒护符", "绵绵护"),
        width=1,
        height=1,
        rotatable=False,
        tags=("amulet", "burst", "cotton_core"),
        link_preferences={"burst": 5.0, "鲁莽挥击": 5.0, "clock": 3.5},
        base_cost=5,
    ),
    ItemMeta(
        id="muscle_faith",
        name="肌肉信仰",
        aliases=("肌肉信", "肌肉"),
        width=1,
        height=1,
        rotatable=False,
        tags=("relic", "burst"),
        link_preferences={"burst": 3.5, "weapon": 3.0, "大摆钟": 2.5},
        base_cost=4,
    ),
    # --- Generic food / medicine placeholders matching category rules ---
    ItemMeta(
        id="energy_drink",
        name="能量饮料",
        aliases=("能量饮",),
        width=1,
        height=1,
        rotatable=False,
        tags=("food", "drink"),
        link_preferences={"托盘": 3.0, "food": 2.0},
        base_cost=2,
    ),
    ItemMeta(
        id="nutrition_meal",
        name="营养餐",
        aliases=("特制营养餐",),
        width=2,
        height=1,
        rotatable=True,
        tags=("food",),
        link_preferences={"托盘": 3.5, "food": 2.0},
        base_cost=3,
    ),
    ItemMeta(
        id="first_aid_kit",
        name="急救包",
        aliases=("医疗包", "急救箱"),
        width=2,
        height=1,
        rotatable=True,
        tags=("medicine", "sustain"),
        link_preferences={"原木书桌": 2.5, "medicine": 2.5},
        base_cost=3,
    ),
    ItemMeta(
        id="healing_potion",
        name="特效药",
        aliases=("恢复药剂", "止痛药", "回复药"),
        width=1,
        height=1,
        rotatable=False,
        tags=("medicine", "sustain"),
        link_preferences={"原木书桌": 2.5, "medicine": 2.5},
        base_cost=2,
    ),
)

ITEMS: dict[str, ItemMeta] = {item.name: item for item in _ITEM_LIST}
_ALIAS_INDEX: dict[str, ItemMeta] = {}
for _item in _ITEM_LIST:
    _ALIAS_INDEX[normalize_item_key(_item.name)] = _item
    for _alias in _item.aliases:
        _ALIAS_INDEX[normalize_item_key(_alias)] = _item


def resolve_item(raw_text: str, *, min_similarity: float = 0.72) -> ItemMeta | None:
    """Resolve raw OCR text to a known ItemMeta via exact, alias, or fuzzy matching."""
    key = normalize_item_key(raw_text)
    if not key:
        return None
    if key in _ALIAS_INDEX:
        return _ALIAS_INDEX[key]
    # Substring check (longer keys first to avoid short accidental hits).
    for alias_key, meta in sorted(_ALIAS_INDEX.items(), key=lambda kv: len(kv[0]), reverse=True):
        if len(alias_key) >= 2 and alias_key in key:
            return meta
    best_meta: ItemMeta | None = None
    best_ratio = 0.0
    for alias_key, meta in _ALIAS_INDEX.items():
        if len(alias_key) < 2:
            continue
        ratio = SequenceMatcher(None, key, alias_key).ratio()
        if ratio > best_ratio:
            best_ratio = ratio
            best_meta = meta
    if best_meta is not None and best_ratio >= min_similarity:
        return best_meta
    return None


# ---------------------------------------------------------------------------
# Archetype Blueprints (BV1tNSbzKEKt)
# ---------------------------------------------------------------------------

DECOMPOSER_BLUEPRINT = ArchetypeBlueprint(
    id="decomposer",
    name="分解者 · 最强之盾",
    subtitle="不死之身（腐蚀+护盾+食物回血体系）",
    character_name="分解者",
    stages={
        "early_1_4": StageRule(
            stage="early_1_4",
            priority_items=("腐蚀斩击", "怀表", "火腿", "垃圾袋"),
            secondary_items=("分解射线", "托盘", "腐朽护符", "大肉包", "冰点冷萃", "原木书桌"),
            secondary_tags=("food",),
            max_out_items=("腐蚀斩击", "怀表", "火腿", "垃圾袋"),
        ),
        "mid_4_8": StageRule(
            stage="mid_4_8",
            priority_items=("腐蚀斩击", "怀表", "火腿", "垃圾袋", "腐朽护符", "冰点冷萃"),
            secondary_items=("原木书桌", "锈迹护腕", "剑士肩甲", "治疗宝石"),
            keep_base_only_items=("分解射线", "动感冰川", "托盘", "柠檬水"),
            secondary_tags=("food", "medicine"),
            max_out_items=("腐蚀斩击", "怀表", "火腿", "垃圾袋", "腐朽护符", "冰点冷萃"),
        ),
        "challenge": StageRule(
            stage="challenge",
            max_out_items=(
                "腐蚀斩击",
                "怀表",
                "火腿",
                "垃圾袋",
                "腐朽护符",
                "原木书桌",
                "冰点冷萃",
            ),
            max_out_tags=("food", "medicine"),
            keep_base_only_items=(
                "分解射线",
                "治疗宝石",
                "动感冰川",
                "锈迹护腕",
                "剑士肩甲",
                "托盘",
                "柠檬水",
            ),
        ),
    },
    # 7×5 board. The top-left 5×3 is open from turn one. Stars are
    # relative to the item, with clockwise turns from the shop icon.
    anchors=(
        AnchorSpec("腐蚀斩击", row=0, col=3, rotation=1, priority=22),
        AnchorSpec("怀表", row=0, col=2, priority=21),
        AnchorSpec("火腿", row=1, col=1, priority=20),
        AnchorSpec("垃圾袋", row=0, col=1, priority=19),
        AnchorSpec("冰点冷萃", row=1, col=4, priority=18),
        AnchorSpec("腐朽护符", row=0, col=4, rotation=1, priority=18),
        AnchorSpec("原木书桌", row=2, col=1, priority=17),
        AnchorSpec("托盘", row=2, col=5, priority=14),
    ),
)

COTTON_FLUFF_BLUEPRINT = ArchetypeBlueprint(
    id="cotton_fluff",
    name="棉绒绒 · 最强之矛",
    subtitle="最强之矛（武器架+钟表加速+极限爆发）",
    character_name="棉绒绒",
    stages={
        "early_1_4": StageRule(
            stage="early_1_4",
            priority_items=("薄荷料理", "鲁莽挥击", "武器架", "盾纹徽章"),
            secondary_items=("学识宝石", "碎甲风暴", "怀表", "托盘", "陨铁"),
            max_out_items=("鲁莽挥击", "武器架", "怀表"),
        ),
        "mid_4_8": StageRule(
            stage="mid_4_8",
            priority_items=("薄荷料理", "鲁莽挥击", "武器架", "学识宝石", "盾纹徽章"),
            secondary_items=("碎甲风暴", "大摆钟", "原木书桌", "竹本！Vitamin！", "陨铁"),
            max_out_items=("鲁莽挥击", "武器架", "大摆钟", "原木书桌"),
        ),
        "challenge": StageRule(
            stage="challenge",
            max_out_items=("鲁莽挥击", "怀表", "大摆钟", "原木书桌", "武器架", "绵绵护符"),
            keep_base_only_items=(
                "薄荷料理",
                "竹本！Vitamin！",
                "学识宝石",
                "盾纹徽章",
                "肌肉信仰",
                "陨铁",
                "托盘",
            ),
        ),
    },
    anchors=(
        AnchorSpec("武器架", row=1, col=3, rotation=0, priority=22),
        AnchorSpec("鲁莽挥击", row=1, col=1, rotation=0, priority=23),
        AnchorSpec("怀表", row=2, col=2, rotation=0, priority=21),
        AnchorSpec("绵绵护符", row=2, col=1, rotation=0, priority=20),
        AnchorSpec("大摆钟", row=1, col=5, rotation=0, priority=21),
        AnchorSpec("原木书桌", row=3, col=3, rotation=0, priority=20),
        AnchorSpec("薄荷料理", row=3, col=1, rotation=0, priority=16),
        AnchorSpec("托盘", row=4, col=0, rotation=0, priority=12),
        AnchorSpec("学识宝石", row=0, col=0, rotation=0, priority=14),
        AnchorSpec("盾纹徽章", row=1, col=0, rotation=1, priority=13),
        AnchorSpec("碎甲风暴", row=0, col=3, rotation=0, priority=15),
        AnchorSpec("竹本！Vitamin！", row=0, col=2, rotation=0, priority=12),
        AnchorSpec("陨铁", row=0, col=5, rotation=0, priority=11),
        AnchorSpec("肌肉信仰", row=1, col=6, rotation=0, priority=10),
    ),
)

ARCHETYPES: dict[ArchetypeId, ArchetypeBlueprint] = {
    "decomposer": DECOMPOSER_BLUEPRINT,
    "cotton_fluff": COTTON_FLUFF_BLUEPRINT,
}


def get_blueprint(archetype: ArchetypeId) -> ArchetypeBlueprint:
    return ARCHETYPES[archetype]


def stage_for_round(round_no: int | None, mode: str = "regular") -> StageKind:
    """Map current round number and mode to blueprint stage."""
    if mode == "challenge" or (round_no is not None and round_no >= 9):
        return "challenge"
    if round_no is None or round_no <= 4:
        return "early_1_4"
    return "mid_4_8"


def item_role(blueprint: ArchetypeBlueprint, stage: StageKind, item: ItemMeta) -> ItemRole:
    """Classify an item's role under the given blueprint and stage.

    Explicit per-item rules always take precedence over category tag rules
    (e.g., in decomposer challenge mode, 柠檬水 and 治疗宝石 stay keep_base_only
    even though food/medicine tags default to max_out).
    """
    rule = blueprint.stage_rule(stage)
    # 1. Explicit item-name overrides first.
    if item.name in rule.keep_base_only_items:
        return "keep_base_only"
    if item.name in rule.max_out_items and stage == "challenge":
        return "max_out"
    if item.name in rule.priority_items:
        return "priority"
    if item.name in rule.secondary_items:
        return "secondary"
    if item.name in rule.max_out_items:
        return "max_out"

    # 2. Category tag rules (e.g., 所有食物 / 食物 / 药品).
    tag_set = set(item.tags)
    if tag_set & set(rule.keep_base_only_tags):
        return "keep_base_only"
    if tag_set & set(rule.max_out_tags):
        return "max_out"
    if tag_set & set(rule.priority_tags):
        return "priority"
    if tag_set & set(rule.secondary_tags):
        return "secondary"
    return "ignore"


def should_upgrade(blueprint: ArchetypeBlueprint, stage: StageKind, item: ItemMeta) -> bool:
    """Return True if buying duplicates/UP copies to star-up this item is desired."""
    role = item_role(blueprint, stage, item)
    if role == "keep_base_only":
        return False
    if role in ("max_out", "priority"):
        return True
    if role == "secondary":
        if blueprint.id == "decomposer":
            challenge = blueprint.stage_rule("challenge")
            return item.name in challenge.max_out_items or (
                stage == "mid_4_8"
                and item.name not in challenge.keep_base_only_items
                and bool(set(item.tags).intersection(challenge.max_out_tags))
            )
        # In challenge mode secondary doesn't exist; in early/mid allow upgrading
        # secondary items that are listed in max_out for challenge or current stage.
        rule = blueprint.stage_rule(stage)
        challenge_rule = blueprint.stage_rule("challenge")
        if item.name in rule.max_out_items or item.name in challenge_rule.max_out_items:
            return True
        if (
            set(item.tags) & set(challenge_rule.max_out_tags)
            and item.name not in challenge_rule.keep_base_only_items
        ):
            return True
    return False


def item_priority_score(
    blueprint: ArchetypeBlueprint,
    stage: StageKind,
    item: ItemMeta,
    *,
    is_owned: bool,
    is_upgrade: bool,
    allow_keep_base_placeholder: bool = False,
) -> float | None:
    """Return draft score for buying an item, or None if it should be skipped."""
    role = item_role(blueprint, stage, item)
    if role == "ignore":
        return None
    if role == "keep_base_only" and is_owned:
        if not allow_keep_base_placeholder:
            return None
        return 15.0

    base_scores: dict[ItemRole, float] = {
        "max_out": 110.0,
        "priority": 100.0,
        "secondary": 65.0,
        "keep_base_only": 72.0,
        "ignore": 0.0,
    }
    score = base_scores[role]

    if is_owned:
        if not should_upgrade(blueprint, stage, item):
            return None
        # Upgrading a core piece is generally high value; UP badge gives extra push.
        score += 28.0 if is_upgrade else 12.0
    else:
        # Acquiring the first copy of a missing core piece gets an urgency boost.
        if role in ("max_out", "priority"):
            score += 20.0
        if is_upgrade:
            score += 10.0

    anchor = blueprint.anchor_for(item.name)
    if anchor is not None:
        score += anchor.priority * 0.5
    return score
