"""Frame-local visual targets. All public coordinates use the normalized game video."""

from dataclasses import dataclass, replace

import cv2

from cloud_nte.game.common.visual import Region

from .perception import encode_jpeg, mask_private, model_pixels

MAX_MARKS = 24


@dataclass(frozen=True)
class SomMark:
    id: int
    text: str
    box: Region
    center: tuple[float, float]
    kind: str
    score: float


@dataclass(frozen=True)
class SomMap:
    marks: tuple[SomMark, ...]
    width: int
    height: int

    def lookup(self, mark_id):
        return next((m for m in self.marks if m.id == mark_id), None)

    def legend(self):
        return [
            dict(id=m.id, text=m.text, center=list(m.center), box=list(m.box)) for m in self.marks
        ]

    def overlay(self):
        return [dict(box=list(m.box), label=f"[{m.id}]") for m in self.marks]


def public_ocr(result, width, height, *, left=0, top=0):
    """Also exclude OCR boxes touching masks, even if a recognizer infers a partial label."""
    for label, score, points in zip(result["texts"], result["scores"], result["boxes"]):
        label = " ".join(label.split())
        if not 0.8 <= score <= 1 or not label or not len(points):
            continue
        xs, ys = zip(*points)
        x, y, r, b = min(xs) + left, min(ys) + top, max(xs) + left, max(ys) + top
        if not (0 <= x < r <= width and 0 <= y < b <= round(height * 0.95)):
            continue
        if x < round(width * 0.23) and b > round(height * 0.79):
            continue
        yield label, score, (x, y, r, b)


def _overlap(a, b):
    x, y, right, bottom = a
    u, v, end, base = b
    return max(0, min(right, end) - max(x, u)) * max(0, min(bottom, base) - max(y, v))


def _duplicate(a, b):
    # OCR sometimes returns slightly different spellings of the same target.
    common = _overlap(a, b)
    return common >= 0.7 * max((r - x) * (bottom - y) for x, y, r, bottom in (a, b))


def build_som_map(pixels, vision) -> SomMap:
    masked = mask_private(pixels)
    h, w = masked.shape[:2]
    if vision is None:
        return SomMap((), w, h)
    result = vision.text(masked)
    candidates = []
    for label, score, (x, y, r, b) in public_ocr(result, w, h):
        if len(label) > 60:
            continue
        box = tuple(round(float(n), 6) for n in (x / w, y / h, (r - x) / w, (b - y) / h))
        center = (round(float(x + r) / (2 * w), 6), round(float(y + b) / (2 * h), 6))
        candidates.append(((x, y, r, b), SomMark(0, label, box, center, "text", float(score))))

    def reading_order(item):
        (x, y, r, b), mark = item
        return y, x, b, r, mark.text

    kept = []
    for candidate in sorted(candidates, key=lambda c: (-c[1].score, reading_order(c))):
        if not any(_duplicate(candidate[0], bounds) for bounds, _ in kept):
            kept.append(candidate)
            if len(kept) == MAX_MARKS:
                break
    ordered = sorted(kept, key=reading_order)
    return SomMap(tuple(replace(m, id=i) for i, (_, m) in enumerate(ordered, 1)), w, h)


def _label_position(box, size, width, height, occupied):
    x, y, right, bottom = box
    w, h = size
    # Prefer the closest free spot beside the text. Scan adjacent rows for dense menus.
    for row in range(height // h + 2):
        for top in (y - row * h, bottom + row * h):
            for left in (x - w - 2, right + 2, x):
                if 0 <= left <= width - w and 0 <= top <= height - h:
                    rect = (left, top, left + w, top + h)
                    if not any(_overlap(rect, other) for other in occupied):
                        return rect
    left, top = min(x, width - w), max(0, y - h)
    return left, top, left + w, top + h


def render_som_image(pixels, som_map: SomMap) -> bytes:
    image = model_pixels(pixels)
    if image.shape[1] < 1280:
        height = round(image.shape[0] * 1280 / image.shape[1])
        image = cv2.resize(image, (1280, height), interpolation=cv2.INTER_LINEAR)
    height, width = image.shape[:2]
    boxes = [
        (round(x * width), round(y * height), round((x + w) * width), round((y + h) * height))
        for x, y, w, h in (m.box for m in som_map.marks)
    ]
    occupied = [
        *boxes,
        (0, round(height * 0.95), width, height),
        (0, round(height * 0.79), round(width * 0.23), height),
    ]
    layer = image.copy()
    for box, mark in zip(boxes, som_map.marks):
        cv2.rectangle(layer, box[:2], box[2:], (12, 12, 12), 3)
        cv2.rectangle(layer, box[:2], box[2:], (0, 255, 255), 1)
        label = f"[{mark.id}]"
        font = cv2.FONT_HERSHEY_SIMPLEX
        (w, h), base = cv2.getTextSize(label, font, 0.52, 1)
        rect = _label_position(box, (w + 8, h + base + 5), width, height, occupied)
        occupied.append(rect)
        cv2.rectangle(layer, rect[:2], rect[2:], (10, 10, 10), -1)
        cv2.putText(
            layer, label, (rect[0] + 4, rect[1] + h + 2), font, 0.52, (0, 255, 255), 1, cv2.LINE_AA
        )
    return encode_jpeg(cv2.addWeighted(layer, 0.88, image, 0.12, 0))
