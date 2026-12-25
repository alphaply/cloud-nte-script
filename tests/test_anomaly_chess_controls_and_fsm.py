"""Unit tests for dual-mode drag/rotate, vision parsing, full FSM flow, and Dev Console actions."""

from __future__ import annotations

from dataclasses import dataclass
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import numpy as np
import pytest

from cloud_nte.game.common.visual import GameFrame, TextHit
from cloud_nte.game.inspection.actions import dispatch as inspection_dispatch
from cloud_nte.game.modules.anomaly_chess.config import AnomalyChessConfig
from cloud_nte.game.modules.anomaly_chess.controls import (
    backpack_cell_center,
    backpack_item_center,
    drag_with_rotate,
    refresh_button_point,
    rotate_button_point,
    sell_zone_point,
    shop_slot_center,
    start_battle_button_point,
    warehouse_cell_center,
)
from cloud_nte.game.modules.anomaly_chess.task import anomaly_chess
from cloud_nte.game.modules.anomaly_chess.vision import (
    CALIBRATION,
    GameState,
    classify_screen,
    detect_grid_cells,
    parse_hud_metrics,
    parse_shop_slots,
    region_center,
)

# ---------------------------------------------------------------------------
# 1. Coordinate Conversion & Dual-Mode Drag/Rotate Tests
# ---------------------------------------------------------------------------


def test_coordinate_calculators_stay_normalized_and_ordered():
    s0 = shop_slot_center(0)
    s1 = shop_slot_center(1)
    s2 = shop_slot_center(2)
    s3 = shop_slot_center(3)
    assert s0[0] == s1[0] == s2[0] == s3[0]
    assert s0[1] < s1[1] < s2[1] < s3[1]

    b00 = backpack_cell_center(0, 0)
    b46 = backpack_cell_center(4, 6)
    assert 0 < b00[0] < b46[0] < 1
    assert 0 < b00[1] < b46[1] < 1

    # 2x1 item center at (1, 1) must be midpoint of cells (1, 1) and (1, 2).
    c11 = backpack_cell_center(1, 1)
    c12 = backpack_cell_center(1, 2)
    mid = backpack_item_center(1, 1, width=2, height=1)
    assert abs(mid[0] - (c11[0] + c12[0]) / 2) < 1e-4
    assert abs(mid[1] - c11[1]) < 1e-4

    w00 = warehouse_cell_center(0, 0)
    w26 = warehouse_cell_center(2, 6)
    assert b46[1] < w00[1] < w26[1] < 1

    for pt in (
        sell_zone_point(),
        refresh_button_point(),
        start_battle_button_point(),
        rotate_button_point(),
    ):
        assert 0 <= pt[0] <= 1 and 0 <= pt[1] <= 1

    with pytest.raises(ValueError):
        backpack_cell_center(5, 0)
    with pytest.raises(ValueError):
        warehouse_cell_center(0, 8)
    with pytest.raises(ValueError):
        shop_slot_center(4)


class RecordingMouse:
    def __init__(self):
        self.events: list[tuple] = []

    async def move(self, x: float, y: float):
        self.events.append(("move", round(x, 1), round(y, 1)))

    async def down(self, *, button: str = "left"):
        self.events.append(("down", button))

    async def up(self, *, button: str = "left"):
        self.events.append(("up", button))


def _make_drag_game(mouse: RecordingMouse, *, rotate_hit: TextHit | None = None):
    locator = SimpleNamespace(
        bounding_box=AsyncMock(return_value={"x": 0.0, "y": 0.0, "width": 1000.0, "height": 1000.0})
    )
    page = SimpleNamespace(
        mouse=mouse,
        locator=lambda _selector: locator,
        bring_to_front=AsyncMock(),
        evaluate=AsyncMock(),
    )
    game = SimpleNamespace(
        browser=SimpleNamespace(page=page),
        checkpoint=AsyncMock(),
        tap=AsyncMock(),
        find=AsyncMock(return_value=rotate_hit),
        current="stale",
        _mouse_point=None,
    )
    return game


@pytest.mark.asyncio
async def test_drag_with_rotate_right_click_mid_drag_sequence():
    mouse = RecordingMouse()
    game = _make_drag_game(mouse)

    await drag_with_rotate(
        game,
        (0.1, 0.2),
        (0.5, 0.6),
        rotate_times=2,
        rotate_mode="right_click_mid_drag",
        steps=4,
        step_delay=0,
        right_click_hold=0,
        settle=0,
    )

    button_seq = [(ev[0], ev[1]) for ev in mouse.events if ev[0] in ("down", "up")]
    # Left pressed -> two right down/up pairs mid-drag -> Left released!
    assert button_seq == [
        ("down", "left"),
        ("down", "right"),
        ("up", "right"),
        ("down", "right"),
        ("up", "right"),
        ("up", "left"),
    ]
    # Ensure moves happened both before and after the mid-drag right clicks.
    first_right_idx = next(i for i, e in enumerate(mouse.events) if e == ("down", "right"))
    last_right_idx = max(i for i, e in enumerate(mouse.events) if e == ("up", "right"))
    assert any(e[0] == "move" for e in mouse.events[:first_right_idx])
    assert any(e[0] == "move" for e in mouse.events[last_right_idx + 1 :])
    # No fallback UI tap calls in right_click_mid_drag mode.
    game.tap.assert_not_awaited()
    assert game.current is None


