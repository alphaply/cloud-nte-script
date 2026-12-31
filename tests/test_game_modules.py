from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import numpy as np
import pytest

from cloud_nte.game.common.parsing import integer_amount
from cloud_nte.game.common.results import complete
from cloud_nte.game.common.visual import GameFrame, TextHit, VisualGame, load_template
from cloud_nte.game.modules.stamina.budget import StaminaLedger
from cloud_nte.game.modules.stamina.cultivation import parse_fraction, source_target
from cloud_nte.game.runner import execute_steps
from cloud_nte.planning.routine import CombatConfig, RoutineConfig
from cloud_nte.runtime.browser import TaskError


@pytest.mark.parametrize(
    "text,expected",
    [
        ("1,370", 1370),
        ("1.370", 1370),
        ("0", 0),
        ("1,000,001", 1000001),
        ("12.5", None),
        ("+2685.39/小时", None),
        ("00:28:42", None),
        ("领取40", None),
        ("-1", None),
    ],
)
def test_integer_amount_never_parses_rates_or_timer(text, expected):
    assert integer_amount(text) == expected


def test_cultivation_source_excludes_boxes_and_resolves_actual_guide_variant():
    assert source_target("异象巡礼材料自选箱II", "异能材料") is None
    boss = source_target("异象巡礼「贵腐巢母」", "异能材料")
    assert boss.category == "weekly" and boss.target_name == "贵腐巢母" and boss.runs == 1
    ordinary = source_target("胡迪尼的诡计舞台·小心鸽子", "异能升级材料")
    assert ordinary.category == "ability" and ordinary.target_name == "小心鸽子"
    assert source_target("猎人交易所", "异能升级材料") is None
    assert parse_fraction("０／８") == (0, 8)
    assert parse_fraction("0/8今日") is None


async def test_frame_roi_reuse_and_coordinates_return_to_full_video():
    calls = []

    def text(frame, roi):
        calls.append(roi)
        return {
            "texts": ["目标"],
            "scores": [0.99],
            "latency_ms": 12,
            "boxes": [[[10, 20], [30, 20], [30, 40], [10, 40]]],
        }

    game = object.__new__(VisualGame)
    frame = GameFrame(np.zeros((1080, 1920, 3), np.uint8), b"", 1920, 1080, 0)
    game.frame = AsyncMock(return_value=frame)
    game.vision = SimpleNamespace(text=text)
    game.ctx = SimpleNamespace(emit=lambda event: None)
    game.browser = SimpleNamespace(frames=SimpleNamespace(last_latency_ms=5))
    hit = (await game.texts((0.25, 0.5, 0.5, 0.25)))[0]
    assert hit.x == pytest.approx(500 / 1920) and hit.y == pytest.approx(570 / 1080)
    await game.texts((0.25, 0.5, 0.5, 0.25))
    assert len(calls) == 1


@pytest.mark.parametrize(("width", "height"), [(1920, 1080), (1280, 720)])
async def test_phone_row_centers_are_absolute_and_from_one_capture(width, height):
    from cloud_nte.game.modules.gifts import gifts

    game = object.__new__(VisualGame)
    frame = GameFrame(np.zeros((height, width, 3), np.uint8), b"", width, height, 0)
    game.frame = AsyncMock(return_value=frame)
    game.ctx = SimpleNamespace(emit=Mock())
    game.browser = SimpleNamespace(frames=SimpleNamespace(last_latency_ms=1))

    def read(_, roi):
        x, y, w, h = roi
        assert (w, h) == (int(width * .24), int(height * .05))
        return {"texts": ["集市", "霸遇", "编队"], "scores": [.84, .78, .92], "latency_ms": 1,
                "boxes": [[(width * cx - x + dx, height * .771 - y + dy)
                           for dx, dy in [(-7, -4), (7, -4), (7, 4), (-7, 4)]]
                          for cx in [.75, .813, .88]]}

    game.vision = SimpleNamespace(text=read)
    entry = await gifts.wait_phone_entry(game)
    assert (entry.x, entry.y) == pytest.approx((.813, .771))
    game.frame.assert_awaited_once_with(fresh=True)


@pytest.mark.parametrize("name", ["map_phone", "minimap_bookshop"])
async def test_fountain_route_can_reject_two_matching_landmarks(name):
    template = load_template(Path("src/cloud_nte/game/assets") / f"{name}.png")
    h, w = template.shape[:2]
    pixels = np.zeros((1080, 1920, 3), np.uint8)
    for x in (100, 180):
        pixels[120:120+h, x:x+w] = template
    game = object.__new__(VisualGame)
    game.frame = AsyncMock(return_value=GameFrame(pixels, b"", 1920, 1080, 0))
    assert len(await game.markers(name, (.02, .02, .12, .20))) == 2


