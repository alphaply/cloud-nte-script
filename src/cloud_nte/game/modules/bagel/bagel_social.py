"""Read public posts and operate only the controls on a verified mutual-help post."""

import asyncio
import re
import time
from contextlib import nullcontext
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from statistics import median

import cv2
import numpy as np

from cloud_nte.game.common.visual import load_template, normalized_text
from cloud_nte.game.modules.bagel.bagel import (
    AUTHOR,
    FOLLOW,
    POST_NO,
    REPLY,
    SIDEBAR,
    SORT,
    _text_matches,
    crop,
    input_text,
    read_lines,
    stop,
)
from cloud_nte.game.modules.bagel.bagel_progress import ACTION_LABELS, SOCIAL_ACTIONS
from cloud_nte.runtime.browser import TaskError

_RE_PATTERN_SPAM = re.compile(r"(^[a-z\s]+$|^[0-9\s]+$|^[\W_]+$)", re.IGNORECASE)
_RE_SPAM_CLEANER = re.compile(r"[\d\s\=\÷\+\*\/\\|\[\]\{\}\(\)\<\>\?¿¡§¶†‡■□▲△▼▽◆◇○●•★☆\-]")
_WHITELIST_STRICT_EXACT = {
    "服了",
    "呃呃",
    "草生",
    "确实",
    "qs",
    "gg",
    "fr",
    "4k",
    "xd",
    ":)",
    "(:",
    "6",
    "六",
    "绷",
    "典",
    "乐",
    "草",
    "喂",
    "哈",
    "神",
    "大",
    "巨",
    "顶",
    "寄",
    "润",
    "麻",
    "躺",
}
_WHITELIST_SPECIAL_MEMES = {
    "114514",
    "1919810",
    "2333",
    "666",
    "520",
    "1314",
    "886",
    "555",
    "7777777",
    "awsl",
    "yyds",
    "nsdd",
    "xswl",
    "dddd",
    "jbl",
    "vrc",
    "lol",
    "lmao",
    "rofl",
    "omg",
    "wtf",
    "wth",
    "wip",
    "afk",
    "brb",
    "thx",
    "mvp",
    "npc",
    "ㄹㅇ",
    "ㄱㅇㅇ",
    "www",
    "???",
    "!!!",
    "!?",
    "qaq",
    "orz",
    "otz",
    "owo",
    "qwq",
    "tat",
}


@dataclass(frozen=True)
class FeedCard:
    title: str
    author: str
    x: float
    y: float

    def same_post(self, other):
        # A clipped card at a viewport edge may temporarily lose its byline.
        if self.title == other.title:
            return not self.author or not other.author or self.author == other.author
        return (not self.author and self.title == other.author or
                not other.author and other.title == self.author)


