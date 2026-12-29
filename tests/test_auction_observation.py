"""Synthetic OCR boxes except for the repository's existing exhibition fixture."""

import json
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from pydantic import ValidationError

from cloud_nte.core.config import Settings
from cloud_nte.core.models import Run, RunEvent
from cloud_nte.game.common.visual import GameFrame, TextHit, VisualGame
from cloud_nte.game.inspection.actions import dispatch
from cloud_nte.game.modules.auction import task
from cloud_nte.game.modules.auction.config import AuctionConfig
from cloud_nte.game.modules.auction.vision import Sample, amount, classify, classify_pair
from cloud_nte.game.runner import execute_steps
from cloud_nte.planning.plans import ModuleInstance, module_config, run_once_plan
from cloud_nte.planning.routine import DEFAULT_STEPS, RoutineConfig
from cloud_nte.runtime.browser import TaskError
from cloud_nte.runtime.vision import Vision
from scripts.replay_auction import replay_trace


def hit(text, x=0.25, y=0.5, *, score=0.99):
    return TextHit(text, score, x, y, 0.1, 0.03)


def board(seconds=17):
    return [
        hit("第3回合"),
        hit(f"倒计时{seconds}秒"),
        hit("当前估价：123,456"),
        hit("确认出价"),
        hit("放弃"),
        hit("金贝铢：2,030,900"),
        hit("天黑了"),
        hit("珊瑚场"),
    ]


def lobby():
    return [hit("即刻落槌", 0.1, 0.06), hit("展览柜收益", 0.13, 0.26), hit("我的资产")]


def simulated_game(tmp_path, hits):
    frames = [GameFrame(None, bytes([i]), 1920, 1080, i / 2, video_frames=i) for i in range(1, 4)]
    return SimpleNamespace(
        ctx=SimpleNamespace(emit=Mock(), artifact_dir=tmp_path),
        browser=SimpleNamespace(input=SimpleNamespace(release=AsyncMock())),
        texts=AsyncMock(return_value=hits),
        frame=AsyncMock(side_effect=frames),
        capture_evidence=AsyncMock(return_value="observed.png"),
        map_ready=AsyncMock(return_value=False),
        ensure_map=AsyncMock(),
        wait_text=AsyncMock(),
        tap=AsyncMock(),
        press=AsyncMock(),
        click_text=AsyncMock(),
    )


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("11,002", 11002),
        ("１２３，４５６", 123456),
        ("1.2501万", 12501),
        ("0", 0),
        ("1,20", None),
        ("1.000", None),
        ("1 000", None),
        ("0008", None),
        ("3.1", None),
        ("-1", None),
        ("10/100", None),
        ("1e6", None),
        ("10000亿", None),
        ("1,000万", None),
        ("1.10001万", None),
        ("1,222.333", None),
        ("009万", None),
        ("1000000000", None),
    ],
)
def test_amount_is_exact_or_rejected(raw, expected):
    assert amount(raw) == expected


def test_amount_rejects_unlabelled_clipped_low_score_and_misaligned_digits():
    hits = board()
    hits[2] = hit("当前估价", 0.2, 0.4)
    number = hit("15,100", 0.32, 0.4)
    assert classify([*hits, number]).estimate == 15100
    for candidates in (
        [],
        [replace(number, y=0.48)],
        [replace(number, x=0.97)],
        [number, hit("999", 0.37, 0.4)],
        [replace(number, score=0.879)],
        [number, hit("当前估价:1000")],
        [replace(number, text="1.20")],
    ):
        assert classify([*hits, *candidates]).phase == "unknown"


def test_settlement_overlay_never_invites_bids_even_with_bid_controls_and_timer():
    overlay = [hit(w) for w in ("我的资产", "出售价值", "奖励金获取", "跳过动画", "退出(108s)")]
    assert classify([*board(), *overlay]).phase == "settlement"
    for word in overlay[1:]:
        assert classify([*board(), replace(word, score=0.45)]).phase == "settlement"
    assert classify([hit("我的资产"), hit("当前估价:123456"), hit("倒计时20秒")]).phase == "unknown"
    source = Path("tests/fixtures/exhibition_income_ocr.json")
    assert (
        classify([TextHit(**r) for r in json.loads(source.read_text(encoding="utf-8"))]).phase
        == "unknown"
    )


