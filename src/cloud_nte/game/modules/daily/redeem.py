"""Redeem selected catalog codes and use the game's response as the receipt."""

import asyncio
import inspect
import re
import time
from types import SimpleNamespace

from cloud_nte.core.remote_catalog import code_expired
from cloud_nte.game.common.account_guard import NOTICE_REGION, stop_if_account_in_use
from cloud_nte.game.common.cloud_editor import editor_state
from cloud_nte.game.common.results import StepResult, complete, skip
from cloud_nte.game.common.visual import FULL, REWARD_TITLES, VisualGame, normalized_text, pixel_roi
from cloud_nte.runtime.browser import TaskError

NO_CODES = "没有待领取的国服兑换码"
FEEDBACK_REGION = (.20, .08, .60, .67)
FEEDBACK = {
    "expired": ("已过期", "已失效", "未在有效期内", "无效", "不存在", "兑换码错误"),
    "already_used": ("已使用", "已经被使用", "已兑换", "重复", "已领取"),
    "redeemed": ("兑换成功", "领取成功", "已发放", "请前往邮件"),
}
ENTRY = {"兑换码", "礼包兑换", "兑换码兑换", "兑换中心"}
SUBMIT = {"兑换", "确认兑换", "确定兑换", "立即兑换"}
ACCOUNT = {"账户", "账号", "账户设置", "账号设置"}
SETTINGS = {"设置", "游戏设置", "系统设置"}
PHONE_MORE = (1797 / 1920, 185 / 1080)
PLACEHOLDER = re.compile(r"(?:请)?输入(?:您的|你的)?(?:礼包)?兑换码[.。]*|请输入礼包码[.。]*")
REJECTED = re.compile(r"(?:未|没有|并非)(?:兑换成功|领取成功|已发放)|兑换失败|稍后再试")


def eligible_codes(rows, *, retry_failed=False):
    """Recheck expiry at execution time; queueing or entering the world may take minutes."""
    now = time.time()
    pending, seen = [], set()
    for row in rows or ():
        status = row.get("status")
        if status != "unredeemed" and not (retry_failed and status == "failed"):
            continue
        code = row.get("code")
        if (row.get("region") != "国服" or not isinstance(code, str)
                or not re.fullmatch(r"[A-Za-z0-9_-]{2,64}", code) or code.lower() in seen):
            continue
        remote = SimpleNamespace(status=row.get("remote_status"), expires_at=row.get("expires_at"))
        try:
            if code_expired(remote, now):
                continue
        except (TypeError, ValueError):
            continue
        seen.add(code.lower())
        pending.append(row)
    return pending


def _cancel_check(game):
    cancelled = getattr(game.ctx, "cancel_requested", None)
    if cancelled and cancelled():
        raise TaskError("cancelled", "已取消兑换，停止后续输入", "cancelled")


async def _unverified(game, message, **details):
    shot = await game.capture_evidence("redeem_entry_unverified", fresh=False, required=True)
    raise TaskError("redeem_entry_unverified", message, details={"screenshot": shot, **details})


async def _screen(game):
    _cancel_check(game)
    hits = await game.texts(FULL, fresh=True)
    if getattr(game.current, "stale", False):
        await _unverified(game, "未取得最新兑换画面，已停止操作")
    await stop_if_account_in_use(game, hits)
    _cancel_check(game)
    return [hit for hit in hits if hit.score >= .90]


def _unique(hits, labels):
    matches = [h for h in hits if normalized_text(h.text) in labels]
    return matches[0] if len(matches) == 1 else None


def _phone_more(frame, hits):
    """The current phone uses the profile ellipsis. Its dock gear opens audio settings."""
    if frame is None or frame.stale:
        return False
    for name, x, y in (("环期赏令", .929, .493), ("都市大亨", .869, .493), ("编队", .869, .771)):
        hit = _unique(hits, {name})
        if not hit or abs(hit.x - x) > .018 or abs(hit.y - y) > .025:
            return False
    import cv2

    # The three bright dots are 10 pixels apart on the reference 1080p frame.
    patch = frame.pixels[
        round(180 * frame.height / 1080) : round(190 * frame.height / 1080),
        round(1782 * frame.width / 1920) : round(1812 * frame.width / 1920),
    ]
    if not patch.size:
        return False
    row = cv2.resize(patch, (30, 10))[4:6].min(axis=2).mean(axis=0)
    return max(row[9], row[19]) < 95 and all(row[i : i + 2].mean() > 125 for i in (4, 14, 24))


