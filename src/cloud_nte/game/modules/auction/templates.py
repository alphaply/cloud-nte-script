"""Fixed CN HUD geometry at 960×540. Only small, anonymous UI descriptors are bundled."""

import re
from dataclasses import replace
from functools import lru_cache
from pathlib import Path

from cloud_nte.game.common.visual import TextHit, normalized_text
from cloud_nte.game.modules.auction.vision import MIN_SCORE, MONEY_SCORE

# Optional calibrated full tiles from the normalized CN grid, never colour swatches.
TARGETS = {
    "永恒之心": ("heart.png", 1, 1_300_000),
    "碧波天垂": ("wave.png", 2, 11_000_000),
}
KEEPSAKE_TARGETS = {
    "烟云盏": ("bowl.png", 1, 500_000),
    "古旧手提箱": ("suitcase.png", (3, 2), 577_777),
}


def priced_targets(names, estimate, *, keepsakes=False):
    """Recheck the floor on the observation that identified the item."""
    catalog = TARGETS | KEEPSAKE_TARGETS if keepsakes else TARGETS
    return tuple(
        name
        for name, (_, _, minimum) in catalog.items()
        if name in names and (estimate or 0) >= minimum
    )


@lru_cache(maxsize=1)
def target_templates():
    import cv2

    result = {}
    for name, (filename, cells, _) in TARGETS.items():
        path = Path(__file__).with_name(filename)
        if not path.is_file():
            continue
        tile = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
        side = cells * 28
        if tile is not None and tile.shape == (side, side) and tile[4:-4, 4:-4].std() >= 18:
            result[name] = tile[4:-4, 4:-4]
    return result


@lru_cache(maxsize=1)
def keepsake_templates():
    import cv2

    result = {}
    for name, (filename, cells, _) in KEEPSAKE_TARGETS.items():
        path = Path(__file__).with_name(filename)
        tile = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
        width, height = cells if isinstance(cells, tuple) else (cells, cells)
        # These two files already exclude the 4 px border. Cropping twice
        # displaces the template from the grid origin used by _icons.
        shape = (height * 28 - 8, width * 28 - 8)
        if tile is not None and tile.shape == shape and tile.std() >= 18:
            result[name] = tile
    return result


def _resampled_heart(grid, icon, x, y):
    """Recheck the same peak when subpixel grid scaling softens the small diamond."""
    import cv2

    height, width = icon.shape
    tile = grid[y : y + height, x : x + width]
    blue, _, red = cv2.split(tile)
    if (cv2.subtract(blue, red) > 40).sum() < icon.size // 6:
        return False
    gray = cv2.cvtColor(tile, cv2.COLOR_BGR2GRAY)
    sample = cv2.GaussianBlur(gray, (3, 3), 0)
    reference = cv2.GaussianBlur(icon, (3, 3), 0)
    # A blurred scroll can have the same outline. Require the facet edges
    # to retain at least half of the template's fine contrast.
    if cv2.absdiff(gray, sample).mean() < cv2.absdiff(icon, reference).mean() * 0.5:
        return False
    return cv2.matchTemplate(sample, reference, cv2.TM_CCOEFF_NORMED)[0, 0] >= 0.96


def _icons(grid, templates, catalog, *, offset_y=0):
    if grid is None or not templates:
        return ()
    import cv2

    gray = cv2.cvtColor(grid, cv2.COLOR_BGR2GRAY)
    matches = []
    # Bidding, settlement and warehouse grids extend only at verified seams.
    rows = round((offset_y + grid.shape[0]) / 28.2)
    columns = round(grid.shape[1] / 28.2)
    for name, icon in templates.items():
        if min(gray.shape) < icon.shape[0]:
            continue
        cells = catalog[name][1]
        width, height = cells if isinstance(cells, tuple) else (cells, cells)
        scores = cv2.matchTemplate(gray, icon, cv2.TM_CCOEFF_NORMED)
        for row in range(rows + 1 - height):
            y = round(row * 28.2) + 4 - offset_y
            if y < 1 or y >= scores.shape[0]:
                continue
            for col in range(columns + 1 - width):
                x = round(col * 28.2) + 4
                neighborhood = scores[y - 1 : y + 2, x - 1 : x + 2]
                if not neighborhood.size:
                    continue
                score = neighborhood.max()
                if score >= 0.94:
                    matches.append((name, col, row))
                elif name == "永恒之心" and score >= 0.90:
                    dx, dy = cv2.minMaxLoc(neighborhood)[3]
                    if _resampled_heart(grid, icon, x - 1 + dx, y - 1 + dy):
                        matches.append((name, col, row))
    return tuple(matches)


def target_icons(grid, *, offset_y=0):
    """Find only the two bidding targets. Keep positions across paired frames."""
    return _icons(grid, target_templates(), TARGETS, offset_y=offset_y)


def keepsake_icons(grid, *, offset_y=0):
    return _icons(grid, keepsake_templates(), KEEPSAKE_TARGETS, offset_y=offset_y)


def protected_icons(grid, *, offset_y=0):
    """Find bidding targets and keepsakes that must never enter automatic sale."""
    return (*target_icons(grid, offset_y=offset_y), *keepsake_icons(grid, offset_y=offset_y))


# Compare text *and* the luminance of the surrounding control. A disabled
# animation button has the very same letters as an enabled one.
BOXES = {
    "出价": (841, 491, 900, 515),
    "放弃": (698, 491, 754, 515),
    "仪器": (175, 491, 231, 515),
    "确认出价": (620, 467, 696, 492),
    "清空": (464, 468, 512, 494),
    "2": (292, 273, 336, 307),
    "00": (291, 466, 337, 499),
    "0000": (365, 466, 429, 499),
    "输入范围": (581, 377, 655, 401),
    "跳过动画": (684, 488, 759, 513),
    "开始匹配": (791, 484, 869, 509),
    "选择会场": (848, 332, 917, 355),
    "小吱": (817, 385, 908, 444),
    "哈尼娅": (817, 385, 908, 444),
    "螺钿宝箱": (409, 494, 466, 515),
    "皮制宝箱": (404, 494, 461, 515),
    "奇趣的保险箱": (399, 494, 476, 515),
    "古典的保险箱": (399, 494, 476, 515),
}
BOXES_NUM = {
    "wallet": (843, 20, 941, 45),
    "hall": (665, 19, 756, 45),
    "estimate": (817, 73, 929, 95),
    "amount": (574, 374, 748, 402),
    "price": (48, 257, 202, 285),
    "value": (226, 257, 391, 285),
}


