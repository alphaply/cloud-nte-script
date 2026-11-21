"""Short maintainable Bagel post corpus with optional Vision LLM fallback."""

import asyncio
import base64
import json
import random
import re
import urllib.error
import urllib.request

import cv2
import numpy as np

# Kept intentionally short, natural and free of rare glyphs or intricate
# punctuation so the cloud client virtual input bar and OCR verify cleanly.
BAGEL_CORPUS: tuple[tuple[str, str], ...] = (
    ("街头随拍", "分享今天的风景，欢迎互赞互评。"),
    ("镜头日常", "今日随手拍一张，路过的朋友来点个赞。"),
    ("留一张纪念", "记录这一刻的光影，欢迎互赞互关。"),
    ("城市漫步", "闲逛时拍到的画面，来串门留脚印吧。"),
    ("今日明信片", "存一张日常照片，欢迎大家来互评。"),
    ("午后光影", "光线刚好拍一张，期待你的点赞反馈。"),
    ("路边一瞬", "出门顺手留个影，欢迎路过互助。"),
    ("日常碎片", "把今天的见闻存进相册，来坐坐。"),
    ("转角风景", "换个视角看街区，欢迎一起打卡交流。"),
    ("随手定格", "此刻风景不错，分享给同好们。"),
    ("散步记录", "放慢脚步拍几张，欢迎互赞支持。"),
    ("窗外小景", "随便拍拍日常心情，留赞回访。"),
    ("街角光斑", "天气还行出来逛逛，欢迎评论聊天。"),
    ("今日打卡", "日常照片更新啦，顺路来互助吧。"),
    ("微风时刻", "氛围很舒服，顺手记下这一幕。"),
    ("光影日记", "不同角度各留一张，欢迎点个喜欢。"),
    ("闲暇一拍", "简单记录一下今天，有空来互赞。"),
    ("暮色将近", "颜色柔和的时候抓拍一张分享给你。"),
    ("晴日漫游", "阳光很好的午后，留下清晰一帧。"),
    ("街景存照", "随便走走拍的画面，感谢顺手点赞。"),
    ("小憩片刻", "停下来看两眼风景，欢迎评论互动。"),
    ("城市微光", "留住眼前干净的画面，一起打卡。"),
    ("周末逛街", "分享一张生活碎片，欢迎路过留评。"),
    ("旅途剪影", "每换一个角度都有新发现，来互关吧。"),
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


def _encode_preview_jpeg(frame_pixels: object) -> bytes | None:
    if frame_pixels is None or not isinstance(frame_pixels, np.ndarray) or frame_pixels.size == 0:
        return None
    h, w = frame_pixels.shape[:2]
    scale = min(1.0, 960.0 / max(1, w))
    resized = (
        cv2.resize(frame_pixels, (max(1, round(w * scale)), max(1, round(h * scale))))
        if scale < 1.0
        else frame_pixels
    )
    ok, buf = cv2.imencode(".jpg", resized, [cv2.IMWRITE_JPEG_QUALITY, 82])
    return bytes(buf) if ok else None


def _chat_endpoint(base_url: str) -> str:
    url = base_url.strip().rstrip("/")
    if url.endswith("/chat/completions"):
        return url
    if url.endswith("/v1") or re.search(r"/v\d+$", url):
        return f"{url}/chat/completions"
    return f"{url}/v1/chat/completions"


def _parse_llm_payload(raw_text: str) -> tuple[str, str] | None:
    text = str(raw_text or "").strip()
    match = re.search(r"\{[\s\S]*\}", text)
    if match:
        text = match.group(0)
    try:
        data = json.loads(text)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    title = _sanitize_text(data.get("title", ""), max_len=10)
    body = _sanitize_text(data.get("body", ""), max_len=24)
    if len(title) < 2 or len(body) < 4:
        return None
    return title, body


def _call_vision_llm_sync(cfg: dict, jpeg_bytes: bytes) -> tuple[str, str] | None:
    endpoint = _chat_endpoint(str(cfg.get("base_url") or ""))
    model = str(cfg.get("model") or "gpt-4o-mini").strip()
    timeout = max(2.0, min(20.0, float(cfg.get("timeout_seconds") or 6.0)))
    image_b64 = base64.b64encode(jpeg_bytes).decode("ascii")
    payload = {
        "model": model,
        "temperature": 0.7,
        "max_tokens": 120,
        "response_format": {"type": "json_object"},
        "messages": [
            {
                "role": "system",
                "content": (
                    "你是游戏内社交相册助手。根据图片生成极其简短自然的中文帖子，"
                    "不要使用生僻字、表情或复杂符号，只输出 JSON："
                    '{"title":"4到8字短标题","body":"10到20字短正文"}。'
                ),
            },
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "为这张游戏截图配一个简短自然的标题和正文，字数尽量精简。"},
                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{image_b64}"}},
                ],
            },
        ],
    }
    headers = {"Content-Type": "application/json"}
    if cfg.get("api_key"):
        headers["Authorization"] = f"Bearer {cfg['api_key']}"
    req = urllib.request.Request(
        endpoint, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST"
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            response_data = json.loads(resp.read().decode("utf-8"))
        content = response_data["choices"][0]["message"]["content"]
        return _parse_llm_payload(content)
    except (urllib.error.URLError, TimeoutError, ValueError, KeyError, IndexError, TypeError, OSError):
        return None


async def generate_bagel_caption(
    game,
    frame_pixels: object = None,
    *,
    exclude_titles: set[str] | None = None,
) -> tuple[str, str]:
    """Use Vision LLM when enabled and responsive; otherwise fall back cleanly to the short corpus."""
    ctx = getattr(game, "ctx", None) if game is not None else None
    cfg = getattr(ctx, "vision_llm", None) if ctx is not None else None
    if isinstance(cfg, dict) and cfg.get("enabled") and cfg.get("base_url") and cfg.get("model"):
        jpeg_bytes = _encode_preview_jpeg(frame_pixels)
        if jpeg_bytes:
            generated = await asyncio.to_thread(_call_vision_llm_sync, cfg, jpeg_bytes)
            if generated and (not exclude_titles or generated[0] not in exclude_titles):
                return generated
    return pick_corpus_caption(exclude_titles)