@pytest.mark.asyncio
async def test_drag_with_rotate_click_rotate_button_fallback_sequence():
    mouse = RecordingMouse()
    rotate_btn = TextHit("旋转", 0.96, 0.49, 0.82, 0.08, 0.05)
    game = _make_drag_game(mouse, rotate_hit=rotate_btn)

    await drag_with_rotate(
        game,
        (0.1, 0.2),
        (0.5, 0.6),
        rotate_times=5,  # 5 % 4 == 1 rotation!
        rotate_mode="click_rotate_button",
        steps=4,
        step_delay=0,
        settle=0,
    )

    # Pure left drag without any right-click events.
    button_seq = [(ev[0], ev[1]) for ev in mouse.events if ev[0] in ("down", "up")]
    assert button_seq == [("down", "left"), ("up", "left")]

    # First tap selects the placed item at end=(0.5, 0.6); second tap hits 「旋转」 once.
    assert game.tap.await_count == 2
    first_call = game.tap.await_args_list[0].args
    second_call = game.tap.await_args_list[1].args
    assert first_call == (0.5, 0.6)
    assert second_call == (0.49, 0.82)


@pytest.mark.asyncio
async def test_drag_with_rotate_modulo_zero_skips_rotation():
    mouse = RecordingMouse()
    game = _make_drag_game(mouse)

    await drag_with_rotate(
        game,
        (0.1, 0.2),
        (0.5, 0.6),
        rotate_times=4,
        rotate_mode="click_rotate_button",
        steps=4,
        step_delay=0,
        settle=0,
    )
    assert [(ev[0], ev[1]) for ev in mouse.events if ev[0] in ("down", "up")] == [
        ("down", "left"),
        ("up", "left"),
    ]
    game.tap.assert_not_awaited()


# ---------------------------------------------------------------------------
# 2. Vision Parsing & Grid Cell Detection Tests
# ---------------------------------------------------------------------------


def _hit(text: str, region: tuple[float, float, float, float], score: float = 0.95) -> TextHit:
    cx, cy = region_center(region)
    return TextHit(text, score, cx, cy, 0.08, 0.04)


def test_vision_classify_and_parse_shop_and_grid():
    cal = CALIBRATION
    # Classify PREP_SHOP + parse HUD + 4 shop slots.
    hits = [
        _hit("12", cal.hud_gold_region),
        _hit("第3回合", cal.hud_round_region),
        _hit("2胜", cal.hud_wins_region),
        _hit("刷新 免费", cal.shop_refresh_button_region),
        _hit("开始战斗", cal.shop_start_battle_region),
        TextHit(
            "腐蚀斩击",
            0.95,
            cal.shop_slot_regions[0][0] + 0.05,
            cal.shop_slot_regions[0][1] + 0.05,
            0.08,
            0.03,
        ),
        TextHit(
            "UP",
            0.92,
            cal.shop_slot_regions[0][0] + 0.10,
            cal.shop_slot_regions[0][1] + 0.03,
            0.03,
            0.02,
        ),
        TextHit(
            "4",
            0.95,
            cal.shop_slot_regions[0][0] + 0.06,
            cal.shop_slot_regions[0][1] + 0.14,
            0.03,
            0.03,
        ),
        TextHit(
            "薄荷饭",
            0.93,
            cal.shop_slot_regions[1][0] + 0.05,
            cal.shop_slot_regions[1][1] + 0.05,
            0.08,
            0.03,
        ),
        TextHit(
            "3",
            0.95,
            cal.shop_slot_regions[1][0] + 0.06,
            cal.shop_slot_regions[1][1] + 0.14,
            0.03,
            0.03,
        ),
        TextHit(
            "已售罄",
            0.95,
            cal.shop_slot_regions[2][0] + 0.05,
            cal.shop_slot_regions[2][1] + 0.10,
            0.08,
            0.03,
        ),
    ]
    assert classify_screen(hits) == GameState.PREP_SHOP
    assert parse_hud_metrics(hits) == (12, 3, 2, 0)

    slots = parse_shop_slots(hits)
    assert len(slots) == 4
    assert slots[0].item_name == "腐蚀斩击"
    assert slots[0].price == 4
    assert slots[0].has_up_badge is True
    assert slots[1].item_name == "薄荷料理"
    assert slots[1].price == 3
    assert slots[2].sold_out is True
    assert slots[3].sold_out is True

    # Synthetic 1080p BGR image testing detect_grid_cells (locked, empty, occupied, expandable).
    img = np.zeros((1080, 1920, 3), dtype=np.uint8)
    gx, gy, gw, gh = cal.backpack_grid_region
    x0, y0, w_px, h_px = int(gx * 1920), int(gy * 1080), int(gw * 1920), int(gh * 1080)
    cw, ch = w_px / 7, h_px / 5

    def paint(row: int, col: int, bgr: tuple[int, int, int]):
        cx0, cy0 = int(x0 + col * cw), int(y0 + row * ch)
        cx1, cy1 = int(x0 + (col + 1) * cw), int(y0 + (row + 1) * ch)
        img[cy0:cy1, cx0:cx1] = bgr

    # Default black -> locked; paint (1,1) gray -> empty; (1,2) vivid red -> occupied; (1,3) vivid green -> expandable.
    paint(1, 1, (130, 130, 130))  # low S, medium V -> empty
    paint(1, 2, (30, 40, 220))  # vivid red BGR -> occupied
    paint(1, 3, (40, 220, 50))  # vivid green BGR -> expandable

    grid = detect_grid_cells(img, cal.backpack_grid_region, rows=5, cols=7)
    assert grid.cells[0][0] == "locked"
    assert grid.cells[1][1] == "empty"
    assert grid.cells[1][2] == "occupied"
    assert grid.cells[1][3] == "expandable"
    assert grid.expandable_coords() == [(1, 3)]


