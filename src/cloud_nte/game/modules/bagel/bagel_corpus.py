"""Short maintainable Bagel post & reply corpus (inspired by ok-nte BagelAITools)."""

import random
import re

# Ported from ok-nte assets/presets/bagel.json (preset_posts["zh_CN"]),
# replacing "今日" -> "今天" to avoid the in-game profanity filter ("*" masking "日").
OKNTE_PRESET_POSTS: tuple[str, ...] = (
    "随手一拍",
    "太美丽啦",
    "这角色这衣服这场景绝配",
    "今天打卡",
    "每张都好看到可以当壁纸",
    "这光影绝了",
    "被治愈到了",
    "继续加油高产中",
    "主页还有其他好看的",
    "今天份的美图",
    "吃得太好了吧",
    "直觉告诉我这篇在呗果要爆",
    "太真实了",
)

# Ported from ok-nte assets/presets/bagel.json (preset_replies["zh_CN"]),
# replacing "今日" -> "今天" and keeping each reply within 25 characters.
OKNTE_PRESET_REPLIES: tuple[str, ...] = (
    "非常好的帖子，使我疯狂点赞！",
    "前排围观，给大佬递茶~",
    "火钳刘明，这贴必火！",
    "拍的太好了，强烈支持一波！",
    "好耶、捕获一只宝藏！",
    "太强了，果断收藏点赞三连走起。",
    "这一贴尊嘟太美丽啦！",
    "谁懂，一打开呗果就被美图暴击！",
    "呜呜捕捉到宝藏帖子，果断点赞！",
    "纯路人，但在呗果刷到这个，直接留下回复！",
    "大家快来看，这贴拍的很好！",
    "这拍照技巧我实名羡慕。",
    "天哪这个构图！请狠狠把教程砸向我！",
    "这角色这衣服和场景绝配，种草了！",
    "又是被别人家画质惊艳到的一天。",
    "这个地方在哪呀？好美，我也得去打个卡！",
    "每一张都好看得可以直出当壁纸的程度，爱了爱了。",
    "这光影绝了！是不是偷偷开了什么高级滤镜？",
    "被治愈到了！",
    "多发点爱看！",
    "今天的呗果冲浪体验，因这篇帖子而变得极好~",
    "继续加油高产！",
    "呗主主页还有其他好看的吗？",
    "今天份的美图已被我成功吸收！",
    "忍不住点进来看了好久，支持！",
    "前排围观，大佬吃得太好了吧！",
    "我一直在刷帖，直到我看到了这篇（手动滑稽）",
    "火钳刘明！直觉告诉我这篇在呗果要爆！",
    "满分一百的话，呗主我给101分！",
    "太真实了。",
)

# Kept intentionally short, natural, free of rare glyphs, intricate punctuation,
# or substrings prone to the in-game profanity filter (such as "日" -> "*").
BAGEL_CORPUS: tuple[tuple[str, str], ...] = (
    ("随手一拍", "分享眼前的风景，欢迎互赞互评。"),
    ("太美丽啦", "每一张都好看到可以当壁纸，来串门。"),
    ("这角色这衣服这场景绝配", "光影和构图都刚好，欢迎互赞互关。"),
    ("今天打卡", "留下今天份的随拍，欢迎路过留赞。"),
    ("每张都好看到可以当壁纸", "精选刚拍的画面，欢迎点个喜欢。"),
    ("这光影绝了", "色调和光线都很舒服，欢迎互评聊天。"),
    ("被治愈到了", "把好看的瞬间存进相册，期待回访。"),
    ("继续加油高产中", "相册照片更新啦，顺路来互助互关吧。"),
    ("主页还有其他好看的", "不同角度各留一张，欢迎来主页看看。"),
    ("今天份的美图", "随手定格这一刻，欢迎一起打卡交流。"),
    ("吃得太好了吧", "抓拍到很满意的一帧，欢迎留赞支持。"),
    ("直觉告诉我这篇在呗果要爆", "刚拍出的得意角度，欢迎来围观点赞。"),
    ("太真实了", "出门闲逛顺手留影，欢迎评论互动。"),
    ("街头随拍", "分享眼前的风景，欢迎大家来互评。"),
    ("镜头瞬间", "随手拍下一张照片，路过的朋友来点赞。"),
    ("城市漫步", "闲逛时拍到的画面，来串门留脚印吧。"),
    ("街区明信片", "存一张城市照片，欢迎互赞互关。"),
    ("午后光影", "光线刚好拍一张，期待你的点赞反馈。"),
    ("路边一瞬", "出门顺手留个影，欢迎路过互助。"),
    ("生活碎片", "把眼前的见闻存进相册，来坐坐。"),
    ("转角风景", "换个视角看街区，欢迎一起打卡交流。"),
    ("随手定格", "此刻风景不错，分享给同好们。"),
    ("散步记录", "放慢脚步拍几张，欢迎互赞支持。"),
    ("晴空漫游", "阳光很好的午后，留下清晰一帧。"),
)

_CLEAN_RE = re.compile(r"[^\u4e00-\u9fffA-Za-z0-9，。！？、\s]")


def _sanitize_text(text: str, *, max_len: int) -> str:
    cleaned = _CLEAN_RE.sub("", str(text or "")).replace("\n", " ").strip()
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned[:max_len].strip("，、 ")


def pick_corpus_caption(
    exclude_titles: set[str] | None = None, rng: random.Random | None = None
) -> tuple[str, str]:
    """Randomly pick one unused short `(title, body)` pair from the local corpus."""
    chooser = rng or random
    pool = [pair for pair in BAGEL_CORPUS if not exclude_titles or pair[0] not in exclude_titles]
    if not pool:
        pool = list(BAGEL_CORPUS)
    return chooser.choice(pool)


def pick_reply_content(
    author_name: str = "",
    *,
    index: int | None = None,
    replace_author: bool | None = None,
    rng: random.Random | None = None,
) -> str:
    """Pick a reply from `OKNTE_PRESET_REPLIES` and optionally substitute the author's name."""
    chooser = rng or random
    if index is not None:
        base_reply = OKNTE_PRESET_REPLIES[index % len(OKNTE_PRESET_REPLIES)]
    else:
        base_reply = chooser.choice(OKNTE_PRESET_REPLIES)
    clean_author = str(author_name or "").strip()
    if clean_author and clean_author != "呗主":
        should_replace = chooser.random() < 0.4 if replace_author is None else replace_author
        if should_replace:
            base_reply = base_reply.replace("呗主", clean_author).replace("博主", clean_author)
    return base_reply


async def generate_bagel_caption(
    game=None,
    frame_pixels: object = None,
    *,
    exclude_titles: set[str] | None = None,
) -> tuple[str, str]:
    """Select a clean, short `(title, body)` pair from the local corpus."""
    return pick_corpus_caption(exclude_titles)
