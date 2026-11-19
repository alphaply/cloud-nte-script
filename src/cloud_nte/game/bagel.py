"""Operate the in-game Bagel phone app on the browser video surface."""

import asyncio
import re
from dataclasses import asdict

from cloud_nte.browser import TaskError
from cloud_nte.game.bagel_progress import LIMIT, BagelJournal
from cloud_nte.game.visual import normalized_text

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
CAPTIONS = (
    ("街头随拍", "分享今天的风景，欢迎互赞互评互关。"),
    ("镜头里的日常", "今日随拍一张，欢迎来互赞互评。"),
    ("留一张纪念", "记录路上的风景，一起互赞互关吧。"),
    ("海特洛随手拍", "分享此刻的画面，欢迎互评互关。"),
    ("今天的明信片", "留个影，想互赞互评的朋友来坐坐。"),
)
REPLIES = ("来串门啦！", "来留个脚印！", "谢谢分享！", "互助打卡！", "来看看你的动态！")


def stop(message):
    return TaskError("bagel_unconfirmed", message)


async def read_lines(game, region, *, fresh=True):
    return [
        normalized_text(h.text)
        for h in await game.texts(region, fresh=fresh)
        if h.score >= 0.75 and h.text.strip()
    ]


async def enter_feed(game):
    await game.phone()
    await game.click_text("呗果", (0.71, 0.36, 0.25, 0.44))
    await game.wait_text("创作中心", SIDEBAR)


async def open_compose(game):
    await game.click_text("发布", (0, 0.88, 0.12, 0.1))
    await game.wait_text("发布帖子", COMPOSE)
    await game.wait_text("发布次数", QUOTA, contains=True, timeout=6)
    lines = "".join(await read_lines(game, QUOTA, fresh=False))
    match = re.search(r"([0-5])/5", lines)
    if not match:
        raise stop("未读清今日发布次数")
    return int(match[1])


async def open_picker(game):
    await game.click_text("请选择发布内容", PHOTO_PROMPT)
    await game.wait_text("图片", PICKER)
    await game.wait_text("确认", (0.80, 0.85, 0.18, 0.11))


async def feed_to_phone(game):
    await game.wait_text("创作中心", SIDEBAR)
    await game.press("Escape")
    await game.wait_text("环期赏令", (0.70, 0.2, 0.28, 0.5), timeout=5)


async def start_camera(game):
    await game.phone()
    await game.tap(0.748, 0.875)
    await game.wait_text("拍照", CAMERA, contains=True)


async def input_text(game, point, value, region):
    # The cloud client opens a text editor across the top of the video.
    await game.tap(*point)
    await game.wait_text("确认", (0.81, 0, 0.11, 0.065), timeout=5)
    await game.browser.input.command({"type": "text", "text": value})
    await game.click_text("确认", (0.81, 0, 0.11, 0.065))
    expected = normalized_text(value)
    for _ in range(4):
        # The composer wraps body text. OCR returns one hit per displayed line.
        actual = "".join(await read_lines(game, region))
        if expected in actual:
            return
        await asyncio.sleep(0.25)
    raise stop("未能核对输入到呗果的文字")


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


async def capture_batch(game, journal):
    from cloud_nte.game.bagel_album import album, matches, signature

    quota = await open_compose(game)
    pending = journal.data["pending"]
    if quota >= LIMIT and not pending:
        await game.press("Escape")
        await game.wait_text("创作中心", SIDEBAR)
        return "游戏内今日发布次数已用完"
    await open_picker(game)
    stamps = await album(game)
    await close_picker(game)
    if pending:
        before = pending["before"]
        if (
            len(stamps) != before + 1
            or not matches(stamps[-1], pending["stamp"], tolerance=16)
            or (before and not matches(stamps[before - 1], pending["previous"], tolerance=16))
        ):
            raise stop("相册中的新增照片与拍摄记录未对应，保留待核对进度")
        await journal.confirm(photo={"index": before, "stamp": stamps[-1]})

    remaining = LIMIT - len(journal.data["photos"])
    count = min(remaining, LIMIT - quota, 36 - len(stamps))
    if count > 0:
        await feed_to_phone(game)
        await start_camera(game)
    for _ in range(count):
        frame = await game.frame(fresh=True)
        await journal.begin(
            "photo",
            before=len(stamps),
            previous=stamps[-1] if stamps else "",
            stamp=signature(crop(frame.pixels, (0.09, 0.11, 0.82, 0.78))),
        )
        await game.press("f", settle=0.9)
        await game.wait_text("显示玩家信息", (0.01, 0.897, 0.21, 0.09), contains=True, timeout=6)
        # The actor can change pose between the camera HUD and the shutter.
        # Store the actual exposure before leaving its preview.
        preview = await game.frame()
        stamp = signature(crop(preview.pixels, (0.2066, 0.2014, 0.5978, 0.5273)))
        await journal.confirm(photo={"index": len(stamps), "stamp": stamp, "preview": True})
        stamps.append(stamp)
        await game.press("Escape")
        await game.wait_text("拍照", CAMERA, contains=True)
    if count > 0:
        await game.press("Escape")
        await enter_feed(game)
    if count < remaining:
        return "相册已满，已保留原有照片" if len(stamps) >= 36 else "游戏内今日发布额度不足"
    return ""


