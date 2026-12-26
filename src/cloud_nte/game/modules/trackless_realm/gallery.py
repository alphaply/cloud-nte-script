"""Read the station gallery. Grid position alone never authorizes equipment or exchange."""

import re
from dataclasses import dataclass

import cv2
import numpy as np

from cloud_nte.game.common.visual import normalized_text
from cloud_nte.runtime.browser import TaskError

from .catalog import DEFINITIONS, SUPPLY_CATALOG
from .config import LANE_LABELS, Lane, SupplyId
from .snapshot import SupplyItem
from .vision import Scan, reference_pixels

TITLE = (0.01, 0.01, 0.28, 0.10)
DETAIL = (0.736, 0.205, 0.255, 0.085)
KIND = (0.68, 0.43, 0.084, 0.055)
COST = (0.821, 0.866, 0.05, 0.045)
ACTION = (0.69, 0.91, 0.26, 0.055)
BALANCE = (0.817, 0.018, 0.09, 0.078)


def tabs(screen: Scan):
    return {
        lane: hit
        for lane, label in LANE_LABELS.items()
        if (hit := screen.one(label + "线", (0.28, 0.015, 0.42, 0.09)))
    }


def active_lane(screen: Scan, lanes: list[Lane]):
    if not screen.one("异境补给站", TITLE):
        return None
    labels = tabs(screen)
    if not labels:
        return "up" if lanes == ["up"] else None
    if list(labels) != lanes:
        return None
    im = reference_pixels(screen.frame)
    active = []
    for lane, hit in labels.items():
        x, y = round(hit.x * 1920), round(hit.y * 1080)
        border = im[y - 36 : y - 24, x - 40 : x + 40, :3]
        if (border.mean(axis=(1, 2)) > 140).sum() >= 2:
            active.append(lane)
    return active[0] if len(active) == 1 else None


def _currency(patch):
    h, s, v = cv2.split(cv2.cvtColor(patch, cv2.COLOR_BGR2HSV))
    colors = {"limited": (h < 15) | (h > 165), "permanent": (h >= 78) & (h <= 105)}
    valid = [key for key, mask in colors.items() if (mask & (s > 40) & (v > 135)).sum() >= 75]
    return valid[0] if len(valid) == 1 else None


def feathers(screen: Scan, route=None):
    """Only a number alongside this route's feather icon counts as a balance."""
    text = screen.text(BALANCE)
    if not re.fullmatch(r"(?:\d{1,5}|\d{1,2},\d{3})", text):
        return None
    im = reference_pixels(screen.frame)
    unit = _currency(im[49:72, 1520:1543, :3])
    if not unit or (route and route != unit):
        return None
    return int(text.replace(",", ""))


def _badge_owner(image, x, y):
    h, s, v = cv2.split(
        cv2.cvtColor(image[y - 15 : y + 16, x - 15 : x + 16, :3], cv2.COLOR_BGR2HSV)
    )
    colors = h[(v > 140) & (s > 30)]
    if colors.size < 60:
        return None
    hue = np.median(colors)
    if 90 < hue < 113:
        return "up"
    if 125 < hue < 147:
        return "middle"
    if 163 < hue < 180:
        return "down"
    return None


def card_center(index: int, bottom: bool):
    row, column = divmod(index, 6)
    return 165 + 201 * column, (293 + (row - 2) * 243 if bottom else 253 + row * 243)


def page_bottom(screen: Scan):
    """The scroll thumb and visible row of price labels must agree."""
    if not screen.one("异境补给站", TITLE):
        return None
    image = reference_pixels(screen.frame)
    indexes = []
    for bottom in (False, True):
        rail = image[800:850, 1299:1306] if bottom else image[202:252, 1299:1306]
        price_y = 403 if bottom else 363
        if (rail.mean(axis=2) > 153).sum() < 70:
            continue
        statuses = sum(
            h.score >= 0.84
            and 0.055 < h.x < 0.651
            and abs(h.y * 1080 - price_y) < 9
            and re.fullmatch(
                r"(?:50|100|200|当前|已拥有|未使用|终点站|第.{1,3}站)", normalized_text(h.text)
            )
            is not None
            for h in screen.hits
        )
        if statuses >= 3:
            indexes.append(bottom)
    return indexes[0] if len(indexes) == 1 else None


