import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call

import pytest

from cloud_nte.game import runner
from cloud_nte.game.common.results import skip
from cloud_nte.game.common.visual import GameFrame, TextHit
from cloud_nte.game.modules.daily import redeem
from cloud_nte.orchestration.tasks import TASKS
from cloud_nte.planning.routine import DEFAULT_STEPS, RoutineConfig
from cloud_nte.runtime.browser import TaskError


def pending(code="Ns_2026-A", **kwargs):
    return {"region": "国服", "status": "unredeemed", "code": code, "expires_at": None, **kwargs}


def hit(label, x=.5, y=.5, score=.99):
    return TextHit(label, score, x, y, .1, .04)


PHONE = [hit("设置", .88, .87)]
SETTINGS = [hit("设置", .09, .06), hit("账户", .12, .54)]
ACCOUNT = [*SETTINGS, hit("兑换码", .35, .46), hit("兑换", .83, .46)]
FORM = [hit("请输入兑换码"), hit("兑换", .59, .68)]
ENTRY = [PHONE, SETTINGS, ACCOUNT, FORM]


def typed(code):
    return [hit(code), FORM[1]]


def mock_game(monkeypatch, screens, feedback=()):
    # Every banner disappears before the final frame of its burst. Require the
    # entire burst to have been captured before the first potentially slow OCR.
    monkeypatch.setattr(redeem, "asyncio", SimpleNamespace(sleep=AsyncMock(), to_thread=asyncio.to_thread))
    frames = [GameFrame(text, b"", 1280, 720, 0) for label in feedback
              for text in ("", label, "", "", "", "")]

    def ocr(pixels, roi):
        assert game.frame.await_count % 6 == 0 or game.frame.await_count == len(frames) + 1
        assert roi == (256, 57, 768, 482)
        return {"texts": [pixels], "scores": [.99]}

    game = SimpleNamespace(
        ctx=SimpleNamespace(emit=Mock(), cancel_requested=lambda: False),
        phone=AsyncMock(), texts=AsyncMock(side_effect=[[], *screens]), current=None,
        tap=AsyncMock(), press=AsyncMock(), checkpoint=AsyncMock(), dismiss_reward=AsyncMock(),
        browser=SimpleNamespace(page=SimpleNamespace(keyboard=SimpleNamespace(type=AsyncMock())),
                                input=SimpleNamespace(release=AsyncMock())),
        frame=AsyncMock(side_effect=[*frames, GameFrame("", b"", 1280, 720, 0)]), vision=SimpleNamespace(text=ocr),
        capture_evidence=AsyncMock(return_value="evidence.png"),
    )
    return game


async def test_no_eligible_code_skips_before_game_or_cloud(monkeypatch):
    excluded = [pending(region="国际服"), pending(remote_status="expired"),
                pending(expires_at="2022-01-03T00:00:00+08:00"), pending(expires_at="bad"),
                pending("code\ntext"), *(pending(status=s) for s in (
                    "ignored", "failed", "expired", "redeemed", "already_used", "unknown"))]
    assert await redeem.redeem_codes(None, pending_codes=excluded) == skip(redeem.NO_CODES, verified=True)
    assert "redeem" not in DEFAULT_STEPS
    monkeypatch.setattr(runner, "run_game", AsyncMock(side_effect=AssertionError("must not enter game")))
    ctx = SimpleNamespace(pending_redeem_codes=excluded, emit=Mock(), routine_config={"steps": ["redeem"]})
    task = TASKS["redeem_codes"]
    assert not task["schedulable"]
    assert (await task["run"](ctx, task["params"]()))["status"] == "skipped"
    assert (await runner.daily_task(ctx, None))["status"] == "skipped"
    ctx.plan_config = {"name": "可选", "modules": [{"kind": "redeem"}, {"kind": "gifts"}]}
    result = await runner.daily_task(ctx, None)
    assert result["status"] == "skipped" and result["steps"][0]["message"] == redeem.NO_CODES
    runner.run_game.assert_not_awaited()


