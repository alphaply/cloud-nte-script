"""Normalized coordinate mapping and dual-mode drag/rotate primitives for 「异象竞逐」."""

from __future__ import annotations

import asyncio
from typing import Any

from cloud_nte.game.common.visual import Region, ensure_game_focus
from cloud_nte.game.modules.anomaly_chess.config import RotateMode
from cloud_nte.game.modules.anomaly_chess.strategy import (
    BACKPACK_COLS,
    BACKPACK_ROWS,
    WAREHOUSE_COLS,
    WAREHOUSE_ROWS,
    ZoneKind,
)
from cloud_nte.game.modules.anomaly_chess.vision import (
    CALIBRATION,
    CalibrationConfig,
    region_center,
)
from cloud_nte.runtime.browser import TaskError

Point = tuple[float, float]


# ---------------------------------------------------------------------------
# Normalized Coordinate Calculators (0..1)
# ---------------------------------------------------------------------------


def _grid_cell_center(region: Region, rows: int, cols: int, row: int, col: int) -> Point:
    if not (0 <= row < rows and 0 <= col < cols):
        raise ValueError(f"Grid cell ({row}, {col}) outside {rows}x{cols}")
    gx, gy, gw, gh = region
    cx = gx + (col + 0.5) * (gw / cols)
    cy = gy + (row + 0.5) * (gh / rows)
    return (round(cx, 5), round(cy, 5))


def _grid_item_center(
    region: Region,
    rows: int,
    cols: int,
    row: int,
    col: int,
    width: int = 1,
    height: int = 1,
) -> Point:
    if width < 1 or height < 1 or row < 0 or col < 0 or row + height > rows or col + width > cols:
        raise ValueError(f"Item footprint ({row},{col}) {width}x{height} outside {rows}x{cols}")
    gx, gy, gw, gh = region
    cx = gx + (col + width / 2.0) * (gw / cols)
    cy = gy + (row + height / 2.0) * (gh / rows)
    return (round(cx, 5), round(cy, 5))


def shop_slot_center(slot_index: int, cal: CalibrationConfig = CALIBRATION) -> Point:
    if not 0 <= slot_index < len(cal.shop_slot_regions):
        raise ValueError(
            f"Shop slot index {slot_index} out of range 0..{len(cal.shop_slot_regions) - 1}"
        )
    cx, cy = region_center(cal.shop_slot_regions[slot_index])
    return (round(cx, 5), round(cy, 5))


def backpack_cell_center(row: int, col: int, cal: CalibrationConfig = CALIBRATION) -> Point:
    return _grid_cell_center(cal.backpack_grid_region, BACKPACK_ROWS, BACKPACK_COLS, row, col)


def backpack_item_center(
    row: int,
    col: int,
    width: int = 1,
    height: int = 1,
    cal: CalibrationConfig = CALIBRATION,
) -> Point:
    return _grid_item_center(
        cal.backpack_grid_region, BACKPACK_ROWS, BACKPACK_COLS, row, col, width, height
    )


def warehouse_cell_center(row: int, col: int, cal: CalibrationConfig = CALIBRATION) -> Point:
    return _grid_cell_center(cal.warehouse_grid_region, WAREHOUSE_ROWS, WAREHOUSE_COLS, row, col)


def warehouse_item_center(
    row: int,
    col: int,
    width: int = 1,
    height: int = 1,
    cal: CalibrationConfig = CALIBRATION,
) -> Point:
    return _grid_item_center(
        cal.warehouse_grid_region, WAREHOUSE_ROWS, WAREHOUSE_COLS, row, col, width, height
    )


def zone_item_center(
    zone: ZoneKind,
    row: int,
    col: int,
    width: int = 1,
    height: int = 1,
    cal: CalibrationConfig = CALIBRATION,
) -> Point:
    if zone == "backpack":
        return backpack_item_center(row, col, width, height, cal)
    return warehouse_item_center(row, col, width, height, cal)


