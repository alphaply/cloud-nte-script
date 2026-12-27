"""05:00 mining pass over an active auction. No account images in the repo."""

import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from cloud_nte.game.common.visual import FULL, VisualGame, pixel_roi
from cloud_nte.game.modules.auction import sale, scan, session, task, warehouse
from cloud_nte.game.modules.auction.config import AuctionConfig
from cloud_nte.game.modules.auction.vision import Screen
from cloud_nte.runtime.browser import TaskError
from cloud_nte.runtime.vision import Vision
from tests.test_auction_live import board, final_card, frame_with_seat, hall, hit, modal, wallet

PERMIT = [hit("异晶开采凭证", 0.50, 0.133), hit("点击领取今日奖励", 0.50, 0.902)]
RECEIPT = [hit("获得物品", 0.50, 0.43), hit("点击空白区域关闭", 0.50, 0.89)]


def replay(tmp_path, monkeypatch, *panels, image=None):
    """Use real VisualGame capture, find and permit handling, with offline video/input."""
    monkeypatch.setattr(task.asyncio, "sleep", AsyncMock())
    game = object.__new__(VisualGame)
    game.ctx = SimpleNamespace(
        emit=Mock(), log=Mock(), run_id="test", expected_uid="test", artifact_dir=tmp_path
    )
    game.current = game.last_video = None
    game.vision = Vision(Path(".runtime"))
    game.checkpoint = AsyncMock()
    game.tap, game.press = AsyncMock(), AsyncMock()
    game.markers = AsyncMock(return_value=[])
    game.map_ready = AsyncMock(return_value=False)
    frames = SimpleNamespace(last_game_video_frames=0, last_latency_ms=1)
    game.browser = SimpleNamespace(frames=frames, input=SimpleNamespace(release=AsyncMock()))
    clean = frame_with_seat(2).pixels
    ticket = clean.copy()
    for region in ((0.40, 0.60, 0.19, 0.13), (0.45, 0.89, 0.10, 0.025)):
        x, y, w, h = pixel_roi(region, 640, 360)
        ticket[y : y + h, x : x + w] = 235
    if image:
        ticket = game.vision.decode(image)

    async def capture(**kwargs):
        frames.last_game_video_frames += 1
        return frames.last_game_video_frames.to_bytes(2)

    def decode(data):
        panel = panels[int.from_bytes(data) - 1]
        return ticket if panel and panel[0] in PERMIT else clean

    async def texts(region=FULL, *, fresh=False):
        if fresh or game.current is None:
            await game.frame(fresh=True)
        panel = panels[game.current.video_frames - 1]
        if image and panel is PERMIT:
            return await VisualGame.texts(game, region)
        x, y, w, h = region
        return [p for p in panel if x <= p.x <= x + w and y <= p.y <= y + h]

    frames.capture, game.vision.decode, game.texts = capture, decode, texts
    return game


async def test_reset_during_paid_opening_resumes_same_admission(tmp_path, monkeypatch):
    fee = modal("匹配成功后将扣除入场费20,000，是否继续？")
    live = wallet(board(), 6_373_527)
    path = os.environ.get("CLOUD_NTE_AUCTION_PERMIT_FRAME")
    game = replay(
        tmp_path,
        monkeypatch,
        hall(),
        fee,
        fee,
        PERMIT,
        [],
        RECEIPT,
        live,
        live,
        live,
        image=Path(path).read_bytes() if path else None,
    )
    settings = AuctionConfig(mode="red", venue="真珠场")
    active = session.AuctionSession(game, settings)
    active.book = Mock()
    active.controls.button = AsyncMock()
    monkeypatch.setattr(session, "board_controls_visible", lambda f: f.video_frames == 7)
    monkeypatch.setattr(task, "board_texts", AsyncMock(return_value=live))

    async def run(*args, **kwargs):
        return await active.join(Screen("lobby", "", venue="真珠场", assets=6_393_527), [], 16)

    monkeypatch.setattr(session, "run_session", run)
    result, pair = await task.auction(game, SimpleNamespace(auction=settings))
    assert (result.phase, result.round_no, result.assets) == ("bidding", 1, 6_373_527)
    assert [s.video_frames for s in pair] == [8, 9]
    active.book.admit.assert_called_once_with(16, 6_393_527, 20_000)
    active.book.action.assert_called_once()
    assert [c.args[2] for c in active.controls.button.await_args_list] == ["开始匹配", "确认"]
    claim, close = game.tap.await_args_list
    assert claim.args == pytest.approx((0.5, 0.902), abs=0.002)
    assert close.args == pytest.approx((0.36, 0.83))
    game.press.assert_not_awaited()
    assert game._frame_handler is None


