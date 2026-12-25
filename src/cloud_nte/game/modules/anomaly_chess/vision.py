"""Screen observation, HUD/shop/grid parsing, and centralized calibration ROIs for 「异象竞逐」.

All uncalibrated screen regions, keywords, and HSV thresholds live inside
``CalibrationConfig`` at the top of this module so live Dev Console sessions
only need to update one block and trigger ``reload_anomaly_chess``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Literal

from cloud_nte.game.common.visual import FULL, Region, TextHit, normalized_text, pixel_roi
from cloud_nte.game.modules.anomaly_chess.blueprints import resolve_item

# ---------------------------------------------------------------------------
# Centralized Calibration Block — modify here & hot-reload in Dev Console
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class HSVRange:
    """Inclusive OpenCV HSV range (H: 0..179, S: 0..255, V: 0..255)."""

    low: tuple[int, int, int]
    high: tuple[int, int, int]
    min_ratio: float = 0.06


@dataclass(frozen=True)
class CalibrationConfig:
    """Single source of truth for normalized ROIs, keywords & color thresholds."""

    # --- Overworld & Event Hub navigation ---
    overworld_event_entry_button: Region = (0.76, 0.02, 0.08, 0.08)  # TODO(calibrate)
    phone_event_icon_region: Region = (0.70, 0.18, 0.28, 0.55)  # TODO(calibrate)
    event_hub_title_region: Region = (0.02, 0.02, 0.26, 0.10)  # TODO(calibrate)
    event_hub_sidebar_region: Region = (0.03, 0.14, 0.22, 0.76)  # TODO(calibrate)
    event_hub_scroll_point: tuple[float, float] = (0.14, 0.55)  # TODO(calibrate)
    event_hub_enter_button_region: Region = (0.68, 0.78, 0.28, 0.16)  # TODO(calibrate)

    # --- Event Home / Mode & Character Select ---
    event_home_title_region: Region = (0.04, 0.03, 0.34, 0.12)  # TODO(calibrate)
    event_home_actions_region: Region = (0.55, 0.65, 0.42, 0.30)  # TODO(calibrate)
    event_home_mode_region: Region = (0.12, 0.20, 0.76, 0.55)  # TODO(calibrate)
    event_home_rewards_button_region: Region = (0.04, 0.76, 0.24, 0.18)  # TODO(calibrate)
    character_select_title_region: Region = (0.28, 0.04, 0.44, 0.12)  # TODO(calibrate)
    character_cards_region: Region = (0.12, 0.20, 0.76, 0.56)  # TODO(calibrate)
    character_confirm_region: Region = (0.68, 0.82, 0.26, 0.13)  # TODO(calibrate)

    # --- Grid Expansion Overlay ---
    expand_grid_title_region: Region = (0.28, 0.06, 0.44, 0.12)  # TODO(calibrate)
    expand_grid_confirm_region: Region = (0.38, 0.82, 0.24, 0.12)  # TODO(calibrate)

    # --- Prep / Shop HUD & Grids ---
    hud_gold_region: Region = (0.05, 0.02, 0.14, 0.08)  # TODO(calibrate)
    hud_round_region: Region = (0.38, 0.02, 0.14, 0.08)  # TODO(calibrate)
    hud_wins_region: Region = (0.52, 0.02, 0.14, 0.08)  # TODO(calibrate)
    shop_panel_region: Region = (0.04, 0.14, 0.30, 0.76)  # TODO(calibrate)
    shop_slot_regions: tuple[Region, Region, Region, Region] = (
        (0.05, 0.18, 0.13, 0.26),  # TODO(calibrate): slot 0 (top-left)
        (0.19, 0.18, 0.13, 0.26),  # TODO(calibrate): slot 1 (top-right)
        (0.05, 0.46, 0.13, 0.26),  # TODO(calibrate): slot 2 (bottom-left)
        (0.19, 0.46, 0.13, 0.26),  # TODO(calibrate): slot 3 (bottom-right)
    )
    shop_refresh_button_region: Region = (0.05, 0.76, 0.13, 0.09)  # TODO(calibrate)
    shop_refresh_cost_region: Region = (0.05, 0.76, 0.13, 0.09)  # TODO(calibrate)
    shop_start_battle_region: Region = (0.76, 0.84, 0.20, 0.12)  # TODO(calibrate)
    shop_sell_zone: tuple[float, float] = (0.25, 0.80)  # TODO(calibrate)
    item_rotate_button_region: Region = (0.42, 0.78, 0.16, 0.10)  # TODO(calibrate)

    # 8 cols x 5 rows backpack outer frame & 8 cols x 3 rows warehouse outer frame.
    backpack_grid_region: Region = (0.38, 0.15, 0.56, 0.46)  # TODO(calibrate)
    warehouse_grid_region: Region = (0.38, 0.64, 0.56, 0.24)  # TODO(calibrate)

    # --- Battle, Round Result, Match End & Rewards ---
    battle_hud_region: Region = (0.30, 0.02, 0.40, 0.12)  # TODO(calibrate)
    round_result_region: Region = (0.25, 0.14, 0.50, 0.34)  # TODO(calibrate)
    round_result_continue_region: Region = (0.34, 0.76, 0.32, 0.16)  # TODO(calibrate)
    match_end_region: Region = (0.22, 0.12, 0.56, 0.56)  # TODO(calibrate)
    rewards_panel_region: Region = (0.14, 0.12, 0.72, 0.76)  # TODO(calibrate)

    # --- State OCR Keywords ---  # TODO(calibrate)
    state_keywords: dict[str, tuple[str, ...]] = field(
        default_factory=lambda: {
            "event_hub": ("活动", "限时活动", "活动中心", "异象竞逐"),
            "event_home": ("异象竞逐", "常规赛", "挑战赛", "开始对局", "继续对局", "开始挑战"),
            "character_select": ("选择角色", "选择参赛角色", "分解者", "棉绒绒"),
            "expand_grid": ("扩容", "扩展背包", "选择格子", "解锁格位", "确认扩容"),
            "prep_shop": ("开始战斗", "刷新", "商店", "备战"),
            "in_battle": ("战斗中", "自动战斗", "回合战斗", "加速", "跳过战斗"),
            "round_result": ("回合胜利", "回合失败", "本回合胜利", "本回合失败", "战斗胜利", "战斗失败"),
            "match_end": ("对局结束", "挑战结束", "最终结算", "本次战绩", "返回大厅", "再来一局"),
            "rewards": ("活动奖励", "任务奖励", "积分奖励", "一键领取", "全部领取"),
        }
    )

    # --- Color / HSV Thresholds for Badges & Grid Cells ---  # TODO(calibrate)
    up_badge_hsv: HSVRange = HSVRange((15, 130, 150), (38, 255, 255), min_ratio=0.03)
    shop_lock_hsv: HSVRange = HSVRange((95, 110, 110), (130, 255, 255), min_ratio=0.04)
    expandable_cell_hsv: HSVRange = HSVRange((40, 90, 120), (85, 255, 255), min_ratio=0.14)
    occupied_cell_hsv: HSVRange = HSVRange((0, 55, 85), (179, 255, 255), min_ratio=0.28)
    locked_cell_max_v: float = 58.0  # Mean V below this indicates locked/dark grid cell.


CALIBRATION = CalibrationConfig()

CALIBRATION_CHECKLIST: tuple[dict[str, str], ...] = (
    {
        "item": "entry_hotkey & overworld_event_entry_button / phone_event_icon_region",
        "target": "大世界进入活动中心入口",
        "verify": "确认大世界快捷键（F4/F3）或手机菜单「活动」图标位置，能稳定打开活动中心",
    },
    {
        "item": "event_hub_sidebar_region & event_hub_scroll_point & event_hub_enter_button_region",
        "target": "活动中心左侧列表与进入按钮",
        "verify": "确认左侧列表可 OCR 扫到「异象竞逐」，滚轮位置有效且右侧进入按钮可点击",
    },
    {
        "item": "event_home_* & character_select_*",
        "target": "活动主页模式切换、领奖与选角界面",
        "verify": "确认「常规赛」「挑战赛」「继续对局」「开始对局」「分解者」「棉绒绒」及确认按钮 ROI",
    },
    {
        "item": "expand_grid_title_region & expand_grid_confirm_region & expandable_cell_hsv",
        "target": "回合背包扩容界面",
        "verify": "确认扩容提示标题、高亮可选格 HSV 阈值以及确认按钮位置",
    },
    {
        "item": "hud_gold_region / hud_round_region / hud_wins_region",
        "target": "备战顶部 HUD（金币、回合、胜场）",
        "verify": "调用 anomaly_chess_observe 确认金币、当前回合、胜场数均可准确解析",
    },
    {
        "item": "shop_slot_regions[0..3] / shop_refresh_* / shop_start_battle_region / shop_sell_zone",
        "target": "4 格商店、刷新费、出售区与开始战斗按钮",
        "verify": "核对 4 格卡片名称/价格/UP 角标/锁定态与刷新费用识别",
    },
    {
        "item": "backpack_grid_region (8x5) & warehouse_grid_region (8x3)",
        "target": "8×5 背包与 8×3 仓库外框坐标",
        "verify": "确认外框四边紧贴网格，(row,col) 格心准确落在每格正中",
    },
    {
        "item": "drag_with_rotate mode (right_click_mid_drag vs click_rotate_button) & item_rotate_button_region",
        "target": "Welink 云游戏拖拽中右键透传实测",
        "verify": "实测拖拽期间右键是否旋转；若云端不透传则切 click_rotate_button 并标定旋转按钮 ROI",
    },
    {
        "item": "blueprints.ITEMS cell sizes (width, height, rotatable)",
        "target": "核心道具占用格数与可旋转属性",
        "verify": "对照实机商店/背包逐一核对分解者与棉绒绒核心道具格数",
    },
    {
        "item": "battle_hud_region / round_result_* / match_end_region / rewards_panel_region",
        "target": "战斗等待、回合结算、整局结算与活动领奖",
        "verify": "确认战斗态不会误判为备战态，胜负结算与一键领奖可安全闭环返回大世界",
    },
)


# ---------------------------------------------------------------------------
# Observation Models
# ---------------------------------------------------------------------------


class GameState(StrEnum):
    OVERWORLD = "OVERWORLD"
    EVENT_HUB = "EVENT_HUB"
    EVENT_HOME = "EVENT_HOME"
    CHARACTER_SELECT = "CHARACTER_SELECT"
    EXPAND_GRID = "EXPAND_GRID"
    PREP_SHOP = "PREP_SHOP"
    IN_BATTLE = "IN_BATTLE"
    ROUND_RESULT = "ROUND_RESULT"
    MATCH_END = "MATCH_END"
    REWARDS = "REWARDS"
    UNKNOWN = "UNKNOWN"


GridCellState = Literal["locked", "empty", "occupied", "expandable"]


@dataclass(frozen=True)
class ShopSlotView:
    index: int
    raw_name: str
    item_name: str | None
    price: int | None
    has_up_badge: bool
    locked: bool
    sold_out: bool
    center: tuple[float, float]


@dataclass
class GridObservation:
    rows: int
    cols: int
    cells: list[list[GridCellState]]

    def unlocked_mask(self) -> list[list[bool]]:
        return [[cell != "locked" for cell in row] for row in self.cells]

    def occupied_count(self) -> int:
        return sum(cell == "occupied" for row in self.cells for cell in row)

    def unlocked_count(self) -> int:
        return sum(cell != "locked" for row in self.cells for cell in row)

    def expandable_coords(self) -> list[tuple[int, int]]:
        return [
            (r, c)
            for r, row in enumerate(self.cells)
            for c, cell in enumerate(row)
            if cell == "expandable"
        ]

    def summary(self) -> dict[str, Any]:
        counts: dict[str, int] = {"locked": 0, "empty": 0, "occupied": 0, "expandable": 0}
        for row in self.cells:
            for cell in row:
                counts[cell] = counts.get(cell, 0) + 1
        return {
            "rows": self.rows,
            "cols": self.cols,
            "counts": counts,
            "expandable_coords": self.expandable_coords(),
        }


@dataclass
class BoardObservation:
    state: GameState
    gold: int | None = None
    round_no: int | None = None
    wins: int | None = None
    refresh_cost: int | None = None
    shop_slots: list[ShopSlotView] = field(default_factory=list)
    backpack: GridObservation | None = None
    warehouse: GridObservation | None = None
    raw_texts: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "state": self.state.value,
            "gold": self.gold,
            "round_no": self.round_no,
            "wins": self.wins,
            "refresh_cost": self.refresh_cost,
            "shop_slots": [
                {
                    "index": s.index,
                    "raw_name": s.raw_name,
                    "item_name": s.item_name,
                    "price": s.price,
                    "has_up_badge": s.has_up_badge,
                    "locked": s.locked,
                    "sold_out": s.sold_out,
                    "center": list(s.center),
                }
                for s in self.shop_slots
            ],
            "backpack": self.backpack.summary() if self.backpack else None,
            "warehouse": self.warehouse.summary() if self.warehouse else None,
            "raw_texts": self.raw_texts[:40],
        }


# ---------------------------------------------------------------------------
# Pure Region & Text Helpers
# ---------------------------------------------------------------------------


def in_region(hit: TextHit, region: Region) -> bool:
    rx, ry, rw, rh = region
    return rx <= hit.x <= rx + rw and ry <= hit.y <= ry + rh


def region_center(region: Region) -> tuple[float, float]:
    rx, ry, rw, rh = region
    return (rx + rw / 2.0, ry + rh / 2.0)


def _hits_in(hits: list[TextHit], region: Region, *, min_score: float = 0.65) -> list[TextHit]:
    return [h for h in hits if h.score >= min_score and in_region(h, region)]


def _contains_any(hits: list[TextHit], keywords: tuple[str, ...]) -> bool:
    texts = [normalized_text(h.text) for h in hits]
    return any(normalized_text(kw) in t for t in texts for kw in keywords)


def _extract_first_int(text: str) -> int | None:
    match = re.search(r"\d+", normalized_text(text))
    return int(match.group(0)) if match else None


def classify_screen(
    hits: list[TextHit],
    *,
    map_ready: bool = False,
    cal: CalibrationConfig = CALIBRATION,
) -> GameState:
    """Classify current UI state from OCR hits using deterministic priority order."""
    if map_ready:
        return GameState.OVERWORLD

    valid = [h for h in hits if h.score >= 0.65]
    if not valid:
        return GameState.UNKNOWN

    kw = cal.state_keywords

    # Highest specificity modal / terminal screens first.
    if _contains_any(_hits_in(valid, cal.match_end_region), kw["match_end"]):
        return GameState.MATCH_END
    if _contains_any(_hits_in(valid, cal.round_result_region), kw["round_result"]):
        return GameState.ROUND_RESULT
    if _contains_any(_hits_in(valid, cal.expand_grid_title_region), kw["expand_grid"]):
        return GameState.EXPAND_GRID
    if _contains_any(_hits_in(valid, cal.rewards_panel_region), kw["rewards"]):
        return GameState.REWARDS

    # Character select before event home (both may mention activity title).
    char_title = _hits_in(valid, cal.character_select_title_region)
    char_cards = _hits_in(valid, cal.character_cards_region)
    if _contains_any(char_title, ("选择角色", "选择参赛角色")) or (
        _contains_any(char_cards, ("分解者",)) and _contains_any(char_cards, ("棉绒绒",))
    ):
        return GameState.CHARACTER_SELECT

    # Prep / shop screen: require Start Battle or Refresh button in expected areas.
    if _contains_any(_hits_in(valid, cal.shop_start_battle_region), ("开始战斗", "开战")) or (
        _contains_any(_hits_in(valid, cal.shop_refresh_button_region), ("刷新",))
        and _contains_any(valid, ("开始战斗", "备战", "商店"))
    ):
        return GameState.PREP_SHOP

    # Active combat HUD.
    if _contains_any(_hits_in(valid, cal.battle_hud_region), kw["in_battle"]) or _contains_any(
        valid, ("战斗中", "自动战斗", "跳过战斗")
    ):
        return GameState.IN_BATTLE

    # Event home (inside 「异象竞逐」 lobby).
    home_title = _hits_in(valid, cal.event_home_title_region)
    home_actions = _hits_in(valid, cal.event_home_actions_region)
    home_modes = _hits_in(valid, cal.event_home_mode_region)
    if _contains_any(home_actions, ("开始对局", "继续对局", "开始挑战")) or (
        _contains_any(home_title, ("异象竞逐",))
        and _contains_any(home_modes + home_actions, ("常规赛", "挑战赛", "开始对局", "继续对局"))
    ):
        return GameState.EVENT_HOME

    # Event hub (outer activity list with 「异象竞逐」 in sidebar or hub title).
    hub_title = _hits_in(valid, cal.event_hub_title_region)
    hub_sidebar = _hits_in(valid, cal.event_hub_sidebar_region)
    if _contains_any(hub_title, ("活动", "限时活动", "活动中心")) or _contains_any(
        hub_sidebar, ("异象竞逐",)
    ):
        return GameState.EVENT_HUB

    return GameState.UNKNOWN


def parse_hud_metrics(
    hits: list[TextHit],
    cal: CalibrationConfig = CALIBRATION,
) -> tuple[int | None, int | None, int | None, int | None]:
    """Parse (gold, round_no, wins, refresh_cost) from HUD OCR hits."""
    gold: int | None = None
    round_no: int | None = None
    wins: int | None = None
    refresh_cost: int | None = None

    for hit in _hits_in(hits, cal.hud_gold_region):
        text = normalized_text(hit.text)
        value = _extract_first_int(text)
        if value is not None:
            gold = value
            break

    for hit in _hits_in(hits, cal.hud_round_region):
        text = normalized_text(hit.text)
        match = re.search(r"第?(\d+)(?:回合|局|/\d+)?", text)
        if match:
            round_no = int(match.group(1))
            break

    for hit in _hits_in(hits, cal.hud_wins_region):
        text = normalized_text(hit.text)
        match = re.search(r"(\d+)(?:胜|/\d+)?", text)
        if match:
            wins = int(match.group(1))
            break

    for hit in _hits_in(hits, cal.shop_refresh_cost_region):
        text = normalized_text(hit.text)
        if "免费" in text:
            refresh_cost = 0
            break
        value = _extract_first_int(text)
        if value is not None:
            refresh_cost = value
            break

    return gold, round_no, wins, refresh_cost


def _hsv_match_ratio(pixels: Any, region: Region, hsv_range: HSVRange) -> float:
    if pixels is None:
        return 0.0
    try:
        import cv2
        import numpy as np
    except Exception:
        return 0.0
    h, w = pixels.shape[:2]
    x, y, rw, rh = pixel_roi(region, w, h)
    if rw <= 0 or rh <= 0:
        return 0.0
    crop = pixels[y : y + rh, x : x + rw]
    if crop.size == 0:
        return 0.0
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(hsv, np.array(hsv_range.low, dtype=np.uint8), np.array(hsv_range.high, dtype=np.uint8))
    return float((mask > 0).mean())


def parse_shop_slots(
    hits: list[TextHit],
    frame_pixels: Any = None,
    cal: CalibrationConfig = CALIBRATION,
) -> list[ShopSlotView]:
    """Parse all 4 shop slots (name, price, UP badge, lock, sold out)."""
    slots: list[ShopSlotView] = []
    for idx, region in enumerate(cal.shop_slot_regions):
        slot_hits = _hits_in(hits, region, min_score=0.55)
        center = region_center(region)
        sold_out = _contains_any(slot_hits, ("已售罄", "售罄", "已购买"))
        locked = _contains_any(slot_hits, ("已锁定", "锁定")) or (
            _hsv_match_ratio(frame_pixels, region, cal.shop_lock_hsv) >= cal.shop_lock_hsv.min_ratio
        )
        has_up = any(
            re.search(r"(?<![a-z])up(?![a-z])|升级|可合成", normalized_text(h.text).lower())
            for h in slot_hits
        ) or (
            _hsv_match_ratio(frame_pixels, region, cal.up_badge_hsv) >= cal.up_badge_hsv.min_ratio
        )

        price: int | None = None
        name_candidates: list[str] = []
        for hit in sorted(slot_hits, key=lambda h: h.y):
            txt = normalized_text(hit.text)
            if not txt or txt.lower() in {"up", "已锁定", "锁定", "已售罄", "售罄", "已购买"}:
                continue
            if re.fullmatch(r"[\$¥￥]?\d+金?", txt):
                price = _extract_first_int(txt)
                continue
            name_candidates.append(hit.text.strip())

        raw_name = " ".join(name_candidates).strip()
        resolved = resolve_item(raw_name) if raw_name else None
        if resolved is None:
            for candidate in name_candidates:
                resolved = resolve_item(candidate)
                if resolved is not None:
                    raw_name = candidate
                    break

        slots.append(
            ShopSlotView(
                index=idx,
                raw_name=raw_name,
                item_name=resolved.name if resolved else None,
                price=price,
                has_up_badge=has_up,
                locked=locked,
                sold_out=sold_out or (not raw_name and price is None),
                center=center,
            )
        )
    return slots


def detect_grid_cells(
    frame_pixels: Any,
    region: Region,
    rows: int,
    cols: int,
    cal: CalibrationConfig = CALIBRATION,
) -> GridObservation:
    """Classify each cell in an R x C grid as locked, empty, occupied, or expandable."""
    if frame_pixels is None:
        return GridObservation(
            rows=rows,
            cols=cols,
            cells=[["empty" for _ in range(cols)] for _ in range(rows)],
        )
    import cv2
    import numpy as np

    h, w = frame_pixels.shape[:2]
    gx, gy, gw, gh = pixel_roi(region, w, h)
    cell_w = gw / cols
    cell_h = gh / rows
    grid: list[list[GridCellState]] = []

    exp_low = np.array(cal.expandable_cell_hsv.low, dtype=np.uint8)
    exp_high = np.array(cal.expandable_cell_hsv.high, dtype=np.uint8)
    occ_low = np.array(cal.occupied_cell_hsv.low, dtype=np.uint8)
    occ_high = np.array(cal.occupied_cell_hsv.high, dtype=np.uint8)

    for r in range(rows):
        row_states: list[GridCellState] = []
        for c in range(cols):
            # Sample inner 64% of each cell to avoid grid borders.
            x0 = int(gx + (c + 0.18) * cell_w)
            x1 = max(x0 + 1, int(gx + (c + 0.82) * cell_w))
            y0 = int(gy + (r + 0.18) * cell_h)
            y1 = max(y0 + 1, int(gy + (r + 0.82) * cell_h))
            crop = frame_pixels[max(0, y0) : min(h, y1), max(0, x0) : min(w, x1)]
            if crop.size == 0:
                row_states.append("locked")
                continue
            hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
            mean_v = float(hsv[:, :, 2].mean())
            exp_ratio = float((cv2.inRange(hsv, exp_low, exp_high) > 0).mean())
            occ_ratio = float((cv2.inRange(hsv, occ_low, occ_high) > 0).mean())
            if exp_ratio >= cal.expandable_cell_hsv.min_ratio:
                row_states.append("expandable")
            elif mean_v < cal.locked_cell_max_v:
                row_states.append("locked")
            elif occ_ratio >= cal.occupied_cell_hsv.min_ratio:
                row_states.append("occupied")
            else:
                row_states.append("empty")
        grid.append(row_states)

    return GridObservation(rows=rows, cols=cols, cells=grid)


async def observe_board(
    game: Any,
    *,
    fresh: bool = True,
    cal: CalibrationConfig = CALIBRATION,
) -> BoardObservation:
    """Capture one frame and parse state, HUD metrics, 4 shop slots, and both grids."""
    frame = await game.frame(fresh=fresh)
    hits = await game.texts(FULL, fresh=False)
    is_map = False
    if hasattr(game, "map_ready"):
        try:
            is_map = bool(await game.map_ready())
        except Exception:
            is_map = False
    state = classify_screen(hits, map_ready=is_map, cal=cal)
    gold, round_no, wins, refresh_cost = parse_hud_metrics(hits, cal=cal)
    pixels = getattr(frame, "pixels", None)
    shop_slots = parse_shop_slots(hits, pixels, cal=cal) if state == GameState.PREP_SHOP else []
    backpack = (
        detect_grid_cells(pixels, cal.backpack_grid_region, rows=5, cols=8, cal=cal)
        if state in (GameState.PREP_SHOP, GameState.EXPAND_GRID)
        else None
    )
    warehouse = (
        detect_grid_cells(pixels, cal.warehouse_grid_region, rows=3, cols=8, cal=cal)
        if state == GameState.PREP_SHOP
        else None
    )
    return BoardObservation(
        state=state,
        gold=gold,
        round_no=round_no,
        wins=wins,
        refresh_cost=refresh_cost,
        shop_slots=shop_slots,
        backpack=backpack,
        warehouse=warehouse,
        raw_texts=[h.text for h in hits if h.score >= 0.65],
    )
