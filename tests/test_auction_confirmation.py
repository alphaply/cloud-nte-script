"""Missed inputs must never turn into a second purchase, match or claim."""

import os
import sqlite3
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from cloud_nte.game.common.visual import GameFrame, VisualGame
from cloud_nte.game.modules.auction import loadout, session, task, warehouse
from cloud_nte.game.modules.auction.config import AuctionConfig
from cloud_nte.game.modules.daily import pearls
from cloud_nte.runtime.browser import TaskError
from cloud_nte.runtime.vision import Vision
from tests.test_auction_live import FREE, board, final_card, hall, hit, modal, sea_game, wallet
from tests.test_auction_modes import TICKET, coral, coral_steps, paid
from tests.test_auction_receipts import kit
from tests.test_auction_warehouse import enabled, pair, warehouse_pair
from tests.test_pearls import game as exhibition

FEE = modal("匹配成功后将扣除入场费20,000，是否继续？")
WALLET = 6_797_736
LOBBY = [
    replace(h, text="当前：真珠场") if h.text.startswith("当前") else h
    for h in wallet(hall(), WALLET)
]
OPENING = wallet(board(), WALLET - 20_000)


async def start(game):
    active = session.AuctionSession(game, AuctionConfig(mode="red", venue="真珠场"))
    active.book.begin()
    active.book.action(1, "refill", WALLET + 10_000, 10_000, items=["超级鉴定仪器"])
    active.log.begin_match(1)
    lobby, samples = await active.lobby()
    return active, lobby, samples


def assert_single_reservation(active):
    with sqlite3.connect(active.book.path) as db:
        assert db.execute("SELECT ordinal,opening,pending FROM sea_games").fetchall() == [
            (1, WALLET, 20_000)
        ]
        assert db.execute(
            "SELECT action,amount FROM auction_actions ORDER BY action"
        ).fetchall() == [
            ("admission", 20_000),
            ("refill", 10_000),
        ]
        assert db.execute("SELECT phase,opening FROM auction_pending").fetchall() == [
            ("admission", WALLET + 10_000)
        ]


@pytest.mark.parametrize("misses", [0, 1, 2, 3])
async def test_same_prompt_retries_confirm_only_and_keeps_one_reservation(
    tmp_path, monkeypatch, misses
):
    game = sea_game(tmp_path, monkeypatch, LOBBY, *([FEE] * (misses + 1)), OPENING)
    active, lobby, samples = await start(game)
    if misses < 3:
        view, _ = await active.join(lobby, samples, 1)
        assert view.phase == "bidding" and active.spent == 20_000
    else:
        with pytest.raises(TaskError, match="持续未退出"):
            await active.join(lobby, samples, 1)
        assert active.spent == 0
    assert_single_reservation(active)
    assert [call.args for call in game.tap.await_args_list] == [(0.86, 0.92)] + [(0.6, 0.66)] * min(
        misses + 1, 3
    )


@pytest.mark.parametrize("follow", [[FREE, board()], [FEE], [[hit("匹配中", 0.5, 0.2)], FREE]])
async def test_free_bid_retries_only_the_original_zero_fee_confirm(tmp_path, monkeypatch, follow):
    game = sea_game(tmp_path, monkeypatch, hall(), FREE, *follow)
    active = session.AuctionSession(game, AuctionConfig(mode="dividend", dividend_bid=10_000))
    active.book.begin()
    active.log.begin_match(1)
    lobby, samples = await active.lobby()
    if follow[0] == FREE:
        view, _ = await active.join(lobby, samples, 1)
        assert view.phase == "bidding" and active.spent == 0
    else:
        with pytest.raises(TaskError):
            await active.join(lobby, samples, 1)
    assert [c.args for c in game.tap.await_args_list] == [(0.86, 0.92)] + [(0.6, 0.66)] * (
        2 if follow[0] == FREE else 1
    )
    with sqlite3.connect(active.book.path) as db:
        assert db.execute("SELECT ordinal,pending FROM sea_games").fetchall() == [(1, 0)]
        assert db.execute("SELECT count(*) FROM auction_pending").fetchone() == (0,)


