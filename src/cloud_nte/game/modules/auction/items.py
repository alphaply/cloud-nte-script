"""Locate individual CN warehouse tiles in paired, overlap-verified grids."""

import re

from cloud_nte.game.common.visual import normalized_text
from cloud_nte.game.modules.auction.evidence import nonred_background, quality_corners
from cloud_nte.game.modules.auction.templates import TARGETS, read_crop, target_icons
from cloud_nte.game.modules.auction.vision import amount


def candidate_tiles(grids, disputed=None, nonred=False):
    """Use either icon as a veto, but require both origins of the selected quality."""
    if (
        len(grids) != 2
        or any(g is None or not g.size or g.ndim != 3 or g.shape[2] != 3 for g in grids)
        or grids[0].shape != grids[1].shape
    ):
        return None
    first, second = (quality_corners(g, "非红" if nonred else "红") for g in grids)
    if first is None or second is None:
        return None
    common = set(first).intersection(second)
    if disputed is not None:
        disputed.update(set(first).symmetric_difference(second))
    origins = tuple(point for point in first if point in common)
    blocked = set()
    for grid in grids:
        for name, x, y in target_icons(grid):
            size = TARGETS[name][1]
            blocked.update((x + i, y + j) for i in range(size) for j in range(size))
    return origins, blocked


def viewport(grid, windows):
    """Match each view independently. Scroll distance is not a positioning signal."""
    import cv2

    offsets = []
    if len(windows) != 2:
        return None
    for window in windows:
        if window.shape != grid[:281].shape or window.std() < 14:
            return None
        scores = cv2.matchTemplate(
            grid[4:-4, 4:-4], window[4:-4, 4:-4], cv2.TM_CCOEFF_NORMED
        ).ravel()
        offset = int(scores.argmax())
        if scores[offset] < 0.88 or any(
            score > scores[offset] - 0.06 and abs(i - offset) > 5 for i, score in enumerate(scores)
        ):
            return None
        offsets.append(offset)
    return offsets[1] if abs(offsets[0] - offsets[1]) <= 1 else None


def tile_size(grid, origin):
    """The first dark seam on each axis bounds an item, including adjacent reds."""
    col, row = origin
    x, y = round(col * 28.2), round(row * 28.2)
    # A warehouse pass shares one value plane across all candidate origins.
    v = grid if grid.ndim == 2 else grid.max(axis=2)

    def span(start, at, pixels):
        for i in range(start + 1, round(len(pixels) / 28.2)):
            edge = round(i * 28.2)
            if pixels[edge - 2 : edge + 2, at + 4 : at + 18].mean(axis=1).min() < 80:
                return i - start
        return round(len(pixels) / 28.2) - start

    return span(col, y, v.T), span(row, x, v)


def low_price(price, threshold, size):
    # A missing or unrecognised rare-item icon must not waive its value floor.
    return 0 < price < threshold and not any(
        size == (cells, cells) and price >= minimum for _, cells, minimum in TARGETS.values()
    )


def item_name(text):
    """OCR may drop a corner quote or read the opening 「 as ‘ on compact cards."""
    return re.sub(r"[「」【】\[\]]", "", normalized_text(text)).removeprefix("‘")


def _check_quoted_name(crop, name):
    if len(name) == 2:
        # Isolate the two characters between the corner quotes.
        text, score = crop((468, 201, 493, 219))
    else:
        # A suffix outside the quotes must also agree.
        text, score = crop((455, 201, 554, 220), zoom=True)
    return score >= 0.88 and item_name(text) == name


def item_detail(frame, vision, nonred=False, weak_title=False, diagnostic=None, compact=False):
    """Confirm the requested quality on the card independently of the grid."""
    import cv2

    def reject(reason, name=None):
        if diagnostic is not None:
            diagnostic["rejected"] = reason
        return (name, None) if name is not None else None

    if frame.width < 960 or frame.width * 9 != frame.height * 16 or frame.pixels is None:
        return reject("详情画幅")
    shift = 10 if compact else 0

    def crop(box, *, zoom=False):
        x, y, right, bottom = box
        return read_crop(frame, vision, (x, y - shift, right, bottom - shift), zoom=zoom)

    picture = cv2.resize(frame.pixels, (960, 540), interpolation=cv2.INTER_AREA)
    hue, sat, val = cv2.split(cv2.cvtColor(picture, cv2.COLOR_BGR2HSV))
    red = ((hue >= 166) | (hue <= 6)) & (sat > 140) & (val > 60)
    button_top = 323 if compact else 341
    if (val[button_top : button_top + 41, 360:600] > 175).mean() < 0.85:
        return reject("出售按钮底色")
    red_ratio = red[195 - shift : 284 - shift, 353:608].mean()
    if nonred:
        # Inspect the bare gradient at the right edge, away from the item artwork.
        background = nonred_background(hue, sat, val)
        if red_ratio >= 0.20 or background[262 - shift : 282 - shift, 589:605].mean() < 0.70:
            return reject("非红品质底色")
    elif red_ratio < 0.20:
        return reject("红品底色")
    for text, box in (("展览收益", (459, 234, 510, 251)), ("价值", (460, 258, 488, 274))):
        label, confidence = crop(box)
        if normalized_text(label) != text or confidence < 0.88:
            return reject(f"{text}标签复读 {label!r} ({confidence:.3f})")
    # A known detail card can be dismissed when the price is unclear,
    # but a sale requires two exact reads on each frame and a second inspection.
    name, confidence = crop((454, 200, 547, 221))
    raw = normalized_text(name)
    name = item_name(raw)
    if diagnostic is not None:
        diagnostic.update(card_name=name, card_score=confidence)
    if not re.fullmatch(r"[\w·-]{2,24}", name):
        return reject("详情名称格式", name)
    if weak_title or confidence < 0.85:
        if (not weak_title and name == raw) or not _check_quoted_name(crop, name):
            return reject("详情名称复读", name)
    wide, narrow = (490, 257, 581, 276), (490, 258, 568, 274)
    price = None
    for zoom in (False, True):
        a, sa = crop(wide, zoom=zoom)
        b, sb = crop(narrow, zoom=zoom)
        if diagnostic is not None:
            diagnostic["price_reads"] = [(a, sa), (b, sb)]
        if not a or not b:
            # Keep every observed digit as a veto on a fresh pair. An empty
            # crop alone is not evidence for or against the other crop.
            partial = amount(a or b, exact_digits=True) if a or b else price
            if (a or b) and (not partial or (price and partial != price)):
                return reject("单价冲突或格式错误", name)
            if diagnostic is not None:
                diagnostic["price"] = partial
            return reject("单价缺读", name)
        value = amount(a, exact_digits=True)
        # A second scale can reinforce weak but agreeing digits. A conflict
        # on either scale vetoes the sale, regardless of confidence.
        if not value or value != amount(b, exact_digits=True) or (zoom and value != price):
            return reject("单价冲突或格式错误", name)
        if min(sa, sb) >= 0.88 and max(sa, sb) >= 0.90:
            return name, value
        price = value
    if diagnostic is not None:
        diagnostic["price"] = price
    return reject("单价置信度", name)