# ---------------------------------------------------------------------------
# 3. Full End-to-End FSM Mock Test
# ---------------------------------------------------------------------------


@dataclass
class ScriptedScene:
    map_ready: bool
    hits: list[TextHit]
    pixels: np.ndarray | None = None


class ScriptedGame:
    """Deterministic multi-screen fake VisualGame for full FSM verification."""

    def __init__(self, scenes: list[ScriptedScene]):
        self.scenes = scenes
        self.cursor = 0
        self.current: GameFrame | None = None
        self.mouse = RecordingMouse()
        self.actions: list[tuple] = []
        self.evidence: dict[str, str] = {}
        locator = SimpleNamespace(
            bounding_box=AsyncMock(
                return_value={"x": 0.0, "y": 0.0, "width": 1920.0, "height": 1080.0}
            )
        )
        self.browser = SimpleNamespace(
            page=SimpleNamespace(
                mouse=self.mouse,
                locator=lambda _s: locator,
                bring_to_front=AsyncMock(),
                evaluate=AsyncMock(),
            ),
            input=SimpleNamespace(release=AsyncMock()),
        )
        self.ctx = SimpleNamespace(
            emit=lambda ev: self.actions.append(("emit", ev["details"].get("phase"))),
            log=lambda msg: None,
            artifact_dir=None,
            run_id="test_ac",
        )

    @property
    def scene(self) -> ScriptedScene:
        return self.scenes[min(self.cursor, len(self.scenes) - 1)]

    def _advance(self) -> None:
        if self.cursor + 1 < len(self.scenes):
            self.cursor += 1
        self.current = None

    async def checkpoint(self):
        return None

    async def frame(self, fresh: bool = False):
        sc = self.scene
        pixels = (
            sc.pixels if sc.pixels is not None else np.full((1080, 1920, 3), 130, dtype=np.uint8)
        )
        self.current = GameFrame(
            pixels=pixels, data=b"png", width=1920, height=1080, captured_at=1.0
        )
        return self.current

    async def texts(self, region=None, *, fresh: bool = False):
        return list(self.scene.hits)

    async def find(
        self,
        labels,
        region=None,
        *,
        contains: bool = False,
        fresh: bool = False,
        score: float = 0.65,
    ):
        wanted = [labels] if isinstance(labels, str) else list(labels)
        for hit in self.scene.hits:
            if hit.score < score:
                continue
            if region is not None:
                rx, ry, rw, rh = region
                if not (rx <= hit.x <= rx + rw and ry <= hit.y <= ry + rh):
                    continue
            if any((w in hit.text if contains else w == hit.text) for w in wanted):
                return hit
        return None

    async def map_ready(self) -> bool:
        return self.scene.map_ready

    async def ensure_map(self):
        self.actions.append(("ensure_map",))
        while self.cursor + 1 < len(self.scenes) and not self.scene.map_ready:
            self._advance()

    async def phone(self):
        self.actions.append(("phone",))

    async def press(self, key: str, *, settle: float = 0.0):
        self.actions.append(("press", key))
        self._advance()

    async def scroll(self, dy: float, x: float = 0.5, y: float = 0.5, *, settle: float = 0.0):
        self.actions.append(("scroll", dy))
        self._advance()

    async def tap(self, x: float, y: float, *, settle: float = 0.0):
        self.actions.append(("tap", round(x, 3), round(y, 3)))
        self._advance()

    async def dismiss_reward(self, *, fresh: bool = True) -> bool:
        self.actions.append(("dismiss_reward",))
        return False

    async def capture_evidence(self, label: str, **_kwargs):
        self.evidence[label] = f"{label}.png"
        return f"{label}.png"