async def my_profile(game):
    await game.click_text("我的", SIDEBAR)
    await game.wait_text("帖子", (0.16, 0.265, 0.105, 0.08))
    names = await read_lines(game, (0.241, 0.133, 0.36, 0.076))
    if len(names) != 1:
        raise stop("未确认呗果当前作者名称")
    return names[0]


async def verify_publication(game, journal, *, just_submitted=False):
    pending = journal.data["pending"]
    await my_profile(game)
    for _ in range(3):
        if await game.find(pending["title"], (0.162, 0.35, 0.82, 0.64), fresh=True):
            await journal.confirm()
            return
        await asyncio.sleep(0.35)
    if not just_submitted:
        raise stop("个人帖子列表尚未确认上次提交的标题")
    quota = await open_compose(game)
    await game.press("Escape")
    await game.wait_text("创作中心", SIDEBAR)
    if quota != pending["before"] + 1:
        raise stop("已提交的照片帖尚未在个人页或今日发布次数中确认")
    await journal.confirm()


async def publish_photo(game, journal, slot):
    from cloud_nte.game.bagel_album import album

    photo = journal.data["photos"][slot]
    quota = await open_compose(game)
    if quota >= LIMIT:
        await game.press("Escape")
        await game.wait_text("创作中心", SIDEBAR)
        return "游戏内今日发布次数已用完"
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
    if await game.find("请选择发布内容", PHOTO_PROMPT, fresh=True):
        raise stop("照片尚未附到帖子")
    title, body = CAPTIONS[slot]
    title += journal.day.replace("-", "")[2:]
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
    reason = ""
    if pending == "photo" or len(journal.data["photos"]) < LIMIT:
        reason = await capture_batch(game, journal)
    # A fresh cloud album can reuse the ordinals of lost photos. Only the
    # most recent exposure assigned to each ordinal can still occupy it.
    slots = {photo["index"]: i for i, photo in enumerate(journal.data["photos"])}
    if len(slots) < len(journal.data["photos"]) and not reason:
        reason = "云相册已更换，部分旧照片已不在当前相册中"
    for slot in sorted(slots.values()):
        if slot in journal.data["published"]:
            continue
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


async def bagel(game):
    from cloud_nte.game.bagel_social import browse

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

    journal = BagelJournal(game.ctx, remember)
    if journal.complete:
        return journal.result("skipped", "今天的呗果日常已完成")
    remember(journal)
    reason = ""
    try:
        await enter_feed(game)
        pending = (journal.data["pending"] or {}).get("kind")
        if pending in (None, "photo", "publish"):
            reason = await photo_posts(game, journal)
        if not journal.social_complete:
            own_name = await my_profile(game)
            await browse(game, journal, own_name)
        if not journal.complete and not reason:
            reason = "本日发布额度、相册空间或符合条件的帖子不足"
    except TaskError as exc:
        if exc.code not in {
            "bagel_unconfirmed",
            "bagel_pending",
            "bagel_day_changed",
            "game_page_not_recognized",
        }:
            raise
        reason = "。".join(filter(None, (reason, exc.message)))
        if exc.details.get("expected_text"):
            reason += f"（{exc.details['expected_text']}）"
        await game.capture_evidence("bagel_unconfirmed")
    await game.browser.input.release()
    await game.ensure_map()
    return journal.result("succeeded" if journal.complete else "partial", reason)
