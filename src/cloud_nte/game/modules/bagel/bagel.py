"""Operate the in-game Bagel phone app on the browser video surface."""

import asyncio
import re
from dataclasses import asdict

from cloud_nte.game.common.visual import normalized_text
from cloud_nte.game.modules.bagel.bagel_corpus import (
    BAGEL_CORPUS,
    OKNTE_PRESET_REPLIES,
    generate_bagel_caption,
)
from cloud_nte.game.modules.bagel.bagel_progress import LIMIT, BagelJournal
from cloud_nte.runtime.browser import TaskError

SIDEBAR = (0, 0.10, 0.155, 0.32)
SORT = (0.18, 0.12, 0.14, 0.075)
COMPOSE = (0.015, 0.06, 0.20, 0.09)
QUOTA = (0.52, 0.81, 0.16, 0.075)
PICKER = (0.03, 0.03, 0.25, 0.08)
PHOTO_PROMPT = (0.12, 0.40, 0.47, 0.18)
PUBLISH = (0.84, 0.85, 0.15, 0.1)
CAMERA = (0.875, 0.56, 0.12, 0.25)
AUTHOR = (0.751, 0.14, 0.127, 0.064)
FOLLOW = (0.879, 0.14, 0.10, 0.064)
REPLY = (0.704, 0.871, 0.28, 0.071)
POST_NO = (0.025, 0.821, 0.21, 0.062)
CAPTIONS = BAGEL_CORPUS
CAMERA_OFFSETS = ((180, -24), (-220, 32), (240, 20), (-160, -28))
CAMERA_STEPS = ("d", "a", "w", "s")
REPLIES = OKNTE_PRESET_REPLIES
_CORE_TEXT_RE = re.compile(r"[^\u4e00-\u9fffA-Za-z0-9]")
_STAR_CORE_TEXT_RE = re.compile(r"[^\u4e00-\u9fffA-Za-z0-9*]")
_EMPTY_PLACEHOLDERS = ("请输入标题", "请输入正文", "说点什么", "搜索帖子")
_PUBLISH_COUNT_RE = re.compile(r"(?<!\d)([0-5])/5(?!\d)")


def stop(message):
    return TaskError("bagel_unconfirmed", message)


async def read_lines(game, region, *, fresh=True, min_score=0.75):
    return [
        normalized_text(h.text)
        for h in await game.texts(region, fresh=fresh)
        if h.score >= min_score and h.text.strip()
    ]


async def enter_feed(game):
    await game.phone()
    await game.click_text("呗果", (0.71, 0.36, 0.25, 0.44))
    await game.wait_text("创作中心", SIDEBAR)


async def read_publish_quota(game):
    await game.wait_text("发布次数", QUOTA, contains=True, timeout=6)
    lines = await read_lines(game, QUOTA, fresh=False)
    # A cloud frame can report both "今日发布次数:0" and "0/5".
    # Prefer a complete counter in an individual hit to joining overlapping text.
    counts = {int(number) for line in lines for number in _PUBLISH_COUNT_RE.findall(line)}
    if not counts:
        counts = {int(number) for number in _PUBLISH_COUNT_RE.findall("".join(lines))}
    return counts.pop() if len(counts) == 1 else None


async def open_compose(game):
    await game.click_text("发布", (0, 0.88, 0.12, 0.1))
    await game.wait_text("发布帖子", COMPOSE)
    quota = await read_publish_quota(game)
    if quota is None:
        raise stop("未读清今日发布次数")
    return quota


async def open_picker(game):
    await game.click_text("请选择发布内容", PHOTO_PROMPT)
    await game.wait_text("图片", PICKER)


async def feed_to_phone(game):
    await game.wait_text("创作中心", SIDEBAR)
    await game.press("Escape")
    await game.wait_text("环期赏令", (0.70, 0.2, 0.28, 0.5), timeout=5)


async def start_camera(game):
    await game.phone()
    await game.tap(0.748, 0.875)
    await game.wait_text("拍照", CAMERA, contains=True)


def _text_matches(expected: str, actual: str) -> bool:
    norm_expected = normalized_text(expected)
    norm_actual = normalized_text(actual)
    if not norm_actual:
        return False
    if any(placeholder in norm_actual and placeholder not in norm_expected for placeholder in _EMPTY_PLACEHOLDERS):
        return False
    core_expected = _CORE_TEXT_RE.sub("", norm_expected)
    core_actual = _CORE_TEXT_RE.sub("", norm_actual)
    if norm_expected in norm_actual or (core_expected and core_expected in core_actual):
        return True
    if "*" in norm_actual and core_expected and len(core_actual) >= 1:
        star_actual = _STAR_CORE_TEXT_RE.sub("", norm_actual)
        norm_pattern = re.sub(r"(\\\*)+", ".+", re.escape(norm_actual))
        core_pattern = re.sub(r"(\\\*)+", ".+", re.escape(star_actual))
        if (norm_pattern and re.search(norm_pattern, norm_expected)) or (
            core_pattern and re.search(core_pattern, core_expected)
        ):
            return True
    if len(core_expected) >= 4 and len(core_actual) >= 2:
        expected_chars = set(core_expected)
        matched_chars = sum(1 for ch in expected_chars if ch in core_actual)
        if matched_chars / len(expected_chars) >= 0.5:
            return True
    return False