def gallery_items(screen: Scan, bottom: bool) -> list[SupplyItem]:
    image = reference_pixels(screen.frame)
    result = []
    for i, item in enumerate(SUPPLY_CATALOG):
        if (bottom and i < 12) or (not bottom and i >= 18):
            continue
        x, y = card_center(i, bottom)
        states = [
            normalized_text(h.text)
            for h in screen.hits
            if h.score >= 0.84 and abs(h.x * 1920 - x) < 44 and abs(h.y * 1080 - y - 110) < 10
        ]
        if len(states) != 1:
            continue
        state = states[0]
        base = {"name": item.name, "kind": item.kind}
        if state == str(item.reference_price):
            result.append(SupplyItem(**base, owned=False, price=int(state), currency="幽翎羽"))
        elif state == "当前":
            owner = _badge_owner(image, x + 51, y + 55)
            if owner or not tabs(screen):
                result.append(SupplyItem(**base, owned=True, equipped=owner or "up"))
        elif state in ("已拥有", "未使用"):
            result.append(SupplyItem(**base, owned=True))
        elif re.fullmatch(r"(?:终点站|始发站|第.{1,3}站)", state):
            result.append(SupplyItem(**base, owned=True, locked=True, used_at=state))
    return result


def matches_card(screen: Scan, bottom: bool, expected: SupplyItem) -> bool:
    # The diagnostic console reloads code at safe read boundaries. Match all
    # fields, even when the verified card was read by the previous model class.
    return any(card.model_dump() == expected.model_dump() for card in gallery_items(screen, bottom))


def combine_items(*pages):
    items = {}
    owners = set()
    for page in pages:
        for item in page:
            if item.name in items:
                if item != items[item.name]:
                    raise TaskError("trackless_supplies", "滚动前后补给状态不同，未采信库存")
                continue
            if item.equipped:
                if item.equipped in owners:
                    raise TaskError("trackless_supplies", "同一路出现多件当前补给，停止换装")
                owners.add(item.equipped)
            items[item.name] = item
    return list(items.values())


@dataclass(frozen=True)
class SupplyDetail:
    name: SupplyId
    lane: Lane
    action: str
    price: int
    balance: int
    position: tuple[float, float]


def detail(screen: Scan, view, lane: Lane, name: SupplyId) -> SupplyDetail | None:
    """The actual card and button must independently agree with the planned operation."""
    if active_lane(screen, view.lanes) != lane:
        return None
    spec = DEFINITIONS[name]
    title = screen.one(name, DETAIL)
    kind = screen.one(spec.kind, KIND)
    balance = feathers(screen, view.route)
    if not title or not kind or min(title.score, kind.score) < 0.9 or balance is None:
        return None
    button = next(
        (
            h
            for h in screen.hits
            if 0.7 < h.x < 0.95
            and 0.91 < h.y < 0.965
            and h.score >= 0.93
            and normalized_text(h.text) in ("兑换", "装备", "卸下", "使用")
        ),
        None,
    )
    if not button:
        return None
    action = normalized_text(button.text)
    if action == "使用" or (action == "卸下" and screen.text(ACTION) == "回收卸下"):
        # After exchange the left button is 回收 (refund). Its amount is
        # not a second price. Only the right-hand 使用 equips this card.
        if button.x < 0.845 or screen.text(ACTION) != "回收" + action:
            return None
        if action == "使用":
            action = "装备"
    elif screen.text(ACTION) != action:
        return None
    value = screen.text(COST)
    if action == "兑换":
        icon = reference_pixels(screen.frame)[935:977, 1520:1584, :3]
        if value != str(spec.reference_price) or _currency(icon) != view.route:
            return None
        price = int(value)
    elif value:
        return None
    else:
        price = 0
    return SupplyDetail(name, lane, action, price, balance, (button.x, button.y))
