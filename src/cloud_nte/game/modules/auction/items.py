"""Locate individual CN warehouse tiles in paired, overlap-verified grids."""

import re

from cloud_nte.game.common.visual import normalized_text
from cloud_nte.game.modules.auction.config import RED_THRESHOLD
from cloud_nte.game.modules.auction.evidence import nonred_background, quality_corners
from cloud_nte.game.modules.auction.templates import (
    TARGETS,
    priced_targets,
    read_crop,
    target_icons,
)
from cloud_nte.game.modules.auction.vision import amount

# Reference chart order, left to right. The two bid targets have conservative
# reveal floors in templates.py. These are instead the exact warehouse values.
TIER_SEVEN = {
    "永恒之心": 1_314_520,
    "烟云盏": 500_000,
    "翠刃": 8_989_898,
    "碧波天垂": 11_235_813,
    "超级存储盘": 5_121_024,
    "夜光杯": 16_800_000,
    "金锦鲤雕像": 22_668_888,
    "古旧手提箱": 577_777,
    "Pendragon模型": 20_171_210,
}
PROTECTED_NAMES = (*TIER_SEVEN, "守望者", "乐园巧克力", "家用电影机")


def protected_name(name):
    text = item_name(name).casefold()
    return text == "碧波" or any(key.casefold() in text for key in PROTECTED_NAMES)


def ordinary_item(name, price, size):
    """Only the verified 5×5 pig in tier 4 is dearer than the cheapest tier 7."""
    if protected_name(name):
        return False
    if item_name(name) == "储钱小哼":
        return price == 500_001 and size == (5, 5)
    return price < RED_THRESHOLD


def retained_tier_seven(sale):
    """Name only retained reds. A lone red has an exact, unique unit price.

    A mixed lot needs independent paired icon evidence. Never decompose a
    sum into possible items or treat a forced conversion as proof of retention.
    """
    if (
        sale.get("sale_policy") != "keep_red"
        or sale.get("return_credit")
        or sale.get("won") is False
    ):
        return ()
    value = sale.get("red_value") or 0
    # The settlement card shows only the first ten rows. A target below
    # them may have been verified on a stitched bid panel in this same lot.
    seen = set(sale.get("settlement_targets") or ())
    for turn in sale.get("rounds") or ():
        if turn.get("verified"):
            seen.update(
                priced_targets(turn.get("targets") or (), turn.get("estimate"), keepsakes=True)
            )
    icons = tuple(name for name in TIER_SEVEN if name in seen)
    for count in (sale.get("red_total"), sale.get("red_acquired")):
        if count is not None and count < len(icons):
            return ()
    if sale.get("red_total") == sale.get("red_acquired") == 1:
        names = tuple(name for name, price in TIER_SEVEN.items() if value == price)
        return names if not icons or icons == names else ()
    if sum(TIER_SEVEN[name] for name in icons) <= value:
        return icons
    return ()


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


def item_detail(
    frame,
    vision,
    nonred=False,
    weak_title=False,
    diagnostic=None,
    compact=False,
    confirmed_title=None,
):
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
    # The compact 「几何」摆件 card can turn its closing quote into a comma.
    # Require the independent full title and both exact price reads below.
    comma_quote = (
        compact
        and not nonred
        and not weak_title
        and confirmed_title == "几何摆件"
        and name == "几何,摆件"
        and confidence >= 0.75
    )
    if comma_quote:
        name = confirmed_title
    if not re.fullmatch(r"[\w·-]{2,24}", name):
        return reject("详情名称格式", name)
    if not comma_quote and (weak_title or confidence < 0.85):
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
        if comma_quote and value != 61_803:
            return reject("几何摆件单价不符", name)
        if min(sa, sb) >= 0.88 and max(sa, sb) >= 0.90:
            return name, value
        price = value
    if diagnostic is not None:
        diagnostic["price"] = price
    return reject("单价置信度", name)