async def input_text(game, point, value, region):
    # The cloud client opens a text editor across the top of the video.
    await game.tap(*point, settle=.35)
    # The editor belongs to the cloud webpage, above the decoded game video.
    try:
        confirm = await game.wait_text("确认", (0.81, 0, 0.11, 0.065), timeout=15, include_overlay=True)
    except TaskError as error:
        if error.code != "game_page_not_recognized":
            raise
        raise stop("点击文字栏后未出现云端输入框的确认按钮") from error
    await game.browser.input.command({"type": "text", "text": value})
    # This button belongs to the browser editor. Refocusing the video would blur it.
    await game.tap(confirm.x, confirm.y, focus_game=False, settle=.35)
    await asyncio.sleep(.5)
    actual = ""
    for _ in range(4):
        # The composer wraps body text. OCR returns one hit per displayed line.
        actual = "".join(await read_lines(game, region, min_score=0.6))
        if not any(p in normalized_text(actual) and p not in normalized_text(value) for p in _EMPTY_PLACEHOLDERS):
            # The browser editor can intercept the mouse-up that opened it.
            # Release the game-side buttons after the editor has closed.
            await game.browser.input.release()
            return
        await asyncio.sleep(0.25)
    capture = getattr(game, "capture_evidence", None)
    if capture is not None:
        await capture("bagel_text_unconfirmed", required=True)
    raise TaskError(
        "bagel_unconfirmed",
        "未能核对输入到呗果的文字",
        details={"expected_text": value, "actual_text": actual},
    )


def crop(pixels, region):
    height, width = pixels.shape[:2]
    x, y, w, h = region
    return pixels[
        round(height * y) : round(height * (y + h)), round(width * x) : round(width * (x + w))
    ]


async def close_picker(game):
    await game.press("Escape")
    await game.wait_text("发布帖子", COMPOSE)
    await game.press("Escape")
    await game.wait_text("创作中心", SIDEBAR)


def exhausted_quota(journal):
    # A different device can finish the day without sharing our per-post
    # journal. An exhausted publishing counter cannot prove social progress.
    if not journal.data["published"] and not journal.data["posts"] and not journal.data.get("unverified_social"):
        raise TaskError("bagel_external_quota", "游戏内今日已发帖 5/5，本地无互动记录，停止以免重复提交")
    return "游戏内今日发布次数已用完"