@pytest.mark.parametrize("stage", ["hall", "warehouse", "showcase", "post_reveal", "keyboard"])
async def test_reset_between_samples_discards_old_controls(tmp_path, monkeypatch, stage):
    game = replay(tmp_path, monkeypatch, [], PERMIT, RECEIPT, hall(), hall())
    active = session.AuctionSession(game, AuctionConfig(mode="red"))
    with game.handle_frames(task._handle_reset):
        if stage == "warehouse":
            _, pair = await warehouse._capture(active, scan=True)
        elif stage == "showcase":
            await game.frame(fresh=True)
            assert (await game.wait_text("即刻落槌", (0.04, 0.025, 0.12, 0.06))).x == 0.09
        elif stage == "post_reveal":
            await game.frame(fresh=True)
            monkeypatch.setattr(session, "board_controls_visible", lambda f: f.video_frames == 4)
            assert await active._probe_post_reveal(2) == "board"
        elif stage == "keyboard":
            monkeypatch.setattr(task, "check_notice", AsyncMock(return_value=True))
            monkeypatch.setattr(task, "keypad_lines", lambda *_: [])
            _, pair, _ = await task.read_pair(game, scene="echo", keypad=True)
        else:
            _, pair = await active.lobby(assets=1_200_000, after_exit=True)
        if stage in {"warehouse", "hall", "keyboard"}:
            assert [s.video_frames for s in pair] == [4, 5]
    assert game.tap.await_count == 2
    game.press.assert_not_awaited()


async def test_reset_mid_scroll_uses_two_post_reset_grids(tmp_path, monkeypatch):
    game = replay(tmp_path, monkeypatch, [], PERMIT, RECEIPT, board(), board())
    active = session.AuctionSession(game, AuctionConfig(mode="red"))
    monkeypatch.setattr(scan, "_same_anchors", lambda *_: True)
    monkeypatch.setattr(scan, "board_grid", lambda f: f.video_frames)
    with game.handle_frames(task._handle_reset):
        grids = await scan._peek(active, Screen("bidding", "", seat_no=2), frame_with_seat(2))
    assert grids == (4, 5)
    assert game.tap.await_count == 2


async def test_reset_mid_settlement_keeps_only_fresh_price_and_value(tmp_path, monkeypatch):
    card = final_card(price=582_001, value=609_871)
    game = replay(tmp_path, monkeypatch, final_card(), PERMIT, RECEIPT, card, card)
    active = session.AuctionSession(game, AuctionConfig(mode="red"))
    monkeypatch.setattr(task, "card_numbers", lambda frame, vision, hits, numbers: hits)
    with game.handle_frames(task._handle_reset):
        end, pair = await active.read(settling=True)
    assert (end.phase, end.sale_price, end.actual_value) == ("settlement", 582_001, 609_871)
    assert [s.video_frames for s in pair] == [4, 5]
    assert game.tap.await_count == 2


async def test_reset_above_sale_receipt_preserves_exact_paired_credit(tmp_path, monkeypatch):
    credit = [*RECEIPT, hit("498,808", 0.5, 0.581)]
    game = replay(tmp_path, monkeypatch, [], PERMIT, RECEIPT, credit, credit)
    game.markers.side_effect = [[], [hit("pearl_currency", 0.5, 0.54)]]
    active = session.AuctionSession(game, AuctionConfig(mode="red"))
    with game.handle_frames(task._handle_reset):
        await sale.verify_sale_popup(active, 498_808)
    assert active.controls.last_sample.video_frames == 5
    assert game.tap.await_count == 2
    game.press.assert_not_awaited()