@pytest.mark.asyncio
async def test_fixed_run_returns_to_world_without_claiming_rewards():
    cal = CALIBRATION

    # Scene 0: OVERWORLD
    s_overworld_start = ScriptedScene(map_ready=True, hits=[])
    # Scene 1: EVENT_HUB page 1 (异象竞逐 not visible yet -> triggers scroll!)
    s_hub_p1 = ScriptedScene(
        map_ready=False,
        hits=[
            _hit("限时活动", cal.event_hub_title_region),
            _hit("其他活动", cal.event_hub_sidebar_region),
        ],
    )
    # Scene 2: EVENT_HUB page 2 (异象竞逐 visible in sidebar!)
    s_hub_p2 = ScriptedScene(
        map_ready=False,
        hits=[
            _hit("限时活动", cal.event_hub_title_region),
            _hit("异象竞逐", cal.event_hub_sidebar_region),
        ],
    )
    # Scene 3: EVENT_HOME (ready to start match)
    s_home_start = ScriptedScene(
        map_ready=False,
        hits=[
            _hit("异象竞逐", cal.event_home_title_region),
            _hit("常规赛", cal.event_home_mode_region),
            _hit("开始对局", cal.event_home_actions_region),
        ],
    )
    # Scene 4: EVENT_HOME after tapping mode -> still home with start button
    s_home_start2 = ScriptedScene(
        map_ready=False,
        hits=[
            _hit("异象竞逐", cal.event_home_title_region),
            _hit("开始对局", cal.event_home_actions_region),
        ],
    )
    # Scene 5: CHARACTER_SELECT
    s_char_select = ScriptedScene(
        map_ready=False,
        hits=[
            _hit("选择角色", cal.character_select_title_region),
            TextHit("分解者", 0.96, 0.11, 0.20, 0.10, 0.05),
            TextHit("棉绒绒", 0.96, 0.11, 0.45, 0.10, 0.05),
            _hit("确认", cal.character_confirm_region),
        ],
    )
    s_char_confirm = ScriptedScene(
        map_ready=False,
        hits=[
            _hit("分解者", cal.selected_character_region),
            _hit("选择角色", cal.character_select_title_region),
            _hit("确认", cal.character_confirm_region),
        ],
    )
    # Scene 6: PREP_SHOP round 1 (buy 腐蚀斩击 -> then start battle)
    s_prep_r1_buy = ScriptedScene(
        map_ready=False,
        hits=[
            _hit("6", cal.hud_gold_region),
            _hit("第1回合", cal.hud_round_region),
            _hit("0胜", cal.hud_wins_region),
            _hit("刷新 2", cal.shop_refresh_button_region),
            _hit("开始战斗", cal.shop_start_battle_region),
            TextHit(
                "腐蚀斩击",
                0.95,
                cal.shop_slot_regions[0][0] + 0.05,
                cal.shop_slot_regions[0][1] + 0.05,
                0.08,
                0.03,
            ),
            TextHit(
                "4",
                0.95,
                cal.shop_slot_regions[0][0] + 0.06,
                cal.shop_slot_regions[0][1] + 0.14,
                0.03,
                0.03,
            ),
        ],
    )
    # Note: drag_with_rotate doesn't call game.tap, so we intercept drag advancement via a subclass below.
    s_prep_r1_done = ScriptedScene(
        map_ready=False,
        hits=[
            _hit("2", cal.hud_gold_region),
            _hit("第1回合", cal.hud_round_region),
            _hit("0胜", cal.hud_wins_region),
            _hit("刷新 2", cal.shop_refresh_button_region),
            _hit("开始战斗", cal.shop_start_battle_region),
            TextHit(
                "已售罄",
                0.95,
                cal.shop_slot_regions[0][0] + 0.05,
                cal.shop_slot_regions[0][1] + 0.10,
                0.08,
                0.03,
            ),
        ],
    )
    # Scene 7: IN_BATTLE -> transitions to ROUND_RESULT
    s_battle_1 = ScriptedScene(
        map_ready=False,
        hits=[_hit("自动战斗", cal.battle_hud_region)],
    )
    s_round_result_1 = ScriptedScene(
        map_ready=False,
        hits=[
            _hit("回合胜利", cal.round_result_region),
            _hit("继续", cal.round_result_continue_region),
        ],
    )
    # Scene 8: EXPAND_GRID (paint green expandable cells at (1, 1) and (2, 1))
    expand_img = np.zeros((1080, 1920, 3), dtype=np.uint8)
    gx, gy, gw, gh = cal.backpack_grid_region
    x0, y0, w_px, h_px = int(gx * 1920), int(gy * 1080), int(gw * 1920), int(gh * 1080)
    cw, ch = w_px / 7, h_px / 5
    for er, ec in ((1, 1), (2, 1), (0, 6)):
        cx0, cy0 = int(x0 + ec * cw), int(y0 + er * ch)
        cx1, cy1 = int(x0 + (ec + 1) * cw), int(y0 + (er + 1) * ch)
        expand_img[cy0:cy1, cx0:cx1] = (40, 220, 50)  # vivid green BGR -> expandable

    s_expand = ScriptedScene(
        map_ready=False,
        hits=[
            _hit("扩展背包", cal.expand_grid_title_region),
            _hit("确认扩容", cal.expand_grid_confirm_region),
        ],
        pixels=expand_img,
    )
    # Scene 9: PREP_SHOP round 2 (no gold left -> start battle immediately)
    s_prep_r2 = ScriptedScene(
        map_ready=False,
        hits=[
            _hit("1", cal.hud_gold_region),
            _hit("第2回合", cal.hud_round_region),
            _hit("1胜", cal.hud_wins_region),
            _hit("刷新 2", cal.shop_refresh_button_region),
            _hit("开始战斗", cal.shop_start_battle_region),
        ],
    )
    # Scene 10: MATCH_END
    s_match_end = ScriptedScene(
        map_ready=False,
        hits=[
            _hit("对局结束", cal.match_end_region),
            _hit("返回大厅", cal.match_end_region),
        ],
    )
    # Scene 11: EVENT_HOME (after match complete -> click 活动奖励)
    s_home_after = ScriptedScene(
        map_ready=False,
        hits=[
            _hit("异象竞逐", cal.event_home_title_region),
            _hit("开始对局", cal.event_home_actions_region),
            _hit("活动奖励", cal.event_home_rewards_button_region),
        ],
    )
    # Scene 12: REWARDS (claim once, then empty -> Escape)
    s_rewards_claimable = ScriptedScene(
        map_ready=False,
        hits=[
            _hit("活动奖励", cal.rewards_panel_region),
            _hit("一键领取", cal.rewards_panel_region),
        ],
    )
    s_rewards_done = ScriptedScene(
        map_ready=False,
        hits=[_hit("活动奖励", cal.rewards_panel_region)],
    )
    # Scene 13: EVENT_HOME after closing rewards -> ensure_map -> OVERWORLD
    s_home_exit = ScriptedScene(
        map_ready=False,
        hits=[
            _hit("异象竞逐", cal.event_home_title_region),
            _hit("开始对局", cal.event_home_actions_region),
        ],
    )
    s_overworld_end = ScriptedScene(map_ready=True, hits=[])

    class FullFlowGame(ScriptedGame):
        def __init__(self, scenes):
            super().__init__(scenes)
            self._battle_polls = 0
            orig_up = self.mouse.up

            async def wrapped_up(*, button: str = "left"):
                await orig_up(button=button)
                if button == "left":
                    self._advance()

            self.mouse.up = wrapped_up

        async def frame(self, fresh: bool = False):
            # Advance out of IN_BATTLE on second poll.
            if self.scene is s_battle_1:
                self._battle_polls += 1
                if self._battle_polls >= 2:
                    self._advance()
            return await super().frame(fresh=fresh)

    game = FullFlowGame(
        [
            s_overworld_start,
            s_hub_p1,
            s_hub_p2,
            s_home_start,
            s_home_start2,
            s_char_select,
            s_char_confirm,
            s_prep_r1_buy,
            s_prep_r1_done,
            s_battle_1,
            s_round_result_1,
            s_expand,
            s_expand,
            s_expand,
            s_prep_r2,
            s_match_end,
            s_home_after,
            s_rewards_claimable,
            s_rewards_done,
            s_home_exit,
            s_overworld_end,
        ]
    )

    cfg = AnomalyChessConfig(
        run_mode="fixed_runs",
        mode="regular",
        archetype="decomposer",
        max_matches=1,
        claim_rewards=True,
        allow_paid_refresh=False,
    )
    result = await anomaly_chess(game, cfg, battle_poll_interval=0.0)

    assert result.status == "succeeded"
    assert result.verified is True
    assert result.details["matches"] == 1
    assert result.details["wins"] >= 1
    assert result.details["rounds"] == 2
    assert result.details["stage_reached"] == 2
    assert result.details["bought_items"] == 1
    assert result.details["expansions"] >= 1
    assert result.details["rewards_claimed"] == 0
    assert "anomaly_chess_complete" in game.evidence
    assert ("scroll", 500) in game.actions
    assert ("dismiss_reward",) not in game.actions

    history = result.details["state_history"]
    for expected in (
        "EVENT_HUB",
        "EVENT_HOME",
        "CHARACTER_SELECT",
        "PREP_SHOP",
        "IN_BATTLE",
        "ROUND_RESULT",
        "EXPAND_GRID",
        "MATCH_END",
        "OVERWORLD",
    ):
        assert expected in history