async def capture_batch(game, journal):
    from cloud_nte.game.modules.bagel.bagel_album import album, matches, signature

    pending = journal.data["pending"]
    existing_photos = len(journal.data["photos"])
    fresh_start = not pending and existing_photos == 0
    photos = journal.data["photos"]
    published = set(journal.data["published"])
    ready = []
    stamps = []
    quota = 0
    if not fresh_start:
        quota = await open_compose(game)
        if quota >= LIMIT and not pending:
            await game.press("Escape")
            await game.wait_text("创作中心", SIDEBAR)
            return [], exhausted_quota(journal)
        await open_picker(game)
        stamps = await album(game)
        await close_picker(game)
        if pending:
            before = pending["before"]
            if not stamps:
                # A shutter has no publication or social side effect. The
                # verified empty album needs a new exposure in this session.
                journal.data["pending"] = None
                await journal.save()
            elif (len(stamps) == before + 1 and matches(stamps[-1], pending["stamp"], tolerance=36)
                  and (not before or matches(stamps[before-1], pending["previous"], tolerance=16))):
                await journal.confirm(photo={"index": before, "stamp": stamps[-1]})
            else:
                raise stop("相册中的新增照片与拍摄记录未对应，保留待核对进度")
        # Resolve relative ordinals before appending new pictures to this album.
        # Each thumbnail can serve only one daily slot.
        claimed = set()
        for slot in reversed(range(len(photos))):
            photo = photos[slot]
            index = len(stamps) - photo["from_end"] if "from_end" in photo else photo["index"]
            if 0 <= index < len(stamps) and index not in claimed and matches(
                stamps[index], photo["stamp"], tolerance=36 if photo.get("preview") else 14
            ):
                claimed.add(index)
                if slot not in published:
                    photo.pop("from_end", None)
                    photo["index"] = index
                    ready.append(slot)
    missing = [slot for slot in range(LIMIT) if slot not in published and slot not in ready]
    budget = max(0, LIMIT - quota - len(ready))
    slots = missing[:min(budget, 36 - len(stamps))]
    count = len(slots)
    if count and not fresh_start:
        await feed_to_phone(game)
    if count > 0:
        await start_camera(game)
    controls = getattr(getattr(game, "browser", None), "input", None)
    shot_images = getattr(game, "_bagel_shot_images", None)
    if not isinstance(shot_images, dict):
        shot_images = {}
        try:
            game._bagel_shot_images = shot_images
        except AttributeError:
            pass
    for shot_index, slot in enumerate(slots):
        if shot_index > 0 and controls is not None:
            if hasattr(controls, "hold"):
                await controls.hold(CAMERA_STEPS[(shot_index - 1) % len(CAMERA_STEPS)], 0.28)
            if hasattr(controls, "move_relative"):
                dx, dy = CAMERA_OFFSETS[(shot_index - 1) % len(CAMERA_OFFSETS)]
                await controls.move_relative(dx, dy)
            await asyncio.sleep(0.25)
        frame = await game.frame(fresh=True)
        await journal.begin(
            "photo",
            slot=slot, before=len(stamps),
            previous=stamps[-1] if stamps else "",
            stamp=signature(crop(frame.pixels, (0.09, 0.11, 0.82, 0.78))),
        )
        await game.press("f", settle=0.9)
        await game.wait_text("显示玩家信息", (0.01, 0.897, 0.21, 0.09), contains=True, timeout=6)
        # The actor can change pose between the camera HUD and the shutter.
        # Store the actual exposure before leaving its preview.
        preview = await game.frame()
        exposure = crop(preview.pixels, (0.2066, 0.2014, 0.5978, 0.5273))
        stamp = signature(exposure)
        shot_images[slot] = exposure
        photo_record = {"index": len(stamps), "stamp": stamp, "preview": True}
        if fresh_start:
            photo_record["index"] = shot_index
            photo_record["from_end"] = count - shot_index
        await journal.confirm(photo=photo_record)
        stamps.append(stamp)
        ready.append(slot)
        await game.press("Escape", settle=.45)
        await game.wait_text("拍照", CAMERA, contains=True)
    if count > 0:
        await game.press("Escape")
        await enter_feed(game)
    reason = ""
    if count < len(missing):
        reason = "相册已满，已保留原有照片" if len(stamps) >= 36 else "游戏内今日发布额度不足"
    return sorted(ready), reason


async def my_profile(game):
    await game.click_text("我的", SIDEBAR)
    await game.wait_text("帖子", (0.16, 0.265, 0.105, 0.08))
    names = await read_lines(game, (0.241, 0.133, 0.36, 0.076), fresh=False)
    if not names:
        raise stop("未确认呗果当前作者名称")
    return names[0]


async def verify_publication(game, journal, *, just_submitted=False):
    pending = journal.data["pending"]
    # For a live submission the exact +1 counter is sufficient proof. On
    # restart a player may also have posted, so reconcile the title first.
    if just_submitted:
        quota = await open_compose(game)
        await game.press("Escape", settle=.45)
        await game.wait_text("创作中心", SIDEBAR)
        if quota == pending["before"] + 1:
            await journal.confirm()
            return
    await my_profile(game)
    for _ in range(3):
        if await game.find(pending["title"], (0.162, 0.35, 0.82, 0.64), fresh=True):
            await journal.confirm()
            return
        if hasattr(game, "texts"):
            lines = await read_lines(game, (0.162, 0.35, 0.82, 0.64), fresh=False, min_score=0.6)
            if any(_CORE_TEXT_RE.sub("", pending["title"]) == _CORE_TEXT_RE.sub("", line) for line in lines):
                await journal.confirm()
                return
        await asyncio.sleep(0.35)
    quota = await open_compose(game)
    repeated_quota = None
    if not just_submitted and quota == pending["before"] and hasattr(game, "texts"):
        repeated_quota = await read_publish_quota(game)
    await game.press("Escape")
    await game.wait_text("创作中心", SIDEBAR)
    if not just_submitted:
        if repeated_quota == quota:
            await journal.mark_unpublished()
            return
        raise stop("个人帖子列表尚未确认上次提交的标题")
    if quota != pending["before"] + 1:
        raise stop("已提交的照片帖尚未在个人页或今日发布次数中确认")
    await journal.confirm()