@lru_cache(maxsize=1)
def descriptors():
    import numpy as np

    with np.load(Path(__file__).with_name("signals.npz"), allow_pickle=False) as z:
        return {key: z[key] for key in z.files}


def history_slashes(frame, hits):
    """Recover a weak '1' on a cancelled row only when ALL three strokes match '/'."""
    if not any(h.text == "退出竞拍" for h in hits) or frame.pixels is None:
        return hits
    import numpy as np

    if frame.width < 960 or frame.width * 9 != frame.height * 16:
        return hits
    scale = frame.width / 960

    def slash(x, y):
        tile = frame.pixels[
            round((y - 9) * scale) : round((y + 9) * scale),
            round((x - 27) * scale) : round((x + 27) * scale),
        ]
        rows, cols = np.where(tile.min(axis=2) < 150)
        if not (
            20 * scale**2 <= len(rows) <= 42 * scale**2
            and 9 * scale <= np.ptp(rows) <= 13 * scale
            and abs(cols.mean() / scale - 27) < 3
        ):
            return False
        # The isolated italic slash descends to the left. A digit or an
        # adjacent mark cannot fit the same thin diagonal band.
        return bool(
            np.std(cols + rows * 0.30) < 0.95 * scale and np.corrcoef(rows, cols)[0, 1] < -0.66
        )

    for status in hits:
        if status.text != "退出竞拍" or status.score < 0.94 or not 0.23 < status.y < 0.81:
            continue
        y = status.y * 540 + 6
        if all(slash(x, y) for x in (602, 714, 818)):
            hits = [
                h
                for h in hits
                if not (
                    abs(h.y * 540 - y) < 6
                    and min(abs(h.x * 960 - x) for x in (602, 714, 818)) < 5
                    and h.score < 0.8
                    and h.text in ("1", "I", "|")
                )
            ]
    return hits


def signal(plane, box):
    import cv2

    x, y, right, bottom = box
    region = plane[y:bottom, x:right]
    return cv2.resize(region, (24, 12), interpolation=cv2.INTER_AREA)


def glyphs(plane, box, italic, *, tilt=0.22, threshold=134, scale=1):
    import cv2
    import numpy as np

    x, y, right, bottom = box
    image = plane[y:bottom, x:right]
    if italic:
        image = cv2.warpAffine(
            image, np.float32([[1, tilt, -2 * scale], [0, 1, 0]]), (image.shape[1], image.shape[0])
        )
    _, mask = cv2.threshold(image, threshold, 255, cv2.THRESH_BINARY)
    _, _, stats, _ = cv2.connectedComponentsWithStats(mask, 8)
    digits = []
    for x, y, w, h, area in sorted(stats[1:].tolist()):
        if h < scale * (9 if italic else 7) and w <= scale * (5 if italic else 4):
            continue  # separators only
        if (
            h < scale * (10 if italic else 7)
            or not 0.28 <= w / h < 1.08
            or h > scale * (17 if italic else 12)
        ):
            return []
        if x <= 0 or x + w >= image.shape[1] or y <= 0 or y + h >= image.shape[0]:
            return []
        digits.append(
            cv2.resize(
                image[y : y + h, x : x + w],
                (10, 14),
                interpolation=cv2.INTER_AREA if scale > 1 else cv2.INTER_LINEAR,
            )
        )
    return digits


def _amount_pair(image, masks):
    readings = []
    for tilt, threshold in masks:
        digits = glyphs(
            image,
            (0, 0, image.shape[1], image.shape[0]),
            True,
            tilt=tilt,
            threshold=threshold,
            scale=2,
        )
        readings.append(_match_digits(digits, True, 0.85, 0.15))
    return readings


def _native_amount(frame, name):
    """Separate adjacent strokes before downsampling can join them."""
    import cv2

    x, y, r, b = BOXES_NUM[name]
    raw = cv2.cvtColor(frame.pixels[2 * y : 2 * b, 2 * x : 2 * r], cv2.COLOR_BGR2GRAY)
    return _amount_pair(cv2.GaussianBlur(raw, (3, 3), 0.9), ((0.22, 156), (0.24, 164)))