@pytest.mark.parametrize("side,positions,expected", [
    ("top", [142], 1), ("bottom", [142], 1), ("top", [70], 0), ("bottom", [142, 190], 0),
])
async def test_bookshop_half_only_matches_a_unique_icon_at_player_arrow(side, positions, expected):
    template = load_template(Path("src/cloud_nte/game/assets/minimap_bookshop.png"))
    h, w = template.shape[:2]
    top, bottom = (0, h // 2) if side == "top" else (h // 2, h)
    pixels = np.zeros((1080, 1920, 3), np.uint8)
    for x in positions:
        pixels[130 + top:130 + bottom, x:x + w] = template[top:bottom]
    game = object.__new__(VisualGame)
    game.frame = AsyncMock(return_value=GameFrame(pixels, b"", 1920, 1080, 0))
    assert len(await game.markers("minimap_bookshop", (.02, .02, .12, .20))) == expected


async def test_self_captured_indicators_scale_with_viewport():
    import cv2

    asset = load_template(Path("src/cloud_nte/game/assets/activity_claimed.png"))
    small = cv2.resize(asset, None, fx=2 / 3, fy=2 / 3, interpolation=cv2.INTER_AREA)
    pixels = np.zeros((720, 1280, 3), np.uint8)
    h, w = small.shape[:2]
    pixels[150 : 150 + h, 400 : 400 + w] = small
    game = object.__new__(VisualGame)
    game.frame = AsyncMock(return_value=GameFrame(pixels, b"", 1280, 720, 0))
    hits = await game.markers("activity_claimed", (0.2, 0.1, 0.5, 0.5))
    assert len(hits) == 1 and hits[0].score > 0.98
    assert not await game.markers("bp_claimed", (0.2, 0.1, 0.5, 0.5))


@pytest.mark.parametrize("scale", [1, 2 / 3])
@pytest.mark.parametrize("variant", ["portrait", "duplicate", "white"])
async def test_fountain_occlusion_requires_unique_gold_glyph(scale, variant):
    import cv2

    asset = load_template(Path("src/cloud_nte/game/assets/minimap_fountain.png"))
    asset = cv2.resize(asset, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    h, w = asset.shape[:2]
    asset[:, : round(w * 12 / 22)] = (160, 80, 180)
    if variant == "white":
        asset = cv2.cvtColor(cv2.cvtColor(asset, cv2.COLOR_BGR2GRAY), cv2.COLOR_GRAY2BGR)
    width, height = round(1920 * scale), round(1080 * scale)
    pixels = np.zeros((height, width, 3), np.uint8)
    pixels[100 : 100 + h, 100 : 100 + w] = asset
    if variant == "duplicate":
        pixels[160 : 160 + h, 100 : 100 + w] = asset
    game = object.__new__(VisualGame)
    game.frame = AsyncMock(return_value=GameFrame(pixels, b"", width, height, 0))
    hits = await game.markers("minimap_fountain", (0, 0, 0.3, 0.3))
    if variant == "portrait":
        assert len(hits) == 1
        assert hits[0].x * width == pytest.approx(100 + w / 2)
        assert hits[0].y * height == pytest.approx(100 + h / 2)
    else:
        assert not hits


@pytest.mark.parametrize("scale", [1, 2 / 3])
@pytest.mark.parametrize("variant", ["rim", "interior", "white", "duplicate"])
async def test_fountain_rim_fragment_requires_unique_gold_at_the_rim(scale, variant):
    import cv2

    asset = load_template(Path("src/cloud_nte/game/assets/minimap_fountain.png"))
    asset = cv2.resize(asset, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    h, w = asset.shape[:2]
    partial = np.zeros_like(asset)
    offset, bottom = round(w * 12 / 22), round(h * 12 / 23)
    partial[:bottom, offset:] = asset[:bottom, offset:]
    if variant == "white":
        partial = cv2.cvtColor(cv2.cvtColor(partial, cv2.COLOR_BGR2GRAY), cv2.COLOR_GRAY2BGR)
    width, height = round(1920 * scale), round(1080 * scale)
    pixels = np.zeros((height, width, 3), np.uint8)
    centers = [(156, 139)] if variant == "interior" else [(100, 223.5)]
    if variant == "duplicate":
        centers.append((220, 220))
    for cx, cy in centers:
        left, top = round(cx * scale - w / 2), round(cy * scale - h / 2)
        pixels[top : top + h, left : left + w] = partial
    game = object.__new__(VisualGame)
    game.frame = AsyncMock(return_value=GameFrame(pixels, b"", width, height, 0))
    hits = await game.markers("minimap_fountain", (0, 0, 0.3, 0.3))
    assert len(hits) == (1 if variant == "rim" else 0)
    if hits:
        assert hits[0].x * 1920 == pytest.approx(100, abs=1)
        assert hits[0].y * 1080 == pytest.approx(223.5, abs=1)


@pytest.mark.parametrize("variant", ["rim", "interior", "white", "duplicate"])
async def test_live_clipped_fountain_retains_sparse_gold_foreground(variant):
    import cv2

    # Only the 22x23 glyph crop from a 1920x1080 cloud frame is retained.
    # Rim clipping leaves 16/120 gold pixels in its top-right fragment.
    asset = load_template(Path(__file__).parent / "fixtures" / "fountain_rim.png")
    if variant == "white":
        asset = cv2.cvtColor(cv2.cvtColor(asset, cv2.COLOR_BGR2GRAY), cv2.COLOR_GRAY2BGR)
    h, w = asset.shape[:2]
    pixels = np.zeros((1080, 1920, 3), np.uint8)
    origins = [(145, 128)] if variant == "interior" else [(79, 208)]
    if variant == "duplicate":
        origins.append((209, 208))
    for x, y in origins:
        pixels[y : y + h, x : x + w] = asset
    game = object.__new__(VisualGame)
    game.frame = AsyncMock(return_value=GameFrame(pixels, b"", 1920, 1080, 0))
    hits = await game.markers("minimap_fountain", (0.022, 0.025, 0.112, 0.205))
    assert len(hits) == (1 if variant == "rim" else 0)
    if hits:
        assert (hits[0].x * 1920, hits[0].y * 1080) == pytest.approx((90, 219.5))


@pytest.mark.parametrize(
    "error,continue_expected",
    [
        (TaskError("mail_claim_unconfirmed", "没有确认奖励"), True),
        (TaskError("video_stalled", "视频停滞"), False),
        (TaskError("video_layout_unstable", "视口无法确认"), False),
        (TaskError("login_required", "需要登录", "waiting_login"), False),
    ],
)
async def test_step_failure_isolation_does_not_swallow_login_or_stream_errors(
    monkeypatch, error, continue_expected
):
    from cloud_nte.game.modules.daily import daily

    first, second = AsyncMock(side_effect=error), AsyncMock(return_value=complete("已收菜"))
    monkeypatch.setattr(daily, "mail", first)
    monkeypatch.setattr(daily, "coffee", second)
    events = []
    game = SimpleNamespace(
        ctx=SimpleNamespace(log=lambda message: None, emit=events.append),
        capture_evidence=AsyncMock(),
        ensure_map=AsyncMock(),
        browser=SimpleNamespace(input=SimpleNamespace(release=AsyncMock())),
    )
    if continue_expected:
        result = await execute_steps(game, RoutineConfig(), ["mail", "coffee"])
        assert result["status"] == "failed" and len(result["steps"]) == 2
        second.assert_awaited_once()
        assert events[-1]["details"]["verified"]
    else:
        with pytest.raises(TaskError):
            await execute_steps(game, RoutineConfig(), ["mail", "coffee"])
        second.assert_not_called()


def test_stamina_budget_requires_reward_and_debit_and_preserves_reserve():
    ledger = StaminaLedger(limit=80, reserve=20)
    assert ledger.affordable(100, 40)
    assert not ledger.affordable(59, 40)
    for after, seen in [(100, True), (20, True), (60, False)]:
        with pytest.raises(TaskError):
            ledger.confirm(100, after, 40, reward_seen=seen)
        assert ledger.spent == 0 and ledger.claims == 0
    ledger.confirm(100, 68, 40, reward_seen=True)
    ledger.confirm(68, 28, 40, reward_seen=True)
    assert ledger.spent == 80 and ledger.claims == 2
    assert not ledger.affordable(200, 40)


async def test_combat_counter_requires_label_and_exact_counter():
    from cloud_nte.game.combat.combat import encounter_progress

    raw = {"texts": ["3/6"], "scores": [0.95], "boxes": [[[0, 0], [20, 0], [20, 20], [0, 20]]]}
    game = SimpleNamespace(
        vision=SimpleNamespace(text=Mock(return_value=raw)),
        frame=AsyncMock(return_value=SimpleNamespace(pixels=np.zeros((1080, 1920, 3), np.uint8))),
    )
    assert await encounter_progress(game) is None
    raw["texts"].insert(0, "剩余敌人数")
    raw["scores"].insert(0, 0.99)
    raw["boxes"].insert(0, [[0, 0], [140, 0], [140, 30], [0, 30]])
    assert await encounter_progress(game) == (3, 6)
    raw["texts"][1] = "3/6-"
    assert await encounter_progress(game) is None


async def test_unknown_initial_counter_never_moves_or_attacks(monkeypatch):
    from cloud_nte.game.combat import combat

    monkeypatch.setattr(combat.asyncio, "sleep", AsyncMock())
    engage = AsyncMock()
    monkeypatch.setattr(combat, "engage_visible_enemy", engage)
    control = SimpleNamespace(hold=AsyncMock(), release=AsyncMock())
    game = SimpleNamespace(
        vision=SimpleNamespace(text=Mock(return_value={"texts": [], "scores": [], "boxes": []})),
        frame=AsyncMock(return_value=SimpleNamespace(pixels=np.zeros((1080, 1920, 3), np.uint8))),
        browser=SimpleNamespace(input=control),
    )
    with pytest.raises(TaskError) as error:
        await combat.fight(game, CombatConfig(mode="sequence"))
    assert error.value.code == "combat_not_confirmed"
    engage.assert_not_awaited()
    control.hold.assert_not_awaited()


async def test_full_counter_is_not_a_victory_confirmation(monkeypatch):
    from cloud_nte.game.combat import combat

    monkeypatch.setattr(combat, "encounter_progress", AsyncMock(return_value=(6, 6)))
    tick = iter(range(0, 1000, 4))
    monkeypatch.setattr(combat, "time", SimpleNamespace(monotonic=lambda: next(tick)))
    monkeypatch.setattr(combat, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    input_control = SimpleNamespace(hold=AsyncMock(), release=AsyncMock())
    game = SimpleNamespace(
        browser=SimpleNamespace(input=input_control), find=AsyncMock(return_value=None)
    )
    with pytest.raises(TaskError, match="未确认胜利"):
        await combat.fight(game, CombatConfig(mode="sequence"))
    input_control.hold.assert_not_called()
    input_control.release.assert_awaited_once()


async def test_cancelling_combat_releases_all_inputs(monkeypatch):
    import asyncio

    from cloud_nte.game.combat import combat

    monkeypatch.setattr(combat, "encounter_progress", AsyncMock(return_value=(3, 6)))
    control = SimpleNamespace(hold=AsyncMock(), release=AsyncMock())
    game = SimpleNamespace(
        browser=SimpleNamespace(input=control),
        find=AsyncMock(side_effect=asyncio.CancelledError),
    )
    with pytest.raises(asyncio.CancelledError):
        await combat.fight(game, CombatConfig(mode="sequence"))
    control.release.assert_awaited_once()


@pytest.mark.parametrize(
    "text,value",
    [
        ("本周领取奖励次数：０／３", 0),
        ("本周领取奖励次数：3/3", 3),
        ("本周领取奖励次数：4/3", None),
        ("本周领取奖励次数：0/3 1/3", None),
        ("获得道具 0/3", None),
        ("本周领取奖励次数：-1/3", None),
    ],
)
def test_weekly_allowance_includes_a_valid_zero(text, value):
    from cloud_nte.game.modules.stamina.weekly import parse_allowance

    assert parse_allowance(text) == value


async def test_completed_cultivation_never_falls_back_to_default_farming(monkeypatch):
    from cloud_nte.game.modules.stamina import farming
    from cloud_nte.game.modules.stamina.cultivation import CultivationRead

    monkeypatch.setattr(
        farming, "read_cultivation", AsyncMock(return_value=CultivationRead("configured"))
    )
    run = AsyncMock()
    monkeypatch.setattr(farming, "domain_round", run)
    config = RoutineConfig.model_validate({"default_targets": [{"category": "coins", "runs": 5}]})
    result = await farming.stamina(SimpleNamespace(), config)
    assert result.status == "skipped" and result.details["plan"]["source"] == "cultivation"
    run.assert_not_awaited()


async def test_claim_requires_matching_cost_before_click_and_confirmed_debit_after(monkeypatch):
    from cloud_nte.game.modules.stamina import farming

    monkeypatch.setattr(farming, "approach_treasure", AsyncMock())
    monkeypatch.setattr(farming, "open_reward_panel", AsyncMock())
    monkeypatch.setattr(farming, "read_stamina", AsyncMock(return_value=(77, 360)))
    game = SimpleNamespace(
        press=AsyncMock(),
        wait_text=AsyncMock(),
        tap=AsyncMock(),
        frame=AsyncMock(return_value=SimpleNamespace(captured_at=1)),
        find=AsyncMock(return_value=TextHit("领取", .99, .4, .65, .1, .04)),
        texts=AsyncMock(return_value=[TextHit("80", 0.99, 0.3, 0.65, 0.02, 0.03)]),
        click_text=AsyncMock(),
        capture_evidence=AsyncMock(),
        wait_map=AsyncMock(),
        ctx=SimpleNamespace(emit=lambda event: None),
    )
    ledger = StaminaLedger(80, 20)
    info = {"stamina": 116, "reward_cost": 40, "target_name": "小心鸽子"}
    with pytest.raises(TaskError, match="消耗未与副本信息一致"):
        await farming.claim_domain(game, info, ledger)
    game.tap.assert_not_awaited()
    game.texts.return_value = [TextHit("40", 0.99, 0.3, 0.65, 0.02, 0.03)]
    result = await farming.claim_domain(game, info, ledger)
    assert result["reward_verified"] and ledger.spent == 40 and ledger.claims == 1
    game.tap.assert_awaited_once_with(.4, .65, settle=.5)


def test_daily_and_weekly_steps_share_one_run_budget():
    from cloud_nte.game.modules.stamina.budget import run_ledger

    game, config = SimpleNamespace(), RoutineConfig(stamina_budget=80)
    first = run_ledger(game, config)
    first.confirm(100, 60, 40, reward_seen=True)
    second = run_ledger(game, config)
    assert second is first and not second.affordable(100, 60)


async def test_weekly_exit_can_return_to_world_without_a_confirmation_dialog():
    from cloud_nte.game.modules.stamina import farming

    game = SimpleNamespace(
        find=AsyncMock(side_effect=[True, None]), map_ready=AsyncMock(return_value=False),
        press=AsyncMock(), wait_map=AsyncMock(), click_text=AsyncMock(),
        texts=AsyncMock(return_value=[]),
    )
    await farming.abandon_domain(game)
    game.press.assert_awaited_once_with("Escape")
    game.wait_map.assert_awaited_once()
    assert game.wait_map.await_args.kwargs["exit_dialog"].clicks == 0
    game.click_text.assert_not_awaited()


@pytest.mark.parametrize("missing_balance", [True, False])
async def test_claim_survives_failure_to_exit_the_completed_domain(monkeypatch, missing_balance):
    from cloud_nte.game.modules.stamina import farming
    from cloud_nte.planning.routine import FarmTarget

    info = {"stamina": 80, "reward_cost": 40, "target_name": "小心鸽子"}
    monkeypatch.setattr(farming, "goto_domain", AsyncMock(return_value=info))
    monkeypatch.setattr(farming, "enter_domain", AsyncMock())
    monkeypatch.setattr(farming, "fight", AsyncMock(return_value={"cleared": True}))
    monkeypatch.setattr(farming, "approach_treasure", AsyncMock())
    monkeypatch.setattr(farming, "open_reward_panel", AsyncMock())
    balance = AsyncMock(return_value=(40, 360))
    if missing_balance:
        balance.side_effect = TaskError("stamina_unreadable", "miss")
    monkeypatch.setattr(farming, "read_stamina", balance)
    monkeypatch.setattr(
        farming, "abandon_domain", AsyncMock(side_effect=TaskError("map_not_ready", "退出未确认"))
    )
    game = SimpleNamespace(
        press=AsyncMock(),
        wait_text=AsyncMock(),
        tap=AsyncMock(),
        frame=AsyncMock(return_value=SimpleNamespace(captured_at=1)),
        find=AsyncMock(return_value=TextHit("领取", .99, .4, .65, .1, .04)),
        texts=AsyncMock(return_value=[TextHit("40", 0.99, 0.3, 0.65, 0.02, 0.03)]),
        click_text=AsyncMock(),
        capture_evidence=AsyncMock(),
        wait_map=AsyncMock(side_effect=TaskError("map_not_ready", "退出未确认")),
        ctx=SimpleNamespace(log=lambda message: None, emit=lambda event: None),
    )
    ledger = StaminaLedger(80, 0)
    with pytest.raises(TaskError) as failure:
        await farming.domain_round(
            game, FarmTarget(category="coins", target_name="硬币记"), RoutineConfig(combat={"mode": "sequence"}), ledger
        )
    assert failure.value.code == "domain_exit_unconfirmed"
    assert game.ctx.pending_reward is None
    game.tap.assert_awaited_once()
    assert failure.value.details["confirmed_claim"]["after"] == 40
    assert ledger.spent == 40 and len(ledger.receipts) == 1


@pytest.mark.parametrize("kind,cost", [("stamina", 40), ("weekly", 60)])
async def test_confirmed_claim_is_reported_before_a_failing_screenshot(monkeypatch, kind, cost):
    from cloud_nte.game.common import navigation
    from cloud_nte.game.modules.stamina import farming, weekly
    from cloud_nte.game.modules.stamina import reward_navigation as targets
    from cloud_nte.planning.routine import FarmTarget

    emitted = []
    info = {"stamina": 100, "reward_cost": cost, "target_name": "测试副本", "arena_name": "入口"}
    game = SimpleNamespace(
        press=AsyncMock(),
        wait_text=AsyncMock(),
        tap=AsyncMock(),
        frame=AsyncMock(return_value=SimpleNamespace(captured_at=1)),
        find=AsyncMock(return_value=TextHit("领取", .99, .4, .65, .1, .04)),
        texts=AsyncMock(return_value=[TextHit(str(cost), 0.99, 0.3, 0.65, 0.02, 0.03)]),
        click_text=AsyncMock(),
        capture_evidence=AsyncMock(side_effect=OSError("artifact disk unavailable")),
        wait_map=AsyncMock(),
        ctx=SimpleNamespace(log=lambda message: None, emit=emitted.append),
    )
    ledger = StaminaLedger(200, 0)
    monkeypatch.setattr(farming, "approach_treasure", AsyncMock())
    monkeypatch.setattr(farming, "open_reward_panel", AsyncMock())
    monkeypatch.setattr(farming, "read_stamina", AsyncMock(return_value=(100 - cost, 360)))
    monkeypatch.setattr(navigation, "goto_domain", AsyncMock(return_value=info))
    monkeypatch.setattr(navigation, "approach_interaction", AsyncMock())
    monkeypatch.setattr(navigation, "read_stamina", AsyncMock(return_value=(100 - cost, 360)))
    monkeypatch.setattr(targets, "approach_treasure", AsyncMock())
    monkeypatch.setattr(targets, "open_reward_panel", AsyncMock())
    monkeypatch.setattr("cloud_nte.game.modules.stamina.weekly_reward.approach_weekly_reward", AsyncMock())
    monkeypatch.setattr(weekly, "enter_and_fight_weekly", AsyncMock(return_value={"cleared": True}))
    monkeypatch.setattr(weekly, "read_allowance", AsyncMock(return_value=2))
    with pytest.raises(OSError, match="artifact disk unavailable"):
        if kind == "stamina":
            await farming.claim_domain(game, info, ledger)
        else:
            monkeypatch.setattr("cloud_nte.game.modules.stamina.catalog.production_target", lambda _: True)
            await weekly.weekly_round(game, FarmTarget(category="weekly", target_name="贵腐巢母"), RoutineConfig(), ledger, 3)
    business = [event for event in emitted if event["type"] == "step_result"]
    assert len(business) == 1
    receipt = business[0]["details"]
    assert receipt["step"] == f"{kind}_claim" and receipt["verified"]
    assert receipt["details"]["reward_verified"] and receipt["details"]["cost"] == cost
    assert ledger.spent == cost and len(ledger.receipts) == 1
    observation, = [e["details"] for e in emitted if e["type"] == "account_observation"]
    assert observation["resource"] == "stamina" and observation["value"] == 100 - cost
    assert observation["capacity"] == 360 and observation["source"] == "stamina_claim_deducted"
    game.press.assert_not_awaited()
    game.tap.assert_awaited_once_with(.4, .65, settle=.5)


async def test_weekly_zero_allowance_never_enters_challenge(monkeypatch):
    from cloud_nte.game.modules.stamina import weekly

    monkeypatch.setattr(weekly, "read_allowance", AsyncMock(return_value=0))
    challenge = AsyncMock()
    monkeypatch.setattr(weekly, "weekly_round", challenge)
    config = RoutineConfig.model_validate(
        {"prefer_game_cultivation": False, "weekly": {"targets": ["贵腐巢母"]}}
    )
    result = await weekly.weekly(SimpleNamespace(), config)
    assert result.status == "skipped" and result.verified and result.details["remaining"] == 0
    challenge.assert_not_awaited()


@pytest.mark.parametrize(
    "text,value",
    [
        ("剩余「绒绒棉花」领取次数：0/7", 0),
        ("剩余「绒绒棉花」领取次数：7/7", 7),
        ("剩余「绒绒棉花」领取次数：8/7", None),
        ("剩余「绒绒棉花」领取次数：0/7 1/7", None),
        ("已激活7/7", None),
    ],
)
def test_cotton_allowance_only_accepts_named_unambiguous_counter(text, value):
    from cloud_nte.game.modules.daily.house import cotton_allowance

    assert cotton_allowance(text) == value


def test_pass_low_confidence_one_requires_neighbors_and_clipped_digits_are_ignored():
    from cloud_nte.game.modules.daily.pass_rewards import reward_columns

    one = TextHit("1", 0.596, 0.357, 0.275, 0.01, 0.04)
    two = TextHit("2", 0.99, 0.462, 0.275, 0.02, 0.04)
    three = TextHit("3", 0.99, 0.567, 0.275, 0.02, 0.04)
    clipped = TextHit("3", 0.99, 0.832, 0.275, 0.014, 0.04)
    assert reward_columns([one, clipped]) == []
    assert reward_columns([one, two, three, clipped]) == [(1, 0.357), (2, 0.462), (3, 0.567)]


@pytest.mark.parametrize("claim_all_visible", [True, False])
async def test_empty_cotton_still_enters_house_and_tries_claim_all(monkeypatch, claim_all_visible):
    from cloud_nte.game.combat import automatic_combat
    from cloud_nte.game.modules.daily import house

    prepare = AsyncMock()
    monkeypatch.setattr(automatic_combat, "prepare", prepare)
    monkeypatch.setattr(
        house, "cotton_house", AsyncMock(return_value={"house": "维纳公寓", "remaining": 0})
    )
    game = SimpleNamespace(
        ctx=Mock(),
        click_text=AsyncMock(),
        wait_map=AsyncMock(),
        markers=AsyncMock(return_value=[TextHit("house_furniture", 0.99, 0.46, 0.05, 0.02, 0.02)]),
        browser=SimpleNamespace(input=SimpleNamespace(key_down=AsyncMock(), key_up=AsyncMock())),
        tap=AsyncMock(),
        wait_text=AsyncMock(),
        find=AsyncMock(
            return_value=TextHit("一键领取", 0.99, 0.85, 0.88, 0.08, 0.04)
            if claim_all_visible
            else None
        ),
        capture_evidence=AsyncMock(),
        dismiss_reward=AsyncMock(),
    )
    result = await house.furniture(game)
    prepare.assert_awaited_once()
    assert prepare.await_args.args[0] is game and prepare.await_args.kwargs["force"]
    clicked = [c.args[0] for c in game.click_text.await_args_list]
    assert clicked == ["传送", "赋能总览"]
    if claim_all_visible:
        assert result.status == "succeeded" and result.details["claimed_all"] is True
        game.dismiss_reward.assert_awaited_once()
        game.capture_evidence.assert_awaited_once_with("furniture_reward")
    else:
        assert result.status == "skipped" and result.verified
        game.dismiss_reward.assert_not_awaited()
        game.capture_evidence.assert_awaited_once_with("furniture_empty")


async def test_reward_popup_uses_observed_blank_area_close_prompt():
    game = object.__new__(VisualGame)
    game.ctx = SimpleNamespace(log=Mock())
    game.find = AsyncMock(
        side_effect=[
            TextHit("获得物品", 0.99, 0.5, 0.43, 0.08, 0.03),
            TextHit("点击空白区域关闭", 0.99, 0.5, 0.89, 0.1, 0.03),
            None,
            None,
        ]
    )
    game.tap, game.press = AsyncMock(), AsyncMock()
    assert await game.dismiss_reward()
    game.tap.assert_awaited_once_with(.36, pytest.approx(.83), settle=.45)
    game.press.assert_not_awaited()
    assert all(call.kwargs["fresh"] for call in game.find.await_args_list[-2:])


async def test_closed_reward_is_not_retried_on_underlying_item_preview(monkeypatch):
    from cloud_nte.game.common.visual import REWARD_TITLE_REGION

    game = object.__new__(VisualGame)
    game.ctx = SimpleNamespace(log=Mock())
    game.tap, game.press = AsyncMock(), AsyncMock()
    monkeypatch.setattr("cloud_nte.game.common.visual.asyncio.sleep", AsyncMock())

    async def texts(region, *, fresh=False):
        if region == REWARD_TITLE_REGION:
            title = "可获得物品预览" if game.tap.await_count else "获得物品"
            return [TextHit(title, .99, .50, .43, .05, .02)]
        return [TextHit("点击空白区域关闭", .99, .5, .89, .12, .03)]

    game.texts = texts
    assert await game.dismiss_reward()
    game.tap.assert_awaited_once()
    game.press.assert_not_awaited()


@pytest.mark.parametrize(
    "owned,claim,expected", [(False, True, False), (True, False, False), (True, True, True)]
)
@pytest.mark.parametrize("title_y", [0.13, 0.222])
async def test_daily_pass_requires_specific_title_and_claim_hint(owned, claim, expected, title_y):
    game = object.__new__(VisualGame)
    title = TextHit("异晶开采凭证", 0.99, 0.5, title_y, 0.1, 0.03)
    hint = TextHit("点击领取今日奖励", 0.99, 0.5, 0.9, 0.1, 0.03)
    game.find = AsyncMock(
        side_effect=[None, title if owned else None, hint if claim else None, None]
    )
    game.tap = AsyncMock()
    game.ctx = SimpleNamespace(log=lambda message: None)
    assert await game.dismiss_reward() == expected
    assert game.tap.await_count == int(expected)
    _, top, _, height = game.find.await_args_list[1].args[1]
    assert top <= title_y - .015 and top + height >= title_y + .015


async def test_mining_pass_does_not_keep_clicking_when_confirmation_is_stuck(monkeypatch):
    game = object.__new__(VisualGame)
    title = TextHit("异晶开采凭证", 0.99, 0.5, 0.13, 0.1, 0.03)
    hint = TextHit("点击领取今日奖励", 0.99, 0.5, 0.9, 0.1, 0.03)
    game.find = AsyncMock(side_effect=lambda text, *a, **k: title if text == title.text else hint)
    game.tap = AsyncMock()
    game.ctx = SimpleNamespace(log=lambda message: None)
    monkeypatch.setattr("cloud_nte.game.common.visual.asyncio.sleep", AsyncMock())
    with pytest.raises(TaskError) as exc:
        await game.dismiss_mining_pass()
    assert exc.value.code == "mining_pass_not_closed"
    assert game.tap.await_count == 2


@pytest.mark.parametrize("stuck", [False, True])
async def test_reward_close_is_bounded_and_never_clicks_after_overlay_disappears(stuck, monkeypatch):
    game = object.__new__(VisualGame)
    game.ctx = SimpleNamespace(log=Mock())
    reward = TextHit("获得物品", 0.99, 0.5, 0.43, 0.08, 0.03)
    close_hint = TextHit("点击空白区域关闭", 0.99, 0.5, 0.89, 0.1, 0.03)
    post_click = iter([None, reward, reward, None, None])

    async def find(labels, region, *, fresh=False, contains=False):
        if labels == close_hint.text:
            return close_hint
        if isinstance(labels, list):
            return reward
        assert fresh and labels == reward.text
        return reward if stuck else next(post_click)

    game.find = find
    game.tap, game.press = AsyncMock(), AsyncMock()
    monkeypatch.setattr("cloud_nte.game.common.visual.asyncio.sleep", AsyncMock())
    if stuck:
        with pytest.raises(TaskError, match="奖励弹窗仍未关闭") as exc:
            await game.dismiss_reward()
        assert exc.value.details["close_actions"] == ["点击左下空白处", "按 Escape", "点击右下空白处"]
        assert [call.args[0] for call in game.tap.await_args_list] == [.36, .64]
    else:
        assert await game.dismiss_reward()
        game.tap.assert_awaited_once()
    game.press.assert_awaited_once_with("Escape", settle=.45)


@pytest.mark.parametrize("heading,footer,clicks", [
    ("获得物品", "点击空白区域关闭", 1),
    ("获得物品", "", 0),
    ("确认购买", "点击空白区域关闭", 0),
    ("可获得物品预览", "点击空白区域关闭", 0),
    ("异晶开采凭证", "点击领取今日奖励", 0),
])
async def test_wait_map_only_dismisses_a_reward_with_its_close_instruction(heading, footer, clicks, monkeypatch):
    from cloud_nte.game.common.visual import REWARD_CLOSE_REGION, REWARD_TITLE_REGION

    game = object.__new__(VisualGame)
    game.ctx = SimpleNamespace(log=Mock())
    game.map_ready = AsyncMock(side_effect=[False, True])
    game.tap, game.press = AsyncMock(), AsyncMock()
    monkeypatch.setattr("cloud_nte.game.common.visual.asyncio.sleep", AsyncMock())

    async def texts(region, *, fresh=False):
        if game.tap.await_count:
            assert fresh
            return []
        if region == REWARD_CLOSE_REGION and footer:
            return [TextHit(footer, .99, .50, .89, .12, .03)]
        if region == REWARD_TITLE_REGION and heading:
            return [TextHit(heading, .99, .50, .43, .05, .02)]
        return []

    game.texts = texts
    await game.wait_map()
    assert game.tap.await_count == clicks
    game.press.assert_not_awaited()


@pytest.mark.parametrize("remaining,clicks", [(80, 1), (100, 2)])
async def test_coffee_retry_requires_unchanged_page_and_no_balance_debit(
    monkeypatch, remaining, clicks
):
    from cloud_nte.game.modules.daily import daily

    button = TextHit("提取收益", 0.99, 0.185, 0.867, 0.1, 0.03)
    reward = TextHit("获得物品", 0.99, 0.5, 0.43, 0.08, 0.03)
    game = SimpleNamespace(
        tap=AsyncMock(),
        wait_text=AsyncMock(
            side_effect=[TaskError("game_page_not_recognized", "未看到奖励"), button, reward]
        ),
        find=AsyncMock(return_value=TextHit("商铺管理", 0.99, 0.08, 0.04, 0.1, 0.03)),
        ctx=SimpleNamespace(log=lambda message: None),
    )
    monkeypatch.setattr(daily, "coffee_pending", AsyncMock(return_value=remaining))
    if remaining < 100:
        with pytest.raises(TaskError, match="停止重复领取"):
            await daily.claim_coffee(game, button, 100)
    else:
        assert await daily.claim_coffee(game, button, 100) == (reward, 100)
    assert game.tap.await_count == clicks
    for tap in game.tap.await_args_list:
        assert tap.args == (button.x, button.y)
        assert tap.kwargs["hover_settle"] == 0.3 and tap.kwargs["press_ms"] == 150


@pytest.mark.parametrize("feedback_label,verified", [("获得物品", True), ("营收报告", False)])
async def test_coffee_preserves_only_confirmed_receipts_on_cleanup_failure(
    monkeypatch, feedback_label, verified
):
    from cloud_nte.game.modules.daily import daily

    button = TextHit("提取收益", 0.99, 0.185, 0.867, 0.1, 0.03)
    feedback = TextHit(feedback_label, 0.99, 0.5, 0.43, 0.08, 0.03)
    monkeypatch.setattr(daily, "open_city", AsyncMock(return_value=TextHit("一咖舍", .99, .4, .5, .1, .03)))
    monkeypatch.setattr(daily, "coffee_pending", AsyncMock(return_value=100))
    monkeypatch.setattr(daily, "claim_coffee", AsyncMock(return_value=(feedback, 100)))
    game = SimpleNamespace(
        wait_text=AsyncMock(return_value=button),
        tap=AsyncMock(),
        capture_evidence=AsyncMock(),
        click_text=AsyncMock(side_effect=TaskError("game_page_not_recognized", "未看到确定")),
        dismiss_reward=AsyncMock(side_effect=TaskError("reward_popup_not_closed", "未关闭")),
    )
    with pytest.raises(TaskError) as caught:
        await daily.coffee(game)
    assert caught.value.details["reward_verified"] == verified
    assert caught.value.details["observed_pending"] == 100


@pytest.mark.parametrize("timeout,delay", [(30, 12), (45, 40)])
async def test_coffee_waits_for_delayed_response_without_clicking_again(
    monkeypatch, timeout, delay
):
    from types import MethodType

    from cloud_nte.game.common import visual
    from cloud_nte.game.modules.daily import daily

    clock = [0.0]

    async def sleep(seconds):
        clock[0] += seconds

    reward = TextHit("获得物品", 0.99, 0.5, 0.43, 0.08, 0.03)
    game = SimpleNamespace(
        tap=AsyncMock(),
        find=AsyncMock(side_effect=lambda *a, **kw: reward if clock[0] >= delay else None),
    )
    game.wait_text = MethodType(VisualGame.wait_text, game)
    monkeypatch.setattr(visual, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(visual, "asyncio", SimpleNamespace(sleep=sleep))
    pending = AsyncMock()
    monkeypatch.setattr(daily, "coffee_pending", pending)
    assert await daily.claim_coffee(game, reward, 100, timeout=timeout) == (reward, 100)
    game.tap.assert_awaited_once()
    pending.assert_not_awaited()
    assert delay <= clock[0] < timeout



@pytest.mark.asyncio
async def test_claim_domain_prefers_double_claim_and_falls_back_to_single(monkeypatch):
    from cloud_nte.game.modules.stamina import farming
    from cloud_nte.game.modules.stamina.budget import StaminaLedger

    monkeypatch.setattr(farming, "approach_treasure", AsyncMock())
    monkeypatch.setattr(farming, "open_reward_panel", AsyncMock())
    monkeypatch.setattr(
        farming,
        "read_stamina",
        AsyncMock(side_effect=[(80, 240), (40, 240)]),
    )

    async def texts_stub(region, fresh=True):
        if region == (0.27, 0.60, 0.065, 0.095):
            return [TextHit("40", 0.99, 0.30, 0.65, 0.03, 0.03)]
        return [
            TextHit("双倍领取", 0.95, 0.62, 0.65, 0.10, 0.04),
            TextHit("80", 0.95, 0.62, 0.69, 0.03, 0.03),
        ]

    game = SimpleNamespace(
        press=AsyncMock(),
        wait_text=AsyncMock(),
        frame=AsyncMock(return_value=SimpleNamespace(captured_at=1)),
        find=AsyncMock(return_value=TextHit("领取", .99, .4, .65, .1, .04)),
        tap=AsyncMock(),
        click_text=AsyncMock(),
        capture_evidence=AsyncMock(),
        wait_map=AsyncMock(),
        texts=AsyncMock(side_effect=texts_stub),
        ctx=SimpleNamespace(emit=lambda *_a, **_kw: None),
    )
    ledger = StaminaLedger(120, 0)
    ledger.prefer_double_claim = True
    ledger.desired_portions = 2
    info = {"target_name": "硬币记", "reward_cost": 40, "stamina": 160, "planned_portions": 3}
    await farming.claim_domain(game, info, ledger)
    assert info["confirmed_claim"]["cost"] == 80
    assert info["confirmed_claim"]["portions"] == 2
    assert info["confirmed_claim"]["double_claimed"] is True
    assert ledger.spent == 80
    game.tap.assert_awaited_once_with(0.62, 0.65, settle=0.5)

    assert info["repeat_started"] and info["planned_portions"] == 1
    assert "再次挑战" in game.click_text.await_args.args[0]
    ledger.desired_portions = 1
    info2 = {"target_name": "硬币记", "reward_cost": 40, "stamina": 80}
    await farming.claim_domain(game, info2, ledger)
    assert ledger.spent == 120 and ledger.claims == 2
    assert game.click_text.await_args.args[0] == "退出"
    assert info2["confirmed_claim"]["cost"] == 40
    assert info2["confirmed_claim"]["portions"] == 1
    assert info2["confirmed_claim"]["double_claimed"] is False
    assert game.tap.await_args.args == (.4, .65)


@pytest.mark.asyncio
async def test_checklist_stamina_three_runs_completes_in_two_rounds_via_double_claim(
    monkeypatch, mock_opening_heal,
):
    from cloud_nte.game.modules.stamina import cultivation, farming
    from cloud_nte.game.modules.stamina import task as checklist_farming
    from cloud_nte.planning.routine import FarmTarget, RoutineConfig

    monkeypatch.setattr(cultivation, "unavailable_targets", lambda _game: set(), raising=False)

    observed_desired = []

    async def fake_domain_round(_game, _target, _config, ledger):
        observed_desired.append(ledger.desired_portions)
        if ledger.desired_portions >= 2:
            ledger.confirm(160, 80, 80, reward_seen=True)
            return {"target_name": "硬币记", "cost": 80, "portions": 2, "reward_verified": True}
        ledger.confirm(80, 40, 40, reward_seen=True)
        return {"target_name": "硬币记", "cost": 40, "portions": 1, "reward_verified": True}

    monkeypatch.setattr(farming, "domain_round", fake_domain_round)
    config = RoutineConfig(
        prefer_game_cultivation=False,
        prefer_double_claim=True,
        clear_remaining=False,
        default_targets=[FarmTarget(category="coins", target_name="硬币记", runs=3)],
    )
    game = SimpleNamespace(ctx=SimpleNamespace(account_state={}))
    result = await checklist_farming.checklist_stamina(game, config)
    assert observed_desired == [2, 1]
    assert result.details["stamina_spent"] == 120
    assert len(result.details["claims"]) == 2