@pytest.mark.parametrize(
    "follow, starts, admitted",
    [
        ([FREE, board()], 1, True),
        ([hall(), FREE, board()], 2, True),
        ([hall(), hall()], 2, False),
        ([hall(), FEE], 2, False),
        ([wallet(hall(), 1_199_999)], 1, False),
        ([[hit("匹配中", 0.5, 0.2)]], 1, False),
    ],
)
async def test_free_bid_reopens_preview_only_after_two_identical_hall_pairs(
    tmp_path, monkeypatch, follow, starts, admitted
):
    game = sea_game(tmp_path, monkeypatch, hall(), hall(), *follow)
    active = session.AuctionSession(game, AuctionConfig(mode="dividend", dividend_bid=10_000))
    active.book = Mock()
    active.log.begin_match(1)
    lobby, samples = await active.lobby()
    if admitted:
        view, _ = await active.join(lobby, samples, 1)
        assert view.phase == "bidding"
        active.book.admit.assert_called_once_with(1, 1_200_000, 0)
    else:
        with pytest.raises(TaskError):
            await active.join(lobby, samples, 1)
        active.book.admit.assert_not_called()
    assert [c.args for c in game.tap.await_args_list] == [(0.86, 0.92)] * starts + [
        (0.6, 0.66)
    ] * int(admitted)


@pytest.mark.parametrize(
    "case", ["cleared", "late", "persistent", "both", "sale", "reset", "modal", "before", "idle"]
)
async def test_waiting_after_bid_only_rechecks_one_network_hint(tmp_path, monkeypatch, case):
    from cloud_nte.game.modules.auction.vision import Sample, Screen

    monkeypatch.setattr(session.asyncio, "sleep", AsyncMock())
    ctx = SimpleNamespace(expected_uid="u", artifact_dir=tmp_path, run_id="r", emit=Mock())
    game = SimpleNamespace(ctx=ctx, tap=AsyncMock())
    active = session.AuctionSession(game, AuctionConfig(mode="dividend", dividend_bid=10_000))
    active.last_phase = "waiting" if case != "before" else "editing"
    active.pending = 10_000 if case != "idle" else 0
    alert = [hit("确认出售" if case == "sale" else "网络异常", 0.5, 0.4)]
    now = time.monotonic()
    first = [
        Sample(1, now - 2, "a", [] if case == "late" else alert),
        Sample(2, now - 1, "b", alert if case in {"both", "late"} else []),
    ]
    fresh = [
        Sample(2 if case == "reset" else 3, now - 0.5, "c", alert if case == "persistent" else []),
        Sample(4, now - 0.1, "d", []),
    ]
    stop = Screen("blocked", "")
    result = Screen("bid_warning" if case == "modal" else "revealed", "")
    read = AsyncMock(side_effect=[(stop, first, None), (result, fresh, None)])
    monkeypatch.setattr(session, "read_pair", read)
    if case in {"cleared", "late"}:
        assert await active.read(scene="reveal") == (result, fresh)
    else:
        with pytest.raises(TaskError):
            await active.read(scene="reveal")
    assert read.await_count == (1 if case in {"both", "sale", "before", "idle"} else 2)
    if read.await_count == 2:
        assert read.await_args.kwargs["scene"] is None
    assert active.pending == (0 if case == "idle" else 10_000)
    game.tap.assert_not_awaited()