def _phone_entry(hits):
    """The expanded menu covers two of the phone grid labels."""
    menu = [h for h in hits if h.score >= .90 and .75 < h.x < .92 and .13 < h.y < .54]
    entry = _unique(menu, {"兑换码"})
    profile = _unique(menu, {"编辑资料"})
    if (entry and profile and abs(entry.x - profile.x) < .025
            and .05 < entry.y - profile.y < .11 and not _dialog_visible(hits)):
        return entry


def _phone_code_dialog(hits, field=None, *, closing=False):
    """A generic 确认 is actionable only on the verified phone code dialog."""
    title = _unique(hits, {"兑换码"})
    field = field or _unique(hits, {"请输入兑换码"})
    cancel = _unique(hits, {"取消"})
    confirm = _unique(hits, {"确认"})
    if (
        title and abs(title.x - .50) < .05 and abs(title.y - .313) < .04
        and field and .26 < field.x < .74 and abs(field.y - .518) < .04
        and cancel and abs(cancel.x - .365) < .05 and abs(cancel.y - .703) < .04
        and confirm and abs(confirm.x - .635) < .05 and abs(confirm.y - cancel.y) < .025
        and (closing or not _has_feedback(hits))
        and not _dialog_visible([h for h in hits if h is not confirm])
    ):
        return field, confirm


def _form(hits):
    # A title reading “兑换码” alone is not evidence of an editable field.
    central = [h for h in hits if .2 < h.x < .8 and .18 < h.y < .86]
    fields = [h for h in central if PLACEHOLDER.fullmatch(normalized_text(h.text))]
    if len(fields) != 1:
        return None
    field = fields[0]
    button = _unique([h for h in central if h.y > field.y + .025 or (
        abs(h.y - field.y) <= .025 and h.x > field.x + .08)], SUBMIT)
    if button:
        return field, button


async def _open_form(game, previous=None, *, retry=False):
    if previous is None:
        # phone() may itself press Escape during map recovery.
        await stop_if_account_in_use(game, await game.texts(NOTICE_REGION, fresh=True))
        _cancel_check(game)
        try:
            await game.phone()
        except TaskError as exc:
            if exc.code != "game_page_not_recognized":
                raise
            await _unverified(game, "未确认手机菜单，已停止查找兑换入口")
        hits = await _screen(game)
    else:
        field, submitted, status = previous
        hits = await _next_screen(game, submitted, status, close_field=None if retry else field)

    entry = _phone_entry(hits)
    if not entry and _phone_more(game.current, hits):
        await game.tap(*PHONE_MORE)
        entry = _phone_entry(await _screen(game))
        if not entry:
            await _unverified(game, "手机更多菜单未确认兑换码入口")
    if entry:
        await game.tap(entry.x, entry.y)
        if form := _phone_code_dialog(await _screen(game)):
            return form
        await _unverified(game, "手机兑换码弹窗未确认，未输入兑换码")

    if previous is None:
        settings = _unique(hits, SETTINGS)
        if not settings:
            await _unverified(game, "手机菜单未确认更多或设置入口")
        await game.tap(settings.x, settings.y)
        hits = await _screen(game)
    elif confirm := _same_button(hits, field, submitted):
        return field, confirm

    # At most one account tab and one redemption entry. Never re-click a
    # transition that did not materialize, or a submit button with no field.
    account_opened = entry_opened = False
    for page in range(3):
        if page:
            hits = await _screen(game)
        if _has_feedback(hits) or _dialog_visible(hits):
            await _unverified(game, "页面仍有反馈或弹窗，已停止后续兑换")
        title = _unique([h for h in hits if h.y < .24], SETTINGS)
        if (previous is None and page == 0 and not title) or any(normalized_text(h.text) == "环期赏令" for h in hits):
            break
        if form := _form(hits):
            return form
        if not title or entry_opened:
            break
        entry = _unique(hits, ENTRY)
        action = _unique(hits, {"兑换"})
        account = _unique(hits, ACCOUNT)
        if entry and action and abs(entry.y - action.y) < .045 and action.x > entry.x:
            target = action
        elif entry and not action:
            target = entry
        elif action and not entry and account and action.x >= .8:
            target = action
        elif account and not account_opened and not action and not entry:
            account_opened = True
            await game.tap(account.x, account.y)
            continue
        else:
            break
        entry_opened = True
        await game.tap(target.x, target.y)
    await _unverified(game, "未确认设置页、兑换码输入框和兑换按钮，已停止操作")


def _classify(text):
    text = normalized_text(text)
    status = next((key for key, phrases in FEEDBACK.items() if any(p in text for p in phrases)), None)
    if status == "redeemed" and REJECTED.search(text):
        return None
    return status