# ---------------------------------------------------------------------------
# 4. Dev Console Inspection Dispatch Tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_dev_console_reload_observe_enter_and_step_actions(monkeypatch):
    import importlib

    cal = CALIBRATION
    reloaded_modules: list[str] = []

    def spy_reload(module):
        reloaded_modules.append(module.__name__)
        return module

    monkeypatch.setattr(importlib, "reload", spy_reload)

    scene = ScriptedScene(
        map_ready=False,
        hits=[
            _hit("9", cal.hud_gold_region),
            _hit("第4回合", cal.hud_round_region),
            _hit("3胜", cal.hud_wins_region),
            _hit("刷新 2", cal.shop_refresh_button_region),
            _hit("开始战斗", cal.shop_start_battle_region),
            TextHit(
                "怀表",
                0.95,
                cal.shop_slot_regions[0][0] + 0.05,
                cal.shop_slot_regions[0][1] + 0.05,
                0.08,
                0.03,
            ),
            TextHit(
                "4",
                0.95,
                cal.shop_slot_regions[0][0] + 0.06,
                cal.shop_slot_regions[0][1] + 0.14,
                0.03,
                0.03,
            ),
        ],
    )
    game = ScriptedGame([scene])

    reloaded = await inspection_dispatch(game, {"name": "reload_anomaly_chess"})
    assert reloaded["reloaded"] is True
    assert reloaded["module"] == "anomaly_chess"
    assert reloaded["calibration_items"] >= 8
    assert reloaded_modules == [
        "cloud_nte.game.modules.anomaly_chess.config",
        "cloud_nte.game.modules.anomaly_chess.blueprints",
        "cloud_nte.game.modules.anomaly_chess.vision",
        "cloud_nte.game.modules.anomaly_chess.strategy",
        "cloud_nte.game.modules.anomaly_chess.controls",
        "cloud_nte.game.modules.anomaly_chess.rewards",
        "cloud_nte.game.modules.anomaly_chess.task",
    ]

    observed = await inspection_dispatch(
        game, {"name": "anomaly_chess_observe", "anomaly_chess": {"archetype": "cotton_fluff"}}
    )
    assert observed["state"] == "PREP_SHOP"
    assert observed["gold"] == 9
    assert observed["round_no"] == 4
    assert observed["wins"] == 3
    assert observed["archetype"] == "cotton_fluff"
    assert observed["target_character"] == "棉绒绒"
    assert observed["shop_slots"][0]["item_name"] == "怀表"
    assert observed["backpack"]["rows"] == 5 and observed["backpack"]["cols"] == 7
    assert observed["warehouse"]["rows"] == 3 and observed["warehouse"]["cols"] == 7

    # Single-step enter from OVERWORLD -> EVENT_HUB -> EVENT_HOME -> CHARACTER_SELECT
    enter_game = ScriptedGame(
        [
            ScriptedScene(map_ready=True, hits=[]),
            ScriptedScene(
                map_ready=False,
                hits=[
                    _hit("限时活动", cal.event_hub_title_region),
                    _hit("异象竞逐", cal.event_hub_sidebar_region),
                ],
            ),
            ScriptedScene(
                map_ready=False,
                hits=[
                    _hit("异象竞逐", cal.event_home_title_region),
                    _hit("开始对局", cal.event_home_actions_region),
                ],
            ),
            ScriptedScene(
                map_ready=False,
                hits=[
                    _hit("选择角色", cal.character_select_title_region),
                    TextHit("分解者", 0.96, 0.11, 0.20, 0.10, 0.05),
                    TextHit("棉绒绒", 0.96, 0.11, 0.45, 0.10, 0.05),
                ],
            ),
        ]
    )
    entered = await inspection_dispatch(enter_game, {"name": "anomaly_chess_enter"})
    assert entered["state"] == "CHARACTER_SELECT"
    assert entered["entered_action"] == "start_match"

    # Single-step prep on an empty shop immediately clicks Start Battle.
    step_game = ScriptedGame(
        [
            ScriptedScene(
                map_ready=False,
                hits=[
                    _hit("1", cal.hud_gold_region),
                    _hit("第2回合", cal.hud_round_region),
                    _hit("1胜", cal.hud_wins_region),
                    _hit("刷新 2", cal.shop_refresh_button_region),
                    _hit("开始战斗", cal.shop_start_battle_region),
                ],
            ),
            ScriptedScene(map_ready=False, hits=[_hit("自动战斗", cal.battle_hud_region)]),
        ]
    )
    stepped = await inspection_dispatch(step_game, {"name": "anomaly_chess_step"})
    assert stepped["state"] == "PREP_SHOP"
    assert stepped["started_battle"] is True


