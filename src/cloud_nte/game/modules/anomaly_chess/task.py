"""Full Finite State Machine (FSM) and Dev Console debug entries for 「异象竞逐」."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any

from cloud_nte.game.common.results import StepResult, complete
from cloud_nte.game.modules.anomaly_chess.blueprints import ITEMS, get_blueprint
from cloud_nte.game.modules.anomaly_chess.config import AnomalyChessConfig
from cloud_nte.game.modules.anomaly_chess.controls import (
    AnomalyChessControls,
    zone_item_center,
)
from cloud_nte.game.modules.anomaly_chess.strategy import (
    BuyAndMergeAction,
    BuyAndPlaceAction,
    MoveItemAction,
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
    BoardObservation,
    CalibrationConfig,
    GameState,
    observe_board,
    region_center,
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
    emit = getattr(getattr(game, "ctx", None), "emit", None)
    if callable(emit):
        emit(
            {
                "type": "task_phase",
                "message": message,
                "details": {"phase": phase, "step": "anomaly_chess", **details},
            }
        )
    log = getattr(getattr(game, "ctx", None), "log", None)
    if callable(log):
        log(f"[异象竞逐] {message}")


# ---------------------------------------------------------------------------
# Navigation & Per-State Handlers
# ---------------------------------------------------------------------------


async def open_event_hub(
    game: Any,
    config: AnomalyChessConfig,
    *,
    cal: CalibrationConfig = CALIBRATION,
    on_state: Any = None,
) -> BoardObservation:
    """Navigate from OVERWORLD into EVENT_HUB using hotkey or phone menu fallback."""
    obs = await observe_board(game, fresh=True, cal=cal)
    if callable(on_state):
        on_state(obs.state)
    if obs.state in {
        GameState.EVENT_HUB,
        GameState.EVENT_HOME,
        GameState.CHARACTER_SELECT,
        GameState.PREP_SHOP,
        GameState.EXPAND_GRID,
        GameState.IN_BATTLE,
        GameState.ROUND_RESULT,
        GameState.MATCH_END,
        GameState.REWARDS,
    }:
        return obs

    await game.ensure_map()
    _emit_phase(game, "open_event_hub", f"从大世界打开活动中心（入口：{config.entry_hotkey}）")

    if config.entry_hotkey != "phone":
        await game.press(config.entry_hotkey, settle=1.0)
        obs = await observe_board(game, fresh=True, cal=cal)
        if callable(on_state):
            on_state(obs.state)
        if obs.state != GameState.OVERWORLD and obs.state != GameState.UNKNOWN:
            return obs
        _emit_phase(game, "open_event_hub_fallback", "快捷键未打开活动中心，改用手机菜单查找「活动」")

    await game.phone()
    event_btn = await game.find(["活动", "活动中心", "限时活动"], cal.phone_event_icon_region, contains=True, fresh=True)
    if event_btn is None:
        raise TaskError("anomaly_chess_hub_missing", "手机菜单未找到「活动」入口")
    await game.tap(event_btn.x, event_btn.y, settle=1.0)
    obs = await observe_board(game, fresh=True, cal=cal)
    if callable(on_state):
        on_state(obs.state)
    if obs.state not in (GameState.EVENT_HUB, GameState.EVENT_HOME):
        raise TaskError(
            "anomaly_chess_hub_unconfirmed",
            f"打开活动中心后当前页面未识别（{obs.state.value}）",
            details={"state": obs.state.value, "raw_texts": obs.raw_texts[:20]},
        )
    return obs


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
        found = await game.find([ACTIVITY_TITLE], cal.event_hub_sidebar_region, contains=True, fresh=page > 0)
        if found is not None:
            break
        if page < max_scroll_pages - 1:
            sx, sy = cal.event_hub_scroll_point
            await game.scroll(500, x=sx, y=sy, settle=0.6)

    if found is None:
        raise TaskError("anomaly_chess_entry_missing", "活动列表中未找到「异象竞逐」入口")

    await game.tap(found.x, found.y, settle=0.8)
    obs = await observe_board(game, fresh=True, cal=cal)
    if obs.state == GameState.EVENT_HUB:
        enter_btn = await game.find(
            ["前往", "进入活动", "立即参与", "进入", "开始"],
            cal.event_hub_enter_button_region,
            contains=True,
            fresh=False,
        )
        if enter_btn is not None:
            await game.tap(enter_btn.x, enter_btn.y, settle=1.0)
            obs = await observe_board(game, fresh=True, cal=cal)

    if obs.state not in {
        GameState.EVENT_HOME,
        GameState.CHARACTER_SELECT,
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
    claim_first: bool = False,
    cal: CalibrationConfig = CALIBRATION,
) -> str:
    """Handle EVENT_HOME: optional reward claim, mode selection, continue or start new match."""
    if claim_first and config.claim_rewards:
        reward_btn = await game.find(
            ["活动奖励", "领取奖励", "奖励", "任务奖励"],
            cal.event_home_rewards_button_region,
            contains=True,
            fresh=False,
        )
        if reward_btn is not None:
            _emit_phase(game, "open_rewards", "打开活动奖励面板检查待领奖励")
            await game.tap(reward_btn.x, reward_btn.y, settle=0.8)
            return "open_rewards"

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

    start_btn = await game.find(
        ["开始对局", "开始挑战", "开始游戏", "开始"],
        cal.event_home_actions_region,
        contains=True,
        fresh=False,
    )
    if start_btn is None:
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
    char_hit = await game.find([target], cal.character_cards_region, contains=True, fresh=False)
    if char_hit is None:
        raise TaskError(
            "anomaly_chess_character_missing",
            f"选角界面未找到目标角色「{target}」",
            details={"target_character": target},
        )
    _emit_phase(game, "character_select", f"选择角色「{target}」并确认开局")
    await game.tap(char_hit.x, char_hit.y, settle=0.5)
    confirm = await game.find(
        ["确认", "确定", "开始对局", "出战", "确认选择"],
        cal.character_confirm_region,
        contains=True,
        fresh=False,
    )
    if confirm is not None:
        await game.tap(confirm.x, confirm.y, settle=1.0)
    else:
        cx, cy = region_center(cal.character_confirm_region)
        await game.tap(cx, cy, settle=1.0)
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
        # Fallback: pick locked cells adjacent to currently unlocked cells.
        for r in range(5):
            for c in range(8):
                if board.backpack_unlocked[r][c]:
                    continue
                if any(
                    0 <= r + dr < 5
                    and 0 <= c + dc < 8
                    and board.backpack_unlocked[r + dr][c + dc]
                    for dr, dc in ((-1, 0), (1, 0), (0, -1), (0, 1))
                ):
                    candidates.append((r, c))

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
    """Execute one PrepAction on the browser and keep ShadowBoard synchronized."""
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
        board.upgrade_item(action.target_instance_id)
    elif isinstance(action, BuyAndPlaceAction):
        meta = ITEMS[action.item_name]
        w, h = meta.effective_size(action.rotation)
        dest = zone_item_center(action.zone, action.row, action.col, w, h, cal)
        await controls.buy_to_point(action.slot_index, dest, rotate_times=action.rotation)
        board.place(action.zone, action.item_name, action.row, action.col, action.rotation)
    elif isinstance(action, MoveItemAction):
        item = board.items[action.instance_id]
        src = zone_item_center(item.zone, item.row, item.col, item.width, item.height, cal)
        meta = ITEMS[action.item_name]
        w, h = meta.effective_size(action.rotation)
        dest = zone_item_center(action.to_zone, action.to_row, action.to_col, w, h, cal)
        delta_rot = (action.rotation - item.rotation) % 4
        await controls.move_item(src, dest, rotate_times=delta_rot)
        board.move(action.instance_id, action.to_zone, action.to_row, action.to_col, action.rotation)
    elif isinstance(action, SellItemAction):
        item = board.items[action.instance_id]
        src = zone_item_center(item.zone, item.row, item.col, item.width, item.height, cal)
        await controls.sell_item(src)
        board.remove(action.instance_id)
    elif isinstance(action, RefreshShopAction):
        await controls.click_refresh()
    elif isinstance(action, StartBattleAction):
        await controls.click_start_battle()


async def run_prep_shop_phase(
    game: Any,
    board: ShadowBoard,
    config: AnomalyChessConfig,
    *,
    engine: PrepDecisionEngine | None = None,
    cal: CalibrationConfig = CALIBRATION,
    max_substeps: int = 16,
) -> dict[str, Any]:
    """Run one complete PREP_SHOP turn (buy/merge/place/refresh -> Start Battle)."""
    engine = engine or PrepDecisionEngine()
    controls = AnomalyChessControls(game, rotate_mode=config.rotate_mode, cal=cal)
    executed: list[str] = []
    bought = 0
    refreshes = 0
    started_battle = False
    last_obs: BoardObservation | None = None

    for _ in range(max_substeps):
        obs = await observe_board(game, fresh=True, cal=cal)
        last_obs = obs
        if obs.state != GameState.PREP_SHOP:
            break
        if obs.backpack is not None:
            # Sync newly discovered unlocked cells while never forgetting known unlocks.
            observed_mask = obs.backpack.unlocked_mask()
            for r in range(5):
                for c in range(8):
                    if observed_mask[r][c]:
                        board.backpack_unlocked[r][c] = True

        action = engine.next_action(obs, board, config)
        executed.append(type(action).__name__)
        await execute_prep_action(controls, board, action, cal=cal)

        if isinstance(action, (BuyAndMergeAction, BuyAndPlaceAction)):
            bought += 1
        elif isinstance(action, RefreshShopAction):
            refreshes += 1
        elif isinstance(action, StartBattleAction):
            started_battle = True
            break

    return {
        "round_no": last_obs.round_no if last_obs else None,
        "gold_end": last_obs.gold if last_obs else None,
        "bought": bought,
        "refreshes": refreshes,
        "started_battle": started_battle,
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
        if obs.state != GameState.IN_BATTLE:
            return obs
        await asyncio.sleep(poll_interval)
    raise TaskError(
        "anomaly_chess_battle_timeout",
        f"自动战斗超过 {config.battle_timeout_seconds} 秒未结束，已停止等待",
        details={"timeout_seconds": config.battle_timeout_seconds},
    )


async def handle_round_result(
    game: Any,
    obs: BoardObservation,
    *,
    cal: CalibrationConfig = CALIBRATION,
) -> bool | None:
    """Read round victory/defeat and tap continue."""
    joined = " ".join(obs.raw_texts)
    won: bool | None = None
    if any(word in joined for word in ("回合胜利", "本回合胜利", "战斗胜利", "胜利")):
        won = True
    elif any(word in joined for word in ("回合失败", "本回合失败", "战斗失败", "失败")):
        won = False

    cont = await game.find(
        ["继续", "下一回合", "点击继续", "确认", "确定"],
        cal.round_result_continue_region,
        contains=True,
        fresh=False,
    )
    if cont is not None:
        await game.tap(cont.x, cont.y, settle=0.8)
    else:
        cx, cy = region_center(cal.round_result_continue_region)
        await game.tap(cx, cy, settle=0.8)
    return won


async def handle_rewards_panel(
    game: Any,
    *,
    cal: CalibrationConfig = CALIBRATION,
) -> int:
    """Claim available activity rewards on REWARDS screen and close panel."""
    claimed = 0
    for _ in range(4):
        btn = await game.find(
            ["一键领取", "全部领取", "领取全部", "领取"],
            cal.rewards_panel_region,
            contains=True,
            fresh=claimed > 0,
        )
        if btn is None:
            break
        await game.tap(btn.x, btn.y, settle=0.8)
        claimed += 1
        if hasattr(game, "dismiss_reward"):
            await game.dismiss_reward(fresh=True)
    await game.press("Escape", settle=0.6)
    return claimed


async def handle_match_end(
    game: Any,
    *,
    cal: CalibrationConfig = CALIBRATION,
) -> None:
    """Confirm match settlement and return to EVENT_HOME."""
    btn = await game.find(
        ["返回大厅", "返回", "确认", "确定", "继续"],
        cal.match_end_region,
        contains=True,
        fresh=False,
    )
    if btn is not None:
        await game.tap(btn.x, btn.y, settle=0.8)
    else:
        cx, cy = region_center(cal.round_result_continue_region)
        await game.tap(cx, cy, settle=0.8)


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
    max_fsm_ticks: int = 240,
) -> StepResult:
    """Production entrypoint for 「异象竞逐」 executed by ``runner.execute_steps``."""
    cfg = _extract_config(config)
    engine = PrepDecisionEngine()
    board = ShadowBoard()
    metrics = RunMetrics()
    unknown_streak = 0
    rewards_checked_after_matches = False

    def record_state(state: GameState) -> None:
        if not metrics.state_history or metrics.state_history[-1] != state.value:
            metrics.state_history.append(state.value)

    _emit_phase(
        game,
        "start",
        f"启动异象竞逐（流派：{cfg.archetype}，角色：{cfg.target_character}，目标局数：{cfg.max_matches}）",
    )

    # Initial entry from overworld or activity hub.
    obs = await find_and_enter_activity(game, cfg, cal=cal, on_state=record_state)
    record_state(obs.state)

    for _ in range(max_fsm_ticks):
        if obs.round_no is not None:
            metrics.stage_reached = max(metrics.stage_reached, obs.round_no)
        if obs.wins is not None:
            metrics.wins = max(metrics.wins, obs.wins)

        if obs.state == GameState.OVERWORLD:
            if metrics.matches >= cfg.max_matches:
                break
            obs = await find_and_enter_activity(game, cfg, cal=cal)
            record_state(obs.state)
            continue

        if obs.state == GameState.EVENT_HUB:
            if metrics.matches >= cfg.max_matches:
                break
            obs = await find_and_enter_activity(game, cfg, cal=cal)
            record_state(obs.state)
            continue

        if obs.state == GameState.EVENT_HOME:
            if metrics.matches >= cfg.max_matches:
                if cfg.claim_rewards and not rewards_checked_after_matches:
                    rewards_checked_after_matches = True
                    reward_btn = await game.find(
                        ["活动奖励", "领取奖励", "奖励", "任务奖励"],
                        cal.event_home_rewards_button_region,
                        contains=True,
                        fresh=False,
                    )
                    if reward_btn is not None:
                        await game.tap(reward_btn.x, reward_btn.y, settle=0.8)
                        obs = await observe_board(game, fresh=True, cal=cal)
                        record_state(obs.state)
                        continue
                break
            board = ShadowBoard()
            await handle_event_home(game, cfg, claim_first=False, cal=cal)
            obs = await observe_board(game, fresh=True, cal=cal)
            record_state(obs.state)
            unknown_streak = 0
            continue

        if obs.state == GameState.CHARACTER_SELECT:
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
            turn = await run_prep_shop_phase(game, board, cfg, engine=engine, cal=cal)
            metrics.rounds += 1
            metrics.bought_items += turn["bought"]
            metrics.refreshes += turn["refreshes"]
            if turn["round_no"] is not None:
                metrics.stage_reached = max(metrics.stage_reached, turn["round_no"])
            obs = await observe_board(game, fresh=True, cal=cal)
            record_state(obs.state)
            unknown_streak = 0
            continue

        if obs.state == GameState.IN_BATTLE:
            obs = await wait_battle_end(
                game, cfg, poll_interval=battle_poll_interval, cal=cal
            )
            record_state(obs.state)
            unknown_streak = 0
            continue

        if obs.state == GameState.ROUND_RESULT:
            won = await handle_round_result(game, obs, cal=cal)
            if won is True:
                metrics.wins += 1
            obs = await observe_board(game, fresh=True, cal=cal)
            record_state(obs.state)
            unknown_streak = 0
            continue

        if obs.state == GameState.MATCH_END:
            metrics.matches += 1
            _emit_phase(
                game,
                "match_end",
                f"完成第 {metrics.matches}/{cfg.max_matches} 局异象竞逐（胜场：{metrics.wins}，最高回合：{metrics.stage_reached}）",
            )
            await handle_match_end(game, cal=cal)
            obs = await observe_board(game, fresh=True, cal=cal)
            record_state(obs.state)
            unknown_streak = 0
            continue

        if obs.state == GameState.REWARDS:
            metrics.rewards_claimed += await handle_rewards_panel(game, cal=cal)
            obs = await observe_board(game, fresh=True, cal=cal)
            record_state(obs.state)
            unknown_streak = 0
            continue

        # UNKNOWN state handling with bounded retry.
        unknown_streak += 1
        if hasattr(game, "dismiss_reward") and await game.dismiss_reward(fresh=False):
            obs = await observe_board(game, fresh=True, cal=cal)
            record_state(obs.state)
            continue
        if unknown_streak >= 4:
            raise TaskError(
                "anomaly_chess_state_unknown",
                "连续未识别异象竞逐当前界面，已安全停止",
                details={"raw_texts": obs.raw_texts[:20], "state_history": metrics.state_history},
            )
        await asyncio.sleep(0.5)
        obs = await observe_board(game, fresh=True, cal=cal)
        record_state(obs.state)

    # Safely return to overworld.
    await game.ensure_map()
    record_state(GameState.OVERWORLD)
    if hasattr(game, "capture_evidence"):
        await game.capture_evidence("anomaly_chess_complete")

    summary = (
        f"异象竞逐完成 {metrics.matches} 局（{cfg.target_character} · {cfg.mode}），"
        f"累计胜场 {metrics.wins}，最高到达第 {metrics.stage_reached} 回合"
    )
    if metrics.rewards_claimed:
        summary += f"，领取奖励 {metrics.rewards_claimed} 次"

    return complete(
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
        state_history=metrics.state_history,
    )


# ---------------------------------------------------------------------------
# Dev Console Diagnostic Helpers (used by inspection/actions.py)
# ---------------------------------------------------------------------------


async def observe(
    game: Any,
    config: Any = None,
    *,
    cal: CalibrationConfig = CALIBRATION,
) -> dict[str, Any]:
    """Read-only observation of current screen, HUD, 4 shop slots, and 8x5 / 8x3 grids."""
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
        entered_action = await handle_event_home(game, cfg, claim_first=False, cal=cal)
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
    turn = await run_prep_shop_phase(game, active_board, cfg, cal=cal)
    return {"state": GameState.PREP_SHOP.value, **turn}