def sell_zone_point(cal: CalibrationConfig = CALIBRATION) -> Point:
    return cal.shop_sell_zone


def refresh_button_point(cal: CalibrationConfig = CALIBRATION) -> Point:
    cx, cy = region_center(cal.shop_refresh_button_region)
    return (round(cx, 5), round(cy, 5))


def start_battle_button_point(cal: CalibrationConfig = CALIBRATION) -> Point:
    cx, cy = region_center(cal.shop_start_battle_region)
    return (round(cx, 5), round(cy, 5))


def rotate_button_point(cal: CalibrationConfig = CALIBRATION) -> Point:
    cx, cy = region_center(cal.item_rotate_button_region)
    return (round(cx, 5), round(cy, 5))


# ---------------------------------------------------------------------------
# Dual-Mode Smooth Drag & Rotate Primitive
# ---------------------------------------------------------------------------


def _validate_point(point: Point, label: str) -> None:
    if not (0.0 <= point[0] <= 1.0 and 0.0 <= point[1] <= 1.0):
        raise ValueError(f"{label} point {point} lies outside normalized game frame [0, 1]")


async def _video_bounds(game: Any) -> dict[str, float]:
    bounds = await game.browser.page.locator("#gameVideo video").bounding_box()
    if not bounds:
        raise TaskError("no_video", "游戏画面不可见，已停止拖拽操作")
    return bounds


async def drag_with_rotate(
    game: Any,
    start: Point,
    end: Point,
    *,
    rotate_times: int = 0,
    rotate_mode: RotateMode = "right_click_mid_drag",
    steps: int = 14,
    step_delay: float = 0.025,
    right_click_hold: float = 0.09,
    settle: float = 0.95,
    cal: CalibrationConfig = CALIBRATION,
) -> None:
    """Drag an item from ``start`` to ``end`` and rotate it ``rotate_times % 4`` times.

    Supports two cloud-game compatible modes:
    - ``right_click_mid_drag``: press left button at ``start``, lift partway,
      press/release right mouse button ``rotate_times % 4`` times while holding
      left button, smoothly drag to ``end``, and release left button.
    - ``click_rotate_button``: drag cleanly from ``start`` to ``end``, release,
      tap ``end`` to select the placed item, then tap the UI 「旋转」 button
      ``rotate_times % 4`` times (fallback if Welink drops mid-drag right-clicks).
    """
    _validate_point(start, "start")
    _validate_point(end, "end")
    if rotate_mode not in ("right_click_mid_drag", "click_rotate_button"):
        raise ValueError(f"Unsupported rotate_mode: {rotate_mode}")

    turns = rotate_times % 4
    await game.checkpoint()
    await ensure_game_focus(game)
    bounds = await _video_bounds(game)
    mouse = game.browser.page.mouse

    sx = bounds["x"] + bounds["width"] * start[0]
    sy = bounds["y"] + bounds["height"] * start[1]
    ex = bounds["x"] + bounds["width"] * end[0]
    ey = bounds["y"] + bounds["height"] * end[1]

    total_steps = max(2, steps)
    mid_step = total_steps // 2

    await mouse.move(sx, sy)
    await asyncio.sleep(0.1)
    await mouse.down(button="left")
    try:
        await asyncio.sleep(0.14)
        for idx in range(1, total_steps + 1):
            t = idx / total_steps
            cx = sx + (ex - sx) * t
            cy = sy + (ey - sy) * t
            await mouse.move(cx, cy)
            if step_delay > 0:
                await asyncio.sleep(step_delay)
            if rotate_mode == "right_click_mid_drag" and turns > 0 and idx == mid_step:
                for _ in range(turns):
                    await mouse.down(button="right")
                    try:
                        await asyncio.sleep(right_click_hold)
                    finally:
                        await mouse.up(button="right")
                    if right_click_hold > 0:
                        await asyncio.sleep(right_click_hold)
        # Welink can drop the last interpolated point. Keep the last few
        # samples within a small radius of the intended cell before release.
        for offset in (2, 0, 2):
            await mouse.move(ex + offset, ey + offset)
            await asyncio.sleep(0.07)
        await asyncio.sleep(0.12)
    finally:
        await mouse.up(button="left")

    game._mouse_point = (ex, ey)
    game.current = None
    if settle > 0:
        await asyncio.sleep(settle)

    if rotate_mode == "click_rotate_button" and turns > 0:
        # Tap placed item to open its action popup, then tap 「旋转」 button.
        await game.tap(end[0], end[1], settle=0.25)
        for attempt in range(3):
            if attempt:
                await asyncio.sleep(0.7)
            rotate_hit = await game.find(
                ["旋转"], cal.item_rotate_button_region, contains=True, fresh=True
            )
            if rotate_hit:
                break
        else:
            # Keep the unrotated placement. The board reader checks its actual
            # footprint before recording it and blocks unverified occupied cells.
            await game.press("Escape", settle=0.6)
            return
        for _ in range(turns):
            await game.tap(rotate_hit.x, rotate_hit.y, settle=0.22)