async def test_missed_confirm_settles_one_ticket_and_clears_pending(tmp_path, monkeypatch):
    monkeypatch.setattr(task, "red_corners", lambda grid: ())
    game = sea_game(
        tmp_path,
        monkeypatch,
        coral(1_200_000),
        TICKET,
        *coral_steps(5_000),
        final_card(assets=1_196_000, reward=1_000, price=50_000, value=40_000),
        coral(1_196_000),
    )
    result = await session.run_session(game, paid(spend_limit=10_000))
    assert result.details["matches"] == 1
    assert result.details["spent"] == result.details["ticket"] == 5_000
    assert result.details["cash_change"] == -4_000
    with sqlite3.connect(tmp_path / "auction.sqlite3") as db:
        assert db.execute("SELECT count(*) FROM auction_pending").fetchone() == (0,)
        assert db.execute("SELECT pending FROM sea_games WHERE receipt IS NOT NULL").fetchall() == [
            (0,)
        ]
    taps = [c.args for c in game.tap.await_args_list]
    assert taps.count((0.86, 0.92)) == 1
    assert taps.count((0.6, 0.66)) == 2
    assert taps.count((0.687, 0.885)) == 1


@pytest.mark.parametrize("fault", ["old", "frozen", "template", "moving"])
async def test_second_fee_tap_needs_fresh_frames_and_stable_controls(tmp_path, monkeypatch, fault):
    game = sea_game(tmp_path, monkeypatch, LOBBY, FEE, FEE)
    active, lobby, samples = await start(game)
    read = active.read

    async def observe(**kwargs):
        screen, pair = await read(**kwargs)
        if not kwargs.get("fee_preview"):
            if fault == "old":
                pair[0] = replace(pair[0], video_frames=active.controls.last_input)
            elif fault == "frozen":
                pair[0] = replace(pair[0], video_frames=pair[1].video_frames)
            elif fault == "template":
                pair[1] = replace(pair[1], numbers={"hall": WALLET - 20_000})
            else:
                moved = [*pair[1].hits[:-1], replace(pair[1].hits[-1], x=0.62)]
                pair[1] = replace(pair[1], hits=moved)
        return screen, pair

    active.read = observe
    with pytest.raises(TaskError):
        await active.join(lobby, samples, 1)
    assert game.tap.await_count == 2
    assert_single_reservation(active)


@pytest.mark.parametrize(
    "follow",
    [
        [modal("匹配成功后将扣除入场费5,000，是否继续？")],
        [[*FEE, hit("6,777,736", 0.73, 0.06)]],
        [[*FEE, hit("当前：珊瑚场", 0.71, 0.57)]],
        [[*FEE, hit("匹配成功", 0.5, 0.85)]],
        [[*FEE, hit("确认购买", 0.5, 0.45)]],
        [[*FEE, hit("网络异常", 0.5, 0.45)]],
        [[hit("匹配中", 0.5, 0.2)], FEE],
        [LOBBY, FEE],
        [[], FEE],
        [FEE[:-1]],
        [wallet(board(), WALLET)],
    ],
)
async def test_changed_or_interrupted_prompt_never_reconfirms(tmp_path, monkeypatch, follow):
    game = sea_game(tmp_path, monkeypatch, LOBBY, FEE, *follow)
    active, lobby, samples = await start(game)
    with pytest.raises(TaskError):
        await active.join(lobby, samples, 1)
    assert [call.args for call in game.tap.await_args_list] == [(0.86, 0.92), (0.6, 0.66)]
    assert active.spent == 0
    assert_single_reservation(active)


