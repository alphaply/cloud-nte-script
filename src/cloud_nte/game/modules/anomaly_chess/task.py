"""Full Finite State Machine (FSM) and Dev Console debug entries for 「异象竞逐」."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field, replace
from typing import Any

from cloud_nte.game.common.results import StepResult, complete
from cloud_nte.game.common.visual import FULL, TextHit
from cloud_nte.game.modules.anomaly_chess.blueprints import ITEMS, get_blueprint
from cloud_nte.game.modules.anomaly_chess.config import AnomalyChessConfig
from cloud_nte.game.modules.anomaly_chess.controls import (
    AnomalyChessControls,
    zone_item_center,
)
from cloud_nte.game.modules.anomaly_chess.rewards import redeem_completed_store
from cloud_nte.game.modules.anomaly_chess.strategy import (
    BuyAndMergeAction,
    BuyAndPlaceAction,
    MoveItemAction,
    PlacedItem,
    PrepAction,
    PrepDecisionEngine,
    RefreshShopAction,
    SellItemAction,
    ShadowBoard,
    StartBattleAction,
)
from cloud_nte.game.modules.anomaly_chess.vision import (
    CALIBRATION,
    CALIBRATION_CHECKLIST,
    CARD_LIMIT,
    BoardObservation,
    CalibrationConfig,
    GameState,
    earned_cards,
    in_region,
    observe_board,
)
from cloud_nte.runtime.browser import TaskError

ACTIVITY_TITLE = "异象竞逐"
MODE_LABELS = {
    "regular": ("常规赛", "普通模式", "常规模式"),
    "challenge": ("挑战赛", "挑战模式", "无尽挑战"),
}


def _extract_config(config: Any) -> AnomalyChessConfig:
    if isinstance(config, AnomalyChessConfig):
        return config
    if hasattr(config, "anomaly_chess") and isinstance(config.anomaly_chess, AnomalyChessConfig):
        return config.anomaly_chess
    if isinstance(config, dict):
        return AnomalyChessConfig.model_validate(config)
    return AnomalyChessConfig()


def _emit_phase(game: Any, phase: str, message: str, **details: Any) -> None:
    ctx = getattr(game, "ctx", None)
    emit = getattr(ctx, "emit", None)
    if callable(emit):
        emit(
            {
                "type": "task_phase",
                "message": message,
                "details": {"phase": phase, "step": "anomaly_chess", **details},
            }
        )
        # The WebUI already persists task_phase as a visible run event.
        return
    log = getattr(ctx, "log", None)
    if callable(log):
        log(f"[异象竞逐] {message}")


# ---------------------------------------------------------------------------
# Navigation & Per-State Handlers
# ---------------------------------------------------------------------------


async def _wait_hub(game: Any, cal: CalibrationConfig) -> BoardObservation:
    for _ in range(3):
        title = await game.find(
            ["活动", "限时活动", "活动中心"], cal.event_hub_title_region, fresh=True, score=0.65
        )
        if title:
            return BoardObservation(state=GameState.EVENT_HUB)
        await asyncio.sleep(0.45)
    return await observe_board(game, fresh=True, cal=cal)


async def open_event_hub(
    game: Any,
    config: AnomalyChessConfig,
    *,
    cal: CalibrationConfig = CALIBRATION,
    on_state: Any = None,
) -> BoardObservation:
    """Navigate from OVERWORLD into EVENT_HUB using hotkey or phone menu fallback."""
    if hasattr(game, "map_ready") and await game.map_ready():
        obs = BoardObservation(state=GameState.OVERWORLD)
    else:
        obs = await observe_board(game, fresh=True, cal=cal)
    if callable(on_state):
        on_state(obs.state)
    if obs.state in {
        GameState.EVENT_HUB,
        GameState.EVENT_HOME,
        GameState.CHARACTER_SELECT,
        GameState.TUTORIAL,
        GameState.PREP_SHOP,
        GameState.EXPAND_GRID,
        GameState.IN_BATTLE,
        GameState.ROUND_RESULT,
        GameState.MATCH_END,
        GameState.REWARDS,
    }:
        return obs

    if obs.state != GameState.OVERWORLD:
        await game.ensure_map()
    _emit_phase(game, "open_event_hub", f"从大世界打开活动中心（入口：{config.entry_hotkey}）")

    if config.entry_hotkey != "phone":
        await game.press(config.entry_hotkey, settle=1.8)
        obs = await _wait_hub(game, cal)
        if callable(on_state):
            on_state(obs.state)
        if obs.state != GameState.OVERWORLD and obs.state != GameState.UNKNOWN:
            return obs
        _emit_phase(
            game, "open_event_hub_fallback", "快捷键未打开活动中心，改用手机菜单查找「活动」"
        )

    await game.phone()
    event_btn = await game.find(
        ["活动", "活动中心", "限时活动"], cal.phone_event_icon_region, contains=True, fresh=True
    )
    if event_btn is None:
        raise TaskError("anomaly_chess_hub_missing", "手机菜单未找到「活动」入口")
    await game.tap(event_btn.x, event_btn.y, settle=1.8)
    obs = await _wait_hub(game, cal)
    if callable(on_state):
        on_state(obs.state)
    if obs.state not in (GameState.EVENT_HUB, GameState.EVENT_HOME):
        raise TaskError(
            "anomaly_chess_hub_unconfirmed",
            f"打开活动中心后当前页面未识别（{obs.state.value}）",
            details={"state": obs.state.value, "raw_texts": obs.raw_texts[:20]},
        )
    return obs


def _activity_entry(hits: list[TextHit], cal: CalibrationConfig) -> TextHit | None:
    if not any(
        h.score >= 0.65 and ACTIVITY_TITLE in h.text and in_region(h, cal.event_home_title_region)
        for h in hits
    ):
        return None
    return next(
        (
            h
            for h in hits
            if h.score >= 0.65
            and h.text in ("前往竞技", "继续竞技")
            and in_region(h, cal.event_hub_enter_button_region)
        ),
        None,
    )


async def find_and_enter_activity(
    game: Any,
    config: AnomalyChessConfig,
    *,
    cal: CalibrationConfig = CALIBRATION,
    max_scroll_pages: int = 6,
    on_state: Any = None,
) -> BoardObservation:
    """In EVENT_HUB, locate 「异象竞逐」 in the left sidebar (scrolling if needed) and enter."""
    obs = await open_event_hub(game, config, cal=cal, on_state=on_state)
    if obs.state != GameState.EVENT_HUB:
        return obs

    _emit_phase(game, "scan_event_hub", "在活动中心左侧列表查找「异象竞逐」")
    found = None
    for page in range(max_scroll_pages):
        found = await game.find(
            [ACTIVITY_TITLE], cal.event_hub_sidebar_region, contains=True, fresh=page > 0
        )
        if found is not None:
            break
        if page < max_scroll_pages - 1:
            sx, sy = cal.event_hub_scroll_point
            await game.scroll(500, x=sx, y=sy, settle=0.6)

    if found is None:
        raise TaskError("anomaly_chess_entry_missing", "活动列表中未找到「异象竞逐」入口")

    await game.tap(found.x, found.y, settle=1.5)
    obs = await observe_board(game, fresh=True, cal=cal)
    if obs.state == GameState.EVENT_HUB:
        for attempt in range(3):
            hits = await game.texts(FULL, fresh=attempt > 0)
            enter_btn = _activity_entry(hits, cal)
            cards = earned_cards(hits, cal)
            if enter_btn and (not config.clear_shop or cards is not None):
                break
            await asyncio.sleep(0.5)
        else:
            raise TaskError(
                "anomaly_chess_entry_unverified", "活动标题、前往竞技按钮或卡牌进度未确认"
            )
        obs.cards_earned = cards
        if cards is not None:
            _emit_phase(game, "event_progress", f"炫光卡牌累计 {cards}/{CARD_LIMIT}")
        if config.clear_shop and cards == CARD_LIMIT:
            return obs
        await game.tap(enter_btn.x, enter_btn.y, settle=3)
        deadline = time.monotonic() + 50
        unchanged = retries = 0
        while True:
            obs = await observe_board(game, fresh=True, cal=cal)
            if (
                obs.state not in (GameState.UNKNOWN, GameState.EVENT_HUB)
                or time.monotonic() >= deadline
            ):
                break
            # A low_cpu stream can miss the first click. Only retry this free
            # navigation button after two fresh frames of the same activity.
            if obs.state == GameState.EVENT_HUB and retries < 2 and cards is not None:
                hits = await game.texts(FULL, fresh=False)
                current = _activity_entry(hits, cal)
                if current and current.text == enter_btn.text and earned_cards(hits, cal) == cards:
                    unchanged += 1
                    if unchanged == 2:
                        retries += 1
                        unchanged = 0
                        _emit_phase(game, "retry_entry", f"活动入口未响应，第 {retries} 次重试")
                        await game.tap(current.x, current.y, settle=3)
                        continue
                else:
                    unchanged = 0
            else:
                unchanged = 0
            await asyncio.sleep(0.75)

    if obs.state not in {
        GameState.EVENT_HOME,
        GameState.CHARACTER_SELECT,
        GameState.TUTORIAL,
        GameState.PREP_SHOP,
        GameState.EXPAND_GRID,
        GameState.IN_BATTLE,
        GameState.ROUND_RESULT,
        GameState.MATCH_END,
        GameState.REWARDS,
    }:
        raise TaskError(
            "anomaly_chess_enter_unconfirmed",
            f"点击「异象竞逐」后未进入活动界面（当前：{obs.state.value}）",
            details={"state": obs.state.value},
        )
    return obs


async def handle_event_home(
    game: Any,
    config: AnomalyChessConfig,
    *,
    cal: CalibrationConfig = CALIBRATION,
) -> str:
    """Select a mode only on a lobby that explicitly offers it."""
    # Prefer resuming an in-progress run if present.
    resume = await game.find(
        ["继续对局", "继续挑战"],
        cal.event_home_actions_region,
        contains=True,
        fresh=False,
    )
    if resume is not None:
        _emit_phase(game, "resume_match", "检测到未完成对局，点击继续对局")
        await game.tap(resume.x, resume.y, settle=1.0)
        return "resume_match"

    # Select requested mode if visible.
    if config.mode in MODE_LABELS:
        mode_hit = await game.find(
            list(MODE_LABELS[config.mode]),
            cal.event_home_mode_region,
            contains=True,
            fresh=False,
        )
        if mode_hit is not None:
            await game.tap(mode_hit.x, mode_hit.y, settle=0.5)

    for attempt in range(3):
        start_btn = await game.find(
            ["开始对局", "开始挑战", "开始游戏", "开始"],
            cal.event_home_actions_region, contains=True, fresh=attempt > 0,
        )
        if start_btn:
            break
        await asyncio.sleep(0.7)
    else:
        raise TaskError("anomaly_chess_start_missing", "活动主页未识别到开始/继续对局按钮")
    _emit_phase(game, "start_match", f"开始新对局（模式：{config.mode}，流派：{config.archetype}）")
    await game.tap(start_btn.x, start_btn.y, settle=1.0)
    return "start_match"


async def handle_character_select(
    game: Any,
    config: AnomalyChessConfig,
    *,
    cal: CalibrationConfig = CALIBRATION,
) -> str:
    """Select the configured character (default 分解者, optional 棉绒绒) and confirm."""
    target = config.target_character
    for attempt in range(3):
        char_hit = next(
            (
                h for h in await game.texts(FULL, fresh=attempt > 0)
                if h.score >= 0.65 and target in h.text and in_region(h, cal.character_cards_region)
            ),
            None,
        )
        if char_hit:
            break
        await asyncio.sleep(0.7)
    else:
        raise TaskError(
            "anomaly_chess_character_missing",
            f"选角界面未找到目标角色「{target}」",
            details={"target_character": target},
        )
    _emit_phase(game, "character_select", f"选择角色「{target}」并确认开局")
    await game.tap(char_hit.x, char_hit.y, settle=0.85)
    for _ in range(4):
        hits = await game.texts(FULL, fresh=True)
        selected = any(
            h.score >= 0.65 and target in h.text and in_region(h, cal.selected_character_region)
            for h in hits
        )
        confirm = next(
            (
                h
                for h in hits
                if h.score >= 0.65
                and h.text in ("开始竞技", "继续竞技", "确认")
                and in_region(h, cal.character_confirm_region)
            ),
            None,
        )
        if selected and confirm:
            break
        await asyncio.sleep(0.5)
    else:
        raise TaskError("anomaly_chess_selection_unverified", "选中角色或开局按钮未确认")
    if confirm.text == "继续竞技":
        _emit_phase(game, "resume_match", "检测到上一局存档，继续竞技")
    await game.tap(confirm.x, confirm.y, settle=2.1)
    return target


async def handle_expand_grid(
    game: Any,
    board: ShadowBoard,
    obs: BoardObservation,
    config: AnomalyChessConfig,
    *,
    max_picks: int = 2,
    cal: CalibrationConfig = CALIBRATION,
) -> list[tuple[int, int]]:
    """Select optimal core-adjacent cells in EXPAND_GRID and confirm."""
    blueprint = get_blueprint(config.archetype)
    controls = AnomalyChessControls(game, rotate_mode=config.rotate_mode, cal=cal)

    candidates: list[tuple[int, int]] = []
    if obs.backpack is not None:
        candidates = obs.backpack.expandable_coords()
    if not candidates:
        raise TaskError("anomaly_chess_no_expansion", "未识别到可扩容格位")
    chosen = board.choose_expand_cells(candidates, max_picks, blueprint)
    _emit_phase(game, "expand_grid", f"背包扩容选择格位：{chosen}")
    for r, c in chosen:
        await controls.click_expand_cell(r, c)
        board.unlock_cell(r, c, zone="backpack")
    await controls.confirm_expand()
    return chosen


async def execute_prep_action(
    controls: AnomalyChessControls,
    board: ShadowBoard,
    action: PrepAction,
    *,
    cal: CalibrationConfig = CALIBRATION,
) -> None:
    """Send one action. The caller must confirm its effect before updating the board."""
    if isinstance(action, BuyAndMergeAction):
        target_item = board.items[action.target_instance_id]
        dest = zone_item_center(
            action.target_zone,
            action.target_row,
            action.target_col,
            target_item.width,
            target_item.height,
            cal,
        )
        await controls.buy_to_point(action.slot_index, dest, rotate_times=0)

    elif isinstance(action, BuyAndPlaceAction):
        meta = ITEMS[action.item_name]
        w, h = meta.effective_size(action.rotation)
        dest = zone_item_center(action.zone, action.row, action.col, w, h, cal)
        await controls.buy_to_point(action.slot_index, dest, rotate_times=action.rotation)

    elif isinstance(action, MoveItemAction):
        item = board.items[action.instance_id]
        src = zone_item_center(item.zone, item.row, item.col, item.width, item.height, cal)
        meta = ITEMS[action.item_name]
        w, h = meta.effective_size(action.rotation)
        dest = zone_item_center(action.to_zone, action.to_row, action.to_col, w, h, cal)
        delta_rot = (action.rotation - item.rotation) % 4
        await controls.move_item(src, dest, rotate_times=delta_rot)

    elif isinstance(action, SellItemAction):
        item = board.items[action.instance_id]
        src = zone_item_center(item.zone, item.row, item.col, item.width, item.height, cal)
        await controls.sell_item(src)

    elif isinstance(action, RefreshShopAction):
        await controls.click_refresh()
    elif isinstance(action, StartBattleAction):
        await controls.click_start_battle()


def _movement_visible(obs, source, target) -> bool:
    vacated = set(source.cells())
    if target:
        dest = obs.backpack if target.zone == "backpack" else obs.warehouse
        if not dest or not all(dest.cells[r][c] == "occupied" for r, c in target.cells()):
            return False
        if source.zone == target.zone:
            vacated.difference_update(target.cells())
    grid = obs.backpack if source.zone == "backpack" else obs.warehouse
    return bool(grid and all(grid.cells[r][c] == "empty" for r, c in vacated))


def _refresh_confirmed(before: BoardObservation, after: BoardObservation, cost: int) -> bool:
    if cost:
        return before.gold is not None and after.gold is not None and before.gold - after.gold == cost
    if before.refresh_cost == 0 and after.refresh_cost is not None and after.refresh_cost > 0:
        return True
    # OCR text, UP badges and missing cards can flicker without a refresh.
    def offers(panel):
        return {
            slot.index: slot.item_name for slot in panel.shop_slots
            if slot.item_name and not slot.sold_out and not slot.locked
        }

    previous, current = offers(before), offers(after)
    return any(previous[i] != current[i] for i in previous.keys() & current.keys())


async def _read_prep(game, cal, *, changed=None):
    # Re-read the result of a drag/refresh, never issue the paid input again.
    for attempt in range(3):
        if attempt:
            await asyncio.sleep(0.7)
        obs = await observe_board(game, fresh=True, cal=cal)
        if obs.state == GameState.PREP_SHOP and (not changed or changed(obs)):
            break
    return obs


async def run_prep_shop_phase(
    game: Any,
    board: ShadowBoard,
    config: AnomalyChessConfig,
    *,
    engine: PrepDecisionEngine | None = None,
    cal: CalibrationConfig = CALIBRATION,
    max_substeps: int = 64,
    prep_timeout: float = 52.0,
    initial: BoardObservation | None = None,
) -> dict[str, Any]:
    """Run one complete PREP_SHOP turn (buy/merge/place/refresh -> Start Battle)."""
    engine = engine or PrepDecisionEngine()
    controls = AnomalyChessControls(game, rotate_mode=config.rotate_mode, cal=cal)
    executed: list[str] = []
    bought = refreshes = 0
    started = False
    deadline = time.monotonic() + prep_timeout
    obs = initial or await observe_board(game, fresh=True, cal=cal)
    # The first challenge frame can still be fading in. Do not treat a
    # missing balance / four prices / refresh cost as an empty shop.
    for _ in range(2):
        if config.mode != "challenge" or (
            obs.gold is not None
            and obs.round_no is not None
            and obs.refresh_cost is not None
            and len(obs.shop_slots) == 4
            and all(slot.sold_out or slot.price is not None for slot in obs.shop_slots)
        ):
            break
        await asyncio.sleep(0.4)
        obs = await observe_board(game, fresh=True, cal=cal)
    starting_gold = obs.gold
    refresh_limit = engine.refresh_limit(config, starting_gold or 0)
    ignored = set()
    stop_reason = "预算或阵容已满足"
    refresh_blocked = False
    retried_free = False
    reread = False
    for step in range(max_substeps + 1):
        if obs.state != GameState.PREP_SHOP:
            obs = await _read_prep(game, cal)
            if obs.state != GameState.PREP_SHOP:
                break
        if (
            obs.backpack
            and obs.round_no == 1
            and not board.items
            and config.target_character == "分解者"
        ):
            if (
                obs.backpack.occupied_count() == 2
                and obs.backpack.cells[0][1:3] == ["occupied"] * 2
            ):
                board.place("backpack", "腐蚀斩击", 0, 1)
        # Mid-match resume: never overwrite unidentified occupied cells.
        for zone, grid in (("backpack", obs.backpack), ("warehouse", obs.warehouse)):
            if grid:
                known = board.occupancy_map(zone)
                board.sync_unlocked_mask(
                    zone,
                    [
                        [cell == "empty" or (r, c) in known for c, cell in enumerate(row)]
                        for r, row in enumerate(grid.cells)
                    ],
                )
        choices = obs
        if ignored:
            choices = replace(obs, shop_slots=[s for s in obs.shop_slots if s.index not in ignored])
        action = engine.next_action(choices, board, config)
        if step == max_substeps or time.monotonic() >= deadline:
            stop_reason = "备战时限"
            action = StartBattleAction()
        elif isinstance(action, RefreshShopAction) and (
            refresh_blocked or refreshes >= refresh_limit
        ):
            stop_reason = "未确认刷新结果" if refresh_blocked else "刷新次数上限"
            action = StartBattleAction()
        elif isinstance(action, StartBattleAction) and (
            obs.gold is None or obs.refresh_cost is None
        ):
            if not reread and (config.mode == "challenge" or (obs.gold or 0) >= 10):
                reread = True
                await asyncio.sleep(0.35)
                obs = await observe_board(game, fresh=True, cal=cal)
                continue
            stop_reason = "金币或刷新价格未识别"
        executed.append(type(action).__name__)
        await execute_prep_action(controls, board, action, cal=cal)
        if isinstance(action, StartBattleAction):
            started = True
            start_gold = starting_gold if starting_gold is not None else "未知"
            end_gold = obs.gold if obs.gold is not None else "未知"
            _emit_phase(
                game,
                "battle_start",
                f"第 {obs.round_no} 回合开始战斗，购买 {bought} 次，刷新 {refreshes} 次，"
                f"金币 {start_gold} → {end_gold}，背包占用 {obs.backpack.occupied_count() if obs.backpack else '?'} 格（{stop_reason}）",
                gold_start=starting_gold,
                gold_end=obs.gold,
                refresh_cost=obs.refresh_cost,
                refreshes=refreshes,
                bought=bought,
                stop_reason=stop_reason,
                occupied=obs.backpack.occupied_count() if obs.backpack else None,
            )
            break

        source = target = None
        if isinstance(action, (MoveItemAction, SellItemAction)):
            source = board.items[action.instance_id]
            if isinstance(action, MoveItemAction):
                target = PlacedItem(
                    "", action.item_name, action.to_zone, action.to_row, action.to_col, action.rotation
                )

        def changed(frame):
            if source:
                return _movement_visible(frame, source, target)
            if isinstance(action, RefreshShopAction):
                return _refresh_confirmed(obs, frame, action.cost)
            return True

        after = await _read_prep(game, cal, changed=changed)
        if after.state != GameState.PREP_SHOP:
            break
        if isinstance(action, (BuyAndMergeAction, BuyAndPlaceAction)):
            slot = after.shop_slots[action.slot_index]
            verified = (
                slot.sold_out
                or slot.item_name != action.item_name
                or (obs.gold is not None and after.gold is not None and after.gold < obs.gold)
            )
            if not verified:
                ignored.add(action.slot_index)
                obs = after
                continue
            bought += 1
            balance = f"，剩余 {after.gold} 金币" if after.gold is not None else ""
            _emit_phase(game, "purchase", f"第 {obs.round_no} 回合购入{action.item_name}{balance}")
            if isinstance(action, BuyAndPlaceAction):
                grid = after.backpack if action.zone == "backpack" else after.warehouse
                placed = PlacedItem(
                    "", action.item_name, action.zone, action.row, action.col, action.rotation
                )
                if not grid or not all(grid.cells[r][c] == "occupied" for r, c in placed.cells()):
                    # Payment alone cannot establish where the item landed.
                    obs = after
                    continue
        elif isinstance(action, RefreshShopAction):
            if not changed(after):
                if not retried_free and action.cost == 0 and after.refresh_cost == 0:
                    retried_free = True
                else:
                    refresh_blocked = True
                obs = after
                continue
            refreshes += 1
            reread = False
            ignored.clear()
        elif source:
            if not changed(after):
                # Unknown occupied cells are masked on the next observation.
                board.items.pop(action.instance_id, None)
                obs = after
                continue
            if isinstance(action, MoveItemAction):
                _emit_phase(
                    game,
                    "placement",
                    f"{action.item_name} 已移至{'背包' if action.to_zone == 'backpack' else '仓库'}第 {action.to_row + 1} 行第 {action.to_col + 1} 列",
                )
        engine.apply_action(board, action)
        obs = after

    return {
        "round_no": obs.round_no,
        "gold_end": obs.gold,
        "stop_reason": stop_reason,
        "bought": bought,
        "refreshes": refreshes,
        "started_battle": started,
        "actions": executed,
        "backpack_items": len(board.items_in("backpack")),
        "warehouse_items": len(board.items_in("warehouse")),
    }


async def wait_battle_end(
    game: Any,
    config: AnomalyChessConfig,
    *,
    poll_interval: float = 1.5,
    cal: CalibrationConfig = CALIBRATION,
) -> BoardObservation:
    """Wait passively during IN_BATTLE with anti-stuck timeout."""
    deadline = time.monotonic() + config.battle_timeout_seconds
    _emit_phase(game, "in_battle", "自动战斗进行中，静默等待结算")
    while time.monotonic() < deadline:
        obs = await observe_board(game, fresh=True, cal=cal)
        # During matchmaking the shop can briefly reappear, and the combat
        # fade can resemble the world map. Both settlements require a click,
        # so no other frame authorizes an action after combat is confirmed.
        if obs.state in (GameState.ROUND_RESULT, GameState.MATCH_END):
            return obs
        await asyncio.sleep(poll_interval)
    raise TaskError(
        "anomaly_chess_battle_timeout",
        f"自动战斗超过 {config.battle_timeout_seconds} 秒未结束，已停止等待",
        details={"timeout_seconds": config.battle_timeout_seconds},
    )


def round_outcome(obs: BoardObservation) -> bool | None:
    # Both victory and defeat screens contain the label 胜利场数.
    for title in obs.raw_texts:
        if title.endswith(("战败", "失败")):
            return False
        if title.endswith("胜利"):
            return True
    return None


async def result_button(game, labels, region):
    # The full-frame detector sees the black captions on light rounded buttons;
    # isolating a single caption in a tight crop can lose every character.
    for attempt in range(4):
        hits = await game.texts(FULL, fresh=attempt > 0)
        button = next(
            (h for h in hits if h.score >= 0.6 and h.text in labels and in_region(h, region)), None
        )
        if button:
            return button
        await asyncio.sleep(0.5)
    return None


async def _after_settlement(game, previous, labels, region, cal):
    """Allow a slow fade without crediting a round twice or leaving a challenge."""
    unchanged = 0
    for _ in range(7):
        obs = await observe_board(game, fresh=True, cal=cal)
        if obs.state in (GameState.UNKNOWN, GameState.OVERWORLD):
            unchanged = 0
        elif obs.state != previous:
            return obs
        else:
            unchanged += 1
            if unchanged in (2, 4):
                button = await result_button(game, labels, region)
                if button:
                    await game.tap(button.x, button.y, settle=1.5)
                    continue
        await asyncio.sleep(0.7)
    raise TaskError("anomaly_chess_settlement_timeout", "多次等待结算翻页仍未推进，保留本局")


async def handle_round_result(
    game: Any,
    obs: BoardObservation,
    *,
    cal: CalibrationConfig = CALIBRATION,
) -> bool | None:
    """Read round victory/defeat and tap continue."""
    won = round_outcome(obs)
    cont = await result_button(
        game, ("下一回合", "点击继续", "继续"), cal.round_result_continue_region
    )
    if cont is None:
        raise TaskError("anomaly_chess_no_continue", "回合结算未确认下一回合按钮")
    await game.tap(cont.x, cont.y, settle=2.0)
    return won


async def handle_rewards_panel(
    game: Any,
    *,
    cal: CalibrationConfig = CALIBRATION,
) -> int:
    """Claim available activity rewards on REWARDS screen and close panel."""
    btn = await game.find(["一键领取", "全部领取", "领取全部", "领取"], cal.rewards_panel_region)
    if btn is not None:
        await game.tap(btn.x, btn.y, settle=0.8)
        if hasattr(game, "dismiss_reward"):
            await game.dismiss_reward(fresh=True)
    await game.press("Escape", settle=0.6)
    return int(btn is not None)


async def handle_match_end(
    game: Any,
    obs: BoardObservation,
    *,
    cal: CalibrationConfig = CALIBRATION,
) -> None:
    """Confirm match settlement and return to EVENT_HOME."""
    btn = await result_button(game, ("离开", "返回大厅", "确认", "确定"), cal.match_end_region)
    if not btn:
        raise TaskError("anomaly_chess_no_exit", "整局结算未确认离开按钮")
    await game.tap(btn.x, btn.y, settle=1.4)
    if "挑战赛" in obs.raw_texts:
        # Leaving an eight-win regular game forfeits this match's optional
        # challenge. Never acknowledge unrelated prompts with the same buttons.
        for _ in range(3):
            hits = await game.texts(FULL, fresh=True)
            if any(
                h.score >= 0.65
                and "放弃挑战赛资格" in h.text
                and "是否离开" in h.text
                and in_region(h, cal.leave_prompt_region)
                for h in hits
            ):
                confirm = next(
                    (
                        h
                        for h in hits
                        if h.score >= 0.65
                        and h.text == "确认"
                        and in_region(h, cal.leave_confirm_region)
                    ),
                    None,
                )
                if confirm:
                    await game.tap(confirm.x, confirm.y, settle=1.4)
                    return
            await asyncio.sleep(0.4)


# ---------------------------------------------------------------------------
# Full FSM Orchestrator
# ---------------------------------------------------------------------------


@dataclass
class RunMetrics:
    matches: int = 0
    wins: int = 0
    rounds: int = 0
    stage_reached: int = 0
    rewards_claimed: int = 0
    expansions: int = 0
    bought_items: int = 0
    refreshes: int = 0
    state_history: list[str] = field(default_factory=list)


async def anomaly_chess(
    game: Any,
    config: Any = None,
    *,
    cal: CalibrationConfig = CALIBRATION,
    battle_poll_interval: float = 1.5,
    max_fsm_ticks: int = 2000,
) -> StepResult:
    """Production entrypoint for 「异象竞逐」 executed by ``runner.execute_steps``."""
    cfg = _extract_config(config)
    engine = PrepDecisionEngine()
    board = ShadowBoard()
    metrics = RunMetrics()
    target_matches = None if cfg.clear_shop else cfg.max_matches
    cards_earned = None
    store_pending = ""
    unknown_streak = 0
    rounds_this_match = 0
    challenge = False
    settled = False

    def record_state(state: GameState) -> None:
        if not metrics.state_history or metrics.state_history[-1] != state.value:
            metrics.state_history.append(state.value)

    _emit_phase(
        game,
        "start",
        f"启动异象竞逐（流派：{cfg.archetype}，角色：{cfg.target_character}，目标：{target_matches or '清空竞逐商店'}）",
    )

    # Initial entry from overworld or activity hub.
    obs = await find_and_enter_activity(game, cfg, cal=cal, on_state=record_state)
    record_state(obs.state)

    for _ in range(max_fsm_ticks):
        if obs.state == GameState.EVENT_HUB and obs.cards_earned == CARD_LIMIT and cfg.clear_shop:
            cards_earned = CARD_LIMIT
            _emit_phase(game, "reward_cap", "已获得全部 4,200 张炫光卡牌，停止对局并核对库存")
            try:
                store = await redeem_completed_store(game)
                metrics.rewards_claimed += store.redeemed
                store_pending = store.pending
            finally:
                await game.ensure_map()
            break
        if obs.round_no is not None:
            metrics.stage_reached = max(metrics.stage_reached, obs.round_no)
        if settled and obs.state == GameState.MATCH_END:
            raise TaskError("anomaly_chess_exit_unconfirmed", "未确认已离开结算页，停止重复点击")
        if (
            obs.state == GameState.CHARACTER_SELECT
            and target_matches is not None
            and metrics.matches >= target_matches
        ):
            break

        if obs.state in (GameState.OVERWORLD, GameState.EVENT_HUB):
            settled = False
            if target_matches is not None and metrics.matches >= target_matches:
                break
            obs = await find_and_enter_activity(game, cfg, cal=cal)
            record_state(obs.state)
            continue

        if obs.state == GameState.EVENT_HOME:
            if target_matches is not None and metrics.matches >= target_matches:
                break
            board = ShadowBoard()
            await handle_event_home(game, cfg, cal=cal)
            obs = await observe_board(game, fresh=True, cal=cal)
            record_state(obs.state)
            unknown_streak = 0
            continue

        if obs.state == GameState.TUTORIAL:
            for text, x, y in cal.tutorial_prompts:
                if any(text in line for line in obs.raw_texts):
                    await game.tap(x / 960, y / 540, settle=0.85)
                    break
            after = await observe_board(game, fresh=True, cal=cal)
            if after.state == GameState.TUTORIAL and after.raw_texts == obs.raw_texts:
                raise TaskError("anomaly_chess_tutorial_stuck", "引导页未推进，停止重复点击")
            obs = after
            record_state(obs.state)
            continue

        if obs.state == GameState.CHARACTER_SELECT:
            board = ShadowBoard()
            settled = challenge = False
            rounds_this_match = 0
            await handle_character_select(game, cfg, cal=cal)
            obs = await observe_board(game, fresh=True, cal=cal)
            record_state(obs.state)
            unknown_streak = 0
            continue

        if obs.state == GameState.EXPAND_GRID:
            chosen = await handle_expand_grid(game, board, obs, cfg, cal=cal)
            metrics.expansions += len(chosen)
            obs = await observe_board(game, fresh=True, cal=cal)
            record_state(obs.state)
            unknown_streak = 0
            continue

        if obs.state == GameState.PREP_SHOP:
            if rounds_this_match == 0 and obs.round_no and obs.round_no > 1:
                # The game preserves wins when a run resumes from 继续竞技.
                # Even in challenge the banner says 常规赛. The denominator
                # changes from eight to four only after winning regular play.
                challenge = challenge or (
                    obs.round_no >= 9
                    and any("/4" in t.replace(" ", "") for t in obs.raw_texts if "胜" in t)
                )
                metrics.wins += (obs.wins or 0) + (8 if challenge else 0)
                rounds_this_match = obs.round_no - 1
            if rounds_this_match >= cfg.max_rounds_per_match:
                raise TaskError("anomaly_chess_round_limit", "已达单局回合上限，保留当前对局")
            # 挑战赛只能在八胜结算时进入。此前仍按常规赛阶段选购。
            strategy = cfg.model_copy(update={"mode": "challenge" if challenge else "regular"})
            turn = await run_prep_shop_phase(
                game, board, strategy, engine=engine, cal=cal, initial=obs
            )
            metrics.bought_items += turn["bought"]
            metrics.refreshes += turn["refreshes"]
            if not turn["started_battle"]:
                obs = await observe_board(game, fresh=True, cal=cal)
                record_state(obs.state)
                continue
            rounds_this_match += 1
            metrics.rounds += 1
            if turn["round_no"] is not None:
                metrics.stage_reached = max(metrics.stage_reached, turn["round_no"])
            # A stale prep frame can survive Start for >1 second on Welink.
            # Do not submit another purchase or count a second round.
            for attempt in range(6):
                obs = await observe_board(game, fresh=True, cal=cal)
                if obs.state in (GameState.UNKNOWN, GameState.OVERWORLD):
                    await asyncio.sleep(0.7)
                    continue
                if obs.state != GameState.PREP_SHOP:
                    break
                if (
                    attempt in (1, 3)
                    and turn["round_no"] is not None
                    and obs.round_no == turn["round_no"]
                    and "开始战斗" in obs.raw_texts
                ):
                    # Refresh or merge animations can swallow Start. Retry this
                    # free button only after two new frames of the same round.
                    _emit_phase(
                        game, "retry_start", f"第 {obs.round_no} 回合仍在备战，重新点击开始战斗"
                    )
                    await AnomalyChessControls(game, cal=cal).click_start_battle()
                else:
                    await asyncio.sleep(0.6)
            else:
                # Slow matchmaking can fade to black. Wait for the actual
                # settlement rather than starting a second round of purchases.
                obs = await wait_battle_end(game, cfg, poll_interval=battle_poll_interval, cal=cal)
            record_state(obs.state)
            unknown_streak = 0
            continue

        if obs.state == GameState.IN_BATTLE:
            obs = await wait_battle_end(game, cfg, poll_interval=battle_poll_interval, cal=cal)
            record_state(obs.state)
            unknown_streak = 0
            continue

        if obs.state == GameState.ROUND_RESULT:
            won = await handle_round_result(game, obs, cal=cal)
            if won is True:
                metrics.wins += 1
            _emit_phase(game, "round_result", f"回合结算，累计 {metrics.wins} 胜")
            obs = await _after_settlement(
                game, obs.state, ("下一回合", "点击继续", "继续"), cal.round_result_continue_region, cal
            )
            record_state(obs.state)
            unknown_streak = 0
            continue

        if obs.state == GameState.MATCH_END:
            if round_outcome(obs):
                metrics.wins += 1
            if (
                not challenge
                and cfg.mode in ("challenge", "auto")
                and ("挑战赛" in obs.raw_texts or round_outcome(obs) is True)
            ):
                button = await result_button(game, ("挑战赛",), cal.settlement_actions_region)
                if button and rounds_this_match < cfg.max_rounds_per_match:
                    _emit_phase(game, "challenge", "常规赛八胜，进入挑战赛")
                    await game.tap(button.x, button.y, settle=1.5)
                    challenge = True
                    obs = await _after_settlement(
                        game, obs.state, ("挑战赛",), cal.settlement_actions_region, cal
                    )
                    record_state(obs.state)
                    continue
            metrics.matches += 1
            settled = True
            _emit_phase(
                game,
                "match_end",
                f"完成第 {metrics.matches} 局异象竞逐（胜场：{metrics.wins}，最高回合：{metrics.stage_reached}）",
            )
            await handle_match_end(game, obs, cal=cal)
            if ("结算奖励" in obs.raw_texts or "离开" in obs.raw_texts) and hasattr(
                game, "wait_map"
            ):
                try:
                    await game.wait_map(timeout=60)
                except TaskError as exc:
                    if exc.code != "map_not_ready":
                        raise
                    current = await observe_board(game, fresh=True, cal=cal)
                    if current.state == GameState.MATCH_END and "离开" in current.raw_texts:
                        await handle_match_end(game, current, cal=cal)
                        await game.wait_map(timeout=30)
                    else:
                        await game.ensure_map()
                obs = BoardObservation(state=GameState.OVERWORLD)
            else:
                obs = await observe_board(game, fresh=True, cal=cal)
            record_state(obs.state)
            unknown_streak = 0
            continue

        if obs.state == GameState.REWARDS:
            if cfg.clear_shop:
                metrics.rewards_claimed += await handle_rewards_panel(game, cal=cal)
            else:
                await game.press("Escape", settle=0.8)
            obs = await observe_board(game, fresh=True, cal=cal)
            record_state(obs.state)
            unknown_streak = 0
            continue

        # UNKNOWN state handling with bounded retry.
        unknown_streak += 1
        if unknown_streak >= 9:
            raise TaskError(
                "anomaly_chess_state_unknown",
                "连续未识别异象竞逐当前界面，已安全停止",
                details={"raw_texts": obs.raw_texts[:20], "state_history": metrics.state_history},
            )
        await asyncio.sleep(0.5)
        obs = await observe_board(game, fresh=True, cal=cal)
        record_state(obs.state)

    else:
        raise TaskError("anomaly_chess_incomplete", "未在步数上限内确认整局完成")

    # Safely return to overworld.
    await game.ensure_map()
    record_state(GameState.OVERWORLD)
    if hasattr(game, "capture_evidence"):
        await game.capture_evidence("anomaly_chess_complete")

    summary = (
        f"异象竞逐完成 {metrics.matches} 局（{cfg.target_character} · {cfg.mode}），"
        f"累计胜场 {metrics.wins}，最高到达第 {metrics.stage_reached} 回合"
    )
    if store_pending:
        summary += f"，竞逐商店部分完成，{store_pending}"
    elif cards_earned == CARD_LIMIT:
        summary += "，炫光卡牌已满且竞逐商店已清空"
    if metrics.rewards_claimed:
        summary += f"，领取奖励 {metrics.rewards_claimed} 次"

    result = complete(
        summary,
        matches=metrics.matches,
        wins=metrics.wins,
        rounds=metrics.rounds,
        stage_reached=metrics.stage_reached,
        rewards_claimed=metrics.rewards_claimed,
        expansions=metrics.expansions,
        bought_items=metrics.bought_items,
        refreshes=metrics.refreshes,
        archetype=cfg.archetype,
        character=cfg.target_character,
        mode=cfg.mode,
        run_mode=cfg.run_mode,
        cards_earned=cards_earned,
        state_history=metrics.state_history,
    )
    if store_pending:
        result.status = "partial"
        result.verified = False
        result.details["store_pending"] = store_pending
    return result


# ---------------------------------------------------------------------------
# Dev Console Diagnostic Helpers (used by inspection/actions.py)
# ---------------------------------------------------------------------------


async def observe(
    game: Any,
    config: Any = None,
    *,
    cal: CalibrationConfig = CALIBRATION,
) -> dict[str, Any]:
    """Read-only observation of current screen, HUD, 4 shop slots, and 7x5 / 7x3 grids."""
    cfg = _extract_config(config)
    obs = await observe_board(game, fresh=True, cal=cal)
    return {
        **obs.to_dict(),
        "archetype": cfg.archetype,
        "target_character": cfg.target_character,
        "calibration_items": len(CALIBRATION_CHECKLIST),
    }


async def enter_activity(
    game: Any,
    config: Any = None,
    *,
    cal: CalibrationConfig = CALIBRATION,
) -> dict[str, Any]:
    """Single-step Dev Console test: Overworld -> Event Hub -> 「异象竞逐」 -> Home/CharSelect."""
    cfg = _extract_config(config)
    obs = await find_and_enter_activity(game, cfg, cal=cal)
    entered_action = None
    if obs.state == GameState.EVENT_HOME:
        entered_action = await handle_event_home(game, cfg, cal=cal)
        obs = await observe_board(game, fresh=True, cal=cal)
    return {
        "state": obs.state.value,
        "entered_action": entered_action,
        "archetype": cfg.archetype,
        "target_character": cfg.target_character,
        "observation": obs.to_dict(),
    }


async def step_prep(
    game: Any,
    config: Any = None,
    *,
    board: ShadowBoard | None = None,
    cal: CalibrationConfig = CALIBRATION,
) -> dict[str, Any]:
    """Single-step Dev Console test: run one prep shop buy/place/refresh/battle cycle."""
    cfg = _extract_config(config)
    active_board = board if board is not None else ShadowBoard()
    obs = await observe_board(game, fresh=True, cal=cal)
    if obs.state == GameState.EXPAND_GRID:
        chosen = await handle_expand_grid(game, active_board, obs, cfg, cal=cal)
        return {"state": obs.state.value, "expanded_cells": chosen}
    if obs.state != GameState.PREP_SHOP:
        return {
            "state": obs.state.value,
            "skipped": True,
            "reason": "当前不在备战商店或扩容界面",
            "observation": obs.to_dict(),
        }
    turn = await run_prep_shop_phase(game, active_board, cfg, cal=cal, initial=obs)
    return {"state": GameState.PREP_SHOP.value, **turn}