async def publish_photo(game, journal, slot):
    from cloud_nte.game.modules.bagel.bagel_album import album

    photo = journal.data["photos"][slot]
    quota = await open_compose(game)
    if quota >= LIMIT:
        await game.press("Escape")
        await game.wait_text("创作中心", SIDEBAR)
        return exhausted_quota(journal)
    await open_picker(game)
    try:
        await album(game, select=photo)
    except TaskError as exc:
        if exc.code != "bagel_photo_missing":
            raise
        await game.capture_evidence("bagel_missing_photo")
        await close_picker(game)
        raise
    await game.click_text("确认", (0.8, 0.85, 0.18, 0.11))
    await game.wait_text("发布帖子", COMPOSE)
    if await game.find("请选择发布内容", PHOTO_PROMPT):
        raise stop("照片尚未附到帖子")
    shot_images = getattr(game, "_bagel_shot_images", None) or {}
    used_titles = set(journal.data.setdefault("used_titles", []))
    title, body = await generate_bagel_caption(
        game, shot_images.get(slot), exclude_titles=used_titles
    )
    if title not in used_titles:
        used_titles.add(title)
        journal.data["used_titles"] = sorted(used_titles)
    await input_text(game, (0.803, 0.229), title, (0.71, 0.19, 0.26, 0.082))
    await input_text(game, (0.79, 0.417), body, (0.71, 0.369, 0.26, 0.34))
    button = await game.wait_text("发布", PUBLISH)
    await journal.begin("publish", slot=slot, title=title, before=quota)
    await game.tap(button.x, button.y)
    await game.wait_text("创作中心", SIDEBAR, timeout=10)
    await verify_publication(game, journal, just_submitted=True)


async def photo_posts(game, journal):
    pending = (journal.data["pending"] or {}).get("kind")
    if pending == "publish":
        await verify_publication(game, journal)
    if len(journal.data["published"]) >= LIMIT:
        return ""
    slots, reason = await capture_batch(game, journal)
    for slot in slots:
        try:
            limit = await publish_photo(game, journal, slot)
        except TaskError as exc:
            if exc.code != "bagel_photo_missing":
                raise
            reason = exc.message
            if exc.details.get("empty"):
                break
            continue
        if limit:
            return limit
    return reason


async def bagel(game, config=None):
    from cloud_nte.game.modules.bagel.bagel_social import browse

    action_names = ("like", "favorite", "follow", "comment")
    actions = tuple(
        kind for kind in action_names
        if getattr(config, kind, kind in {"like", "favorite"})
    )

    def remember(journal):
        result = journal.result("partial", "当前已保存的呗果进度")
        game.pending_step_results = [
            {
                "step": "bagel",
                "module_id": getattr(game, "current_module_id", "bagel"),
                "name": "呗果日常",
                **asdict(result),
            }
        ]

    journal = BagelJournal(game.ctx, remember, actions=actions)
    if journal.complete:
        return journal.result("skipped", "今天的呗果日常已完成")
    remember(journal)
    reason = ""
    recoverable = {
        "bagel_unconfirmed",
        "bagel_pending",
        "bagel_day_changed",
        "game_page_not_recognized",
    }
    try:
        pending = (journal.data["pending"] or {}).get("kind")
        if pending is not None or journal.data["photos"]:
            await enter_feed(game)
        await journal.defer_social()
        pending = (journal.data["pending"] or {}).get("kind")
        if pending in (None, "photo", "publish"):
            try:
                reason = await photo_posts(game, journal)
            except TaskError as exc:
                if exc.code not in recoverable:
                    raise
                reason = "。".join(filter(None, (reason, exc.message)))
                if exc.details.get("expected_text"):
                    reason += f"（{exc.details['expected_text']}）"
                game.ctx.log(f"呗果发帖暂停：{reason}")
                await game.capture_evidence("bagel_unconfirmed", required=True)
                if not journal.social_complete and not journal.data["pending"]:
                    if await game.find("发布帖子", COMPOSE, fresh=True):
                        await game.tap(.954, .063)
                    await game.ensure_map()
                    await enter_feed(game)
        pending = (journal.data["pending"] or {}).get("kind")
        if not journal.social_complete and pending not in {"photo", "publish"}:
            own_name = await my_profile(game)
            await browse(game, journal, own_name)
        if not journal.complete and not reason:
            reason = "本日发布额度、相册空间或符合条件的帖子不足"
    except TaskError as exc:
        if exc.code == "bagel_external_quota":
            await game.browser.input.release()
            await game.ensure_map()
            result = journal.result("partial", exc.message)
            result.message = f"本地照片 {journal.counts['photos']}/5。{exc.message}"
            result.details["observed_publish_quota"] = LIMIT
            return result
        if exc.code not in recoverable:
            raise
        reason = "。".join(filter(None, (reason, exc.message)))
        if exc.details.get("expected_text"):
            reason += f"（{exc.details['expected_text']}）"
        await game.capture_evidence("bagel_unconfirmed", required=True)
    await game.browser.input.release()
    await game.ensure_map()
    return journal.result("succeeded" if journal.complete else "partial", reason)