@pytest.mark.parametrize("changed", [False, True])
async def test_private_fee_capture_replays_admission_without_duplicate_debit(
    tmp_path, monkeypatch, changed
):
    path = os.environ.get("CLOUD_NTE_AUCTION_ADMISSION_FRAME")
    if not path:
        pytest.skip("Set CLOUD_NTE_AUCTION_ADMISSION_FRAME to replay the private 06:31 capture")
    game = sea_game(tmp_path, monkeypatch, LOBBY)
    active, lobby, samples = await start(game)
    game.vision = Vision(Path(".runtime"))
    game.browser.frames = SimpleNamespace(last_latency_ms=1)
    data = Path(path).read_bytes()
    pixels = game.vision.decode(data)
    height, width = pixels.shape[:2]
    source = GameFrame(pixels, data, width, height, time.monotonic())
    moved = pixels.copy()
    moved[
        round(0.04 * height) : round(0.07 * height), round(0.71 * width) : round(0.76 * width)
    ] = 245
    original = game.frame

    async def capture(fresh):
        frame = await original(fresh)
        # 30/40 preview, 50 immediate probe, 60/70 fresh OCR, 80+ real transition.
        if frame.video_frames <= 70:
            frame = replace(
                source,
                pixels=moved if changed and frame.video_frames > 40 else pixels,
                video_frames=frame.video_frames,
                captured_at=frame.captured_at,
                regions={},
            )
        game.current = frame
        return frame

    game.frame = capture
    game.texts = VisualGame.texts.__get__(game)
    detect = session.board_controls_visible
    assert not detect(source)
    monkeypatch.setattr(
        session, "board_controls_visible", lambda f: f.video_frames >= 80 or detect(f)
    )
    monkeypatch.setattr(task, "board_texts", AsyncMock(return_value=OPENING))
    if changed:
        with pytest.raises(TaskError, match="余额已变化"):
            await active.join(lobby, samples, 1)
    else:
        result, _ = await active.join(lobby, samples, 1)
        assert (result.round_no, result.assets, active.spent) == (1, 6_777_736, 20_000)
    assert_single_reservation(active)
    taps = [c.args for c in game.tap.await_args_list]
    assert taps[0] == (0.86, 0.92) and len(taps) == (2 if changed else 3)
    assert all(point == pytest.approx((0.604, 0.659), abs=0.005) for point in taps[1:])


async def test_same_venue_cards_retry_only_selected_card(tmp_path, monkeypatch):
    cards = [
        hit("请选择一个拍卖场", 0.5, 0.85),
        hit("海贝场", 0.24, 0.74),
        hit("珊瑚场", 0.5, 0.74),
        hit("真珠场", 0.76, 0.74),
    ]
    game = sea_game(tmp_path, monkeypatch, wallet(hall(), WALLET), cards, cards, LOBBY)
    active = session.AuctionSession(game, AuctionConfig(mode="red"))
    original, samples = await active.lobby()
    selected, _ = await active.select(original, samples, "真珠场")
    assert selected.venue == "真珠场" and selected.assets == WALLET
    assert [c.args for c in game.tap.await_args_list] == [(0.91, 0.63), (0.76, 0.74), (0.76, 0.74)]


@pytest.mark.parametrize(
    "case",
    ["normal", "transition", "miss", "changed", "price", "receipt", "popup", "stale", "persistent"],
)
async def test_partial_kit_without_refill_only_retries_escape(tmp_path, monkeypatch, case):
    # Only the appraisal tool was used. The identification tool is still
    # present, so the permanent refill button must never be pressed.
    lobby = [*LOBBY, hit(loadout.KIT, 0.68, 0.731)]
    used = ("超级品鉴仪器",)
    original = kit(used, WALLET)
    follow = {
        "normal": [],
        "transition": [original],
        "miss": [original, original],
        "changed": [original, kit(used, WALLET - 10_000)],
        "price": [original, kit(("特殊鉴定仪器",), WALLET)],
        "receipt": [original, [*original, hit("获得物品", 0.5, 0.434)]],
        "popup": [original, modal("是否消耗10,000金贝铢一键补全？")],
        "stale": [original],
        "persistent": [original] * 3,
    }[case]
    game = sea_game(tmp_path, monkeypatch, lobby, original, *follow, lobby)
    active = session.AuctionSession(game, AuctionConfig(mode="red", instruments="refill"))
    active.book.begin()
    page, samples = await active.lobby()
    if case == "stale":
        capture = game.frame

        async def freeze(fresh):
            frame = await capture(fresh)
            return replace(frame, video_frames=50) if frame.video_frames == 60 else frame

        game.frame = freeze
    action = loadout.prepare_kit(active, page, samples, 1)
    if case in ("normal", "transition", "miss", "stale"):
        assert (await action)[0] == page
    else:
        with pytest.raises(TaskError):
            await action
    assert [c.args for c in game.tap.await_args_list] == [(0.732, 0.778)]
    assert [c.args for c in game.press.await_args_list] == [("Escape",)] * (
        2 if case in ("miss", "persistent") else 1
    )
    assert active.spent == active.refill == 0
    with sqlite3.connect(active.book.path) as db:
        assert not db.execute("SELECT 1 FROM auction_actions").fetchone()
        assert not db.execute("SELECT 1 FROM auction_pending").fetchone()