@pytest.mark.parametrize(
    ("word", "phase"),
    [
        ("出价成功", "locked"),
        ("已放弃", "out"),
        ("已淘汰", "out"),
        ("超时未出价", "timeout"),
        ("连接中断", "blocked"),
        ("一键补全", "blocked"),
        ("确认放弃", "blocked"),
        ("第5回合", "unknown"),
        ("倒计时5秒", "unknown"),
    ],
)
def test_contradictory_or_terminal_evidence_stops_a_bid(word, phase):
    assert classify([*board(), hit(word)]).phase == phase


def test_readback_is_separate_from_estimate_and_other_assets():
    screen = classify([*board(), hit("输入金额:99,101")])
    assert (screen.phase, screen.entered, screen.estimate) == ("editing", 99101, 123456)
    assert (screen.venue, screen.field, screen.balance) == ("珊瑚场", "天黑了", 2030900)
    assert classify([*board()[:5], hit("我的资产:250,000")]).balance is None
    assert classify([*board(), hit("输入金额:1.001")]).entered is None
    assert classify(board(seconds=0)).phase == "expired"
    assert classify([*board(), hit("输入金额:12.5万")]).entered is None
    assert classify([*board(), hit("未出价")]).phase == "unknown"
    assert classify([*board(), hit("999", x=0.4)]).phase == "unknown"
    assert classify([hit("第三轮"), *board()[1:]]).round_no == 3


def test_stale_frames_and_clock_or_round_changes_do_not_confirm():
    a = Sample(15, 1.0, "first", board())
    b = Sample(16, 1.3, "second", board(16))
    assert classify_pair(a, b).phase == "bidding"
    for changed in (
        replace(b, video_frames=15),
        replace(b, video_frames=None),
        replace(b, digest=a.digest),
        replace(b, captured_at=0.9),
        replace(b, hits=board(19)),
        replace(b, hits=[hit("第4回合"), *board()[1:]]),
        replace(b, hits=[*board()[:2], hit("当前估价:12345"), *board()[3:]]),
    ):
        assert classify_pair(a, changed).phase == "unknown"


@pytest.mark.parametrize(
    "params",
    [
        {"spend_limit": True},
        {"spend_limit": "123"},
        {"spend_limit": -1},
        {"spend_limit": 1.1},
        {"spend_limit": 10**9},
        {"venue": "未知"},
        {"mode": "auto"},
        {"mode": "bargain"},
        {"mode": "progressive", "spend_limit": 999},
        {"mode": "dividend", "spend_limit": 1},
        {"max_matches": True},
        {"max_matches": 0},
        {"max_matches": 11},
        {"auto_sell": True},
    ],
)
def test_limits_cannot_be_bypassed_in_plan(params):
    with pytest.raises(ValidationError):
        ModuleInstance(kind="auction", params={"auction": params})


