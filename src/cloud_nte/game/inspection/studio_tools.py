"""Local, single-frame tools. Never read the preview JPEG or the surrounding page."""

import asyncio
import json
import math
import re
import time
from pathlib import Path

from .actions import preflight_reload


def safe_name(value):
    if not isinstance(value, str) or not re.fullmatch(r"[\w-]{1,64}", value):
        raise ValueError("名称仅支持 1–64 个汉字、字母、数字、下划线或短横线")
    return value


def normalized_region(region):
    if (
        not isinstance(region, (list, tuple))
        or len(region) != 4
        or not all(type(v) in (float, int) and math.isfinite(v) and 0 <= v <= 1 for v in region)
    ):
        raise ValueError("请框选有效的归一化区域 (x, y, w, h)")
    x, y, w, h = region
    if not w or not h or x + w > 1.0000001 or y + h > 1.0000001:
        raise ValueError("选区为空或超出画面")
    return tuple(region)


async def _pixels(game):
    frame = await game.frame(fresh=True)
    if getattr(frame, "stale", False):
        raise ValueError("游戏画面未刷新，请重新取帧")
    return frame.pixels


async def roi_ocr(game, region):
    region = normalized_region(region)
    hits = await game.texts(region, fresh=True)
    if getattr(game.current, "stale", False):
        raise ValueError("游戏画面未刷新，请重新识别")
    return {
        "region": region,
        "hits": [
            {
                "text": hit.text,
                "score": float(hit.score),
                "box": (hit.x - hit.width / 2, hit.y - hit.height / 2, hit.width, hit.height),
                "code": f"await game.find({hit.text!r}, region={region!r}, fresh=True)",
            }
            for hit in hits
        ],
    }


def sanitize_frame(pixels):
    # Same pre-resize masks as agent.perception.model_image.
    masked = pixels.copy()
    h, w = masked.shape[:2]
    masked[round(h * 0.95) :] = 0
    masked[round(h * 0.79) :, : round(w * 0.23)] = 0
    return masked


def encode_png(pixels) -> bytes:
    import cv2

    ok, data = cv2.imencode(".png", pixels)
    if not ok:
        raise ValueError("PNG 编码失败")
    return data.tobytes()


def _png(path, pixels):
    raw = encode_png(pixels)
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_bytes(raw)
    return len(raw)


def _matches(image, template):
    import cv2

    candidates = []
    base_h, base_w = image.shape[:2]
    for scale in (1.0, 0.9, 1.1, 0.8, 1.2):
        w, h = round(template.shape[1] * scale), round(template.shape[0] * scale)
        if not (1 <= w <= base_w and 1 <= h <= base_h):
            continue
        patch = cv2.resize(template, (w, h))
        # Normalized squared error also works for single-color templates.
        scores = cv2.matchTemplate(image, patch, cv2.TM_SQDIFF)
        for _ in range(5):
            error, _, (x, y), _ = cv2.minMaxLoc(scores)
            if not math.isfinite(error):
                break
            score = 1 - math.sqrt(max(0, error) / (w * h * 3)) / 255
            candidates.append((score, x, y, w, h, scale))
            scores[max(0, y - h // 2) : y + h // 2 + 1, max(0, x - w // 2) : x + w // 2 + 1] = (
                math.inf
            )
    hits = []
    for score, x, y, w, h, scale in sorted(candidates, reverse=True):
        box = (x / base_w, y / base_h, w / base_w, h / base_h)
        if any(
            abs(box[0] - a) < c / 2 and abs(box[1] - b) < d / 2
            for a, b, c, d in (hit["box"] for hit in hits)
        ):
            continue
        hits.append({"score": round(score, 5), "box": box, "scale": scale})
        if len(hits) == 5:
            break
    return hits


async def capture_template_and_match(game, region, name, *, match=True):
    import cv2

    x, y, w, h = normalized_region(region)
    path = Path(game.ctx.artifact_dir) / "draft-templates" / f"{safe_name(name)}.png"
    pixels = await _pixels(game)

    def capture():
        image = cv2.resize(pixels, (1920, 1080))
        patch = image[
            round(y * 1080) : round((y + h) * 1080), round(x * 1920) : round((x + w) * 1920)
        ]
        if not patch.size:
            raise ValueError("选区小于一个像素")
        _png(path, patch)
        return {"path": str(path), "hits": _matches(image, patch) if match else []}

    return await asyncio.to_thread(capture)


async def export_sanitized_fixture(game, topic, with_ocr=True):
    stamp = time.time_ns()
    folder = Path(game.ctx.artifact_dir) / "fixtures" / f"{safe_name(topic)}_{stamp}"
    pixels = await _pixels(game)

    def export():
        # Same pre-resize masks as agent.perception.model_image. Keep native PNG resolution
        # and OCR only the masked copy, never cached recognition of the original frame.
        masked = sanitize_frame(pixels)
        h, w = masked.shape[:2]
        _png(folder / "frame.png", masked)
        if with_ocr:
            result = game.vision.text(masked)
            (folder / "ocr.json").write_text(json.dumps(result, ensure_ascii=False), "utf-8")
        meta = {
            "topic": topic,
            "timestamp_ns": stamp,
            "width": w,
            "height": h,
            "ocr": with_ocr,
            "masked": ["bottom_uid", "chat"],
        }
        (folder / "meta.json").write_text(json.dumps(meta, ensure_ascii=False), "utf-8")
        return {"path": str(folder), **meta}

    return await asyncio.to_thread(export)


def reload_status(root=None):
    scope = "动作执行前重载任务模块。诊断入口、浏览器参数、通信服务及依赖变更需重启。"
    try:
        return {"ok": True, "scope": scope, **preflight_reload(root)}
    except (SyntaxError, UnicodeError, OSError) as exc:
        return {
            "ok": False,
            "scope": scope,
            "source_revision": None,
            "file": Path(getattr(exc, "filename", "") or "").name,
            "line": getattr(exc, "lineno", None),
            "error": getattr(exc, "msg", str(exc)),
        }