def read_digits(plane, name, *, seat_box=None, tilt=0.22, threshold=134, frame=None):
    """An independent veto. Never fill in a missing digit or authorize a price alone."""
    italic = seat_box is not None or name in ("amount", "value", "price")
    digits = glyphs(plane, seat_box or BOXES_NUM[name], italic, tilt=tilt, threshold=threshold)
    # The smaller amber seat font needs a larger gap from the runner-up.
    minimum, margin = (0.80, 0.12) if seat_box is not None else (0.84, 0.035)
    if not digits and name == "amount" and seat_box is None:
        native = frame is not None and (frame.width, frame.height) == (1920, 1080)
        if native:
            a, b = _native_amount(frame, name)
            if a is not None or b is not None:
                return a if a == b else None
        # Compressed italic pairs such as "48" can form a single component.
        # Only retry failed segmentation, never replace a conflicting number.
        retry = glyphs(plane, BOXES_NUM[name], True, tilt=0.26, threshold=142)
        value = _match_digits(retry, True, 0.90, margin)
        if value is not None and not native:
            return value
        # Some pairs (44, 48, 77) stay joined. Require two complete
        # segmentations, a wide runner-up gap and no conflicting read.
        veto = _match_digits(retry, True, minimum, margin)
        votes = []
        # A compressed leading 44 (449,972) can stay joined until the last mask.
        for t, v in ((0.21, 142), (0.24, 142), (0.28, 142), (0.22, 158), (0.23, 164), (0.28, 168)):
            found = glyphs(plane, BOXES_NUM[name], True, tilt=t, threshold=v)
            value = _match_digits(found, True, 0.85, 0.15)
            if value is not None:
                votes.append(value)
        if len(votes) >= 2 and len(set(votes)) == 1 and veto in (None, votes[0]):
            return votes[0]
        if not votes and veto is None:
            # When both 44 and 55 touch, a half-pixel shift can separate the
            # strokes. Require two strict full reads, with no prior number.
            import cv2

            x, y, r, b = BOXES_NUM[name]
            crop = cv2.resize(plane[y:b, x:r], None, fx=2, fy=2, interpolation=cv2.INTER_LANCZOS4)
            a, b = _amount_pair(crop, ((0.22, 172), (0.25, 176)))
            return a if a == b else None
        return None
    if not digits and seat_box is not None:
        # Adjacent amber sevens can touch. Retry only failed segmentation,
        # require two complete reads, and never repair a conflicting price.
        values = [
            _match_digits(glyphs(plane, seat_box, True, tilt=t, threshold=v), True, minimum, margin)
            for t, v in ((0.20, 149), (0.24, 155))
        ]
        return values[0] if values[0] == values[1] else None
    value = _match_digits(digits, italic, minimum, margin)
    # Adjacent sevens can merge on both the animation and the timed card.
    # Keep a conflicting read as a veto. Only retry a missing price.
    if (
        value is None
        and name == "price"
        and frame is not None
        and (frame.width, frame.height) == (1920, 1080)
    ):
        a, b = _native_amount(frame, name)
        return a if a == b else None
    return value


def _match_digits(digits, italic, minimum, margin):
    import numpy as np

    if not 1 <= len(digits) <= 9:
        return None
    samples = descriptors()["italic" if italic else "regular"]
    result = ""
    for glyph in digits:
        data = glyph.astype(np.float32) - glyph.mean()
        scores = (samples @ data.flatten()) / max(1, np.linalg.norm(data))
        best = scores.max(axis=1)
        winner, second = np.argsort(best)[-2:][::-1]
        if best[winner] < minimum or best[winner] - best[second] < margin:
            return None
        result += str(winner)
    return int(result) if not (len(result) > 1 and result.startswith("0")) else None


def amber_rows(frame):
    """A visible price can outlast a failed digit read. Colour alone verifies nothing."""
    import cv2

    pixels = cv2.resize(frame.pixels, (960, 540), interpolation=cv2.INTER_AREA)
    result = {}
    for seat, y in enumerate((133, 213, 293, 373), 1):
        blue, green, red = cv2.split(pixels[y - 12 : y + 12, 89:222])
        amber = (red > 205) & (green > 150) & (blue < 155)
        if amber.sum() >= 10:
            result[seat] = (y, amber[:, 60:77].sum() >= 10)
    return result


def seat_numbers(frame, plane):
    """Only amber full-size revealed numbers, never the tiny history strip."""
    result = {}
    for seat, (y, centered) in amber_rows(frame).items():
        n = read_digits(plane, "seat", seat_box=(89, y - 15, 222, y + 15))
        if n is not None and (n != 0 or centered):
            result[f"seat_{seat}"] = n
    return result


BOARD_HEADER = (
    (465, 30, 502, 49),  # clock
    (712, 23, 776, 41),
    (845, 23, 925, 42),  # wallet
    (418, 83, 514, 104),  # round
    (747, 75, 814, 94),
    (818, 76, 922, 93),  # estimate
)
KEYPAD_LINES = BOARD_HEADER + (
    (599, 307, 716, 323),  # price prompt
    (576, 376, 743, 401),  # full amount or input range
)
LOT_LINES = ((425, 467, 537, 488), (390, 495, 570, 514))
TOOL_LINES = BOARD_HEADER[:4] + (
    (40, 70, 103, 90),  # 仪器列表
    (173, 473, 216, 493),  # 使用
)
# Pure static literal headers that never carry a clock, balance, estimate, lot,
# field, tool name or bid amount. Frame 1 of a cropped pair may reuse Frame 0's
# hit only when the exact crop pixels remain virtually identical.
STATIC_LABEL_BOXES = frozenset(
    {
        BOARD_HEADER[1],  # 我的资产
        BOARD_HEADER[4],  # 当前估价:
        KEYPAD_LINES[6],  # 请输入你愿意出的价格
        TOOL_LINES[4],  # 仪器列表
        TOOL_LINES[5],  # 使用
    }
)


def _gray_960(frame):
    """Return a 960x540 grayscale view, cached only on immutable live captures."""
    if (
        frame is None
        or frame.pixels is None
        or frame.width < 960
        or frame.width * 9 != frame.height * 16
    ):
        return None
    if getattr(frame, "_immutable_pixels", False):
        cached = getattr(frame, "_gray_960", None)
        if cached is not None:
            return cached
    import cv2

    plane = cv2.cvtColor(frame.pixels, cv2.COLOR_BGR2GRAY)
    if plane.shape != (540, 960):
        plane = cv2.resize(plane, (960, 540), interpolation=cv2.INTER_AREA)
    if getattr(frame, "_immutable_pixels", False):
        try:
            frame._gray_960 = plane
        except (AttributeError, TypeError):
            pass
    return plane


def _control_present(plane, name, *, disabled=False):
    import cv2

    box = BOXES[name]
    sample, ref = signal(plane, box), descriptors()[name]
    score = float(cv2.matchTemplate(sample, ref, cv2.TM_CCOEFF_NORMED)[0, 0])
    delta = float(sample.mean() - ref.mean())
    minimum = 0.96 if disabled else MIN_SCORE
    if score < minimum or not (-90 <= delta <= -60 if disabled else abs(delta) <= 19):
        return False
    if name == "跳过动画" and not disabled and sample.mean() < 160:
        return False
    return True


