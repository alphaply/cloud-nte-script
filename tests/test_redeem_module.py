import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call

import pytest

from cloud_nte.game import runner
from cloud_nte.game.common.results import skip
from cloud_nte.game.common.visual import GameFrame, TextHit, VisualGame
from cloud_nte.game.modules.daily import redeem
from cloud_nte.orchestration.tasks import TASKS
from cloud_nte.planning.routine import DEFAULT_STEPS, RoutineConfig
from cloud_nte.runtime.browser import TaskError
from cloud_nte.runtime.vision import Vision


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
        assert game.frame.await_count % 6 == 0
        assert roi == (256, 57, 768, 482)
        return {"texts": [pixels], "scores": [.99]}

    game = SimpleNamespace(
        ctx=SimpleNamespace(emit=Mock(), cancel_requested=lambda: False),
        phone=AsyncMock(), ensure_map=AsyncMock(), texts=AsyncMock(side_effect=[[], *screens]), current=None,
        tap=AsyncMock(), press=AsyncMock(), checkpoint=AsyncMock(), dismiss_reward=AsyncMock(),
        browser=SimpleNamespace(page=SimpleNamespace(keyboard=SimpleNamespace(type=AsyncMock())),
                                input=SimpleNamespace(release=AsyncMock())),
        frame=AsyncMock(side_effect=frames), vision=SimpleNamespace(text=ocr),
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


def phone_screen(height=1080, *, dots=3):
    import cv2
    import numpy as np

    pixels = np.zeros((1080, 1920, 3), dtype=np.uint8)
    for index in range(dots):
        cv2.circle(pixels, (1787 + 10 * index, 185), 3, (187, 187, 187), -1)
    width = height * 16 // 9
    return GameFrame(cv2.resize(pixels, (width, height)), b"", width, height, 0)


GRID = [hit("环期赏令", .929, .493), hit("都市大亨", .869, .493), hit("编队", .869, .771)]
MORE = [hit("编辑资料", .837, .179), hit("兑换码", .837, .256), hit("复制UID", .837, .332)]
# Selected OCR hits from the three ccf13213 failure frames. The expanded menu
# obscures 都市大亨 and clips 环期赏令, but its own 兑换码 entry remains clear.
EXPANDED = [
    hit("编辑资料", .83698, .17870, .9963), hit("兑换码", .83672, .25556, .9959),
    hit("复制UID", .83620, .33241, .9976), hit("脱离卡死", .83698, .41019, .9902),
    hit("手机装饰", .83672, .48611, .9987), hit("期赏令", .93516, .49213, .9823),
    hit("编队", .86875, .77083, .9986),
]


def phone_form(value="请输入兑换码"):
    field = [hit(value, .31, .518)] if value else []
    return [hit("兑换码", .5, .313), *field, hit("取消", .365, .703), hit("确认", .635, .703)]


@pytest.mark.parametrize("banner", ["兑换成功，请稍后前往邮箱领取。", ""])
async def test_phone_submission_finishes_without_rechecking_closed_dialog(monkeypatch, banner):
    screens = [GRID, MORE, phone_form(), phone_form("MIRTH"), phone_form("MIRTH")]
    if not banner:
        screens.append(EXPANDED)
    game = mock_game(monkeypatch, screens, [banner])
    game.current = phone_screen()
    game.ctx.persist_state = AsyncMock()
    result = await redeem.redeem_codes(game, pending_codes=[pending("MIRTH"), pending("COMEBACK", region="国际服")])
    assert result.verified and result.details["redeemed"] == 1
    assert game.ctx.persist_state.await_args_list == [
        call("redeem_pending", "MIRTH", pending("MIRTH")),
        call("redeem_outcome", "MIRTH", dict(code="MIRTH", region="国服", status="redeemed",
                                            game_feedback=banner or "已确认提交，兑换码弹窗已关闭")),
    ]
    assert game.texts.await_count == len(screens) + 1
    assert game.tap.await_args_list.count(call(.635, .703, settle=.08)) == 1
    game.ensure_map.assert_awaited_once()
    game.capture_evidence.assert_not_awaited()


@pytest.mark.parametrize(("last", "status"), [
    ([*EXPANDED, hit("兑换码已过期")], "expired"),
    ([*EXPANDED, *phone_form("MIRTH")], "failed"),
    ([EXPANDED[1]], "failed"),
    ([], "failed"),
])
async def test_missing_banner_requires_actual_return_to_phone_menu(monkeypatch, last, status):
    game = mock_game(monkeypatch, [GRID, MORE, phone_form(), phone_form("MIRTH"), last], [""])
    game.current = phone_screen()
    result = await redeem.redeem_codes(game, pending_codes=[pending("MIRTH")])
    assert result.details[status] == 1
    assert game.tap.await_args_list.count(call(.635, .703, settle=.08)) == 1


@pytest.mark.parametrize(("banner", "last"), [
    ("未兑换成功", EXPANDED),
    ("请稍后再试", EXPANDED),
    ("", [*EXPANDED, hit("兑换失败")]),
])
async def test_return_to_phone_never_overrides_an_error(monkeypatch, banner, last):
    game = mock_game(monkeypatch, [GRID, MORE, phone_form(), phone_form("MIRTH"), last], [banner])
    game.current = phone_screen()
    result = await redeem.redeem_codes(game, pending_codes=[pending("MIRTH")])
    assert result.status == "partial" and result.details["failed"] == 1
    assert (banner or "兑换失败") in result.details["outcomes"][0]["game_feedback"]
    game.browser.page.keyboard.type.assert_awaited_once()


@pytest.mark.parametrize("height", [720, 1080, 1440])
async def test_live_phone_menu_submits_once_and_records_expiry(monkeypatch, height):
    code = "DemoCODE1105"
    banner = "兑换码未在有效期内"
    # The field may be split, misread or completely absent from OCR.
    screens = [GRID, MORE, phone_form(), phone_form("DemoC0DE11O5"), phone_form(None)]
    game = mock_game(monkeypatch, screens, [banner])
    game.current = phone_screen(height)
    game.ctx.persist_state = AsyncMock()
    result = await redeem.redeem_codes(game, pending_codes=[pending(code)])
    assert result.details["expired"] == 1 and "邮箱" not in result.message
    assert game.ctx.persist_state.await_args_list == [
        call("redeem_pending", code, pending(code)),
        call("redeem_outcome", code, dict(code=code, region="国服", status="expired", game_feedback=banner)),
    ]
    game.browser.page.keyboard.type.assert_awaited_once_with(code, delay=55)
    assert game.tap.await_args_list == [
        call(1797 / 1920, 185 / 1080), call(.837, .256),
        call(.31, .518, settle=.8), call(.635, .703, settle=.08),
    ]


@pytest.mark.parametrize("profile", ["low_cpu", "balanced"])
async def test_phone_caret_does_not_block_confirmation(monkeypatch, profile):
    import numpy as np

    from cloud_nte.core.config import Settings

    runtime = Settings().runtime_dir
    if not (runtime / "ocr-config.yaml").is_file():
        pytest.skip("Prepare the pinned OCR runtime first")
    # Only the four labels from the failure frame, including the blinking caret.
    tiles = Vision.decode((Path(__file__).parent / "fixtures/redeem_caret.png").read_bytes())
    frame = phone_screen()
    frame.pixels[:] = 230
    for tile, (x, y) in zip(np.vsplit(tiles, 4), [(885, 306), (485, 527), (625, 728), (1145, 728)]):
        frame.pixels[y:y + 62, x:x + 150] = tile
    reader = SimpleNamespace(current=frame, vision=Vision(runtime, profile=profile),
                             ctx=SimpleNamespace(emit=Mock()),
                             browser=SimpleNamespace(frames=SimpleNamespace(last_latency_ms=0)))
    hits = await VisualGame.texts(reader)
    assert {"兑换码", "取消", "确认"} <= {h.text for h in hits}
    game = mock_game(monkeypatch, [GRID, MORE, phone_form(), hits, hits], ["兑换成功"])
    game.current = phone_screen()
    game.ctx.persist_state = AsyncMock()
    result = await redeem.redeem_codes(game, pending_codes=[pending("MIRTH")])
    assert result.details["redeemed"] == 1
    confirm = next(h for h in hits if h.text == "确认")
    assert game.tap.await_args_list.count(call(confirm.x, confirm.y, settle=.08)) == 1
    game.browser.page.keyboard.type.assert_awaited_once_with("MIRTH", delay=55)


@pytest.mark.parametrize(("grid", "dots"), [
    (GRID, 0), (GRID, 2), (GRID[:-1], 3), ([*GRID, GRID[-1]], 3),
    ([*GRID[:-1], hit("编队", .869, .771, .89)], 3),
    ([*GRID[:-1], hit("编队", .78, .77)], 3),
])
async def test_unverified_phone_menu_never_clicks_the_dock(monkeypatch, grid, dots):
    game = mock_game(monkeypatch, [grid])
    game.current = phone_screen(dots=dots)
    with pytest.raises(TaskError, match="设置入口"):
        await redeem._open_form(game)
    game.tap.assert_not_awaited()


@pytest.mark.parametrize(("screens", "taps"), [
    ([MORE[1:]], 1),
    ([[*MORE, MORE[1]]], 1),
    ([MORE, phone_form()[1:]], 2),
    ([MORE, [*phone_form()[:2], phone_form()[-1]]], 2),
    ([MORE, [*phone_form(), hit("确定")]], 2),
    ([MORE, phone_form(), phone_form()], 3),
    ([MORE, phone_form(), phone_form("MIRTHI")[:-1]], 3),
    ([MORE, phone_form(), phone_form("MIRTHI")[1:]], 3),
    ([MORE, phone_form(), [*phone_form("MIRTHI"), hit("确认", .5, .75)]], 3),
    ([MORE, phone_form(), [*phone_form("MIRTHI")[:-1], hit("确认", .675, .703)]], 3),
    ([MORE, phone_form(), phone_form("Right"), [*phone_form("Right"), hit("兑换码未在有效期内")]], 3),
])
async def test_phone_requires_verified_dialog_before_submission(monkeypatch, screens, taps):
    game = mock_game(monkeypatch, [GRID, *screens])
    game.current = phone_screen()
    game.ctx.persist_state = AsyncMock()
    with pytest.raises(TaskError, match="未"):
        await redeem.redeem_codes(game, pending_codes=[pending("Right")])
    assert game.tap.await_count == taps
    game.frame.assert_not_awaited()


@pytest.mark.browser
async def test_cloud_editor_transfers_only_verified_text_without_refocusing_game(monkeypatch, tmp_path):
    from cloud_nte.core.config import Settings
    from cloud_nte.runtime.browser import BrowserSession

    chrome = Settings().chrome_path
    if not chrome.exists():
        pytest.skip("Prepare the pinned browser runtime first")
    async with BrowserSession(chrome, tmp_path / "redeem") as browser:
        await browser.context.set_offline(True)
        page = browser.page
        await page.set_content("""
            <style>
              * { margin:0; padding:0; box-sizing:border-box }
              #gameVideo video, .cover-panel { position:absolute; inset:0; width:100%; height:100% }
              .input-panel { position:absolute; display:flex; height:5.56vh; width:100% }
              input { width:82.5% } a { width:8.75% }
            </style>
            <div id="gameVideo"><video></video></div>
            <div class="input-layer"><div class="cover-panel"></div>
              <div class="input-panel"><input type="text" value="existing">
                <a class="btn confirm">确认</a><a class="btn cancel">取消</a>
              </div>
            </div>
            <script>
              window.actions = [];
              const field = document.querySelector('input');
              field.oninput = () => actions.push(field.value.length);
              document.querySelector('.confirm').onclick = () => {
                actions.push('transfer');
                document.querySelector('.input-layer').hidden = true;
              };
            </script>
        """)
        game = mock_game(monkeypatch, [])
        game.browser = browser
        with pytest.raises(TaskError, match="非空"):
            await redeem._type_code(game, "Test1")
        assert await page.evaluate("actions") == []
        await page.locator("input").evaluate("field => { field.value = ''; field.maxLength = 3 }")
        with pytest.raises(TaskError, match="未发送"):
            await redeem._type_code(game, "Test1")
        assert await page.evaluate("actions") == [1, 2, 3]
        await page.locator("input").evaluate(
            "field => { field.value = ''; field.maxLength = 8; actions.length = 0 }"
        )
        await redeem._type_code(game, "Test1")
        game.press.assert_not_awaited()
        assert await page.evaluate("actions") == [1, 2, 3, 4, 5, "transfer"]
        await page.evaluate("""() => {
            document.querySelector('.input-layer').hidden = false;
            document.querySelector('input').value = 'MIRH';
            actions.length = 0;
        }""")
        await redeem._type_code(game, "MIRTH", replace=True)
        assert await page.evaluate("actions") == [0, 1, 2, 3, 4, 5, "transfer"]


async def test_burst_receipts_are_immediate_and_mixed_results_do_not_replay(monkeypatch):
    codes = ["Ab_12-Z", "Used", "Old", "NoReply"]
    feedback = ["兑换成功，请前往邮件", "不能重复兑换", "兑换码已过期", "请稍后再试"]
    popup = [hit("不能重复兑换"), hit("确定", .52, .7)]
    screens = [*ENTRY, typed(codes[0]), [hit("获得奖励")],
               typed(codes[0]), typed(codes[1]), popup,
               FORM, typed(codes[2]), FORM, typed(codes[3]), []]
    game = mock_game(monkeypatch, screens, feedback)
    outcomes = []

    async def record(receipt):
        assert game.browser.page.keyboard.type.await_count == len(outcomes) + 1
        assert game.frame.await_count == 6 * (len(outcomes) + 1)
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
    ("already_used", ["已使用", "兑换码已经被使用", "已兑换", "重复", "不能重复", "已领取"]),
    ("expired", ["兑换码未在有效期内", "已过期", "已失效", "无效", "不存在", "兑换码错误", "兑换失败，兑换码已过期"]),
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


async def test_visible_placeholder_or_changed_confirm_never_submits(monkeypatch):
    for hits in (FORM, [hit("Right"), hit("兑换", .71, .7)]):
        game = mock_game(monkeypatch, [*ENTRY, hits])
        with pytest.raises(TaskError, match="未提交") as error:
            await redeem.redeem_codes(game, pending_codes=[pending("Right")])
        assert error.value.details == {"screenshot": "evidence.png", "button_verified": hits == FORM,
                                       "placeholder_visible": hits == FORM}
        assert game.tap.await_count == 4
        game.frame.assert_not_awaited()


@pytest.mark.parametrize(("invalid", "reply", "status"), [
    ("兑换码无效", "兑换成功", "redeemed"),
    ("兑换码无效，请重新输入", "兑换成功", "redeemed"),
    ("该兑换码不存在", "已经兑换，不能重复兑换", "already_used"),
    ("不存在", "已领取", "already_used"),
    ("无效兑换码", "兑换码无效", "expired"),
])
async def test_invalid_code_retypes_once_and_records_only_final_reply(monkeypatch, invalid, reply, status):
    code = "MIRTH"
    partial = phone_form("MIRH")
    popup = [hit(invalid), hit("确定", .5, .72)]
    screens = [GRID, MORE, phone_form(), partial, partial, popup, partial, phone_form("MIRTHI")]
    game = mock_game(monkeypatch, screens, [invalid, reply])
    game.current = phone_screen()
    game.ctx.persist_state = AsyncMock()
    result = await redeem.redeem_codes(game, pending_codes=[pending(code)])
    assert result.verified and result.details[status] == 1
    assert game.ctx.persist_state.await_args_list == [
        call("redeem_pending", code, pending(code)),
        call("redeem_outcome", code, dict(code=code, region="国服", status=status, game_feedback=reply)),
    ]
    assert game.browser.page.keyboard.type.await_args_list == [call(code, delay=55)] * 2
    assert [a.args[0] for a in game.press.await_args_list] == ["Control+a", "Backspace"] * 2
    assert game.tap.await_args_list.count(call(.635, .703, settle=.08)) == 2
    assert call(.5, .72) in game.tap.await_args_list


@pytest.mark.parametrize("reply", ["兑换码已过期", "兑换码错误", "网络连接无效", "账号不存在"])
def test_other_expiry_or_error_messages_never_trigger_retyping(reply):
    assert not redeem._invalid_code({"status": "expired", "game_feedback": reply})


async def test_invalid_twice_continues_with_the_next_code(monkeypatch):
    first, second = "ABCD", "ABCDE1"
    screens = [*ENTRY, typed("ABC"), typed("ABC"), typed(first), FORM, typed("ABCDEI")]
    game = mock_game(monkeypatch, screens, ["兑换码不存在", "兑换码无效", "兑换成功"])
    result = await redeem.redeem_codes(game, pending_codes=[pending(first), pending(second)])
    assert result.verified and result.details["expired"] == result.details["redeemed"] == 1
    assert [a.args[0] for a in game.browser.page.keyboard.type.await_args_list] == [first, first, second]
    assert [o["code"] for o in result.details["outcomes"]] == [first, second]


async def test_invalid_toast_on_expanded_menu_reopens_instead_of_replaying_confirm(monkeypatch):
    screens = [GRID, MORE, phone_form(), phone_form("MIRH"),
               [*EXPANDED, hit("兑换码不存在")], phone_form(), phone_form("MIRTH")]
    game = mock_game(monkeypatch, screens, ["兑换码不存在", "兑换成功"])
    game.current = phone_screen()
    result = await redeem.redeem_codes(game, pending_codes=[pending("MIRTH")])
    assert result.verified and result.details["redeemed"] == 1
    assert game.tap.await_args_list.count(call(.83672, .25556)) == 1
    assert game.tap.await_args_list.count(call(.635, .703, settle=.08)) == 2
    assert game.browser.page.keyboard.type.await_args_list == [call("MIRTH", delay=55)] * 2
    game.ctx.emit.assert_called_once()


@pytest.mark.parametrize("underlay", [phone_form("MIRH"), [phone_form()[-1]]])
async def test_invalid_toast_waits_for_clear_dialog_and_stops_on_logout(monkeypatch, underlay):
    occupied = hit("账号已在其他设备登录，此客户端被强制下线")
    toast = [*underlay, hit("兑换码不存在")]
    screens = [GRID, MORE, phone_form(), phone_form(None), toast, [occupied]]
    game = mock_game(monkeypatch, screens, ["兑换码不存在"])
    game.current = phone_screen()
    with pytest.raises(TaskError) as error:
        await redeem.redeem_codes(game, pending_codes=[pending("MIRTH")])
    assert error.value.code == "account_in_use"
    game.browser.page.keyboard.type.assert_awaited_once()
    assert sum(a.args == (.635, .703) for a in game.tap.await_args_list) == 1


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