def feed_cards(hits, pixels=None):
    columns = [[] for _ in range(4)]
    for hit in sorted(hits, key=lambda h: h.y):
        label = normalized_text(hit.text)
        if hit.score < .65 or not label:
            continue
        column = int((hit.x - .165) // .207)
        if 0 <= column < 4:
            start = .165 + column * .207
            if hit.x - start > .145 and re.fullmatch(r"[♥♡]?\d+[万wW]?", label):
                continue
            if pixels is not None:
                # Only the caption strip has a light background across the
                # card. A screenshot can contain its own headings and buttons.
                strip = crop(pixels, (start + .010, hit.y - .009, .177, .018))
                if (not -.005 <= hit.x - hit.width / 2 - start <= .060
                        or (strip.min(axis=2) > 195).mean() < .55):
                    continue
            columns[column].append(hit)
    cards = []
    for column in columns:
        rows = []
        for hit in column:
            if rows:
                last = rows[-1][-1]
                gap = hit.y - hit.height / 2 - (last.y + last.height / 2)
                if gap < .035:
                    rows[-1].append(hit)
                    continue
            rows.append([hit])
        for row in rows:
            first = row[0]
            author = normalized_text(row[-1].text) if len(row) > 1 else ""
            cards.append(FeedCard(normalized_text(first.text), author, first.x, first.y))
    return sorted(cards, key=lambda c: (not invites_help(c.title), not is_clean_post(c.title), c.y, c.x))


def feed_view(frame, region):
    if frame is None:
        return None
    x, y, w, h = region
    body = frame.pixels[round(y * frame.height):round((y + h) * frame.height),
                        round(x * frame.width):round((x + w) * frame.width)]
    return cv2.resize(cv2.cvtColor(body, cv2.COLOR_BGR2GRAY), (320, 160), interpolation=cv2.INTER_AREA)


def same_view(a, b):
    return a is not None and b is not None and np.mean(cv2.absdiff(a, b) > 22) < .06


# The photo centre also falls inside the video button (8 px higher).
LIGHTBOX_CLOSE = (1827 / 1920, 89 / 1080)


def lightbox_visible(pixels):
    """Match the two observed media controls, both below the app close button."""
    y, x = np.abs(np.indices((32, 32)) - 15.5)
    cross = (np.abs(x-y) <= 3) & (np.maximum(x, y) <= 10)
    for centre in (89, 81):
        area = crop(pixels, (1811 / 1920, (centre - 16) / 1080, 32 / 1920, 32 / 1080))
        icon = cv2.resize(cv2.cvtColor(area, cv2.COLOR_BGR2GRAY), (32, 32))
        if icon[cross].mean() - icon[~cross].mean() >= 95:
            break
    else:
        return False
    # The blurred margins have no sidebar or white author/comments panel.
    for left in (.008, .945):
        side = crop(pixels, (left, .17, .047, .70))
        gray = cv2.cvtColor(side, cv2.COLOR_BGR2GRAY)
        if gray.mean() > 152 or np.mean(cv2.absdiff(gray[1:], gray[:-1]) > 16) > .012:
            return False
    return True


async def dismiss_lightbox(game):
    frame = game.current
    if frame.stale or not lightbox_visible(frame.pixels):
        return False
    game.ctx.log("呗果已识别全屏预览，关闭后核对当前帖子或列表")
    await game.tap(*LIGHTBOX_CLOSE, settle=.55)
    for attempt in range(3):
        if attempt:
            await asyncio.sleep(.35)
        frame = await game.frame(fresh=True)
        if not frame.stale and not lightbox_visible(frame.pixels):
            return True
    # Only send Escape while the same overlay is still visible.
    if not frame.stale:
        await game.press("Escape")
        frame = await game.frame(fresh=True)
        if not frame.stale and not lightbox_visible(frame.pixels):
            return True
    raise stop("未能确认全屏预览已关闭")


def advanced(before, after, old_view=None, new_view=None):
    if not after or same_view(old_view, new_view):
        return False
    # Compare several horizontal bands of the list, away from the toolbar.
    # A changed like count, hover animation or missing OCR label is not a scroll.
    if old_view is not None and new_view is not None:
        offsets = []
        for y in range(0, 145, 16):
            band = old_view[y:y+16]
            if band.std() < 12:
                continue
            _, score, _, (_, new_y) = cv2.minMaxLoc(cv2.matchTemplate(
                new_view, band, cv2.TM_CCOEFF_NORMED))
            if score >= .86:
                offsets.append(y - new_y)
        if len(offsets) >= 2:
            return median(offsets) >= 8
    shifts = []
    for old in before:
        matches = [new for new in after if old.same_post(new) and abs(old.x - new.x) < .12]
        if len(matches) == 1:
            shifts.append(old.y - matches[0].y)
    if shifts:
        return median(shifts) > .04
    # A full page jump has no overlapping anchors. Require independent
    # evidence from the image and multiple previously absent labels.
    return (old_view is not None and new_view is not None
            and np.mean(cv2.absdiff(old_view, new_view) > 22) > .25
            and len({c.title for c in after} - {c.title for c in before}) >= 2)


def is_clean_post(text: str) -> bool:
    """Reject empty strings and pure gibberish/symbol spam (ported from ok-nte posts_filter)."""
    raw = str(text or "").strip()
    if not raw:
        return False
    lower = raw.lower()
    if lower in _WHITELIST_STRICT_EXACT or lower in _WHITELIST_SPECIAL_MEMES:
        return True
    if len(raw) < 3 or _RE_PATTERN_SPAM.match(raw):
        return False
    meaningful = _RE_SPAM_CLEANER.sub("", raw).strip()
    if len(meaningful) < 3:
        return meaningful.lower() in _WHITELIST_STRICT_EXACT or any(
            meme in lower for meme in _WHITELIST_SPECIAL_MEMES
        )
    if _RE_PATTERN_SPAM.match(meaningful):
        return meaningful.lower() in _WHITELIST_STRICT_EXACT or any(
            meme in meaningful.lower() for meme in _WHITELIST_SPECIAL_MEMES
        )
    return True


def invites_help(text):
    text = normalized_text(text)
    if re.search(
        r"(?:拒绝|禁止|谢绝|请勿|不要|不想|不求|不|勿|别)[^，。！!？?]{0,6}(?:互|求赞|回赞)", text
    ):
        return False
    return bool(re.search(r"互[赞評评关關粉]|互[互]+|有[赞評评关]必回|求互|回赞", text))


@lru_cache(maxsize=1)
def heart_template():
    path = Path(__file__).resolve().parents[2] / "assets" / "bagel_unliked.png"
    return load_template(path, grayscale=True)


def heart_state(pixels):
    area = crop(pixels, (0.523, 0.832, 0.021, 0.034))
    template = heart_template()
    gray = cv2.resize(cv2.cvtColor(area, cv2.COLOR_BGR2GRAY), template.shape[::-1])
    if cv2.matchTemplate(gray, template, cv2.TM_CCOEFF_NORMED)[0, 0] > 0.72:
        return "available"
    hsv = cv2.cvtColor(area, cv2.COLOR_BGR2HSV)
    pink = cv2.inRange(hsv, (156, 70, 155), (179, 220, 255))
    if 0.21 < (pink > 0).mean() < 0.7 and pink[pink.shape[0] // 2, pink.shape[1] // 2]:
        return "already"
    return None


# The action row is anchored to the picture. The number beside the star
# changes with the post and does not indicate the current user's selection.
FAVORITE_BUTTON = (1159 / 1920, 917 / 1080)


def star_state(pixels):
    area = crop(pixels, (1139 / 1920, 897 / 1080, 40 / 1920, 40 / 1080))
    icon = cv2.resize(area, (40, 40))
    star = np.zeros((40, 40), np.uint8)
    points = np.array([
        [20, 5], [25, 14], [35, 17], [28, 24], [29, 34],
        [20, 30], [10, 34], [12, 24], [4, 17], [15, 14],
    ], dtype=np.int32)
    cv2.fillPoly(star, [points], 1)
    white = cv2.inRange(icon, (165, 165, 165), (255, 255, 255))
    hsv = cv2.cvtColor(icon, cv2.COLOR_BGR2HSV)
    gold = cv2.inRange(hsv, (12, 65, 160), (39, 255, 255))
    pink = cv2.inRange(hsv, (155, 65, 160), (179, 255, 255))
    for mask in (white | gold | pink, white):
        closed = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
        contours, _ = cv2.findContours(closed, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        shape = np.zeros_like(star)
        cv2.drawContours(shape, contours, -1, 1, -1)
        # Compare the silhouette before using the centre to distinguish an
        # outline from a filled star. Unknown frames must never toggle a star.
        # A half-size frame can round both crop edges by a reference pixel.
        padded = cv2.copyMakeBorder(shape, 1, 1, 1, 1, cv2.BORDER_CONSTANT)
        overlap = cv2.matchTemplate(padded, star, cv2.TM_CCORR).max()
        if overlap / (shape.sum() + star.sum() - overlap) < .73:
            continue
        centre = np.mean(mask[16:24, 16:24] > 0)
        if centre >= .85:
            return "already"
        if centre < .12 and np.mean(white[star != 0] > 0) > .24:
            return "available"
    return None


async def favorite_state(game):
    return star_state((await game.frame(fresh=True)).pixels)


def content_bottom(pixels):
    # The horizontal rule above the comments spans the full author panel.
    # Text in another player's comment must never qualify the parent post.
    h, w = pixels.shape[:2]
    rows = pixels[:, round(w * 0.73) : round(w * 0.96)].mean(axis=2)
    gap = max(1, round(h / 540))
    for y in range(round(0.26 * h), round(0.62 * h)):
        if ((rows[y - gap] > 235) & (rows[y] < rows[y - gap] - 6)).mean() > 0.94:
            return y / h
    return None


async def detail(game):
    # Read the same verified detail frame as the reply field.
    hit = await game.find("No.", POST_NO, contains=True)
    if not hit:
        return None
    number = re.search(r"No[.。]?\s*(\d+)", normalized_text(hit.text), re.I)
    if not number:
        return None
    bottom = content_bottom((await game.frame()).pixels) or 0.48
    names = await read_lines(game, AUTHOR, fresh=False)
    if not names:
        return None
    lines = await read_lines(game, (0.713, 0.203, 0.262, max(0.05, bottom - 0.203)), fresh=False)
    return number[1], names[0], "".join(lines)


async def follow_state(game):
    hits = await read_lines(game, FOLLOW)
    if hits == ["关注"]:
        return "available"
    if hits in (["取消关注"], ["已关注"], ["互相关注"], ["互关"]):
        return "already"
    return None


async def own_comment(game, name, text, *, fresh=True):
    lines = await game.texts((0.71, 0.30, 0.268, 0.54), fresh=fresh)
    return any(
        normalized_text(a.text) == name
        and a.score >= 0.75
        and _text_matches(text, b.text)
        and b.score >= 0.65
        and 0 < b.y - a.y < 0.054
        and abs(a.x - a.width / 2 - b.x + b.width / 2) < 0.025
        for a in lines
        for b in lines
    )


async def interact(game, journal, number, own_name, author_name=""):
    post = journal.data["posts"].setdefault(number, {})
    if journal.data["pending"]:
        await journal.defer_social()
    if number in journal.data.get("unverified_social", {}):
        # A previous submission reserves this post. Never replay a pending
        # toggle or overwrite it with a different action after a config change.
        if number in journal.active_intents:
            await reconcile_social(game, journal, number, own_name)
        return
    for kind in getattr(journal, "actions", SOCIAL_ACTIONS):
        if kind in post or not journal.needs_social(kind):
            continue
        if kind == "like":
            state = heart_state((await game.frame(fresh=True)).pixels)
        elif kind == "favorite":
            state = await favorite_state(game)
        elif kind == "follow":
            state = await follow_state(game)
        else:
            state = "available"
        if state == "already":
            post[kind] = "already"
            await journal.save()
            continue
        if state != "available":
            continue
        reply = None
        if kind == "follow":
            button = await game.wait_text("关注", FOLLOW)
        elif kind == "comment":
            from cloud_nte.game.modules.bagel.bagel_corpus import pick_reply_content

            reply = pick_reply_content(author_name, index=journal.counts["comment"])
            await input_text(game, (0.79, 0.907), reply, (0.705, 0.79, 0.275, 0.064))
            await game.wait_text("取消", (0.704, 0.855, 0.142, 0.072))
            button = await game.wait_text("确认", (0.848, 0.855, 0.138, 0.072))
        await journal.begin(kind, post=number, **({"text": reply} if reply else {}))
        if kind == "like":
            await game.tap(0.533, 0.849)
        elif kind == "favorite":
            await game.tap(*FAVORITE_BUTTON)
        else:
            await game.tap(button.x, button.y)
        deadline = time.monotonic() + 12.
        for _ in range(3):
            if kind == "like":
                ok = heart_state((await game.frame(fresh=True)).pixels) == "already"
            elif kind == "favorite":
                ok = await favorite_state(game) == "already"
            elif kind == "follow":
                ok = await follow_state(game) == "already"
            else:
                ok = await game.find(
                    ["评论成功", "发布评论成功"], (0.35, 0.12, 0.30, 0.48), fresh=True
                ) or await own_comment(game, own_name, reply, fresh=False)
            if ok:
                await journal.confirm()
                break
            if kind == "comment":
                if time.monotonic() >= deadline:
                    break
                await asyncio.sleep(.35)
        if journal.data["pending"]:
            await journal.defer_social()
            await reconcile_social(game, journal, number, own_name)
            if number in journal.data["unverified_social"]:
                action = ACTION_LABELS[kind]
                game.ctx.log(f"呗果帖子 {number} 的{action}已提交待核对，继续浏览")
                return


async def walk_posts(game, tab, tab_region, body_region, **options):
    with game.handle_frames(dismiss_lightbox) if hasattr(game, "handle_frames") else nullcontext():
        return await _walk_posts(game, tab, tab_region, body_region, **options)


async def _walk_posts(game, tab, tab_region, body_region, *, pages, visit, completed=(), cards_per_page=8,
                      needs_follow=None, skip_card=None):
    async def read_list(previous=None):
        try:
            await game.wait_text(tab, tab_region, timeout=8)
        except TaskError as exc:
            # Escape may have closed only the enlarged photo. Pop exactly
            # one verified detail page, never an unidentified overlay.
            if (exc.code != "game_page_not_recognized"
                    or not await game.find("说点什么", REPLY, contains=True, fresh=True)
                    or not await game.find("No.", POST_NO, contains=True)):
                raise
            await game.press("Escape")
            await game.wait_text(tab, tab_region, timeout=8)
        frame = getattr(game, "current", None)
        view = feed_view(frame, body_region)
        # Reuse only after rechecking the tab and matching the full list.
        if previous and same_view(previous[1], view):
            return previous
        cards = feed_cards(await game.texts(body_region), frame.pixels if frame else None)
        # Thumbnails can finish loading and reflow the list during a slow OCR
        # pass. Discard the old click coordinates if the page has changed.
        if frame is not None and time.monotonic() - getattr(frame, "captured_at", float("inf")) > .25:
            fresh = await game.frame(fresh=True)
            if not same_view(view, feed_view(fresh, body_region)):
                await game.wait_text(tab, tab_region, timeout=8)
                cards = feed_cards(await game.texts(body_region), game.current.pixels)
        return cards, feed_view(getattr(game, "current", None), body_region)

    async def opened_detail():
        for attempt in range(4):
            if attempt:
                await asyncio.sleep(.35)
            if await game.find("说点什么", REPLY, contains=True, fresh=True):
                return True
            # A missing reply label is not proof we're back in the list.
            frame = getattr(game, "current", None)
            if frame is not None and heart_state(frame.pixels) and star_state(frame.pixels):
                return True
            if attempt and await game.find(tab, tab_region):
                return False
        return False

    known_labels = {(card.title, card.author) for card in completed if card.author}
    attempts = 0
    numbers = set()
    bylines = set()
    cards, view = await read_list()
    history = [view]
    tried = []
    limit = pages + (24 if needs_follow else 0)
    page = 0
    for page in range(1, limit + 1):
        previous_attempts = attempts
        for _ in range(cards_per_page):
            card = next((c for c in cards if (c.title, c.author) not in known_labels
                         and not (not c.author and c.title in bylines)
                         and not any(c.same_post(old) and (abs(c.x-old.x) < .12 or
                                     (not old.author and old.title == c.author)) for old in tried)
                         and not (skip_card and skip_card(c))), None)
            if card is None:
                break
            tried.append(card)
            attempts += 1
            await game.tap(card.x, card.y, settle=.7)
            if await opened_detail():
                item = await detail(game)
                if item and card.author:
                    known_labels.add((card.title, card.author))
                done = False
                if item:
                    bylines.add(normalized_text(item[1]))
                    if card.author:
                        bylines.add(card.author)
                if item and item[0] not in numbers:
                    numbers.add(item[0])
                    done = await visit(item, card)
                await game.press("Escape")
                if done:
                    return ""
            # Escape can restore an earlier scroll position or reorder the cards.
            cards, view = await read_list((cards, view))
        if page == limit or (page >= pages and not (needs_follow and needs_follow())):
            break
        distance = 1440 if attempts == previous_attempts else 1200
        await game.scroll(distance, x=.72, y=.71)
        next_cards, next_view = await read_list()
        method = "滚轮"
        if not advanced(cards, next_cards, view, next_view):
            method = "拖动"
            await game.drag((.578, .84), (.578, .37), settle=.65)
            next_cards, next_view = await read_list()
            if not advanced(cards, next_cards, view, next_view):
                return f"「{tab}」列表已到底或滚动后未见新帖子，尝试 {attempts} 张，读到 {len(numbers)} 篇不同帖子"
        if any(same_view(prior, next_view) for prior in history):
            return f"「{tab}」返回已浏览的列表，停止重复打开，读到 {len(numbers)} 篇不同帖子"
        history.append(next_view)
        game.ctx.log(f"呗果「{tab}」{method}后确认列表上移，尝试 {attempts} 张，读到 {len(numbers)} 篇不同帖子")
        cards, view = next_cards, next_view
    return f"已达「{tab}」本次浏览上限 {page} 屏"


async def reconcile_social(game, journal, number, own_name):
    unverified = journal.data["unverified_social"]
    intent = unverified[number]
    kind = intent["kind"]
    if kind == "like":
        confirmed = heart_state((await game.frame(fresh=True)).pixels) == "already"
    elif kind == "favorite":
        confirmed = await favorite_state(game) == "already"
    elif kind == "follow":
        confirmed = await follow_state(game) == "already"
    else:
        confirmed = await own_comment(game, own_name, intent.get("text", ""))
        for _ in range(2):
            if confirmed:
                break
            await game.scroll(360, x=.87, y=.71)
            confirmed = await own_comment(game, own_name, intent.get("text", ""))
    if confirmed:
        journal.data["posts"].setdefault(number, {})[kind] = "confirmed"
        del unverified[number]
        await journal.save()


async def resume_liked_post(game, journal, own_name):
    await journal.defer_social()
    unverified = journal.active_intents
    wanted = set(unverified) | {
        number for number, post in journal.data["posts"].items()
        if post.get("like") == "confirmed" and number not in journal.data.get("unverified_social", {})
        and any(k not in post and journal.needs_social(k) for k in journal.actions)
    }
    if not wanted:
        return

    async def resume(item, card):
        number, author, content = item
        if number in unverified and author != own_name:
            await reconcile_social(game, journal, number, own_name)
            wanted.discard(number)
        elif (number in wanted and author != own_name and (invites_help(content) or is_clean_post(content))):
            await interact(game, journal, number, own_name, author_name=author)
            wanted.discard(number)
        return not wanted

    liked_tab = (.35, .26, .16, .10)
    await game.click_text("点赞", liked_tab)
    labels = journal.data.get("feed_labels", {})
    targets = [FeedCard(labels[n]["title"], labels[n]["author"], 0, 0) for n in wanted if n in labels]

    def skip_unrelated(card):
        return len(targets) == len(wanted) and not any(card.same_post(t) for t in targets)

    await walk_posts(game, "点赞", liked_tab, (.165, .36, .827, .61), pages=3, visit=resume,
                     skip_card=skip_unrelated)


async def open_latest(game):
    await game.click_text("推荐", SIDEBAR)
    await game.wait_text("搜索帖子", (0.60, 0.10, 0.35, 0.09))
    if not await game.find("最新", SORT):
        await game.tap(0.296, 0.157)
        await game.click_text("最新", (0.179, 0.18, 0.14, 0.37))


async def browse(game, journal, own_name):
    await resume_liked_post(game, journal, own_name)
    if journal.social_complete:
        return
    if journal.social_reserved:
        raise stop("已核对点赞列表，仍有待确认的互动，保留当天进度")
    await open_latest(game)

    seen = set()

    # Store only cards tied to a verified detail number. Existing daily
    # journals without list labels still reconcile by number after opening.
    labels = journal.data.setdefault("feed_labels", {})
    completed = [FeedCard(label["title"], label["author"], 0, 0)
                 for number, label in labels.items()
                 if all(journal.data["posts"].get(number, {}).get(kind) in ("already", "confirmed")
                        for kind in journal.actions)]

    followed_authors = {
        label["detail_author"] for number, label in labels.items()
        if label.get("detail_author")
        and journal.data["posts"].get(number, {}).get("follow") in ("already", "confirmed")
    }

    def skip_card(card):
        return (card.author in followed_authors and journal.needs_social("follow")
                and not any(journal.needs_social(k) for k in journal.actions if k != "follow")
                and not journal.active_intents)

    async def visit(item, card):
        number, author, content = item
        if number in seen:
            return False
        seen.add(number)
        if number in journal.data.get("unverified_social", {}):
            if number in journal.active_intents and author != own_name:
                await reconcile_social(game, journal, number, own_name)
            return journal.social_complete
        pending = journal.data["pending"]
        prior = journal.data["posts"].get(number, {})
        if (
            author != own_name
            and (invites_help(content) or is_clean_post(content))
            and (not pending or pending.get("post") == number)
            and any(kind not in prior and journal.needs_social(kind) for kind in journal.actions)
        ):
            labels[number] = {"title": card.title, "author": card.author, "detail_author": author}
            await interact(game, journal, number, own_name, author_name=author)
            if journal.data["posts"].get(number, {}).get("follow") in ("already", "confirmed"):
                followed_authors.add(author)
        return journal.social_reserved

    reason = await walk_posts(game, "最新", SORT, (.165, .28, .827, .69), pages=12,
                              visit=visit, completed=completed, skip_card=skip_card,
                              needs_follow=lambda: journal.needs_social("follow"))
    if reason and not journal.social_complete:
        remaining = "、".join(ACTION_LABELS[k] for k in journal.actions if journal.needs_social(k))
        reason += f"。本次读到 {len(seen)} 篇不同帖子"
        if remaining:
            reason += f"，仍需完成{remaining}"
    if journal.social_reserved and journal.active_intents:
        # Reopen the liked post after the server has refreshed comments.
        await game.click_text("我的", SIDEBAR)
        await game.wait_text("帖子", (0.16, 0.265, 0.105, 0.08))
        await resume_liked_post(game, journal, own_name)
        if journal.social_complete:
            return
    if journal.active_intents:
        reason = "。".join(filter(None, (reason, "有已提交的互动仍待游戏画面确认，已保留当天进度")))
    if reason:
        raise stop(reason)