def _has_feedback(hits):
    return any(.2 < h.x < .8 and .08 < h.y < .75 and _classify(h.text) for h in hits)


def _dialog_visible(hits):
    return any(.2 < h.x < .8 and normalized_text(h.text) in (*REWARD_TITLES, "确定", "确认", "知道了")
               for h in hits)


async def _type_code(game, code, *, replace=False):
    """The provider may put its own text input over the game video."""
    page = game.browser.page
    state = await editor_state(page)
    if not state:
        await game.press("Control+a", settle=.1)
        await game.press("Backspace", settle=.1)
        _cancel_check(game)
        await game.checkpoint()
        await page.keyboard.type(code, delay=55)
        return

    panel = page.locator(".input-layer .input-panel:visible")
    field = panel.locator('input[type="text"]:visible')
    transfer = panel.locator("a.btn.confirm:visible", has_text=re.compile(r"^\s*确认\s*$"))
    if (state != "empty" and not replace) or await field.count() != 1 or await transfer.count() != 1:
        await _unverified(game, "云端输入框非空或控件不明确，未输入兑换码")
    await game.checkpoint()
    if state == "filled":
        await field.fill("")
    await field.press_sequentially(code, delay=55)
    _cancel_check(game)
    if await editor_state(page) != "filled" or not await field.evaluate("(el, code) => el.value === code", code):
        await _unverified(game, "云端输入框未核对到完整兑换码，未发送至游戏")
    # This button transfers text to the game. Its own submit button is checked
    # against the video again before and after saving the pending receipt.
    await game.checkpoint()
    await transfer.click(timeout=1500, delay=90)
    await transfer.wait_for(state="hidden", timeout=2500)


def _same_button(hits, field, button):
    nearby = [h for h in hits if abs(h.x - button.x) < .035 and abs(h.y - button.y) < .035]
    if normalized_text(button.text) == "确认":
        form = _phone_code_dialog(hits, field)
        return form[1] if form and form[1] in nearby else None
    if not _has_feedback(hits) and not _dialog_visible(hits):
        return _unique(nearby, SUBMIT)


async def _confirm_button(game, field, button):
    hits = await _screen(game)
    # The blinking caret can turn MIRTH into MIRTHI. Verify the original dialog
    # and a cleared placeholder, leaving code validity to the server.
    confirm = _same_button(hits, field, button)
    empty = any(abs(h.y - field.y) < .04 and abs(h.x - field.x) < .20
                and PLACEHOLDER.fullmatch(normalized_text(h.text)) for h in hits)
    if not confirm or empty:
        await _unverified(game, "兑换码输入框仍为空或未确认原提交按钮，未提交",
                          button_verified=bool(confirm), placeholder_visible=empty)
    return confirm


def _invalid_code(outcome):
    """Only an explicit invalid/unknown code can justify retyping once."""
    if outcome["status"] != "expired":
        return False
    message = re.split(r"[,。!.]", normalized_text(outcome["game_feedback"]), maxsplit=1)[0]
    return bool(re.fullmatch(r"(?:(?:您输入的|该|此)?兑换码)?(?:无效(?:或不存在)?|不存在)|无效的?兑换码", message))


async def _feedback(game, number, *, phone):
    # Capture before OCR: a transient banner can disappear during the first OCR call.
    frames = []
    deadline = time.monotonic() + 3
    snippets = []
    evidence = None
    try:
        for _ in range(6):
            frames.append(await game.frame(fresh=True))
            if time.monotonic() >= deadline:
                break
            await asyncio.sleep(.2)
        for frame in frames:
            if frame.stale:
                continue
            roi = pixel_roi(FEEDBACK_REGION, frame.width, frame.height)
            result = await asyncio.to_thread(game.vision.text, frame.pixels, roi)
            for text, score in zip(result["texts"], result["scores"]):
                if text and text not in snippets:
                    snippets.append(text)
                    evidence = frame
                if score >= .85 and (status := _classify(text)):
                    return {"status": status, "game_feedback": text[:500]}
        # A late result takes precedence over a return to the expanded phone menu.
        hits = await game.texts(FULL, fresh=True)
        if not getattr(game.current, "stale", False):
            await stop_if_account_in_use(game, hits)
            for hit in hits:
                if not (.2 < hit.x < .8 and .08 < hit.y < .75 and hit.score >= .85):
                    continue
                if status := _classify(hit.text):
                    return {"status": status, "game_feedback": hit.text[:500]}
                if hit.text and hit.text not in snippets:
                    snippets.append(hit.text)
                    evidence = game.current
            if phone and _phone_entry(hits) and not any(REJECTED.search(normalized_text(s)) for s in snippets):
                return {"status": "redeemed", "game_feedback": "已确认提交，兑换码弹窗已关闭"}
    except TimeoutError:
        snippets.append("读取兑换反馈超时")
    shot = await game.capture_evidence(f"redeem_failed_{number}", frame=evidence, fresh=False, required=True)
    return {"status": "failed", "game_feedback": " · ".join(snippets)[:500] or "未识别到兑换反馈",
            "screenshot": shot}