def board_controls_visible(frame) -> bool:
    """Fast template-only probe for the live bidding action bar."""
    plane = _gray_960(frame)
    return plane is not None and all(
        _control_present(plane, name) for name in ("出价", "放弃", "仪器")
    )


def skip_animation_visible(frame) -> bool:
    """Fast template-only probe for an active settlement skip button."""
    plane = _gray_960(frame)
    return plane is not None and _control_present(plane, "跳过动画")


def _reusable_static_hit(frame, box):
    if box not in STATIC_LABEL_BOXES:
        return None
    prior = getattr(frame, "_prior_cropped", None)
    if not prior:
        return None
    prev_frame, prev_hits = prior
    if (
        prev_frame is None
        or prev_frame.pixels is None
        or (frame.width, frame.height) != (prev_frame.width, prev_frame.height)
    ):
        return None
    x, y, r, b = box
    cx, cy, cw, ch = (x + r) / 1920, (y + b) / 1080, (r - x) / 960, (b - y) / 540
    matched = None
    for hit in prev_hits:
        if (
            abs(hit.x - cx) < 1e-6
            and abs(hit.y - cy) < 1e-6
            and abs(hit.width - cw) < 1e-6
            and abs(hit.height - ch) < 1e-6
        ):
            matched = hit
            break
    if matched is None:
        return None
    import cv2

    ys = slice(y * frame.height // 540, b * frame.height // 540)
    xs = slice(x * frame.width // 960, r * frame.width // 960)
    diff = cv2.absdiff(frame.pixels[ys, xs], prev_frame.pixels[ys, xs])
    if diff.size and diff.mean() <= 2.5 and (diff.max(axis=2) > 24).mean() <= 0.005:
        return matched
    return None


def read_crop(frame, vision, box, *, zoom=False, canonical=False):
    x, y, r, b = box
    crop = frame.pixels[
        y * frame.height // 540 : b * frame.height // 540,
        x * frame.width // 960 : r * frame.width // 960,
    ]
    if zoom:
        import cv2

        crop = cv2.resize(crop, None, fx=2, fy=2)
    elif canonical:
        import cv2

        crop = cv2.resize(crop, (r - x, b - y), interpolation=cv2.INTER_AREA)
    return vision.text_line(crop)


def _keypad_box(frame, box):
    """Keep the whole bright price and its separators. The empty hint is grey."""
    if box != KEYPAD_LINES[-1] or (frame.width, frame.height) != (1920, 1080):
        return box
    import cv2

    x, y, r, b = BOXES_NUM["amount"]
    area = cv2.cvtColor(frame.pixels[2 * y : 2 * b, 2 * x : 2 * r], cv2.COLOR_BGR2GRAY)
    left, top, width, height = cv2.boundingRect((area > 140).astype("uint8"))
    if not width or top < 4 or top + height > 54:
        return box
    # Only trim blank sides. Include an extra 18 reference pixels per side.
    return (max(x, x + left // 2 - 18), box[1], min(r, x + (left + width + 1) // 2 + 18), box[3])


def _reread_keypad(frame, vision, text, score):
    """Only replace malformed OCR with a new complete amount. Never edit its digits."""
    raw = normalized_text(text)
    if ",." in raw and re.fullmatch(r"[1-9]\d{0,2}(?:,\.?\d{3}){1,2}", raw):
        other, confidence = read_crop(frame, vision, KEYPAD_LINES[-1], canonical=True)
        if (
            confidence >= 0.94
            and re.fullmatch(r"[1-9]\d{0,2}(?:,\d{3}){1,2}", normalized_text(other))
            and re.findall(r"\d+", raw) == re.findall(r"\d+", normalized_text(other))
        ):
            return other, confidence
    return text, score


def fixed_lines(frame, vision, buttons, lines, *, disabled=False):
    """Check control appearance before recognizing any fixed text lines."""
    if frame.width < 960 or frame.width * 9 != frame.height * 16 or frame.pixels is None:
        return None
    import cv2

    if buttons:
        plane = _gray_960(frame)
        if plane is None:
            return None
    hits = []
    for name in buttons:
        x, y, r, b = box = BOXES[name]
        sample, ref = signal(plane, box), descriptors()[name]
        score = float(cv2.matchTemplate(sample, ref, cv2.TM_CCOEFF_NORMED)[0, 0])
        delta = float(sample.mean() - ref.mean())
        minimum = 0.96 if disabled else MIN_SCORE
        if score < minimum or not (-90 <= delta <= -60 if disabled else abs(delta) <= 19):
            return None
        if disabled:
            continue
        hits.append(
            TextHit(
                name, min(score, 1.0), (x + r) / 1920, (y + b) / 1080, (r - x) / 960, (b - y) / 540
            )
        )
    for box in lines:
        if (reused := _reusable_static_hit(frame, box)) is not None:
            hits.append(reused)
            continue
        x, y, r, b = box
        text, score = read_crop(frame, vision, _keypad_box(frame, box))
        if box == KEYPAD_LINES[-1] and text.startswith("可输入") and score < 0.92:
            # The small empty range blurs more than a filled price. Read
            # just that line before falling back to a whole-screen pass.
            # Never repair a digit. empty_range and the wallet still veto it.
            hint, confidence = read_crop(frame, vision, (580, 380, 738, 399))
            if (
                confidence > score
                and re.fullmatch(r"可输入范[围国圈]0~[0-9,]+", normalized_text(hint))
                and re.sub(r"\D", "", hint) == re.sub(r"\D", "", text)
            ):
                text, score = hint, confidence
        if not text or score < 0.84:
            if lines == KEYPAD_LINES and box in BOARD_HEADER[4:]:
                continue  # Only the dim background estimate is optional.
            return None
        if box == KEYPAD_LINES[-1] and frame.width > 960 and score < 0.94:
            text, score = _reread_keypad(frame, vision, text, score)
        if box == BOARD_HEADER[5] and lines != KEYPAD_LINES and score < MONEY_SCORE:
            # Retry a weak complete estimate with a taller crop. Never repair
            # a missing or conflicting digit. hud() still vetoes disagreement.
            other, confidence = read_crop(frame, vision, (815, 74, 911, 96), zoom=True)
            if other and normalized_text(other) == normalized_text(text):
                score = max(score, confidence)
            if score < MONEY_SCORE and frame.width == 1920:
                other, confidence = read_crop(frame, vision, (814, 74, 924, 96), canonical=True)
                if other and normalized_text(other) == normalized_text(text):
                    score = max(score, confidence)
        if box == BOARD_HEADER[2] and score < MONEY_SCORE:
            # Slightly narrower asset text on compressed streams. Keep the
            # full-width read as a veto against a clipped first or last digit.
            asset, confidence = read_crop(frame, vision, (848, 24, 922, 41))
            if asset and normalized_text(asset) == normalized_text(text):
                score = max(score, confidence)
                if score < MONEY_SCORE:
                    # Some compressed wallets need more space above commas.
                    other, confidence = read_crop(frame, vision, (847, 20, 923, 44))
                    if normalized_text(other) == normalized_text(text):
                        score = max(score, confidence)
        if box == (838, 493, 902, 514) and score < 0.94:
            # A weak abbreviated bid can force a full OCR pass during the
            # short reveal window. Never use a badge as the full receipt.
            other, confidence = read_crop(frame, vision, (840, 491, 900, 516))
            if normalized_text(other) == normalized_text(text):
                score = max(score, confidence)
        hits.append(
            TextHit(text, score, (x + r) / 1920, (y + b) / 1080, (r - x) / 960, (b - y) / 540)
        )
    return hits


def keypad_lines(frame, vision):
    return fixed_lines(frame, vision, ("出价", "确认出价", "清空"), KEYPAD_LINES)


def board_lines(frame, vision, *, used=False):
    if used:
        # After a tool is consumed its button stays grey for this round.
        # The only permitted next action here is a bid or withdrawal.
        if fixed_lines(frame, vision, ("仪器",), (), disabled=True) is None:
            return None
        hits = fixed_lines(
            frame, vision, ("出价", "放弃"), BOARD_HEADER + LOT_LINES + (BOXES["仪器"],)
        )
        if not hits or normalized_text(hits[-1].text) != "仪器":
            return None
        return hits
    return fixed_lines(frame, vision, ("出价", "放弃", "仪器"), BOARD_HEADER + LOT_LINES)


def reveal_lines(frame, vision, *, dark_seat=None):
    """After submission, read the badge and only full-size amber seat amounts."""

    # A rank is a receipt, never a new bid. A weak estimate must not
    # obscure the short-lived rank, clock, round, wallet or exact badge.
    header = BOARD_HEADER[:4] if dark_seat is not None else BOARD_HEADER
    hits = fixed_lines(
        frame, vision, ("仪器", "放弃"), header + ((838, 493, 902, 514),), disabled=True
    )
    if (
        not hits
        or hits[-1].score < 0.94
        or not re.fullmatch(r"[0-9,]+(?:\.\d{1,3})?[KM]?", normalized_text(hits[-1].text))
    ):
        return None
    plane = _gray_960(frame)
    if plane is None:
        return None
    if dark_seat is not None:
        if dark_seat not in (1, 2, 3, 4):
            return None
        field = fixed_lines(frame, vision, (), LOT_LINES[:1])
        if not field or field[0].score < 0.94 or normalized_text(field[0].text) != "天黑了":
            return None
        # Rank rows are animated in order. The badge alone only means waiting.
        y = 133 + 80 * (dark_seat - 1)
        row = fixed_lines(frame, vision, (), ((121, y - 15, 191, y + 13),))
        if row and re.fullmatch("第[1-4]名", normalized_text(row[0].text)):
            # The italic 3 can score below threshold on a compressed wide crop.
            if row[0].score < 0.94:
                tight = fixed_lines(frame, vision, (), ((130, y - 11, 182, y + 12),))
                if tight and normalized_text(row[0].text) == normalized_text(tight[0].text):
                    row = tight
            if row[0].score >= 0.94:
                return hits + field + row
        return hits + field
    numbers = seat_numbers(frame, plane)
    for seat, y in enumerate((133, 213, 293, 373), 1):
        value = numbers.get(f"seat_{seat}")
        if not value:
            continue
        row = fixed_lines(frame, vision, (), ((105, y - 11, 209, y + 11),))
        if not row or normalized_text(row[0].text) not in (str(value), f"{value:,}"):
            # A blurry opponent row does not invalidate our own receipt.
            # board_texts still falls back to full OCR if our row is missing.
            continue
        hit = row[0]
        hits.append(TextHit(hit.text, max(0.94, hit.score), hit.x, hit.y, hit.width, hit.height))
    return hits


def first_tool_receipt(frame, vision):
    """On R1 the helper and the auctioneer precede the tool in the centre list."""
    hits = fixed_lines(frame, vision, (), ((383, 285, 481, 309),))
    if hits and hits[0].score >= 0.96 and normalized_text(hits[0].text) == "超级鉴定仪器":
        return hits
    return None


def tool_lines(frame, vision):
    """Only enumerate contiguous, visible rows. Never infer a name from its slot."""
    hits = fixed_lines(frame, vision, ("出价",), TOOL_LINES)
    if not hits or [normalized_text(h.text) for h in hits[-2:]] != ["仪器列表", "使用"]:
        return None
    rows = []
    for row in range(5):
        y = 140 + 66 * row
        tile = frame.pixels[
            (y - 8) * frame.height // 540 : (y + 8) * frame.height // 540,
            102 * frame.width // 960 : 180 * frame.width // 960,
        ]
        if tile.min() < 120:
            if len(rows) != row:
                return None
            rows.append((102, y - 8, 180, y + 8))
    names = fixed_lines(frame, vision, (), rows)
    if not names or any(h.score < 0.94 for h in names):
        return None
    return hits + names


def rotated_amount(hit):
    # A rotated comma looks like a prime. Never infer a value by swapping
    # digits or removing punctuation. Only re-read from the upright pixels.
    return re.fullmatch(r"[0-9]{1,3}(?:[′’'][0-9]{1,3}){1,2}", hit.text.strip())


def _history_zero(frame, y):
    """The whole income cell must contain just one centred red zero."""
    import cv2

    if frame.pixels is None or frame.width < 960 or frame.width * 9 != frame.height * 16:
        return False
    scale = frame.width / 960
    area = frame.pixels[
        round((y - 9) * scale) : round((y + 9) * scale), round(777 * scale) : round(859 * scale)
    ]
    blue, green, red = cv2.split(cv2.resize(area, (82, 18), interpolation=cv2.INTER_AREA))
    contrast = cv2.subtract(red, green)
    # Low-contrast captures can retain a valid red zero at the first threshold
    # while the second threshold removes its anti-aliased edge.  Each threshold
    # still has to pass the shape and colour checks.  A single valid threshold
    # is sufficient because the caller requires the same result on both frames.
    matched = False
    for threshold in (40, 60):
        mask = (
            (contrast > threshold) & (cv2.subtract(red, blue) > threshold) & (red > 130)
        ).astype("uint8")
        # Require exactly one glyph with a closed counter on both masks.
        if cv2.connectedComponents(mask)[0] != 2 or cv2.connectedComponents(1 - mask)[0] != 3:
            continue
        x, top, w, h = cv2.boundingRect(mask)
        if abs(x + w / 2 - 41) > 2 or not (8 <= w <= 11 and 11 <= h <= 15):
            continue
        digit = cv2.resize(contrast[top : top + h, x : x + w], (10, 14))
        if _match_digits([digit], True, 0.88, 0.18) == 0:
            matched = True
    return matched


def history_numbers(frame, vision, hits):
    """Double-check a marginal timestamp, zero income or rotated unsigned amount."""
    from cloud_nte.game.modules.auction.vision import amount

    if not any(h.text == "最高出价" for h in hits):
        return hits
    result = list(hits)
    for i, hit in enumerate(hits):
        y = round(hit.y * 540)
        if (
            0.85 <= hit.score < 0.94
            and abs(hit.x * 960 - 128) < 6
            and 170 <= y <= 404
            and re.fullmatch(r"\d\d:\d\d:\d\d", normalized_text(hit.text))
        ):
            clocks = fixed_lines(
                frame, vision, (), ((96, y - 9, 160, y + 9), (93, y - 10, 163, y + 10))
            )
            if (
                clocks
                and 0.90 <= min(c.score for c in clocks) < 0.96
                and all(normalized_text(c.text) == normalized_text(hit.text) for c in clocks)
            ):
                # Keep the complete timestamp. More vertical margin separates
                # the small colons from the edges of the line on compressed frames.
                clocks = fixed_lines(
                    frame, vision, (), ((98, y - 12, 158, y + 12), (96, y - 13, 160, y + 13))
                )
            if clocks and all(
                c.score >= 0.96 and normalized_text(c.text) == normalized_text(hit.text)
                for c in clocks
            ):
                result[i] = clocks[0]
            continue
        if (
            hit.text == "0"
            and 0.70 <= hit.score < 0.94
            and abs(hit.x * 960 - 818) < 3
            and 165 <= y <= 401
            and any(
                h.text == "收益"
                and h.score >= 0.94
                and abs(h.x * 960 - 818) < 5
                and 14 <= y - h.y * 540 <= 22
                for h in hits
            )
            and _history_zero(frame, y)
        ):
            result[i] = TextHit(hit.text, 0.94, hit.x, hit.y, hit.width, hit.height)
            continue
        if not rotated_amount(hit):
            continue
        for x, title in ((602, "藏品总价值"), (714, "最高出价")):
            if not (165 <= y <= 401 and abs(hit.x * 960 - x) < 5):
                continue
            if not any(
                h.text == title
                and h.score >= 0.94
                and abs(h.x * 960 - x) < 5
                and 14 <= y - h.y * 540 <= 22
                for h in hits
            ):
                continue
            reads = fixed_lines(
                frame,
                vision,
                (),
                ((x - 50, y - 10, x + 50, y + 10), (x - 48, y - 11, x + 48, y + 11)),
            )
            if reads and min(r.score for r in reads) >= 0.96 and reads[0].text == reads[1].text:
                if amount(reads[0].text, exact_digits=True):
                    result[i] = reads[0]
    # Full-frame DBNet can drop a narrow isolated red '0' in the income cell on
    # a lost row. Recover it only when the row is a verified loss with an empty
    # income cell and _history_zero() independently passes shape/color/template checks.
    for label in hits:
        label_y = label.y * 540
        if not (
            label.text == "收益"
            and label.score >= 0.94
            and abs(label.x * 960 - 818) < 5
            and 145 <= label_y <= 385
        ):
            continue
        if not any(
            normalized_text(h.text) == "竞拍失败"
            and h.score >= 0.94
            and abs(h.x * 960 - 432) < 40
            and abs(h.y * 540 - (label_y + 11)) <= 10
            for h in hits
        ):
            continue
        if any(abs(h.x * 960 - 818) < 48 and 10 <= h.y * 540 - label_y <= 26 for h in result):
            continue
        cell_y = round(label_y + 17.5)
        if _history_zero(frame, cell_y):
            result.append(TextHit("0", 0.94, 818 / 960, cell_y / 540, 10 / 960, 14 / 540))
    return result


def weak_card_price(frame, vision, hits, existing, expected, *, animation=False):
    """A run of nines can be detected upside down as unpunctuated sixes."""
    from cloud_nte.game.modules.auction.vision import amount, unique_hit

    weak = existing.score < 0.90 and re.fullmatch(r"[0-9]{6,9}", existing.text.strip())
    # A rotated price with a prime separator can score 0.98. When the
    # first glyph pass fails, require two upright crops and both masks.
    # A compressed frame may drop the rotated comma entirely. Leading
    # zeroes are invalid prices. Only the upright pixels may supply a value.
    inverted = (expected is None and rotated_amount(existing)) or re.fullmatch(
        r"0[0-9]{5,8}", existing.text.strip()
    )
    # A seven-digit price can lose the first rotated separator. This
    # animation-only fallback may authorize Skip, never settlement.
    long_price = animation and re.fullmatch(r"[0-9]{6}[′’'][0-9]", existing.text.strip())
    if not (weak or inverted or long_price) or not unique_hit(
        hits, (0.05, 0.42, 0.11, 0.055), "最终成交价"
    ):
        return None
    second = (51, 258, 175, 288) if long_price else (53, 259, 157, 288)
    crops = fixed_lines(frame, vision, (), ((53, 257, 171, 288), second))
    if not crops or any(h.score < 0.97 for h in crops):
        return None
    price = amount(crops[0].text, exact_digits=True)
    if not price or any(h.text != f"{price:,}" for h in crops):
        return None
    if long_price and not 1_000_000 <= price <= 9_999_999:
        return None
    if expected is not None:
        return crops[0] if price == expected else None

    plane = _gray_960(frame)
    if plane is None:
        return None
    masks = (96, 108) if long_price else (124, 134)
    if all(read_digits(plane, "price", tilt=0.24, threshold=t) == price for t in masks):
        return crops[0]
    return None


def card_numbers(frame, vision, hits, numbers):
    """A detector can omit an italic value such as 999,729 from the final card."""
    from cloud_nte.game.modules.auction.vision import amount, animation_panel, unique_hit

    timer = unique_hit(hits, (0.85, 0.89, 0.12, 0.075), r"退出\(\d+[s秒]\)", minimum=0.85)
    # The animation can also have an inverted or missing price. Only
    # recover that fixed number with independent glyphs. The running
    # value and reward must never be used to settle a match.
    if not timer and not animation_panel(hits):
        return hits
    result = list(hits)
    if timer and timer.score < 0.90:
        text, score = read_crop(frame, vision, (822, 488, 923, 514))
        if score >= 0.90 and normalized_text(text) == normalized_text(timer.text):
            result[result.index(timer)] = replace(timer, score=score)
    fields = (
        (("price", (49, 259, 175, 286)), ("value", (235, 259, 365, 286)))
        if timer
        else (("price", (53, 257, 171, 288)),)
    )
    for name, box in fields:
        expected = numbers.get(name)
        x, y, r, b = BOXES_NUM[name]
        existing = [h for h in hits if x <= h.x * 960 <= r and y <= h.y * 540 <= b]
        if name == "price" and len(existing) == 1:
            upright = weak_card_price(
                frame, vision, hits, existing[0], expected, animation=not timer
            )
            if upright:
                result[result.index(existing[0])] = upright
                continue
        if not expected or len(existing) > 1:
            continue
        if existing and not rotated_amount(existing[0]):
            continue
        # A lone digit is lost in the whitespace of the normal price box.
        # Only narrow it when the independent, full-width glyph read agrees.
        if name == "price" and 0 < expected < 10:
            box = (54, 256, 75, 288)
        reading = fixed_lines(frame, vision, (), (box,))
        if (
            reading
            and reading[0].score >= 0.90
            and amount(reading[0].text, exact_digits=True) == expected
        ):
            h = reading[0]
            if existing:
                result.remove(existing[0])
            result.append(TextHit(h.text, max(h.score, 0.94), h.x, h.y, h.width, h.height))
    return result


def empty_range(frame, hits, vision):
    """Repair only the grey empty prompt. Never alter a typed number."""
    if frame.width < 960 or frame.width * 9 != frame.height * 16 or frame.pixels is None:
        return hits
    box = [h for h in hits if 0.59 < h.x < 0.78 and 0.695 < h.y < 0.745]
    if len(box) != 1 or box[0].score < 0.80:
        return hits
    hit = box[0]
    text = normalized_text(hit.text)
    match = re.fullmatch(r"可输入范[围国圈]0~([1-9]\d{0,2}(?:[,.]?\d{3}){1,2})", text)
    if not match or (
        hit.score >= 0.90 and re.fullmatch(r"可输入范围0~\d{1,3}(?:,\d{3}){1,2}", text)
    ):
        return hits
    import cv2

    from cloud_nte.game.modules.auction.vision import amount

    plane = cv2.cvtColor(frame.pixels, cv2.COLOR_BGR2GRAY)
    plane = cv2.resize(plane, (960, 540), interpolation=cv2.INTER_AREA)
    x, y, r, b = BOXES["输入范围"]
    ref = descriptors()["输入范围"]
    # The whole hint is centred. Its left edge moves with the wallet length.
    score, offset = max(
        (
            float(
                cv2.matchTemplate(signal(plane, (x + dx, y, r + dx, b)), ref, cv2.TM_CCOEFF_NORMED)[
                    0, 0
                ]
            ),
            dx,
        )
        for dx in range(-6, 12)
    )
    weak_prefix = score < 0.93
    if weak_prefix:
        # Compression can blur the prompt without obscuring its digits.
        # Independently identify the complete literal, then read the amount
        # twice. This path is never entered for a filled bid.
        if score < 0.90:
            return hits
        prefix, certainty = read_crop(frame, vision, (580 + offset, 378, 659 + offset, 400))
        if certainty < 0.94 or normalized_text(prefix) != "可输入范围0~":
            return hits
    crop = frame.pixels[
        380 * frame.height // 540 : 397 * frame.height // 540,
        (659 + offset) * frame.width // 960 : (740 - offset) * frame.width // 960,
    ]
    raw, confidence = vision.text_line(crop)
    exact = amount(raw, exact_digits=True)
    if confidence < 0.90 or not exact or str(exact) != re.sub("[,.]", "", match[1]):
        return hits
    if weak_prefix or confidence < 0.94:
        # On a compressed stream the short hint can lose the bottom of an
        # eight. A taller crop may reinforce the same fully punctuated digits.
        # Eight-digit balances span both separators. Preserve the rightmost
        # digit without scaling the line down as far on the second pass.
        box = (
            (657 + offset, 379, 740 - offset, 399)
            if 10_000_000 <= exact < 100_000_000
            else (658 + offset, 378, 739 - offset, 400)
        )
        other, confidence = read_crop(frame, vision, box)
        if confidence < 0.94 or raw != other or other != f"{exact:,}":
            return hits
    # classify() still requires an exact match to a separate wallet read.
    fixed = TextHit(
        f"可输入范围0~{exact:,}", min(score, confidence), hit.x, hit.y, hit.width, hit.height
    )
    return [fixed if h is hit else h for h in hits]


def hud(frame, hits):
    """Reinforce only fixed anchors belonging to an already identified scene."""
    if frame.width < 960 or frame.width * 9 != frame.height * 16 or frame.pixels is None:
        return hits, {}
    import cv2

    words = [normalized_text(h.text) for h in hits]
    numbers = []
    buttons = []
    if "竞拍结束" in words:
        buttons, numbers = ["跳过动画"], ["price", "value", "wallet"]
    elif any("竞拍第" in w for w in words):
        buttons, numbers = ["放弃", "出价", "仪器"], ["wallet", "estimate"]
        if "清空" in words or "确认出价" in words:
            buttons += ["清空", "确认出价", "2", "00", "0000"]
            numbers.append("amount")
    elif "展览柜收益" in words and "我的资产" in words:
        buttons, numbers = ["小吱", "哈尼娅", "开始匹配", "选择会场"], ["hall"]
    else:
        return hits, {}
    plane = _gray_960(frame)
    if plane is None:
        return hits, {}
    templates = descriptors()
    hits = list(hits)
    if "estimate" in numbers:
        if "amount" in numbers and "输入范围" in templates:
            sample = signal(plane, BOXES["输入范围"])
            score = float(
                cv2.matchTemplate(sample, templates["输入范围"], cv2.TM_CCOEFF_NORMED)[0, 0]
            )
            for i, h in enumerate(hits):
                if (
                    score >= 0.93
                    and 0.80 <= h.score < 0.90
                    and 0.59 < h.x < 0.78
                    and 0.695 < h.y < 0.745
                    and re.fullmatch(r"可输入范围0~[0-9,]+", normalized_text(h.text))
                ):
                    # This only recognizes an empty keypad. The entire range
                    # must still match the separately read current wallet.
                    hits[i] = TextHit(h.text, score, h.x, h.y, h.width, h.height)
        # The golden subtitle lowers the score for the whole lot label. Match
        # the white title separately and require a plausible OCR prefix.
        for name in ("螺钿宝箱", "皮制宝箱", "奇趣的保险箱", "古典的保险箱"):
            if name not in templates:
                continue
            score = float(
                cv2.matchTemplate(
                    signal(plane, BOXES[name]), templates[name], cv2.TM_CCOEFF_NORMED
                )[0, 0]
            )
            if score < 0.94:
                continue
            for i, h in enumerate(hits):
                if (
                    0.40 < h.x < 0.60
                    and 0.91 < h.y < 0.965
                    and re.fullmatch(
                        name[0] + "." + name[2:] + r"(?:\(.+\))?", normalized_text(h.text)
                    )
                ):
                    hits[i] = TextHit(name, score, h.x, h.y, h.width, h.height)
    for name in buttons:
        if name not in templates:
            continue
        box = BOXES[name]
        sample = signal(plane, box)
        ref = templates[name]
        if abs(float(sample.mean() - ref.mean())) > 23:
            continue
        score = float(cv2.matchTemplate(sample, ref, cv2.TM_CCOEFF_NORMED)[0, 0])
        portrait = name in ("小吱", "哈尼娅")
        if score < (0.89 if portrait else MIN_SCORE):
            continue
        x, y, r, b = box
        if name == "跳过动画" and sample.mean() < 160:
            continue
        if portrait and any(normalized_text(h.text) == name and h.score >= 0.94 for h in hits):
            continue
        candidates = [h for h in hits if x <= h.x * 960 <= r and y <= h.y * 540 <= b]
        if any(h.score >= MIN_SCORE and normalized_text(h.text) != name for h in candidates):
            continue
        left, top = (x + r) / 1920, (y + b) / 1080
        if portrait:
            top = 0.835
            hits = [
                h for h in hits if not (0.85 < h.x < 0.95 and 0.81 < h.y < 0.86 and h.score < 0.94)
            ]
        elif any(normalized_text(h.text) == name and h.score >= MIN_SCORE for h in candidates):
            continue
        hits = [h for h in hits if h not in candidates]
        hits.append(TextHit(name, score, left, top, (r - x) / 960, (b - y) / 540))
    read = {name: n for name in numbers if (n := read_digits(plane, name, frame=frame)) is not None}
    for name, value in read.items():
        left, top, right, bottom = BOXES_NUM[name]
        for i, hit in enumerate(hits):
            if not (left <= hit.x * 960 <= right and top <= hit.y * 540 <= bottom):
                continue
            # Only strengthen an exact full OCR candidate. A missing digit
            # or decimal-looking suffix never becomes a confirmed amount.
            if MONEY_SCORE <= hit.score < 0.94 and normalized_text(hit.text) in (
                str(value),
                f"{value:,}",
            ):
                hits[i] = TextHit(hit.text, 0.94, hit.x, hit.y, hit.width, hit.height)
    if "estimate" in numbers and "出价" not in words and "确认出价" not in words:
        read.update(seat_numbers(frame, plane))
    return hits, read