# ---------------------------------------------------------------------------
# High-Level Board Action Executor
# ---------------------------------------------------------------------------


class AnomalyChessControls:
    """High-level input wrapper translating strategy actions into game inputs."""

    def __init__(
        self,
        game: Any,
        *,
        rotate_mode: RotateMode = "right_click_mid_drag",
        cal: CalibrationConfig = CALIBRATION,
    ):
        self.game = game
        self.rotate_mode = rotate_mode
        self.cal = cal

    async def buy_to_point(
        self,
        slot_index: int,
        target: Point,
        *,
        rotate_times: int = 0,
    ) -> None:
        start = shop_slot_center(slot_index, self.cal)
        await drag_with_rotate(
            self.game,
            start,
            target,
            rotate_times=rotate_times,
            rotate_mode=self.rotate_mode,
            cal=self.cal,
        )

    async def move_item(
        self,
        start: Point,
        end: Point,
        *,
        rotate_times: int = 0,
    ) -> None:
        await drag_with_rotate(
            self.game,
            start,
            end,
            rotate_times=rotate_times,
            rotate_mode=self.rotate_mode,
            cal=self.cal,
        )

    async def sell_item(self, start: Point) -> None:
        await drag_with_rotate(
            self.game,
            start,
            sell_zone_point(self.cal),
            rotate_times=0,
            rotate_mode=self.rotate_mode,
            cal=self.cal,
        )

    async def click_refresh(self) -> None:
        hit = await self.game.find(
            ["刷新"], self.cal.shop_refresh_button_region, contains=True, fresh=False
        )
        x, y = (hit.x, hit.y) if hit is not None else refresh_button_point(self.cal)
        await self.game.tap(x, y, settle=0.6)

    async def click_start_battle(self) -> None:
        hit = await self.game.find(
            ["开始战斗", "开战"], self.cal.shop_start_battle_region, contains=True, fresh=False
        )
        x, y = (hit.x, hit.y) if hit is not None else start_battle_button_point(self.cal)
        await self.game.tap(x, y, settle=2.2)

    async def click_expand_cell(self, row: int, col: int) -> None:
        x, y = backpack_cell_center(row, col, self.cal)
        await self.game.tap(x, y, settle=0.3)

    async def confirm_expand(self) -> None:
        hit = await self.game.find(
            ["确认", "确定", "完成", "确认扩容"],
            self.cal.expand_grid_confirm_region,
            contains=True,
            fresh=True,
        )
        if hit is not None:
            await self.game.tap(hit.x, hit.y, settle=0.6)
        else:
            cx, cy = region_center(self.cal.expand_grid_confirm_region)
            await self.game.tap(cx, cy, settle=0.6)