@pytest.mark.parametrize("case", ["same", "stale", "other", "price", "receipt", "persistent"])
async def test_warehouse_retries_only_same_named_confirmation(monkeypatch, case):
    def confirmation(text, start):
        return [
            replace(
                a, video_frames=start + i, captured_at=time.monotonic() - 1 + (start + i) * 0.05
            )
            for i, a in enumerate(pair(text))
        ]

    body = "确认出售鲸歌52,000"
    repeat = confirmation(
        {"other": "确认出售烟云盏52,000", "price": "确认出售鲸歌51,000"}.get(case, body),
        1 if case == "stale" else 4,
    )
    if case == "receipt":
        for sample in repeat:
            sample.hits.append(hit("获得物品", 0.5, 0.20))
    final = confirmation(body, 7) if case == "persistent" else warehouse_pair()
    captures = [([], confirmation(body, 1)), ([], repeat), ([], final)]
    active = SimpleNamespace(
        settings=enabled(),
        game=SimpleNamespace(),
        book=Mock(),
        report=Mock(),
        controls=SimpleNamespace(button=AsyncMock(), last_input=3),
    )
    detail = ("鲸歌", 52_000)
    monkeypatch.setattr(warehouse, "_inspect_card", AsyncMock(return_value=(detail, [])))
    monkeypatch.setattr(warehouse, "_capture", AsyncMock(side_effect=captures))
    monkeypatch.setattr(warehouse, "_page", AsyncMock())
    action = warehouse._sell(active, 1, (2, 2), detail, warehouse.Stock(1_000_000, 900_000, 50_000))
    if case != "same":
        with pytest.raises(TaskError):
            await action
        warehouse._page.assert_not_awaited()
    else:
        await action
        warehouse._page.assert_awaited_once()
    active.book.reserve_item.assert_called_once()
    assert [c.args[2] for c in active.controls.button.await_args_list] == ["出售", "确认"] + (
        ["确认"] if case in {"same", "persistent"} else []
    )


@pytest.mark.parametrize("case", ["same", "receipt", "stale", "changed", "moved"])
async def test_showcase_retries_only_unchanged_visible_claim(monkeypatch, case):
    game = exhibition()
    game.ctx = SimpleNamespace(log=Mock())
    original = game.texts.return_value
    game.current = SimpleNamespace(video_frames=2)
    observations = iter([1, 2, 3])

    async def read(region, *, fresh):
        n = next(observations)
        game.current = SimpleNamespace(
            video_frames=1 if case == "stale" else n, stale=False, after_interruption=False
        )
        if n == 1:
            return original
        if case == "receipt":
            return [hit("获得物品", 0.5, 0.43)]
        if case == "changed":
            return [replace(h, text="0") if h.text == "107,856" else h for h in original]
        if case == "moved":
            return [replace(h, x=0.66) if h.text == "领取" else h for h in original]
        return original

    game.texts = read
    monkeypatch.setattr(pearls.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(pearls, "amount", AsyncMock(side_effect=[1000, 107856, 107856, 108856]))
    result = await pearls.claim_lobby_income(game, expected_assets=1000)
    assert result.details["pearls_claimed"] == 107856
    assert game.tap.await_count == (2 if case == "same" else 1)
    game.dismiss_reward.assert_awaited_once()