async def _next_screen(game, submitted, status, *, close_field):
    """Only another submission needs a clear input surface."""
    hits = await _screen(game)
    if close_field and _phone_code_dialog(hits, close_field, closing=True):
        # Used codes can leave the old form under a toast. Escape returns to the expanded menu.
        await game.press("Escape")
    elif _unique([h for h in hits if .2 < h.x < .8 and .08 < h.y < .58], REWARD_TITLES):
        await game.dismiss_reward(fresh=False)
    elif _has_feedback(hits) and not _phone_entry(hits):
        button = _unique([h for h in hits if .30 < h.x < .70 and .5 < h.y < .85],
                         {"确定", "确认", "知道了"})
        # Never press the original submit button under a transient banner.
        if (button and (abs(button.x - submitted.x) >= .035 or abs(button.y - submitted.y) >= .035)
                and not any(normalized_text(h.text) == "取消" for h in hits)
                and any(.2 < h.x < .8 and h.y < button.y and _classify(h.text) == status for h in hits)):
            await game.tap(button.x, button.y)
        else:
            await asyncio.sleep(.35)
    else:
        return hits
    return await _screen(game)


async def _record(game, outcome, record_outcome):
    if record_outcome is not None:
        result = record_outcome(outcome)
        if inspect.isawaitable(result):
            await result
    elif getattr(game.ctx, "persist_state", None):
        await game.ctx.persist_state("redeem_outcome", outcome["code"], outcome)
    else:
        game.ctx.emit({"type": "redeem_outcome", "details": outcome})


async def redeem_codes(game: VisualGame, config=None, *, pending_codes=None, record_outcome=None):
    retry = config.get("retry_failed") if isinstance(config, dict) else getattr(config, "retry_failed", False)
    rows = eligible_codes(
        pending_codes if pending_codes is not None else getattr(game.ctx, "pending_redeem_codes", None),
        retry_failed=retry is True,
    )
    if not rows:
        return skip(NO_CODES, verified=True)
    if pending_codes is None:
        # Multiple instances of this module share one worker snapshot.
        game.ctx.pending_redeem_codes = []

    outcomes = []
    previous = None
    for row in rows:
        _cancel_check(game)
        if not eligible_codes([row], retry_failed=retry is True):
            continue
        code = row["code"]
        for attempt in range(2):
            field, button = await _open_form(game, previous, retry=bool(attempt))
            phone = normalized_text(button.text) == "确认"
            await game.tap(field.x, field.y, settle=.8 if phone else .25)
            _cancel_check(game)
            await _type_code(game, code, replace=previous is not None)
            await asyncio.sleep(.35)
            confirm = await _confirm_button(game, field, button)
            # The reservation can block until SQLite commits. Don't tap stale controls.
            if attempt == 0 and getattr(game.ctx, "persist_state", None):
                await game.ctx.persist_state("redeem_pending", code, row)
                confirm = await _confirm_button(game, field, button)
            _cancel_check(game)
            await game.tap(confirm.x, confirm.y, settle=.08)
            feedback = await _feedback(game, len(outcomes) + 1, phone=phone)
            outcome = {"code": code, "region": "国服", **feedback}
            previous = field, confirm, outcome["status"]
            if attempt or not _invalid_code(outcome):
                break
        await _record(game, outcome, record_outcome)
        outcomes.append(outcome)

    if outcomes:
        _cancel_check(game)
        await game.ensure_map()
    counts = {key: sum(o["status"] == key for o in outcomes) for key in (*FEEDBACK, "failed")}
    message = (f"兑换成功 {counts['redeemed']} 条，已使用 {counts['already_used']} 条，"
               f"过期或无效 {counts['expired']} 条，未确认 {counts['failed']} 条。")
    if counts["redeemed"]:
        message += "请前往邮箱查收奖励。"
    if counts["failed"]:
        return StepResult("partial", message, details={**counts, "outcomes": outcomes})
    return complete(message, **counts, outcomes=outcomes)
