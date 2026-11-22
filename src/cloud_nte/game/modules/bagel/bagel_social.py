"""Read public posts and operate only the controls on a verified mutual-help post."""

import re
from functools import lru_cache
from pathlib import Path

import cv2

from cloud_nte.game.common.visual import normalized_text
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
from cloud_nte.game.modules.bagel.bagel_corpus import pick_reply_content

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


def filter_author_names_smart(hits, x_threshold=0.03, y_threshold=0.04):
    """Filter out author name hits positioned directly below post titles (ported from ok-nte)."""
    if not hits:
        return []
    items = []
    for hit in hits:
        height = float(getattr(hit, "height", 0.0) or 0.0)
        items.append(
            {
                "cx": float(hit.x),
                "ymin": float(hit.y) - height / 2,
                "ymax": float(hit.y) + height / 2,
                "hit": hit,
            }
        )
    items.sort(key=lambda item: item["ymin"])
    keep = [True] * len(items)
    for i, upper in enumerate(items):
        if not keep[i]:
            continue
        for j in range(i + 1, len(items)):
            if not keep[j]:
                continue
            lower = items[j]
            x_aligned = abs(upper["cx"] - lower["cx"]) < x_threshold
            y_adjacent = 0 <= (lower["ymin"] - upper["ymax"]) < y_threshold
            if x_aligned and y_adjacent:
                keep[j] = False
                break
    return [items[idx]["hit"] for idx in range(len(items)) if keep[idx]]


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
    return cv2.imread(str(Path(__file__).resolve().parents[2] / "assets" / "bagel_unliked.png"), 0)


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
    hit = await game.find("No.", POST_NO, contains=True, fresh=True)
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


async def own_comment(game, name, text):
    lines = await game.texts((0.71, 0.30, 0.268, 0.54), fresh=True)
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
    pending = journal.data["pending"]
    for kind in ("like", "follow", "comment"):
        if kind in post:
            continue
        recovering = pending is not None and pending["kind"] == kind
        if pending and not recovering:
            raise stop("此帖仍有其他待核对操作")
        if kind == "like":
            state = heart_state((await game.frame(fresh=True)).pixels)
        elif kind == "follow":
            state = await follow_state(game)
        else:
            reply = (
                pending["text"]
                if recovering
                else pick_reply_content(author_name, index=journal.counts["comment"])
            )
            state = "already" if await own_comment(game, own_name, reply) else "available"
        if recovering:
            if state != "already":
                raise stop("上次互动的提交结果尚未确认")
            await journal.confirm()
            pending = None
            continue
        if state == "already":
            post[kind] = "already"
            await journal.save()
            continue
        if state is None:
            raise stop("未识别详情页的点赞或作者关注状态")
        if kind == "comment":
            await input_text(game, (0.79, 0.907), reply, (0.705, 0.79, 0.275, 0.064))
            await game.wait_text("取消", (0.704, 0.855, 0.142, 0.072))
            button = await game.wait_text("确认", (0.848, 0.855, 0.138, 0.072))
        elif kind == "follow":
            button = await game.wait_text("关注", FOLLOW)
        await journal.begin(kind, post=number, **({"text": reply} if kind == "comment" else {}))
        if kind == "like":
            await game.tap(0.533, 0.849)
        else:
            await game.tap(button.x, button.y)
        for _ in range(3):
            if kind == "like":
                ok = heart_state((await game.frame(fresh=True)).pixels) == "already"
            elif kind == "follow":
                ok = await follow_state(game) == "already"
            else:
                ok = await own_comment(game, own_name, reply) or await game.find(
                    ["评论成功", "发布评论成功"], (0.25, 0.1, 0.50, 0.6), fresh=True
                )
            if ok:
                await journal.confirm()
                break
        else:
            raise stop("互动已提交，尚未确认结果")


async def resume_liked_post(game, journal, own_name):
    pending = journal.data["pending"] or {}
    wanted = (
        {pending["post"]}
        if "post" in pending
        else {
            number
            for number, post in journal.data["posts"].items()
            if "confirmed" in post.values() and len(post) < 3
        }
    )
    if not wanted:
        return
    await game.click_text("点赞", (0.35, 0.26, 0.16, 0.10))
    for page in range(3):
        for x in (0.26, 0.47, 0.675, 0.88):
            await game.wait_text("点赞", (0.35, 0.26, 0.16, 0.10))
            await game.tap(x, 0.53)
            if not await game.find("说点什么", REPLY, fresh=True, contains=True):
                if await game.find("我的", SIDEBAR):
                    continue
                raise stop("从个人点赞列表打开帖子后，尚未确认详情页")
            item = await detail(game)
            if (
                item
                and item[0] in wanted
                and item[1] != own_name
                and (invites_help(item[2]) or is_clean_post(item[2]))
                and await follow_state(game) is not None
            ):
                await interact(game, journal, item[0], own_name, author_name=item[1])
                wanted.discard(item[0])
            await game.press("Escape")
            if not wanted:
                return
        if page < 2:
            await game.scroll(600, x=0.72, y=0.71)


async def browse(game, journal, own_name):
    await resume_liked_post(game, journal, own_name)
    if journal.social_complete:
        return
    await game.click_text("推荐", SIDEBAR)
    await game.wait_text("搜索帖子", (0.60, 0.10, 0.35, 0.09))
    if not await game.find("最新", SORT):
        await game.tap(0.296, 0.157)
        await game.click_text("最新", (0.179, 0.18, 0.14, 0.37))
        await game.wait_text("最新", SORT)
    seen, page_signatures = set(), set()
    for _ in range(12):
        # Four columns of a masonry feed. Filter author names below card titles
        # (ported from ok-nte) and iterate the latest feed directly without search.
        hits = [
            h
            for h in await game.texts((0.165, 0.28, 0.827, 0.69), fresh=True)
            if h.score >= 0.65
        ]
        filtered = filter_author_names_smart(hits)
        mutual_hits = [h for h in filtered if invites_help(h.text)]
        clean_hits = [
            h for h in filtered if not invites_help(h.text) and is_clean_post(h.text)
        ]
        prioritized = mutual_hits + clean_hits
        page = tuple((h.text, round(h.y, 2)) for h in prioritized)
        if page and page in page_signatures:
            break
        page_signatures.add(page)
        targets = [(h.x, h.y) for h in prioritized] + [
            (x, 0.53) for x in (0.265, 0.472, 0.679, 0.886)
        ]
        for x, y in targets:
            await game.wait_text("最新", SORT, timeout=5)
            await game.tap(x, y, settle=0.7)
            if not await game.find("说点什么", REPLY, contains=True, fresh=True):
                if await game.find("最新", SORT):
                    continue
                raise stop("打开帖子后未识别详情页")
            item = await detail(game)
            if item:
                number, author, content = item
                pending = journal.data["pending"]
                prior = journal.data["posts"].get(number, {})
                if (
                    number not in seen
                    and author != own_name
                    and (invites_help(content) or is_clean_post(content))
                    and (not pending or pending.get("post") == number)
                    and (journal.counts["interacted"] < 5 or "confirmed" in prior.values())
                    and await follow_state(game) is not None
                ):
                    await interact(game, journal, number, own_name, author_name=author)
                seen.add(number)
            await game.press("Escape")
            if journal.social_complete:
                return
        await game.scroll(600, x=0.72, y=0.71)