def test_real_result_labels_do_not_mistake_win_counter_for_victory():
    from cloud_nte.game.modules.anomaly_chess.task import round_outcome
    from cloud_nte.game.modules.anomaly_chess.vision import BoardObservation

    cal = CALIBRATION
    hits = [
        _hit("失败", cal.round_result_region),
        _hit("胜利场数", cal.match_end_region),
        _hit("重来机会", cal.match_end_region),
        _hit("下一回合", cal.round_result_continue_region),
    ]
    assert classify_screen(hits) == GameState.ROUND_RESULT
    assert (
        round_outcome(
            BoardObservation(state=GameState.ROUND_RESULT, raw_texts=[h.text for h in hits])
        )
        is False
    )
    hits.pop()
    # Last life lost: reward caption animates in before the two buttons.
    hits.append(_hit("结算奖励", cal.match_end_region))
    assert classify_screen(hits) == GameState.UNKNOWN
    hits.extend([_hit(name, cal.settlement_actions_region) for name in ("挑战赛", "离开")])
    assert classify_screen(hits) == GameState.MATCH_END


@pytest.mark.asyncio
async def test_eighth_win_leaves_regular_match_without_starting_challenge():
    cal = CALIBRATION
    final = ScriptedScene(
        map_ready=False,
        hits=[
            _hit("胜利", cal.round_result_region),
            _hit("结算奖励", cal.match_end_region),
            TextHit("挑战赛", 0.99, 0.396, 0.826, 0.06, 0.04),
            TextHit("离开", 0.99, 0.604, 0.826, 0.06, 0.04),
        ],
    )
    confirm = ScriptedScene(
        map_ready=False,
        hits=[
            _hit("选择离开后会放弃挑战赛资格重新开始，是否离开？", cal.leave_prompt_region),
            TextHit("取消", 0.99, 0.396, 0.659, 0.06, 0.04),
            TextHit("确认", 0.99, 0.604, 0.659, 0.06, 0.04),
        ],
    )
    game = ScriptedGame([final, confirm, ScriptedScene(map_ready=True, hits=[])])
    result = await anomaly_chess(game, AnomalyChessConfig(run_mode="fixed_runs"))
    assert result.details["wins"] == 1 and result.details["matches"] == 1
    assert [a for a in game.actions if a[0] == "tap"] == [
        ("tap", 0.604, 0.826), ("tap", 0.604, 0.659)
    ]


