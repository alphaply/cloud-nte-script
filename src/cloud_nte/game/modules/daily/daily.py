"""Daily actions on observed game pages; every mutation needs a completion signal."""

import asyncio
import re
import time

from cloud_nte.game.common.account_guard import NOTICE_REGION, stop_if_account_in_use
from cloud_nte.game.common.parsing import integer_amount
from cloud_nte.game.common.results import StepResult, complete, skip
from cloud_nte.game.common.visual import VisualGame, normalized_text
from cloud_nte.runtime.browser import TaskError


async def open_city(game: VisualGame, *, reuse_map=False):
    if reuse_map:
        await game.ensure_map(reuse_map=True)
    else:
        await game.ensure_map()
    transition = {"after_frame": game.current} if reuse_map else {}
    await game.press("F5", settle=2)
    title = (0, 0, 0.3, 0.15)
    try:
        await game.wait_text("都市大亨", title, timeout=8, **transition)
    except TaskError as exc:
        if exc.code != "game_page_not_recognized":
            raise
        # In the apartment F5 can reach the video element without opening the city.
        await stop_if_account_in_use(game, await game.texts(NOTICE_REGION, fresh=True))
        if await game.map_ready():
            game.ctx.log("F5 后仍在地图，改从手机菜单打开都市大亨")
            await game.phone()
            city = await game.find("都市大亨", (0.7, 0.2, 0.28, 0.5), score=0.9)
            if not city:
                raise TaskError("game_page_not_recognized", "手机菜单未找到都市大亨") from exc
            await game.tap(city.x, city.y - 0.067)
        await game.wait_text("都市大亨", title, timeout=17, **transition)
    return await game.wait_text(["一咖舍", "都市闲趣"], timeout=20, contains=True)


async def coffee_pending(game):
    hits = await game.texts((0.07, 0.69, 0.28, 0.15), fresh=True)
    amounts = [
        value
        for hit in hits
        if hit.score >= 0.8 and (value := integer_amount(hit.text)) is not None
    ]
    if len(amounts) != 1:
        raise TaskError("coffee_balance_unreadable", "未可靠读取待提取营收，保留当前状态")
    return amounts[0]


async def claim_coffee(game, button, before, *, timeout=30):
    for attempt in range(2):
        # On the streamed shop page a short tap can only highlight the button.
        await game.tap(button.x, button.y, hover_settle=0.3, press_ms=150, settle=0.3)
        try:
            feedback = await game.wait_text(
                ["营收报告", "获得物品"], (0.2, 0.12, 0.6, 0.5), timeout=timeout
            )
            return feedback, before
        except TaskError as exc:
            if exc.code != "game_page_not_recognized" or attempt:
                raise
            # Retry the free-income button once only if the original shop page
            # is still clear and its pending balance has not decreased.
            if not await game.find("商铺管理", (0, 0, 0.35, 0.15), fresh=True):
                raise
            after = await coffee_pending(game)
            if after < before:
                raise TaskError(
                    "coffee_claim_unconfirmed",
                    "营收余额已减少但奖励画面未确认，停止重复领取",
                    details={"before": before, "after": after},
                ) from exc
            before = after
            button = await game.wait_text("提取收益", (0.05, 0.75, 0.3, 0.2))
            game.ctx.log("收菜点击后页面与余额未改变，重新定位按钮后重试一次")


async def coffee(game: VisualGame, config=None, *, reuse_map=False):
    wait_seconds = config.coffee_wait_seconds if config is not None else 30
    hit = await open_city(game, reuse_map=reuse_map)
    # The city label floats above its 3D marker. Use the observed marker base,
    # only while the city and shop name are both present.
    if "一咖舍" not in normalized_text(hit.text):
        hit = await game.wait_text("一咖舍", contains=True)
    # Shift .10 s of the transition wait to the pre-click hover.
    await game.tap(hit.x, min(0.9, hit.y + 0.04), settle=1.9)
    await game.wait_text("商铺管理", (0, 0, 0.35, 0.15))
    button = await game.wait_text("提取收益", (0.05, 0.75, 0.3, 0.2))
    before = await coffee_pending(game)
    if before == 0:
        return skip("一咖舍暂无待提取营收", verified=True, pending=0)
    feedback, before = await claim_coffee(game, button, before, timeout=wait_seconds)
    reward_verified = normalized_text(feedback.text) == "获得物品"
    try:
        await game.capture_evidence("coffee_report")
        if normalized_text(feedback.text) == "营收报告":
            await game.click_text("确定", (0.3, 0.7, 0.4, 0.23))
            await game.wait_text("获得物品", (0.2, 0.08, 0.6, 0.5), timeout=wait_seconds)
            reward_verified = True
        await game.dismiss_reward()
        await game.wait_text("商铺管理", (0, 0, 0.35, 0.15))
    except TaskError as exc:
        exc.details.update(reward_verified=reward_verified, observed_pending=before)
        if reward_verified:
            exc.message = "一咖舍收益已领取，但关闭奖励页尚未确认；" + exc.message
        raise
    return complete("已提取一咖舍营收并确认奖励", observed_pending=before)