def test_catalog_weekly_and_immediate_instances_preserve_existing_pearls(client, account):
    catalog = client.get("/api/v1/modules").json()
    modules = {item["kind"]: item for item in catalog["modules"]}
    assert modules["auction"]["fields"] == ["auction"]
    assert modules["pearls"]["fields"] == []
    assert "auction" not in DEFAULT_STEPS and "pearls" in DEFAULT_STEPS
    path = f"/api/v1/accounts/{account['id']}/week-plan"
    week = client.get(path).json()
    defaults = AuctionConfig().model_dump()
    assert week["module_defaults"]["auction"]["auction"] == defaults
    draft = {k: week[k] for k in ("revision", "timezone", "module_defaults")}
    assert defaults == {
        "mode": "observe",
        "max_matches": 1,
        "spend_limit": 0,
        "run_by": "matches",
        "minutes": 30,
        "venue": None,
        "assistant": "auto",
        "instruments": "off",
        "red_policy": "protect",
        "red_sell_below": 400_000,
        "clean_full_warehouse": False,
        "warehouse_min_free": 1,
        "red_target": None,
        "balance_floor": None,
        "balance_goal": None,
    }
    assert AuctionConfig(spend_limit=None).spend_limit is None
    settings = {"spend_limit": 60000}
    module = {"kind": "auction", "params": {"auction": settings}}
    draft["slots"] = [
        {
            "id": uuid4().hex,
            "weekday": 1,
            "name": "手动",
            "defaults": week["base"],
            "modules": [module, {"kind": "pearls"}],
        }
    ]
    assert client.put(path, json=draft).status_code == 200
    saved = client.get(path).json()["slots"][0]["modules"]
    assert saved[0]["params"]["auction"] == {**defaults, **settings}
    assert saved[1]["params"] == {}
    acc = SimpleNamespace(routine_config={}, week_settings={})
    plan = run_once_plan(acc, [module], 300)
    assert module_config(plan.defaults, plan.modules[0]).auction.model_dump() == {
        **defaults,
        **settings,
    }


async def test_diagnostic_trace_roundtrips_no_navigation_or_charge(monkeypatch, tmp_path):
    monkeypatch.setattr(task.asyncio, "sleep", AsyncMock())
    game = simulated_game(tmp_path, board())
    result = await dispatch(game, {"name": "auction_observe", "save_trace": True})
    assert result["observed_only"] and not result["submitted"] and result["matches"] == 0
    assert replay_trace(tmp_path / result["trace"]) == result["observation"]
    assert result["suggested_bid"] == 111110
    game.map_ready.assert_not_awaited()
    game.tap.assert_not_awaited()
    game.press.assert_not_awaited()
    game.click_text.assert_not_awaited()
    assert game.capture_evidence.await_count == 2