@pytest.mark.asyncio
async def test_hotkey_does_not_open_neighboring_event():
    from cloud_nte.runtime.browser import TaskError

    cal = CALIBRATION
    game = ScriptedGame(
        [
            ScriptedScene(map_ready=False, hits=[_hit("异象竞逐", cal.event_hub_sidebar_region)]),
            ScriptedScene(
                map_ready=False,
                hits=[
                    _hit("活动", cal.event_hub_title_region),
                    _hit("其他活动", cal.event_home_title_region),
                    _hit("前往竞技", cal.event_hub_enter_button_region),
                ],
            ),
        ]
    )
    with pytest.raises(TaskError, match="活动标题"):
        await anomaly_chess(game)
    assert len([a for a in game.actions if a[0] == "tap"]) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("after_click", "expected_retries"),
    [("same", 1), ("stuck", 2), ("other_event", 0), ("other_progress", 0), ("other_button", 0)],
)
async def test_entry_rechecks_the_same_activity_before_retry(monkeypatch, after_click, expected_retries):
    from cloud_nte.game.modules.anomaly_chess import task
    from cloud_nte.runtime.browser import TaskError

    cal = CALIBRATION

    def hub(title="异象竞逐", cards="4,200/4,200", button="前往竞技"):
        return ScriptedScene(
            map_ready=False,
            hits=[
                _hit("活动", cal.event_hub_title_region),
                _hit("异象竞逐", cal.event_hub_sidebar_region),
                _hit(title, cal.event_home_title_region),
                _hit(button, cal.event_hub_enter_button_region),
                _hit(cards, cal.cards_earned_region),
            ],
        )

    scenes = [hub(), hub(), {
        "same": hub(),
        "stuck": hub(),
        "other_event": hub(title="其他活动"),
        "other_progress": hub(cards="2,600/4,200"),
        "other_button": hub(button="继续竞技"),
    }[after_click]]
    if after_click == "same":
        scenes.append(ScriptedScene(False, [_hit("选择角色", cal.character_select_title_region)]))
    game = ScriptedGame(scenes)
    monkeypatch.setattr(task.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(task, "time", SimpleNamespace(monotonic=Mock(side_effect=range(0, 70, 5))))
    config = AnomalyChessConfig(run_mode="fixed_runs")
    if after_click == "same":
        result = await task.find_and_enter_activity(game, config)
        assert result.state == GameState.CHARACTER_SELECT
    else:
        with pytest.raises(TaskError, match="未进入活动界面"):
            await task.find_and_enter_activity(game, config)
    assert game.actions.count(("emit", "retry_entry")) == expected_retries
    assert len([a for a in game.actions if a[0] == "tap"]) == 2 + expected_retries


def test_shop_icon_at_two_stream_sizes_and_unknown_icon():
    import cv2

    from cloud_nte.game.modules.anomaly_chess.vision import _shop_icons

    pixels = np.full((1080, 1920, 3), 170, dtype=np.uint8)
    pixels[200:320, 142:262] = cv2.resize(
        _shop_icons()[0], (120, 120), interpolation=cv2.INTER_NEAREST
    )
    for width, height in [(1920, 1080), (1280, 720)]:
        slots = parse_shop_slots([], cv2.resize(pixels, (width, height)))
        assert slots[0].item_name == "腐蚀斩击"
        assert slots[1].item_name is None


@pytest.mark.asyncio
async def test_resume_uses_continue_not_settle_and_restart():
    from cloud_nte.game.modules.anomaly_chess.task import handle_character_select

    resume = ScriptedScene(
        map_ready=False,
        hits=[
            TextHit("分解者", 0.99, 110 / 960, 102 / 540, 0.06, 0.04),
            TextHit("分解者", 0.99, 864 / 960, 287 / 540, 0.08, 0.05),
            TextHit("结算重开", 0.99, 685 / 960, 509 / 540, 0.08, 0.04),
            TextHit("继续竞技", 0.99, 853 / 960, 509 / 540, 0.08, 0.04),
        ],
    )
    game = ScriptedGame([resume])
    await handle_character_select(game, AnomalyChessConfig())
    assert [a for a in game.actions if a[0] == "tap"][-1] == ("tap", 0.889, 0.943)


@pytest.mark.asyncio
async def test_retry_start_neither_repeats_purchases_nor_counts_a_second_round(monkeypatch):
    from cloud_nte.game.modules.anomaly_chess import task

    prep = ScriptedScene(
        map_ready=False,
        hits=[
            _hit("开始战斗", CALIBRATION.shop_start_battle_region),
            _hit("第6回合", CALIBRATION.hud_round_region),
            _hit("胜4/8", CALIBRATION.hud_wins_region),
        ],
    )
    end = ScriptedScene(
        map_ready=False,
        hits=[
            _hit("胜利", CALIBRATION.round_result_region),
            _hit("结算奖励", CALIBRATION.match_end_region),
            _hit("离开", CALIBRATION.settlement_actions_region),
        ],
    )
    game = ScriptedGame([prep, prep, end, ScriptedScene(map_ready=True, hits=[])])
    monkeypatch.setattr(task.asyncio, "sleep", AsyncMock())
    result = await task.anomaly_chess(game, {"run_mode": "fixed_runs"})
    assert result.details["rounds"] == 1
    assert result.details["wins"] == 5
    assert result.details["bought_items"] == 0
    assert ("emit", "retry_start") in game.actions


@pytest.mark.parametrize("phase", ["purchase", "battle_start", "round_result"])
def test_phase_emits_one_visible_message_with_log_only_fallback(phase):
    from cloud_nte.game.modules.anomaly_chess.task import _emit_phase

    ctx = SimpleNamespace(emit=Mock(), log=Mock())
    game = SimpleNamespace(ctx=ctx)
    message = "第 6 回合购入托盘，剩余 58 金币"
    _emit_phase(game, phase, message, round_no=6)
    ctx.emit.assert_called_once_with({
        "type": "task_phase",
        "message": message,
        "details": {"step": "anomaly_chess", "phase": phase, "round_no": 6},
    })
    ctx.log.assert_not_called()

    del ctx.emit
    _emit_phase(game, phase, message)
    ctx.log.assert_called_once_with(f"[异象竞逐] {message}")


def test_hud_digits_recover_single_digit_and_reject_incomplete_readings():
    from cloud_nte.game.modules.anomaly_chess.vision import read_hud_digits

    pixels = np.zeros((1080, 1920, 3), dtype=np.uint8)
    vision = SimpleNamespace(text_line=Mock(return_value=("7", 0.99)))
    region = CALIBRATION.gold_digits_region
    assert read_hud_digits(vision, pixels, region) is None
    vision.text_line.assert_not_called()
    pixels[153:170, 311:320] = 240
    assert read_hud_digits(vision, pixels, region) == 7
    vision.text_line.return_value = ("7", 0.4)
    assert read_hud_digits(vision, pixels, region) is None
    vision.text_line.return_value = ("x7", 0.99)
    assert read_hud_digits(vision, pixels, region) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("result_state", [GameState.ROUND_RESULT, GameState.MATCH_END])
async def test_battle_fade_cannot_reopen_activities_or_shop_before_settlement(monkeypatch, result_state):
    from cloud_nte.game.modules.anomaly_chess import task
    from cloud_nte.game.modules.anomaly_chess.vision import BoardObservation

    sequence = AsyncMock(side_effect=[
        BoardObservation(state=GameState.PREP_SHOP, round_no=10),
        BoardObservation(state=GameState.UNKNOWN),
        BoardObservation(state=GameState.OVERWORLD),
        BoardObservation(state=GameState.IN_BATTLE),
        BoardObservation(state=result_state),
    ])
    monkeypatch.setattr(task, "observe_board", sequence)
    obs = await task.wait_battle_end(SimpleNamespace(), AnomalyChessConfig(), poll_interval=0)
    assert obs.state == result_state
    assert sequence.await_count == 5


@pytest.mark.parametrize("caption", ["取消匹配", "匹配进行中"])
def test_matchmaking_keeps_the_shop_visible_but_requires_no_more_input(caption):
    cal = CALIBRATION
    hits = [
        _hit("常规赛", cal.event_home_mode_region), _hit("第13回合", cal.hud_round_region),
        _hit("胜3/4", cal.hud_wins_region), _hit("商店", cal.shop_panel_region),
        _hit("刷新", cal.shop_refresh_button_region), _hit(caption, cal.shop_start_battle_region),
    ]
    assert classify_screen(hits) == GameState.IN_BATTLE


@pytest.mark.asyncio
async def test_two_stale_results_advance_once_after_ocr_fade(monkeypatch):
    from cloud_nte.game.modules.anomaly_chess import task
    from cloud_nte.game.modules.anomaly_chess.vision import BoardObservation

    cal = CALIBRATION
    state = GameState.ROUND_RESULT
    frames = [GameState.UNKNOWN, state, state, GameState.PREP_SHOP]
    monkeypatch.setattr(task, "observe_board", AsyncMock(side_effect=[
        BoardObservation(state=value) for value in frames
    ]))
    monkeypatch.setattr(task.asyncio, "sleep", AsyncMock())
    game = SimpleNamespace(
        texts=AsyncMock(return_value=[_hit("下一回合", cal.round_result_continue_region)]),
        tap=AsyncMock(),
    )
    result = await task._after_settlement(game, state, ("下一回合",), cal.round_result_continue_region, cal)
    assert result.state == GameState.PREP_SHOP
    game.tap.assert_awaited_once()


@pytest.mark.asyncio
async def test_read_prep_waits_for_changed_refresh_without_resending(monkeypatch):
    from cloud_nte.game.modules.anomaly_chess import task
    from cloud_nte.game.modules.anomaly_chess.vision import BoardObservation

    frames = AsyncMock(side_effect=[
        BoardObservation(state=GameState.UNKNOWN),
        BoardObservation(state=GameState.PREP_SHOP, gold=62),
        BoardObservation(state=GameState.PREP_SHOP, gold=58),
    ])
    monkeypatch.setattr(task, "observe_board", frames)
    monkeypatch.setattr(task.asyncio, "sleep", AsyncMock())
    game = SimpleNamespace(tap=AsyncMock())
    result = await task._read_prep(game, CALIBRATION, changed=lambda obs: obs.gold != 62)
    assert result.gold == 58 and frames.await_count == 3
    game.tap.assert_not_awaited()


@pytest.mark.asyncio
async def test_rotation_button_can_appear_after_initial_miss(monkeypatch):
    from cloud_nte.game.modules.anomaly_chess import controls

    monkeypatch.setattr(controls.asyncio, "sleep", AsyncMock())
    game = _make_drag_game(RecordingMouse())
    game.find.side_effect = [None, TextHit("旋转", 0.97, 0.6, 0.45, 0.06, 0.03)]
    await drag_with_rotate(
        game, (0.1, 0.2), (0.5, 0.6), rotate_mode="click_rotate_button", rotate_times=1,
    )
    assert game.find.await_count == 2
    assert [c.args for c in game.tap.await_args_list] == [(0.5, 0.6), (0.6, 0.45)]