@pytest.mark.parametrize(
    "panel", [PERMIT[:1], PERMIT[1:], RECEIPT, PERMIT + [hit("确认购买", 0.5, 0.5)]]
)
async def test_reset_never_claims_from_one_anchor_or_unrelated_modal(tmp_path, monkeypatch, panel):
    game = replay(tmp_path, monkeypatch, panel)
    with game.handle_frames(task._handle_reset):
        assert not (await game.frame(fresh=True)).after_interruption
    game.tap.assert_not_awaited()
    game.press.assert_not_awaited()


async def test_reset_keeps_currency_receipt_for_original_accounting(tmp_path, monkeypatch):
    game = replay(tmp_path, monkeypatch, PERMIT, RECEIPT)
    game.markers.return_value = [hit("pearl_currency", 0.5, 0.54)]
    with game.handle_frames(task._handle_reset):
        frame = await game.frame(fresh=True)
    assert frame.video_frames == 2 and frame.after_interruption
    assert await game.texts() == RECEIPT
    game.tap.assert_awaited_once_with(0.5, 0.902, settle=1.5)


@pytest.mark.parametrize("case", ["old_receipt", "missed_close", "no_receipt"])
async def test_reset_only_retries_a_matching_non_currency_receipt(tmp_path, monkeypatch, case):
    panels = [PERMIT, RECEIPT, RECEIPT, hall()] if case != "no_receipt" else [PERMIT, hall()]
    game = replay(tmp_path, monkeypatch, *panels)
    if case == "old_receipt":
        game.markers.side_effect = [[], [hit("pearl_currency", 0.5, 0.54)]]
    with game.handle_frames(task._handle_reset):
        frame = await game.frame(fresh=True)
    assert frame.after_interruption
    assert frame.video_frames == {"old_receipt": 3, "missed_close": 4, "no_receipt": 2}[case]
    assert game.tap.await_count == frame.video_frames - 1
    game.press.assert_not_awaited()


async def test_reset_respects_account_guard_and_unwinds_scope(tmp_path, monkeypatch):
    forced = PERMIT + [hit("账号已在其他设备登录，此客户端被强制下线", 0.5, 0.5)]
    game = replay(tmp_path, monkeypatch, forced, PERMIT)
    with pytest.raises(TaskError) as error:
        await task.auction(game, SimpleNamespace(auction=AuctionConfig(mode="red")))
    assert error.value.code == "account_in_use"
    game.browser.input.release.assert_awaited_once()
    await game.frame(fresh=True)
    game.tap.assert_not_awaited()


async def test_reset_disabled_for_read_only_auction(tmp_path, monkeypatch):
    game = replay(tmp_path, monkeypatch, PERMIT, PERMIT, PERMIT)
    with pytest.raises(TaskError) as error:
        await task.auction(game, SimpleNamespace(auction=AuctionConfig()))
    assert error.value.code == "auction_state_unknown"
    game.tap.assert_not_awaited()


async def test_private_reset_capture_replays_both_anchors(tmp_path, monkeypatch):
    path = os.environ.get("CLOUD_NTE_AUCTION_PERMIT_FRAME")
    if not path:
        pytest.skip("Set CLOUD_NTE_AUCTION_PERMIT_FRAME to replay the private 05:00 capture")
    game = replay(tmp_path, monkeypatch, PERMIT, RECEIPT, hall(), image=Path(path).read_bytes())
    with game.handle_frames(task._handle_reset):
        frame = await game.frame(fresh=True)
    assert frame.after_interruption and frame.video_frames == 3
    assert 0.89 < game.tap.await_args_list[0].args[1] < 0.92
    assert game.tap.await_count == 2
    game.press.assert_not_awaited()