async def test_runner_navigates_to_hall_without_claim_or_match(monkeypatch, tmp_path):
    game = simulated_game(tmp_path, lobby())
    game.map_ready.return_value = True
    monkeypatch.setattr(task.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(task, "open_leisure", AsyncMock())
    settings = ModuleInstance(kind="auction", params={"auction": {"spend_limit": 5161}})
    result = await execute_steps(game, RoutineConfig(), ["auction"], modules=[settings])
    step = result["steps"][0]
    assert step["status"] == "skipped" and step["details"]["spend_limit"] == 5161
    assert step["details"]["matches"] == 0 and not step["details"]["submitted"]
    task.open_leisure.assert_awaited_once_with(game, "即刻落槌")
    game.tap.assert_not_awaited()
    game.click_text.assert_not_awaited()


@pytest.mark.parametrize(
    ("title", "navigate"),
    [("邮件", True), ("商铺管理", True), ("邮件奖励", False), ("确认出价", False)],
)
async def test_hall_leaves_only_known_daily_menus(monkeypatch, tmp_path, title, navigate):
    from cloud_nte.game.modules.auction import session

    game = simulated_game(tmp_path, [])
    game.find = VisualGame.find.__get__(game)
    game.texts.side_effect = lambda region, **kw: (
        [hit(title)] if region == (0, 0, 0.35, 0.15) else []
    )
    monkeypatch.setattr(task, "open_leisure", AsyncMock())
    monkeypatch.setattr(session, "run_session", AsyncMock(return_value="ready"))
    config = SimpleNamespace(auction=AuctionConfig(mode="dividend"))
    assert await task.auction(game, config) == "ready"
    assert task.open_leisure.await_count == int(navigate)
    assert game.wait_text.await_count == int(navigate)
    game.press.assert_not_awaited()


@pytest.mark.parametrize("case", ["permit", "unknown", "observe", "cancelled", "still_blocked"])
async def test_reset_overlay_at_hall_never_replays_navigation(monkeypatch, tmp_path, case):
    from cloud_nte.game.modules.auction import session

    game = simulated_game(tmp_path, lobby())
    game.map_ready.return_value = True
    game.dismiss_mining_pass = AsyncMock(return_value=case != "unknown")
    failure = TaskError("cancelled" if case == "cancelled" else "game_page_not_recognized", "入口")
    game.wait_text.side_effect = [failure, failure if case == "still_blocked" else None]
    monkeypatch.setattr(task, "open_leisure", AsyncMock())
    monkeypatch.setattr(session, "run_session", AsyncMock(return_value="ready"))
    config = SimpleNamespace(auction=AuctionConfig(mode="observe" if case == "observe" else "red"))
    work = task.auction(game, config)
    if case == "permit":
        assert await work == "ready"
        session.run_session.assert_awaited_once()
    else:
        with pytest.raises(TaskError, match="入口"):
            await work
        session.run_session.assert_not_awaited()
    task.open_leisure.assert_awaited_once()
    assert game.dismiss_mining_pass.await_count == int(case not in ("observe", "cancelled"))
    assert game.wait_text.await_count == (2 if case in ("permit", "still_blocked") else 1)
    game.tap.assert_not_awaited()


async def test_unknown_auction_blocks_following_steps_even_when_continue_enabled(
    monkeypatch, tmp_path
):
    game = simulated_game(tmp_path, [*board(), hit("跳过动画")])
    monkeypatch.setattr(task.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(task, "open_leisure", AsyncMock())
    with pytest.raises(TaskError, match="停止后续模块"):
        await execute_steps(game, RoutineConfig(), ["auction", "mail"])
    assert len(game.step_results) == 1
    game.browser.input.release.assert_awaited_once()
    task.open_leisure.assert_not_awaited()
    game.ensure_map.assert_not_awaited()
    game.tap.assert_not_awaited()
    game.press.assert_not_awaited()


def test_statistics_include_losses_and_ignore_replayed_settlements(client, account):
    at = time.time()
    with client.app.state.sessions.begin() as db:
        for net in (-20000, 5000):
            run = Run(
                account_id=account["id"], task_id="routine_plan", params={}, status="succeeded"
            )
            db.add(run)
            db.flush()
            for index, status, verified in (
                (1, "skipped", True),
                (2, "succeeded", False),
                (3, "succeeded", True),
                (4, "succeeded", True),
            ):
                details = dict(
                    index=index,
                    step="auction",
                    module_id=str(index),
                    status=status,
                    verified=verified,
                    account_uid=account["expected_uid"],
                    details={
                        "matches": 1,
                        "spent": 20000,
                        "cash_change": -20000,
                        "net_income": net,
                    },
                )
                db.add(RunEvent(run_id=run.id, created_at=at, message="竞价", details=details))
    stats = client.get(f"/api/v1/accounts/{account['id']}/statistics").json()
    today = next(d for d in stats["weeks"][0]["days"] if d["game_date"] == stats["game_date"])
    assert today["modules"]["auction"]["confirmed"] == {
        "matches": 2,
        "spent": 40000,
        "net_income": -15000,
        "cash_change": -40000,
    }


async def test_project_ocr_on_exhibition_panel_is_not_auction_eligibility():
    runtime = Settings().runtime_dir
    if not (runtime / "ocr-config.yaml").is_file():
        pytest.skip("Local OCR runtime not installed")
    pytest.importorskip("rapidocr")
    image = Path("tests/fixtures/exhibition_income_panel.png").read_bytes()
    vision = Vision(runtime)
    pixels = vision.decode(image)
    height, width = pixels.shape[:2]
    game = SimpleNamespace(
        current=GameFrame(pixels, image, width, height, 1),
        vision=vision,
        ctx=SimpleNamespace(emit=Mock()),
        browser=SimpleNamespace(frames=SimpleNamespace(last_latency_ms=0)),
    )
    hits = await VisualGame.texts(game)
    assert any("展览" in h.text for h in hits)
    assert classify(hits).phase == "unknown"
