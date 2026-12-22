"""Redeem only catalog codes selected for this account, never retry a submission."""

import asyncio
import inspect
import re
import time
from types import SimpleNamespace

from cloud_nte.core.remote_catalog import code_expired
from cloud_nte.game.common.account_guard import NOTICE_REGION, stop_if_account_in_use
from cloud_nte.game.common.results import StepResult, complete, skip
from cloud_nte.game.common.visual import FULL, REWARD_TITLES, VisualGame, normalized_text, pixel_roi
from cloud_nte.runtime.browser import TaskError

NO_CODES = "没有待领取的国服兑换码"
FEEDBACK_REGION = (.20, .08, .60, .67)
FEEDBACK = {
    "expired": ("已过期", "已失效", "无效", "不存在", "兑换码错误"),
    "already_used": ("已使用", "已兑换", "重复", "已领取"),
    "redeemed": ("兑换成功", "领取成功", "已发放", "请前往邮件"),
}
ENTRY = {"兑换码", "礼包兑换", "兑换码兑换", "兑换中心"}
SUBMIT = {"兑换", "确认兑换", "确定兑换", "立即兑换"}
ACCOUNT = {"账户", "账号", "账户设置", "账号设置"}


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


async def _unverified(game, message):
    shot = await game.capture_evidence("redeem_entry_unverified", fresh=False, required=True)
    raise TaskError("redeem_entry_unverified", message, details={"screenshot": shot})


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


def _form(hits, previous=None):
    # A title reading “兑换码” alone is not evidence of an editable field.
    central = [h for h in hits if .2 < h.x < .8 and .18 < h.y < .86]
    fields = [h for h in central if re.fullmatch(
        r"(?:请)?输入(?:您的|你的)?(?:礼包)?兑换码[.。]*|请输入礼包码[.。]*", normalized_text(h.text)
    ) or (previous and normalized_text(h.text) == previous)]
    if len(fields) != 1:
        return None
    field = fields[0]
    button = _unique([h for h in central if h.y > field.y + .025 or (
        abs(h.y - field.y) <= .025 and h.x > field.x + .08)], SUBMIT)
    if button:
        return field, button


async def _open_form(game, previous=None):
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
        settings = _unique(await _screen(game), {"设置", "游戏设置", "系统设置"})
        if not settings:
            await _unverified(game, "手机菜单未确认设置入口")
        await game.tap(settings.x, settings.y)

    # At most one account tab and one redemption entry. Never re-click a
    # transition that did not materialize, or a submit button with no field.
    account_opened = entry_opened = False
    for page in range(3):
        hits = await _screen(game)
        if _has_feedback(hits) or _dialog_visible(hits):
            await _unverified(game, "页面仍有反馈或弹窗，已停止后续兑换")
        title = _unique([h for h in hits if h.y < .24], {"设置", "游戏设置", "系统设置"})
        if (previous is None and page == 0 and not title) or any(normalized_text(h.text) == "环期赏令" for h in hits):
            break
        if form := _form(hits, previous):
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
    if re.search(r"(?:未|没有|并非)(?:兑换成功|领取成功|已发放)", text):
        return None
    return next((status for status, phrases in FEEDBACK.items() if any(p in text for p in phrases)), None)


def _has_feedback(hits):
    return any(.2 < h.x < .8 and .08 < h.y < .75 and _classify(h.text) for h in hits)


def _dialog_visible(hits):
    return any(.2 < h.x < .8 and normalized_text(h.text) in (*REWARD_TITLES, "确定", "确认", "知道了")
               for h in hits)


async def _confirm_button(game, field, button, code):
    hits = await _screen(game)
    typed = _unique([h for h in hits if abs(h.y - field.y) < .04 and abs(h.x - field.x) < .20], {code})
    confirm = _unique([h for h in hits if abs(h.x - button.x) < .035 and abs(h.y - button.y) < .035], SUBMIT)
    if not typed or not confirm or _has_feedback(hits) or _dialog_visible(hits):
        await _unverified(game, "未核对到完整兑换码和原兑换按钮，未提交")
    return confirm


async def _feedback(game, number):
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
        for index in range(len(frames) + 1):
            # Look once more for a persistent modal that arrived after the burst.
            frame = frames[index] if index < len(frames) else await game.frame(fresh=True)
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
    except TimeoutError:
        snippets.append("读取兑换反馈超时")
    shot = await game.capture_evidence(f"redeem_failed_{number}", frame=evidence, fresh=False, required=True)
    return {"status": "failed", "game_feedback": " · ".join(snippets)[:500] or "未识别到兑换反馈",
            "screenshot": shot}


async def _close_feedback(game, status):
    # Never use coordinates from the burst; the dialog might already be gone.
    for _ in range(3):
        hits = await _screen(game)
        if _unique([h for h in hits if .2 < h.x < .8 and .08 < h.y < .58], REWARD_TITLES):
            await game.dismiss_reward(fresh=False)
            return
        if not _has_feedback(hits):
            return
        button = _unique([h for h in hits if .30 < h.x < .70 and .5 < h.y < .85],
                         {"确定", "确认", "知道了"})
        if (button and status != "failed" and not any(normalized_text(h.text) == "取消" for h in hits)
                and any(.2 < h.x < .8 and h.y < button.y and _classify(h.text) == status for h in hits)):
            await game.tap(button.x, button.y)
            return
        await asyncio.sleep(.35)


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
        field, button = await _open_form(game, previous)
        await game.tap(field.x, field.y, settle=.25)
        _cancel_check(game)
        await game.press("Control+a", settle=.1)
        await game.press("Backspace", settle=.1)
        _cancel_check(game)
        await game.checkpoint()
        await game.browser.page.keyboard.type(code, delay=55)
        await asyncio.sleep(.35)
        confirm = await _confirm_button(game, field, button, code)
        # Commit a non-retryable receipt before the irreversible click. A lost
        # stream or process between submission and OCR must not cause a replay.
        if getattr(game.ctx, "persist_state", None):
            await game.ctx.persist_state("redeem_pending", code, row)
            # A modal or a forced logout can appear while awaiting the commit.
            confirm = await _confirm_button(game, field, button, code)
        _cancel_check(game)
        await game.tap(confirm.x, confirm.y, settle=.08)
        outcome = {"code": code, "region": "国服", **await _feedback(game, len(outcomes) + 1)}
        await _record(game, outcome, record_outcome)
        outcomes.append(outcome)
        previous = code
        await _close_feedback(game, outcome["status"])

    counts = {key: sum(o["status"] == key for o in outcomes) for key in (*FEEDBACK, "failed")}
    message = (f"兑换成功 {counts['redeemed']} 条，已使用 {counts['already_used']} 条，"
               f"过期或无效 {counts['expired']} 条，未确认 {counts['failed']} 条。请前往邮箱查收奖励。")
    if counts["failed"]:
        return StepResult("partial", message, details={**counts, "outcomes": outcomes})
    return complete(message, **counts, outcomes=outcomes)