MAIL_FEEDBACK_REGION = (0.2, 0.05, 0.6, 0.65)
MAIL_REWARD_LABELS = {"获得物品", "获得奖励"}
MAIL_EMPTY_LABELS = {"暂无可以领取附件的邮件"}


async def mail_feedback(game):
    # The global empty-mail banner is transient. A full OCR call can outlast it:
    # preserve a short burst before recognition, including a frame taken during
    # the banner, instead of waiting for each OCR result before taking the next.
    # Six frames are a bounded, mail-only buffer, not continuous recording.
    frames = []
    deadline = time.monotonic() + 3
    for _ in range(6):
        frames.append(await game.frame(fresh=True))
        if time.monotonic() >= deadline:
            break
        await asyncio.sleep(0.2)
    for index in range(len(frames) + 1):
        # Persistent reward overlays can arrive after the initial burst.
        frame = frames[index] if index < len(frames) else await game.frame(fresh=True)
        roi = tuple(
            int(value * size)
            for value, size in zip(
                MAIL_FEEDBACK_REGION, (frame.width, frame.height, frame.width, frame.height)
            )
        )
        result = await asyncio.to_thread(game.vision.text, frame.pixels, roi)
        labels = {
            normalized_text(text)
            for text, score in zip(result["texts"], result["scores"])
            if score >= 0.85
        }
        confirmed = labels & (MAIL_REWARD_LABELS | MAIL_EMPTY_LABELS)
        if not confirmed:
            continue
        # Keep the actual confirming frame; a later screenshot can already have
        # lost the empty banner. Do not infer mailbox state from one item's ticks.
        diagnostic = getattr(game.ctx, "diagnostics", None)
        if getattr(game.ctx, "artifact_dir", None) and (diagnostic is None or diagnostic.get("screenshots")):
            name = f"{game.ctx.run_id}_mail_feedback.png"
            await asyncio.to_thread((game.ctx.artifact_dir / name).write_bytes, frame.data)
            game.evidence["mail_feedback"] = name
        return "reward" if confirmed & MAIL_REWARD_LABELS else "empty"
    raise TaskError(
        "mail_claim_unconfirmed",
        "领取全部后未看到邮件奖励或全局无附件提示，停止重复点击",
        details={"sampled_frames": len(frames) + 1, "global_feedback_verified": False},
    )


async def mail(game: VisualGame):
    await game.phone()
    await game.tap(0.868, 0.876)
    await game.wait_text("邮件", (0, 0, 0.35, 0.15))
    if await game.find(["暂无邮件", "没有邮件"], score=0.85):
        return skip("邮件中没有待领取附件", verified=True)
    button = await game.find(["领取全部", "全部领取", "一键领取"], (0, 0.82, 0.23, 0.16))
    if not button:
        raise TaskError("mail_state_unknown", "未识别邮件领取按钮或无附件提示")
    await game.tap(button.x, button.y, settle=0.1)
    feedback = await mail_feedback(game)
    if feedback == "reward":
        await game.dismiss_reward()
        return complete("邮件附件已领取，已确认奖励画面")
    return skip("邮件附件已经领取，已确认全局无附件提示", verified=True)


def _isolated_activity_zero(vision, pixels):
    """Recognize the single centred digit that low_cpu text detection can omit."""
    import cv2

    height, width = pixels.shape[:2]
    counter = pixels[round(.190 * height):round(.252 * height),
                     round(.190 * width):round(.250 * width)]
    # Bound *all* bright ink so the trailing zero of 20, 30 or 100 cannot
    # become a separate candidate. The reset glyph is 40 x 51 at 1080p.
    ink = cv2.inRange(cv2.cvtColor(counter, cv2.COLOR_BGR2GRAY), 162, 255)
    x, y, w, h = cv2.boundingRect(ink)
    if not (.018 * width <= w <= .024 * width and .042 * height <= h <= .052 * height
            and abs(x + w / 2 - .028 * width) <= .003 * width):
        return None
    pad = round(.005 * height)
    crop = counter[max(0, y - pad):y + h + pad, x - pad:x + w + pad]
    text, score = vision.text_line(crop)
    return 0 if normalized_text(text) == "0" and score >= .85 else None