@pytest.mark.parametrize(("screens", "taps"), [
    ([[]], 0),
    ([[hit("设置", score=.63)]], 0),
    ([PHONE, [hit("账户"), hit("兑换")]], 1),
    ([PHONE, FORM], 1),  # A matching form on an unverified page is insufficient.
    ([PHONE, ACCOUNT, [*FORM, hit("确定", .5, .72)]], 2),
    ([PHONE, [hit("设置", .09, .06), hit("退出登录")]], 1),
    ([PHONE, ACCOUNT, [hit("兑换码"), hit("确认")]], 2),
    ([PHONE, ACCOUNT, [FORM[0], hit("确认")]], 2),
    ([PHONE, ACCOUNT, [*FORM, hit("确认兑换", .52, .75)]], 2),
    ([PHONE, ACCOUNT, [*FORM, hit("领取成功", .5, .26)]], 2),
])
async def test_unverified_entry_captures_evidence_without_typing(monkeypatch, screens, taps):
    game = mock_game(monkeypatch, screens)
    with pytest.raises(TaskError) as exc:
        await redeem.redeem_codes(game, pending_codes=[pending()])
    assert exc.value.code == "redeem_entry_unverified" and exc.value.details["screenshot"]
    assert game.tap.await_count == taps
    game.browser.page.keyboard.type.assert_not_awaited()
    game.press.assert_not_awaited()
    game.capture_evidence.assert_awaited_once()


async def test_burst_receipts_are_immediate_and_mixed_results_do_not_replay(monkeypatch):
    codes = ["Ab_12-Z", "Used", "Old", "NoReply"]
    feedback = ["兑换成功，请前往邮件", "不能重复兑换", "无效兑换码", "请稍后再试"]
    popup = [hit("不能重复兑换"), hit("确定", .52, .7)]
    screens = [*ENTRY, typed(codes[0]), [hit("获得奖励")],
               typed(codes[0]), typed(codes[1]), popup,
               FORM, typed(codes[2]), [], FORM, typed(codes[3]), []]
    game = mock_game(monkeypatch, screens, feedback)
    outcomes = []

    async def record(receipt):
        assert game.browser.page.keyboard.type.await_count == len(outcomes) + 1
        assert game.frame.await_count == 6 * (len(outcomes) + 1) + (receipt["status"] == "failed")
        outcomes.append(receipt)

    rows = [pending(c) for c in codes] + [pending(c.lower()) for c in codes]
    result = await redeem.redeem_codes(game, pending_codes=rows, record_outcome=record)
    assert result.status == "partial" and not result.verified and "邮箱" in result.message
    assert result.details == dict(redeemed=1, already_used=1, expired=1, failed=1, outcomes=outcomes)
    assert [o["status"] for o in outcomes] == ["redeemed", "already_used", "expired", "failed"]
    assert [o["code"] for o in outcomes] == codes
    assert all(o["region"] == "国服" for o in outcomes)
    assert "请稍后再试" in outcomes[-1]["game_feedback"] and outcomes[-1]["screenshot"] == "evidence.png"
    assert [c.args[0] for c in game.browser.page.keyboard.type.await_args_list] == codes
    assert [c.args[0] for c in game.press.await_args_list] == ["Control+a", "Backspace"] * 4
    assert game.tap.await_args_list[:3] == [call(.88, .87), call(.12, .54), call(.83, .46)]
    assert game.tap.await_args_list.count(call(.59, .68, settle=.08)) == 4
    assert call(.52, .7) in game.tap.await_args_list
    game.dismiss_reward.assert_awaited_once()
    shot = game.capture_evidence.await_args
    assert shot.args == ("redeem_failed_4",) and shot.kwargs["required"]
    assert shot.kwargs["frame"].pixels == "请稍后再试"


async def test_feedback_timeout_records_failure_without_replaying(monkeypatch):
    game = mock_game(monkeypatch, [*ENTRY, typed("Slow"), []])
    game.frame.side_effect = TimeoutError
    result = await redeem.redeem_codes(game, pending_codes=[pending("Slow"), pending("SLOW")])
    assert result.status == "partial" and result.details["failed"] == 1
    (receipt,) = result.details["outcomes"]
    assert "超时" in receipt["game_feedback"] and receipt["screenshot"] == "evidence.png"
    game.browser.page.keyboard.type.assert_awaited_once()
    game.ctx.emit.assert_called_once_with({"type": "redeem_outcome", "details": receipt})


