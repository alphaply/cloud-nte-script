"""Shadow Board (7x5 backpack + 7x3 warehouse) & pure-Python 2D packing/decision solver.

Zero LLM calls, deterministic, millisecond-level execution compatible with ``low_cpu``.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Literal, Union

from cloud_nte.game.modules.anomaly_chess.blueprints import (
    ITEMS,
    ArchetypeBlueprint,
    ItemMeta,
    StageKind,
    get_blueprint,
    item_priority_score,
    item_role,
    should_upgrade,
    stage_for_round,
)
from cloud_nte.game.modules.anomaly_chess.config import AnomalyChessConfig
from cloud_nte.game.modules.anomaly_chess.vision import BoardObservation, ShopSlotView

BACKPACK_ROWS = 5
BACKPACK_COLS = 7
WAREHOUSE_ROWS = 3
WAREHOUSE_COLS = 7
MAX_ITEM_LEVEL = 5

ZoneKind = Literal["backpack", "warehouse"]


@dataclass
class PlacedItem:
    instance_id: str
    item_name: str
    zone: ZoneKind
    row: int
    col: int
    rotation: int = 0
    level: int = 1

    @property
    def meta(self) -> ItemMeta:
        return ITEMS[self.item_name]

    def links_to(self, other: PlacedItem) -> bool:
        if self.meta.link_tags and not set(self.meta.link_tags).intersection(other.meta.tags):
            return False
        target = set(other.cells())
        for star in self.meta.stars:
            dr, dc = self.meta.rotated(star, self.rotation)
            if (self.row + dr, self.col + dc) in target:
                return True
        return False

    @property
    def width(self) -> int:
        return self.meta.effective_size(self.rotation)[0]

    @property
    def height(self) -> int:
        return self.meta.effective_size(self.rotation)[1]

    def cells(self) -> list[tuple[int, int]]:
        return [(self.row + dr, self.col + dc) for dr, dc in self.meta.offsets(self.rotation)]


@dataclass(frozen=True)
class PlacementCandidate:
    zone: ZoneKind
    row: int
    col: int
    rotation: int
    score: float
    anchor_matched: bool = False
    link_score: float = 0.0


# ---------------------------------------------------------------------------
# Action Types produced by PrepDecisionEngine
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class BuyAndMergeAction:
    slot_index: int
    item_name: str
    target_instance_id: str
    target_zone: ZoneKind
    target_row: int
    target_col: int
    price: int


@dataclass(frozen=True)
class BuyAndPlaceAction:
    slot_index: int
    item_name: str
    zone: ZoneKind
    row: int
    col: int
    rotation: int
    price: int


@dataclass(frozen=True)
class MoveItemAction:
    instance_id: str
    item_name: str
    from_zone: ZoneKind
    from_row: int
    from_col: int
    to_zone: ZoneKind
    to_row: int
    to_col: int
    rotation: int


@dataclass(frozen=True)
class SellItemAction:
    instance_id: str
    item_name: str
    zone: ZoneKind
    row: int
    col: int


@dataclass(frozen=True)
class RefreshShopAction:
    cost: int


@dataclass(frozen=True)
class StartBattleAction:
    reason: str = "prep_complete"


PrepAction = Union[
    BuyAndMergeAction,
    BuyAndPlaceAction,
    MoveItemAction,
    SellItemAction,
    RefreshShopAction,
    StartBattleAction,
]


# ---------------------------------------------------------------------------
# Shadow Board
# ---------------------------------------------------------------------------


def _default_backpack_mask() -> list[list[bool]]:
    """The upper-left 5×3 area is open at the start."""
    return [[r < 3 and c < 5 for c in range(BACKPACK_COLS)] for r in range(BACKPACK_ROWS)]


def _full_mask(rows: int, cols: int) -> list[list[bool]]:
    return [[True for _ in range(cols)] for _ in range(rows)]


@dataclass
class ShadowBoard:
    """In-memory mirror of the 7x5 backpack and 7x3 warehouse."""

    backpack_unlocked: list[list[bool]] = field(default_factory=_default_backpack_mask)
    warehouse_unlocked: list[list[bool]] = field(
        default_factory=lambda: _full_mask(WAREHOUSE_ROWS, WAREHOUSE_COLS)
    )
    items: dict[str, PlacedItem] = field(default_factory=dict)
    _seq: int = 0

    @classmethod
    def full_unlocked(cls) -> ShadowBoard:
        return cls(
            backpack_unlocked=_full_mask(BACKPACK_ROWS, BACKPACK_COLS),
            warehouse_unlocked=_full_mask(WAREHOUSE_ROWS, WAREHOUSE_COLS),
        )

    def clone(self) -> ShadowBoard:
        return copy.deepcopy(self)

    def _dims(self, zone: ZoneKind) -> tuple[int, int]:
        return (
            (BACKPACK_ROWS, BACKPACK_COLS)
            if zone == "backpack"
            else (WAREHOUSE_ROWS, WAREHOUSE_COLS)
        )

    def _mask(self, zone: ZoneKind) -> list[list[bool]]:
        return self.backpack_unlocked if zone == "backpack" else self.warehouse_unlocked

    def sync_unlocked_mask(self, zone: ZoneKind, mask: list[list[bool]]) -> None:
        rows, cols = self._dims(zone)
        if len(mask) != rows or any(len(row) != cols for row in mask):
            raise ValueError(f"Invalid mask dimensions for {zone}: expected {rows}x{cols}")
        copied = [list(row) for row in mask]
        if zone == "backpack":
            self.backpack_unlocked = copied
        else:
            self.warehouse_unlocked = copied

    def unlock_cell(self, row: int, col: int, *, zone: ZoneKind = "backpack") -> None:
        rows, cols = self._dims(zone)
        if not (0 <= row < rows and 0 <= col < cols):
            raise ValueError(f"Cell ({row}, {col}) out of bounds for {zone}")
        self._mask(zone)[row][col] = True

    def occupancy_map(
        self, zone: ZoneKind, *, ignore_id: str | None = None
    ) -> dict[tuple[int, int], str]:
        occupied: dict[tuple[int, int], str] = {}
        for iid, item in self.items.items():
            if item.zone != zone or iid == ignore_id:
                continue
            for cell in item.cells():
                occupied[cell] = iid
        return occupied

    def can_place(
        self,
        zone: ZoneKind,
        item_name: str,
        row: int,
        col: int,
        rotation: int = 0,
        *,
        ignore_id: str | None = None,
    ) -> bool:
        if item_name not in ITEMS:
            return False
        meta = ITEMS[item_name]
        turns = rotation % 4
        if turns not in meta.allowed_rotations() and (turns % 2 != 0 and not meta.rotatable):
            return False
        w, h = meta.effective_size(turns)
        rows, cols = self._dims(zone)
        if row < 0 or col < 0 or row + h > rows or col + w > cols:
            return False
        mask = self._mask(zone)
        occupied = self.occupancy_map(zone, ignore_id=ignore_id)
        for dr, dc in meta.offsets(turns):
            r, c = row + dr, col + dc
            if not mask[r][c] or (r, c) in occupied:
                return False
        return True

    def place(
        self,
        zone: ZoneKind,
        item_name: str,
        row: int,
        col: int,
        rotation: int = 0,
        *,
        level: int = 1,
        instance_id: str | None = None,
    ) -> PlacedItem:
        if not self.can_place(zone, item_name, row, col, rotation):
            raise ValueError(f"Cannot place {item_name} at {zone}({row},{col}) rot={rotation}")
        if instance_id is None:
            self._seq += 1
            instance_id = f"item_{self._seq}"
        placed = PlacedItem(
            instance_id=instance_id,
            item_name=item_name,
            zone=zone,
            row=row,
            col=col,
            rotation=rotation % 4,
            level=level,
        )
        self.items[instance_id] = placed
        return placed

    def remove(self, instance_id: str) -> PlacedItem:
        return self.items.pop(instance_id)

    def move(
        self,
        instance_id: str,
        zone: ZoneKind,
        row: int,
        col: int,
        rotation: int = 0,
    ) -> PlacedItem:
        item = self.items[instance_id]
        if not self.can_place(zone, item.item_name, row, col, rotation, ignore_id=instance_id):
            raise ValueError(
                f"Cannot move {item.item_name} ({instance_id}) to {zone}({row},{col}) rot={rotation}"
            )
        item.zone = zone
        item.row = row
        item.col = col
        item.rotation = rotation % 4
        return item

    def items_in(self, zone: ZoneKind) -> list[PlacedItem]:
        return [item for item in self.items.values() if item.zone == zone]

    def owned_names(self) -> set[str]:
        return {item.item_name for item in self.items.values()}

    def count_owned(self, item_name: str) -> int:
        return sum(1 for item in self.items.values() if item.item_name == item_name)

    def find_upgrade_target(
        self, item_name: str, *, max_level: int = MAX_ITEM_LEVEL
    ) -> PlacedItem | None:
        """Find the best existing copy of ``item_name`` to star-up (prefers backpack)."""
        candidates = [
            item
            for item in self.items.values()
            if item.item_name == item_name and item.level < max_level
        ]
        if not candidates:
            return None
        candidates.sort(
            key=lambda it: (0 if it.zone == "backpack" else 1, -it.level, it.instance_id)
        )
        return candidates[0]

    def upgrade_item(self, instance_id: str, *, max_level: int = MAX_ITEM_LEVEL) -> PlacedItem:
        item = self.items[instance_id]
        item.level = min(max_level, item.level + 1)
        return item

    def unlocked_free_cells(self, zone: ZoneKind) -> int:
        rows, cols = self._dims(zone)
        mask = self._mask(zone)
        occupied = self.occupancy_map(zone)
        return sum(
            1 for r in range(rows) for c in range(cols) if mask[r][c] and (r, c) not in occupied
        )

    def adjacent_items(
        self,
        zone: ZoneKind,
        cells: list[tuple[int, int]],
        *,
        ignore_id: str | None = None,
    ) -> list[PlacedItem]:
        cell_set = set(cells)
        occupied = self.occupancy_map(zone, ignore_id=ignore_id)
        neighbor_ids: set[str] = set()
        for r, c in cell_set:
            for dr, dc in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                nb_cell = (r + dr, c + dc)
                if nb_cell not in cell_set and nb_cell in occupied:
                    neighbor_ids.add(occupied[nb_cell])
        return [self.items[nid] for nid in sorted(neighbor_ids)]

    def _pair_synergy(self, a: ItemMeta, b: ItemMeta) -> float:
        score = 0.0
        for pref_key, weight in a.link_preferences.items():
            if pref_key == b.name or pref_key in b.tags:
                score += weight
        for pref_key, weight in b.link_preferences.items():
            if pref_key == a.name or pref_key in a.tags:
                score += weight
        return score

    def placement_score(
        self,
        item_name: str,
        row: int,
        col: int,
        rotation: int,
        blueprint: ArchetypeBlueprint,
        stage: StageKind,
        *,
        zone: ZoneKind = "backpack",
        ignore_id: str | None = None,
    ) -> PlacementCandidate:
        meta = ITEMS[item_name]
        w, h = meta.effective_size(rotation)
        cells = [(row + dr, col + dc) for dr, dc in meta.offsets(rotation)]

        anchor_matched = False
        score = 0.0
        if zone == "backpack":
            anchor = blueprint.anchor_for(item_name)
            if (
                anchor is not None
                and anchor.row == row
                and anchor.col == col
                and rotation == anchor.rotation
            ):
                anchor_matched = True
                score += 1000.0 + anchor.priority * 1.5

        if blueprint.id == "decomposer" and zone == "backpack":
            # Supplementary food beside the bag or the tray, never on top of
            # a future anchor. This leaves the center intact from round one.
            if "food" in meta.tags and not anchor and (row, col) in ((0, 0), (1, 5)):
                score += 45
            candidate = PlacedItem("", item_name, zone, row, col, rotation)
            link_score = sum(
                8.0 * (candidate.links_to(it) + it.links_to(candidate))
                for it in self.items_in(zone)
                if it.instance_id != ignore_id
            )
        else:
            neighbors = self.adjacent_items(zone, cells, ignore_id=ignore_id)
            link_score = sum(self._pair_synergy(meta, nb.meta) for nb in neighbors)
        score += link_score * 3.0

        # Compactness: reward touching existing items or unlocked-region borders,
        # and prefer keeping core items near the center of the 7x5 board.
        occupied = self.occupancy_map(zone, ignore_id=ignore_id)
        rows, cols = self._dims(zone)
        mask = self._mask(zone)
        cell_set = set(cells)
        border_contacts = 0
        for r, c in cells:
            for dr, dc in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                nr, nc = r + dr, c + dc
                if (nr, nc) in cell_set:
                    continue
                if (
                    nr < 0
                    or nr >= rows
                    or nc < 0
                    or nc >= cols
                    or not mask[nr][nc]
                    or (nr, nc) in occupied
                ):
                    border_contacts += 1
        score += border_contacts * 0.65

        center_r = row + (h - 1) / 2.0
        center_c = col + (w - 1) / 2.0
        target_r = (rows - 1) / 2.0
        target_c = (cols - 1) / 2.0
        score -= (abs(center_r - target_r) + abs(center_c - target_c)) * 0.35

        # Mild tie-breaker favoring unrotated orientation when scores tie.
        if rotation % 2 == 0:
            score += 0.05

        return PlacementCandidate(
            zone=zone,
            row=row,
            col=col,
            rotation=rotation % 4,
            score=round(score, 4),
            anchor_matched=anchor_matched,
            link_score=round(link_score, 4),
        )

    def find_best_placement(
        self,
        item_name: str,
        blueprint: ArchetypeBlueprint,
        stage: StageKind,
        *,
        zone: ZoneKind = "backpack",
        ignore_id: str | None = None,
    ) -> PlacementCandidate | None:
        if item_name not in ITEMS:
            return None
        meta = ITEMS[item_name]
        rows, cols = self._dims(zone)
        rotations = meta.allowed_rotations()
        anchor = blueprint.anchor_for(item_name)
        if anchor and anchor.rotation not in rotations:
            rotations = (*rotations, anchor.rotation)

        reserved = set()
        if zone == "backpack" and blueprint.id == "decomposer":
            for spec in blueprint.anchors:
                if spec.item_name != item_name:
                    reserved.update(
                        (spec.row + dr, spec.col + dc)
                        for dr, dc in ITEMS[spec.item_name].offsets(spec.rotation)
                    )
        best: PlacementCandidate | None = None
        for rot in rotations:
            w, h = meta.effective_size(rot)
            for r in range(rows - h + 1):
                for c in range(cols - w + 1):
                    if not self.can_place(zone, item_name, r, c, rot, ignore_id=ignore_id):
                        continue
                    if reserved and any(
                        (r + dr, c + dc) in reserved for dr, dc in meta.offsets(rot)
                    ):
                        continue
                    cand = self.placement_score(
                        item_name,
                        r,
                        c,
                        rot,
                        blueprint,
                        stage,
                        zone=zone,
                        ignore_id=ignore_id,
                    )
                    if best is None or cand.score > best.score:
                        best = cand
        return best

    def choose_expand_cells(
        self,
        candidates: list[tuple[int, int]],
        count: int,
        blueprint: ArchetypeBlueprint,
    ) -> list[tuple[int, int]]:
        """Choose which expandable cells to unlock, prioritizing blueprint core anchors."""
        anchor_weights: dict[tuple[int, int], float] = {}
        for spec in blueprint.anchors:
            meta = ITEMS.get(spec.item_name)
            if meta is None:
                continue
            for dr, dc in meta.offsets(spec.rotation):
                cell = (spec.row + dr, spec.col + dc)
                anchor_weights[cell] = max(anchor_weights.get(cell, 0.0), float(spec.priority))

        def cell_score(cell: tuple[int, int]) -> tuple[float, float, float]:
            r, c = cell
            adj_unlocked = sum(
                1
                for dr, dc in ((-1, 0), (1, 0), (0, -1), (0, 1))
                if 0 <= r + dr < BACKPACK_ROWS
                and 0 <= c + dc < BACKPACK_COLS
                and self.backpack_unlocked[r + dr][c + dc]
            )
            anchor_bonus = anchor_weights.get(cell, 0.0)
            center_dist = abs(r - 2.0) + abs(c - 3.0)
            return (anchor_bonus + adj_unlocked * 4.0, -center_dist, -r * 0.01 - c * 0.001)

        ranked = sorted(dict.fromkeys(candidates), key=cell_score, reverse=True)
        return ranked[: max(0, count)]

    def choose_sell_candidates(
        self,
        needed_item: str,
        blueprint: ArchetypeBlueprint,
        stage: StageKind,
    ) -> list[PlacedItem]:
        """Return expendable backpack items ordered from least valuable to most valuable."""
        needed_meta = ITEMS.get(needed_item)
        if needed_meta is None:
            return []
        needed_role = item_role(blueprint, stage, needed_meta)
        role_rank = {
            "ignore": 0,
            "secondary": 1,
            "keep_base_only": 2,
            "priority": 3,
            "max_out": 4,
        }
        needed_rank = role_rank[needed_role]

        expendable: list[tuple[tuple[int, int, int, str], PlacedItem]] = []
        for item in self.items_in("backpack"):
            if item.item_name == needed_item:
                continue
            rank = role_rank[item_role(blueprint, stage, item.meta)]
            # Never sell an item of equal or higher tier to make room.
            if rank >= needed_rank:
                continue
            # Never sell starred-up core pieces.
            if rank >= 3:
                continue
            expendable.append(
                ((rank, item.level, item.width * item.height, item.instance_id), item)
            )
        expendable.sort(key=lambda pair: pair[0])
        return [item for _, item in expendable]


# ---------------------------------------------------------------------------
# Prep Decision Engine
# ---------------------------------------------------------------------------


class PrepDecisionEngine:
    """Deterministic shop drafting, packing, warehouse staging, and refresh controller."""

    def score_shop_slot(
        self,
        slot: ShopSlotView,
        board: ShadowBoard,
        blueprint: ArchetypeBlueprint,
        stage: StageKind,
        gold: int,
    ) -> float | None:
        if slot.sold_out or not slot.item_name or slot.item_name not in ITEMS:
            return None
        meta = ITEMS[slot.item_name]
        price = slot.price
        if price is None or price > gold:
            return None

        upgrade_target = board.find_upgrade_target(slot.item_name)
        is_owned = board.count_owned(slot.item_name) > 0
        is_upgrade = bool(slot.has_up_badge or upgrade_target is not None)

        # An UP badge also reveals an existing copy on a resumed board.
        if is_upgrade and not should_upgrade(blueprint, stage, meta):
            return None
        if blueprint.id == "decomposer":
            core = blueprint.stage_rule("challenge").max_out_items
            if meta.name not in core and stage == "early_1_4":
                # Two different fillers suffice for the three-food passive with ham.
                # Keep money available for the next refresh and a core purchase.
                if "food" in meta.tags:
                    fillers = {
                        name
                        for name in board.owned_names()
                        if name not in core and "food" in ITEMS[name].tags
                    }
                    if is_upgrade or len(fillers) >= 2 or price > 4:
                        return None
                if gold - price < 5:
                    return None

        # If owned and already maxed out, skip buying extra copies for keep_base_only or maxed core.
        if is_owned and (upgrade_target is None or not should_upgrade(blueprint, stage, meta)):
            return None

        score = item_priority_score(
            blueprint,
            stage,
            meta,
            is_owned=is_owned,
            is_upgrade=is_upgrade,
        )
        if score is None:
            return None

        if (
            blueprint.id == "decomposer"
            and meta.name in blueprint.stage_rule("challenge").max_out_items
        ):
            score += 90
        # Slight preference for cheaper cost per score when gold is tight.
        score -= price * 0.3
        return round(score, 4)

    def core_deficit_weight(
        self,
        board: ShadowBoard,
        blueprint: ArchetypeBlueprint,
        stage: StageKind,
    ) -> float:
        """Estimate how much core build value is still missing or un-maxed."""
        rule = blueprint.stage_rule(stage)
        core_names = tuple(dict.fromkeys((*rule.priority_items, *rule.max_out_items)))
        deficit = 0.0
        for name in core_names:
            meta = ITEMS.get(name)
            if meta is None:
                continue
            copies = [it for it in board.items.values() if it.item_name == name]
            if not copies:
                deficit += 1.5
            elif should_upgrade(blueprint, stage, meta):
                highest = max(it.level for it in copies)
                if highest < MAX_ITEM_LEVEL:
                    deficit += 0.6 * (MAX_ITEM_LEVEL - highest)
        return round(deficit, 2)

    def should_refresh(
        self,
        gold: int,
        refresh_cost: int | None,
        shop_slots: list[ShopSlotView],
        board: ShadowBoard,
        blueprint: ArchetypeBlueprint,
        stage: StageKind,
        config: AnomalyChessConfig,
    ) -> bool:
        if refresh_cost is None:
            return False
        # Never refresh while an affordable wanted item is still sitting in the shop.
        for slot in shop_slots:
            if self.score_shop_slot(slot, board, blueprint, stage, gold) is not None:
                return False

        # At 7×5, keep searching while empty cells or upgrade targets remain.
        expanded = blueprint.id == "decomposer" and stage != "early_1_4"
        if expanded and board.unlocked_free_cells("backpack") == 0:
            if not any(
                it.level < MAX_ITEM_LEVEL and should_upgrade(blueprint, stage, it.meta)
                for it in board.items_in("backpack")
            ):
                return False
        if refresh_cost == 0:
            return True

        if not config.allow_paid_refresh:
            return False

        remaining = gold - refresh_cost
        if remaining < config.refresh_reserve_gold:
            return False

        # Must still have enough gold after paying refresh to actually buy something (min ~3 gold).
        min_buy_gold = 3
        if remaining < min_buy_gold:
            return False

        if expanded:
            return remaining >= 9
        deficit = self.core_deficit_weight(board, blueprint, stage)
        if deficit >= 2.0:
            return True
        if deficit >= 1.0 and remaining >= max(config.refresh_reserve_gold + 2, 5):
            return True
        return False

    @staticmethod
    def refresh_limit(config: AnomalyChessConfig, starting_gold: int) -> int:
        # A high opening balance can also occur before the eighth win.
        if config.mode == "challenge" or starting_gold >= 100:
            return 28
        return 10

    def align_core(
        self,
        board: ShadowBoard,
        blueprint: ArchetypeBlueprint,
        stage: StageKind,
        *,
        incoming: str | None = None,
    ) -> MoveItemAction | None:
        """Move only identified pieces. Unknown occupied cells stay masked on resume."""
        if blueprint.id != "decomposer":
            return None
        occupied = board.occupancy_map("backpack")
        by_name = {it.item_name: it for it in board.items.values()}
        for anchor in blueprint.anchors:
            name = anchor.item_name
            if incoming and name != incoming:
                continue
            source = by_name.get(name)
            if source is None and name != incoming:
                continue
            target = PlacedItem("", name, "backpack", anchor.row, anchor.col, anchor.rotation)
            if (
                source
                and source.zone == "backpack"
                and source.cells() == target.cells()
                and source.rotation == anchor.rotation
            ):
                continue
            if not all(board.backpack_unlocked[r][c] for r, c in target.cells()):
                continue
            for cell in target.cells():
                blocker = board.items.get(occupied.get(cell, ""))
                if blocker is None or blocker is source:
                    continue
                if blueprint.anchor_for(blocker.item_name):
                    break
                dest = board.find_best_placement(
                    blocker.item_name, blueprint, stage, zone="warehouse"
                )
                if dest:
                    return MoveItemAction(
                        blocker.instance_id,
                        blocker.item_name,
                        "backpack",
                        blocker.row,
                        blocker.col,
                        "warehouse",
                        dest.row,
                        dest.col,
                        dest.rotation,
                    )
                break
            else:
                if source:
                    return MoveItemAction(
                        source.instance_id,
                        name,
                        source.zone,
                        source.row,
                        source.col,
                        "backpack",
                        anchor.row,
                        anchor.col,
                        anchor.rotation,
                    )
        return None

    def _try_promote_warehouse_item(
        self,
        board: ShadowBoard,
        blueprint: ArchetypeBlueprint,
        stage: StageKind,
    ) -> MoveItemAction | None:
        warehouse_items = board.items_in("warehouse")
        if not warehouse_items:
            return None
        role_weight = {
            "max_out": 4,
            "priority": 3,
            "keep_base_only": 2,
            "secondary": 1,
            "ignore": 0,
        }
        warehouse_items.sort(
            key=lambda it: (role_weight[item_role(blueprint, stage, it.meta)], it.level),
            reverse=True,
        )
        for item in warehouse_items:
            cand = board.find_best_placement(item.item_name, blueprint, stage, zone="backpack")
            if cand is not None:
                return MoveItemAction(
                    instance_id=item.instance_id,
                    item_name=item.item_name,
                    from_zone="warehouse",
                    from_row=item.row,
                    from_col=item.col,
                    to_zone="backpack",
                    to_row=cand.row,
                    to_col=cand.col,
                    rotation=cand.rotation,
                )
        return None

    def next_action(
        self,
        obs: BoardObservation,
        board: ShadowBoard,
        config: AnomalyChessConfig,
    ) -> PrepAction:
        """Choose the single highest-priority next action for the current prep screen."""
        blueprint = get_blueprint(config.archetype)
        stage = stage_for_round(obs.round_no, config.mode)
        if config.mode != "challenge" and "常规赛" in obs.raw_texts and (obs.round_no or 0) > 8:
            stage = "mid_4_8"
        gold = obs.gold if obs.gold is not None else 0

        # Expansion needs no clicks. Re-align only the pieces whose target opens up.
        if obs.round_no == 1 or (obs.round_no or 0) >= 5:
            align = self.align_core(board, blueprint, stage)
            if align is not None:
                return align

        # 1. Promote any staged warehouse item if backpack now has room.
        promote = self._try_promote_warehouse_item(board, blueprint, stage)
        if promote is not None:
            return promote

        # 2. Score all shop slots and pick the best actionable buy/merge/sell.
        scored: list[tuple[float, ShopSlotView]] = []
        for slot in obs.shop_slots:
            score = self.score_shop_slot(slot, board, blueprint, stage, gold)
            if score is not None:
                scored.append((score, slot))
        scored.sort(key=lambda pair: (-pair[0], pair[1].index))

        for _, slot in scored:
            assert slot.item_name is not None
            meta = ITEMS[slot.item_name]
            assert slot.price is not None
            price = slot.price

            # 2a. Merge/upgrade onto an existing copy (requires no extra grid space!).
            target = board.find_upgrade_target(slot.item_name)
            if target is not None and should_upgrade(blueprint, stage, meta):
                return BuyAndMergeAction(
                    slot_index=slot.index,
                    item_name=slot.item_name,
                    target_instance_id=target.instance_id,
                    target_zone=target.zone,
                    target_row=target.row,
                    target_col=target.col,
                    price=price,
                )

            clear = self.align_core(board, blueprint, stage, incoming=slot.item_name)
            if clear is not None:
                return clear

            # 2b. Place directly in the 7x5 backpack.
            bp_place = board.find_best_placement(slot.item_name, blueprint, stage, zone="backpack")
            if bp_place is not None:
                return BuyAndPlaceAction(
                    slot_index=slot.index,
                    item_name=slot.item_name,
                    zone="backpack",
                    row=bp_place.row,
                    col=bp_place.col,
                    rotation=bp_place.rotation,
                    price=price,
                )

            # 2c. For high-priority core items, try selling one transitional backpack item first.
            role = item_role(blueprint, stage, meta)
            if role in ("max_out", "priority") and (
                blueprint.id != "decomposer"
                or meta.name in blueprint.stage_rule("challenge").max_out_items
            ):
                sellables = board.choose_sell_candidates(slot.item_name, blueprint, stage)
                for victim in sellables:
                    sim = board.clone()
                    sim.remove(victim.instance_id)
                    if (
                        sim.find_best_placement(slot.item_name, blueprint, stage, zone="backpack")
                        is not None
                    ):
                        return SellItemAction(
                            instance_id=victim.instance_id,
                            item_name=victim.item_name,
                            zone=victim.zone,
                            row=victim.row,
                            col=victim.col,
                        )

            # 2d. Backpack full: hoard core/keep-base pieces in the 7x3 warehouse.
            if (blueprint.id == "decomposer" and blueprint.anchor_for(slot.item_name)) or (
                blueprint.id != "decomposer" and role in ("max_out", "priority", "keep_base_only")
            ):
                wh_place = board.find_best_placement(
                    slot.item_name, blueprint, stage, zone="warehouse"
                )
                if wh_place is not None:
                    return BuyAndPlaceAction(
                        slot_index=slot.index,
                        item_name=slot.item_name,
                        zone="warehouse",
                        row=wh_place.row,
                        col=wh_place.col,
                        rotation=wh_place.rotation,
                        price=price,
                    )

        # 3. Consider refreshing shop if budget & deficit justify it.
        if self.should_refresh(
            gold,
            obs.refresh_cost,
            [],  # All offers were evaluated above, including items that cannot fit.
            board,
            blueprint,
            stage,
            config,
        ):
            return RefreshShopAction(cost=obs.refresh_cost or 0)

        # 4. Otherwise prep is complete -> start battle!
        return StartBattleAction(reason="shop_exhausted_or_budget_saved")

    def apply_action(self, board: ShadowBoard, action: PrepAction) -> None:
        """Apply a non-refresh action to the ShadowBoard mirror."""
        if isinstance(action, BuyAndMergeAction):
            board.upgrade_item(action.target_instance_id)
        elif isinstance(action, BuyAndPlaceAction):
            board.place(
                action.zone,
                action.item_name,
                action.row,
                action.col,
                action.rotation,
            )
        elif isinstance(action, MoveItemAction):
            board.move(
                action.instance_id,
                action.to_zone,
                action.to_row,
                action.to_col,
                action.rotation,
            )
        elif isinstance(action, SellItemAction):
            board.remove(action.instance_id)

    def plan_shop_view(
        self,
        obs: BoardObservation,
        board: ShadowBoard,
        config: AnomalyChessConfig,
        *,
        max_steps: int = 16,
    ) -> list[PrepAction]:
        """Simulate and return all sequential actions for one observed shop view."""
        sim_board = board.clone()
        sim_slots = list(obs.shop_slots)
        gold = obs.gold if obs.gold is not None else 0
        actions: list[PrepAction] = []

        for _ in range(max_steps):
            sim_obs = BoardObservation(
                state=obs.state,
                gold=gold,
                round_no=obs.round_no,
                wins=obs.wins,
                refresh_cost=obs.refresh_cost,
                shop_slots=sim_slots,
                backpack=obs.backpack,
                warehouse=obs.warehouse,
            )
            action = self.next_action(sim_obs, sim_board, config)
            actions.append(action)
            if isinstance(action, (RefreshShopAction, StartBattleAction)):
                break
            self.apply_action(sim_board, action)
            if isinstance(action, (BuyAndMergeAction, BuyAndPlaceAction)):
                gold = max(0, gold - action.price)
                sim_slots = [
                    ShopSlotView(
                        index=s.index,
                        raw_name=s.raw_name,
                        item_name=s.item_name,
                        price=s.price,
                        has_up_badge=s.has_up_badge,
                        locked=s.locked,
                        sold_out=True if s.index == action.slot_index else s.sold_out,
                        center=s.center,
                    )
                    for s in sim_slots
                ]
        return actions