async def read_activity(game: VisualGame) -> int:
    from cloud_nte.web.account_activity import observe_resource

    # An isolated large zero is missed by the detector after the daily reset.
    # Keep the whole header for OCR, then constrain the number to the labelled
    # counter. The 20/40/60/80/100 reward thresholds must never become its value.
    previous_crop = None
    for attempt in range(3):
        hits = await game.texts((250 / 1920, 180 / 1080, 1520 / 1920, 125 / 1080), fresh=True)
        frame = getattr(game, "current", None)
        if getattr(frame, "stale", False):
            previous_crop = None
            continue
        labels = [
            hit
            for hit in hits
            if normalized_text(hit.text) == "活跃度" and hit.score >= 0.85 and 0.18 < hit.x < 0.25
        ]
        values = [
            int(normalized_text(hit.text))
            for hit in hits
            if normalized_text(hit.text).isdecimal()
            and 0.18 < hit.x < 0.25
            and hit.score >= 0.85
            and 0 <= int(normalized_text(hit.text)) <= 100
            and len(labels) == 1
            and abs(hit.x - labels[0].x) < 0.03
            and 0.01 < labels[0].y - hit.y < 0.075
        ]
        if len(values) == 1:
            observe_resource(game, "activity", values[0], 100, "activity_guide")
            return values[0]
        if len(values) > 1:
            break
        if len(labels) == 1:
            # low_cpu can omit the isolated zero when it resizes the whole header.
            digits = await game.texts((.190, .190, .060, .062), fresh=False)
            crop_values = [int(s) for hit in digits if hit.score >= .65
                           and (s := normalized_text(hit.text)).isdecimal() and len(s) <= 3
                           and int(s) <= 100 and abs(hit.x-labels[0].x) < .03
                           and .01 < labels[0].y-hit.y < .075]
            current = crop_values[0] if len(crop_values) == 1 else None
            if (not digits and frame is not None and abs(labels[0].x - .216) < .01
                    and abs(labels[0].y - .261) < .01):
                current = await asyncio.to_thread(_isolated_activity_zero, game.vision, frame.pixels)
            if current is not None and current == previous_crop:
                observe_resource(game, "activity", current, 100, "activity_guide")
                return current
            previous_crop = current
        else:
            previous_crop = None
        if attempt < 2:
            await asyncio.sleep(0.4)
    raise TaskError("activity_unreadable", "未可靠读取当前活跃度")


async def claim_activity(game, button, before):
    await game.tap(button.x, button.y)
    deadline = time.monotonic() + 6
    while time.monotonic() < deadline:
        try:
            updated = await read_activity(game)
        except TaskError as error:
            if error.code != "activity_unreadable":
                raise
            updated = before
        if updated > before:
            return updated
        await asyncio.sleep(0.4)
    game.ctx.log("未确认活跃度增加，停止重复点击，继续领取已解锁奖励")
    return before


ACTIVITY_THRESHOLDS = dict(zip((20, 40, 60, 80, 100), (0.356, 0.482, 0.606, 0.731, 0.857)))


async def activity_reward_marks(game, activity):
    claimed = set()
    for index, (threshold, x) in enumerate(ACTIVITY_THRESHOLDS.items()):
        if threshold > activity:
            break
        if await game.markers("activity_claimed", (x - 0.024, 0.19, 0.048, 0.06), fresh=index == 0):
            claimed.add(threshold)
    return claimed