@pytest.mark.parametrize(("status", "phrases"), [
    ("redeemed", ["兑换 成功", "领取成功", "奖励已发放", "请前往邮件"]),
    ("already_used", ["已使用", "已兑换", "重复", "不能重复", "已领取"]),
    ("expired", ["已过期", "已失效", "无效", "不存在", "兑换码错误"]),
    (None, ["获得奖励", "已提交", "未兑换成功", "输入兑换码", ""]),
])
def test_feedback_requires_explicit_phrase(status, phrases):
    assert all(redeem._classify(label) == status for label in phrases)


async def test_retry_requires_explicit_choice_and_preserves_case(monkeypatch):
    row = pending(status="failed")
    game = mock_game(monkeypatch, [*ENTRY, typed(row["code"]), []], ["已兑换"])
    result = await redeem.redeem_codes(game, runner.RedeemParams(retry_failed=True), pending_codes=[row])
    assert result.verified and result.status == "succeeded"
    assert result.details["already_used"] == 1
    game.ctx.emit.assert_called_once_with({"type": "redeem_outcome", "details": result.details["outcomes"][0]})


async def test_wrong_code_readback_or_changed_confirm_never_submits(monkeypatch):
    for hits in (typed("WRONG"), [hit("Right"), hit("兑换", .71, .7)]):
        game = mock_game(monkeypatch, [*ENTRY, hits])
        with pytest.raises(TaskError, match="未提交"):
            await redeem.redeem_codes(game, pending_codes=[pending("Right")])
        assert game.tap.await_count == 4
        game.frame.assert_not_awaited()


async def test_occupied_before_phone_or_after_reservation_blocks_input(monkeypatch):
    occupied = hit("账号已在其他设备登录，此客户端被强制下线")
    game = mock_game(monkeypatch, [])
    game.texts.side_effect = [[occupied]]
    with pytest.raises(TaskError, match="强制下线"):
        await redeem.redeem_codes(game, pending_codes=[pending()])
    game.phone.assert_not_awaited()
    game = mock_game(monkeypatch, [*ENTRY, typed("First"), [occupied]])
    game.ctx.persist_state = AsyncMock()
    with pytest.raises(TaskError, match="强制下线"):
        await redeem.redeem_codes(game, pending_codes=[pending("First")])
    game.ctx.persist_state.assert_awaited_once()
    assert game.tap.await_count == 4


async def test_interruption_after_first_receipt_stops_all_input(monkeypatch):
    occupied = hit("账号已在其他设备登录，此客户端被强制下线")
    game = mock_game(monkeypatch, [*ENTRY, typed("First"), [occupied]], ["兑换成功"])
    issued = []
    with pytest.raises(TaskError) as exc:
        await redeem.redeem_codes(game, pending_codes=[pending("First"), pending("Next")], record_outcome=issued.append)
    assert exc.value.status == "waiting_login" and exc.value.code == "account_in_use"
    assert len(issued) == 1 and issued[0]["status"] == "redeemed"
    game.browser.input.release.assert_awaited_once()
    game.browser.page.keyboard.type.assert_awaited_once()


async def test_cancellation_and_denied_reservation_never_submit(monkeypatch):
    game = mock_game(monkeypatch, [*ENTRY, typed("First")])
    game.ctx.cancel_requested = lambda: True
    with pytest.raises(TaskError) as exc:
        await redeem.redeem_codes(game, pending_codes=[pending("First")])
    assert exc.value.status == "cancelled"
    game.phone.assert_not_awaited()
    game.ctx.cancel_requested = lambda: False
    game.ctx.persist_state = AsyncMock(side_effect=TaskError("redeem_selection_changed", "已忽略"))
    with pytest.raises(TaskError, match="已忽略"):
        await redeem.redeem_codes(game, pending_codes=[pending("First")])
    game.ctx.persist_state.assert_awaited_once_with("redeem_pending", "First", pending("First"))
    assert game.tap.await_count == 4


async def test_repeated_plan_module_consumes_pending_snapshot_once(monkeypatch):
    game = mock_game(monkeypatch, [*ENTRY, typed("Once"), []], ["兑换成功"])
    game.ctx.pending_redeem_codes = [pending("Once")]
    result = await runner.execute_steps(game, RoutineConfig(), ["redeem", "redeem"])
    assert [s["status"] for s in result["steps"]] == ["succeeded", "skipped"]
    game.phone.assert_awaited_once()
    game.browser.page.keyboard.type.assert_awaited_once()