async def collect_activity_rewards(game, activity):
    known = await activity_reward_marks(game, activity)
    collected, reward_batches = set(), 0
    try:
        for threshold, x in ACTIVITY_THRESHOLDS.items():
            if threshold > activity:
                break
            if threshold in known:
                continue
            await game.tap(x, 0.225)
            # A cloud-side reward animation can appear after the first frame.
            # Wait for its title before dismissing; never repeat the claim click.
            await game.wait_text(["获得物品", "获得奖励", "获得道具"], (0.2, 0.08, 0.6, 0.5), timeout=10)
            reward_batches += 1
            await game.capture_evidence(f"activity_reward_{threshold}")
            await game.dismiss_reward()
            # The popup confirms this tier. Marks may also reveal a batch claim.
            marks = await activity_reward_marks(game, activity)
            marks.add(threshold)
            collected.update(marks - known)
            known.update(marks)
    except TaskError as exc:
        exc.details.update(
            activity=activity,
            thresholds=sorted(collected),
            reward_batches=reward_batches,
            reward_verified=reward_batches > 0,
        )
        if reward_batches:
            exc.message = "已确认活跃度奖励弹窗，收尾或领取标记核对未完成；" + exc.message
        raise
    return sorted(collected), reward_batches


async def _dismiss_pass_reward(game: VisualGame, page: str) -> bool:
    if await game.dismiss_reward():
        return True
    # F2 level rewards can use the much shorter title “获得”. Require both
    # anchors on the same frame before touching the blank footer area.
    for attempt in range(3):
        if attempt:
            await asyncio.sleep(.35)
        if not await game.find("获得", (.40, .20, .20, .12), fresh=True, score=.9):
            continue
        hint = await game.find("点击空白区域关闭", (.31, .83, .38, .10), score=.9)
        if not hint:
            continue
        await game.capture_evidence("battle_pass_reward_popup")
        await game.tap(.36, hint.y - .06, settle=.45)
        await game.wait_text(page, (0, 0, .25, .12), timeout=6)
        return True
    return False


async def _mission_claim_button(game: VisualGame):
    return await game.find(
        ["全部领取", "领取全部", "一键领取"], (0.60, 0.76, 0.36, 0.16), fresh=True
    ) or await game.find("领取", (0.76, 0.24, 0.20, 0.52))


async def claim_battle_pass_f2(game: VisualGame) -> dict:
    """Open F2 battle pass, claim completed mission groups and level rewards."""
    await game.ensure_map()
    await game.press("F2")
    await game.wait_text(["历练奖赏", "环期任务"], (0, 0, 0.25, 0.12))
    await game.tap(0.055, 0.345)
    await game.wait_text("环期任务", (0, 0, 0.25, 0.12))
    mission_claims = 0
    unconfirmed = []
    for group in ("每日任务", "每周任务", "每期任务"):
        tab = await game.find(group, (0.14, 0.22, 0.20, 0.45), fresh=True)
        if not tab:
            unconfirmed.append(group)
            continue
        await game.tap(tab.x, tab.y, settle=0.4)
        if button := await _mission_claim_button(game):
            await game.tap(button.x, button.y, settle=0.8)
            received = await _dismiss_pass_reward(game, "环期任务")
            await game.wait_text("环期任务", (0, 0, .25, .12), timeout=6)
            # Mission XP may have no popup. Check the whole group after rows reflow.
            remaining = await _mission_claim_button(game)
            if received or not remaining:
                mission_claims += 1
            if remaining:
                unconfirmed.append(group)
    await game.tap(0.057, 0.233)
    await game.wait_text("历练奖赏", (0, 0, 0.25, 0.12))
    reward_claimed = False
    # Claim button appears strictly to the left of 解锁精锐猎人补给; never tap unlock or buy-level.
    claim_btn = await game.find(
        ["全部领取", "领取全部", "一键领取", "领取奖励", "领取"],
        (0.58, 0.75, 0.29, 0.14),
        fresh=True,
    )
    if claim_btn:
        await game.tap(claim_btn.x, claim_btn.y, settle=0.8)
        reward_claimed = await _dismiss_pass_reward(game, "历练奖赏")
        if not reward_claimed:
            unconfirmed.append("等级奖励")
    await game.capture_evidence("battle_pass_rewards")
    await game.ensure_map()
    result = {"mission_claims": mission_claims, "reward_claimed": reward_claimed}
    if unconfirmed:
        result["unconfirmed"] = unconfirmed
    return result


async def activity_rewards(game: VisualGame):
    await game.guide("activity")
    activity = await read_activity(game)
    for _ in range(12):
        if activity >= 100:
            break
        claim = await game.find("领取", (0.15, 0.72, 0.74, 0.12))
        if not claim:
            break
        before = activity
        activity = await claim_activity(game, claim, before)
        if activity == before:
            break
        game.ctx.log(f"活跃度增加已确认：{before} → {activity}")
    collected, reward_batches = await collect_activity_rewards(game, activity)
    await game.capture_evidence("activity_rewards")
    bp = (
        await claim_battle_pass_f2(game)
        if hasattr(game, "ensure_map") and hasattr(game, "press")
        else {"mission_claims": 0, "reward_claimed": False}
    )
    bp_claimed = bool(bp["mission_claims"] or bp["reward_claimed"])
    if not collected and not bp_claimed and not bp.get("unconfirmed"):
        message = (
            f"当前活跃度 {activity}，尚未达到首档奖励且环期通行证暂无待领奖励"
            if activity < 20
            else f"当前活跃度 {activity}，已解锁的活跃度与环期通行证奖励已经领取"
        )
        return skip(message, verified=True, activity=activity, battle_pass=bp)
    parts = []
    if collected:
        parts.append(f"活跃度 {activity} 已领取 {'、'.join(map(str, collected))} 档奖励")
    elif activity < 20:
        parts.append(f"活跃度 {activity}，尚未达到首档奖励")
    else:
        parts.append(f"活跃度 {activity}（活跃度档位已领）")
    if bp["mission_claims"] and bp["reward_claimed"]:
        parts.append("已领取 F2 环期通行证任务及等级奖励")
    elif bp["mission_claims"]:
        parts.append("已领取 F2 环期通行证任务奖励")
    elif bp["reward_claimed"]:
        parts.append("已领取 F2 环期通行证等级奖励")
    details = dict(activity=activity, thresholds=collected, reward_batches=reward_batches, battle_pass=bp)
    if bp.get("unconfirmed"):
        parts.append(f"F2 {'、'.join(bp['unconfirmed'])}领取状态待核对")
        return StepResult("partial", "，".join(parts), False, details)
    return complete("，".join(parts), **details)


async def battle_pass(game: VisualGame):
    await game.ensure_map()
    await game.press("F2")
    await game.wait_text(["历练奖赏", "环期任务"], (0, 0, 0.25, 0.12))
    await game.tap(0.055, 0.345)
    await game.wait_text("环期任务", (0, 0, 0.25, 0.12))
    claimed = 0
    for group in ("每日任务", "每周任务", "每期任务"):
        await game.click_text(group, (0.17, 0.24, 0.17, 0.4))
        previous = None
        for _ in range(8):
            # Completed tasks expose a footer claim-all button. Never touch
            # purchase-level or paid-track controls on the same page.
            button = await game.find(
                ["全部领取", "领取全部", "一键领取"], (0.6, 0.76, 0.35, 0.15), fresh=True
            )
            if button:
                await game.tap(button.x, button.y, settle=0.4)
                await game.dismiss_reward()
                if await game.find(
                    ["全部领取", "领取全部", "一键领取"], (0.6, 0.76, 0.35, 0.15), fresh=True
                ):
                    raise TaskError(
                        "pass_claim_unconfirmed", "环期任务领取按钮未更新，停止重复点击"
                    )
                claimed += 1
            hits = await game.texts((0.35, 0.24, 0.18, 0.51))
            counters = []
            for hit in hits:
                match = re.fullmatch(r"\[(\d[\d,]*)/(\d[\d,]*)\]", normalized_text(hit.text))
                if match and hit.y >= 0.315:
                    counters.append(
                        (hit, int(match[1].replace(",", "")), int(match[2].replace(",", "")))
                    )
            if not counters:
                raise TaskError("pass_state_unknown", "未识别环期任务进度，不能确认奖励状态")
            markers = await game.markers("bp_claimed", (0.82, 0.24, 0.1, 0.51))
            for hit, done, total in counters:
                if done >= total and not any(
                    abs(mark.y - (hit.y - 0.028)) < 0.025 for mark in markers
                ):
                    raise TaskError("pass_state_unknown", "有已完成环期任务，但未确认领取标记")
            signature = tuple((hit.text, round(hit.y, 2)) for hit, _, _ in counters)
            if signature == previous or group == "每日任务":
                break
            previous = signature
            await game.scroll(550)
    await game.capture_evidence("battle_pass_tasks")
    from cloud_nte.game.modules.daily.pass_rewards import free_track

    track = await free_track(game)
    return (
        complete("已领取环期奖励并核对任务与免费奖励标记", claim_batches=claimed, free_track=track)
        if claimed or track["claimed_levels"]
        else skip("环期任务与已解锁免费奖励已经领取", verified=True, free_track=track)
    )
