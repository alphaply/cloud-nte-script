"""Read-only 16:9 observations. Coordinates are normalized outside of pixel tests."""

import asyncio
import re
import time
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from cloud_nte.game.common.account_guard import stop_if_account_in_use
from cloud_nte.game.common.visual import FULL, GameFrame, TextHit, normalized_text, pixel_roi
from cloud_nte.runtime.browser import TaskError

from .config import LANE_LABELS, LAYOUTS, STATIONS, SUPPLY_IDS, Lane, Route
from .snapshot import LaneInfo, SupplyItem

GUIDE = (0.015, 0, 0.36, 0.13)
GUIDE_CARDS = (205 / 1920, 230 / 1080, 445 / 1920, 310 / 1080)
PROFILE_NAME = (1290 / 1920, 180 / 1080, 220 / 1920, 65 / 1080)
ROUTE_CARDS = (0.02, 0.11, 0.29, 0.49)
RAIL_TAB = (0.64, 0.075, 0.32, 0.15)
TRAVEL = (0.72, 0.19, 0.275, 0.36)
TELEPORT = (0.68, 0.78, 0.32, 0.2)
INTERACTION = (0.56, 0.36, 0.32, 0.33)
TICKET_HEADER = (0.835, 0.13, 0.16, 0.115)
TICKETS = (0.833, 0.207, 0.165, 0.736)
PREP_START = (0.72, 0.82, 0.275, 0.16)
PICKER = (0.012, 0.07, 0.32, 0.14)
CENTER = (0.22, 0.12, 0.56, 0.76)
ROUTE_RE = re.compile(r"[\u4e00-\u9fff]{2,6}环线")
STATION_RE = re.compile(r"第0?([1-9]|1[0-2])站")
ZONE = ZoneInfo("Asia/Shanghai")


def inside(hit, region):
    x, y, w, h = region
    return x <= hit.x <= x + w and y <= hit.y <= y + h


def guide_label(frame: GameFrame, hit: TextHit) -> TextHit | None:
    """Confirm the ambiguous first glyph on the guide, without guessing a season from a suffix."""
    if normalized_text(hit.text) not in {"默环线", "绒默环线", "纸默环线"}:
        return hit
    if abs(hit.x * 1920 - 301) > 5 or not 250 <= hit.y * 1080 <= 470:
        return None
    import cv2

    x, y, w, h = pixel_roi(GUIDE_CARDS, frame.width, frame.height)
    crop = frame.pixels[y : y + h, x : x + w, :3]
    scaled = cv2.resize(crop, (445, 310), interpolation=cv2.INTER_CUBIC)
    # The right half of 缄 has four horizontal strokes separated by dark
    # gaps and a small enclosed 口. Neither an empty margin nor 绒 suffices.
    top = round(hit.y * 1080) - 246
    glyph = cv2.cvtColor(scaled[top : top + 32, 42:71], cv2.COLOR_BGR2GRAY)
    stripe = glyph[:, 16:20].mean(axis=1)
    if (
        min(stripe[[8, 12, 16, 22]]) - max(stripe[[10, 14]]) >= 55
        and min(stripe[16], stripe[22]) - stripe[19] >= 25
        and min(glyph[9:18, 13:15].mean(), glyph[9:18, 21:23].mean()) > 105
    ):
        return replace(hit, text="缄默环线")
    return None


def route_label(frame: GameFrame, hit: TextHit) -> str | None:
    """Validate the missing 缄 on dark map tiles and light preparation tickets."""
    import cv2

    raw = normalized_text(hit.text)
    if raw not in {"默环线", "绒默环线", "纸默环线"}:
        match = ROUTE_RE.fullmatch(raw)
        return match[0] if match else None
    if frame is None or hit.score < 0.78:
        return None
    x, y = round(hit.x * 1920), round(hit.y * 1080)
    image = reference_pixels(frame)
    if abs(x - 121) <= 6 and 185 < y < 604:
        # Four bright horizontal strokes and two dark interstices on the rail.
        stripe = cv2.cvtColor(image[y - 16 : y + 16, 89:93], cv2.COLOR_BGR2GRAY).mean(axis=1)
        for offset in range(-2, 3):
            bars = [stripe[i + offset] for i in (9, 13, 16, 21)]
            gaps = [stripe[i + offset] for i in (11, 15, 25)]
            if min(bars) - max(gaps) > 62:
                return "缄默环线"
    elif abs(x - 267) <= 6 and 165 < y < 190:
        stripe = cv2.cvtColor(image[y - 23 : y + 18, 222:227], cv2.COLOR_BGR2GRAY).mean(axis=1)
        for offset in range(-2, 3):
            bars = [stripe[i + offset] for i in (14, 19, 24, 30)]
            gaps = [stripe[i + offset] for i in (16, 21, 34)]
            if min(gaps) - max(bars) > 68:
                return "缄默环线"
    return None


def station_number(text: str) -> int | None:
    text = normalized_text(text)
    match = STATION_RE.search(text)
    if match:
        return int(match[1])
    if text.startswith(("始发站", "01始发站")):
        return 1
    for number, glyph in enumerate(
        ("一", "二", "三", "四", "五", "六", "七", "八", "九", "十", "十一", "十二"), 1
    ):
        if f"第{glyph}站" in text:
            return number
    return None


def ticket_total(text: str) -> tuple[int, int] | None:
    text = normalized_text(text)
    if text.count("/") != 1:
        return None
    hits = re.findall(r"(?<![\d.])(\d{1,2})/(30|36)(?![\d.])", text)
    if len(hits) == 1:
        done, total = map(int, hits[0])
        if 0 <= done <= total:
            return done, total
    return None


def route_period(name: str, text: str, now: float | None = None) -> tuple[str, int | None]:
    """Derive a stable date and a conservative deadline, never a moving season key."""
    if name == "节理环线":
        return name, None
    if not ROUTE_RE.fullmatch(name):
        raise TaskError("trackless_identity", "限时路线名称未读清")
    now = datetime.fromtimestamp(now if now is not None else time.time(), ZONE)
    raw = re.sub(r"(?:当前站序|印鉴收集)\d+/\d+", "", normalized_text(text))
    # The clock icon immediately before a two-digit day count can read as 0.
    raw = re.sub(r"^0(?=\d{2}天)", "", raw)
    dates = re.findall(
        r"(?:(20\d{2})[年./-])?(\d{1,2})[月./-](\d{1,2})日?(?:(\d{2}):(\d{2}))?", raw
    )
    if dates:
        year, month, day, hour, minute = dates[-1]
        try:
            expiry = datetime(
                int(year or now.year),
                int(month),
                int(day),
                int(hour or 0),
                int(minute or 0),
                tzinfo=ZONE,
            )
            if not year and expiry < now and now.month == 12 and expiry.month == 1:
                expiry = expiry.replace(year=now.year + 1)
            if now < expiry <= now + timedelta(days=60):
                return f"{name}@{expiry:%Y%m%d}", int(expiry.timestamp())
        except ValueError:
            pass
    # The guide reports whole days and hours, e.g. 12天9小时. At a given
    # instant the expiry can be anywhere in that one-hour interval. Only use
    # a date if the entire interval is on one day. Never round the deadline up.
    for pattern, unit, limit in (
        (r"(?<!\d)(\d{1,2})天(\d{1,2})小时", 3600, 24),
        (r"(?<!\d)(\d{1,2})小时(\d{1,2})分(?:钟)?", 60, 60),
        (r"(?<!\d)(\d{1,2})分(\d{1,2})秒", 1, 60),
    ):
        matches = re.findall(pattern, raw)
        if not matches:
            continue
        count, rest = map(int, matches[0])
        seconds = (count * limit + rest) * unit
        lower = now + timedelta(seconds=seconds)
        upper = lower + timedelta(seconds=unit)
        if (
            len(matches) == 1
            and rest < limit
            and 0 < seconds <= 60 * 86400
            and lower.date() == upper.date()
        ):
            return f"{name}@{lower:%Y%m%d}", int(lower.timestamp())
        break
    # A partial countdown still identifies the timed route. Do not cache it across seasons.
    return name, None


@dataclass(frozen=True)
class Ticket:
    number: int
    stars: int
    x: float
    y: float


@dataclass(frozen=True)
class Row:
    lane: Lane
    y: float
    supply_slot: str = "unknown"
    terminal: bool = False

    @property
    def supply_x(self) -> float:
        return (1484 if self.terminal else 1616) / 1920


def reference_pixels(frame):
    import cv2

    if not frame.width or abs(frame.height / frame.width - 9 / 16) > 0.008:
        raise TaskError("trackless_geometry", "轨外之境需要完整的 16:9 游戏画面")
    if frame.width == 1920 and frame.height == 1080:
        return frame.pixels
    return cv2.resize(frame.pixels, (1920, 1080), interpolation=cv2.INTER_AREA)


def read_star_row(image, y: int) -> int | None:
    """Three independent marks, with a dead band for clipped or low-quality patches."""
    # The scrolling ticket rail fades to black at y=886. A fifth, clipped
    # number at y=885 has no visible marks and must never count as zero.
    if y < 264 or y > 869:
        return None
    return _marks(image, (1647, 1703, 1759), y)


def _marks(image, xs, y):
    import cv2
    import numpy as np

    lights = []
    for x in xs:
        patch = image[y - 16 : y + 16, x - 16 : x + 16]
        gold = cv2.inRange(cv2.cvtColor(patch, cv2.COLOR_BGR2HSV), (11, 96, 142), (42, 255, 255))
        fill = float(np.mean(gold > 0))
        if 0.07 < fill < 0.16 or fill > 0.86:
            return None
        if fill <= 0.07 and np.ptp(patch.astype("float32").mean(axis=2)) < 15:
            return None
        lights.append(fill >= 0.16)
    return sum(lights) if lights == sorted(lights, reverse=True) else None


def visible_tickets(image, hits: list[TextHit], route: Route) -> dict[int, Ticket]:
    found = {}
    for hit in hits:
        if hit.score < 0.82 or not inside(hit, TICKETS) or not 0.849 < hit.x < 0.916:
            continue
        text = normalized_text(hit.text)
        if not re.fullmatch(r"0?[1-9]|1[0-2]", text):
            continue
        number = int(text)
        if number > STATIONS[route]:
            continue
        top = round((hit.y - hit.height / 2) * 1080)
        stars = read_star_row(image, top + 96)
        if stars is None:
            continue
        if number in found:
            raise TaskError("trackless_tickets", "站号重复，未选择站点")
        found[number] = Ticket(number, stars, hit.x, (top + 59) / 1080)
    rows = sorted(found.values(), key=lambda item: item.y)
    if any(a.number >= b.number or b.y - a.y < 0.09 for a, b in zip(rows, rows[1:])):
        raise TaskError("trackless_tickets", "票号与行序不一致")
    return found


def ticket_thumb(image):
    """The ticket rail ignores wheel events on some cloud clients."""
    import numpy as np

    strip = image[254:902, 1846:1854, :3]
    rows = np.flatnonzero((strip.min(axis=2) > 145).sum(axis=1) >= 4)
    if not 165 <= len(rows) <= 315 or rows[-1] - rows[0] > len(rows) + 4:
        return None
    return (rows[0] + rows[-1]) / 2 + 254


def choose_station(
    tickets: dict[int, Ticket], route: Route, requested: int | None
) -> Ticket | None:
    """A gap is unknown. In particular, total // 3 cannot prove a full prefix."""
    for number in [requested] if requested else range(1, STATIONS[route] + 1):
        if number not in tickets:
            raise TaskError("trackless_tickets", f"第 {number} 站印鉴未读清")
        if tickets[number].stars < 3 or requested:
            return tickets[number]
    return None


def _empty_slots(image) -> list[float]:
    """An isolated plus identifies an empty supply slot, not a party member."""
    import cv2

    strip = image[204:955, 1510:1710, :3]
    light = cv2.inRange(strip, (143, 143, 143), (255, 255, 255))
    contours, _ = cv2.findContours(light, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    centers = []
    for contour in contours:
        x, y, w, h = cv2.boundingRect(contour)
        if not (34 <= w <= 82 and 0.93 < w / h < 1.07 and 78 < x + w / 2 < 132):
            continue
        # 暴击率 contains a white four-point star. Empty slots are neutral
        # grey around the plus, unlike the saturated icon behind that star.
        cy, cx = y + h // 2, x + w // 2
        patch = strip[max(0, cy - 40) : cy + 40, cx - 40 : cx + 40]
        if (cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)[:, :, 1] > 85).mean() > 0.25:
            continue
        mask = light[y : y + h, x : x + w] > 0
        if not 0.11 < mask.mean() < 0.46:
            continue
        if (
            mask[:, w // 2 - 1 : w // 2 + 2].mean() > 0.8
            and mask[h // 2 - 1 : h // 2 + 2, :].mean() > 0.8
        ):
            centers.append((y + h / 2 + 204) / 1080)
    centers.sort()
    return centers


def formation_rows(image, hits=()) -> list[Row]:
    """Use labels and weaknesses even when an equipped item hides the plus."""
    import numpy as np

    centers = _empty_slots(image)
    labels = sorted(
        (hit.y, lane)
        for hit in hits
        for lane, label in LANE_LABELS.items()
        if 0.34 < hit.x < 0.55
        and 0.19 < hit.y < 0.87
        and hit.score >= 0.82
        and label in normalized_text(hit.text)
    )
    weaknesses = sorted(
        (hit.y, hit.x)
        for hit in hits
        if 0.35 < hit.x < 0.52 and hit.score >= 0.82 and normalized_text(hit.text) == "怪物弱点"
    )
    if weaknesses:
        terminal = all(x > 0.44 for _, x in weaknesses)
        layout = tuple(lane for _, lane in labels) or ("up",)
        if (
            layout not in LAYOUTS
            or len(weaknesses) != len(layout)
            or any((x > 0.44) != terminal for _, x in weaknesses)
            or any(
                abs((y - top) * 1080 - (0 if terminal else 59)) > 10
                for (top, _), (y, _) in zip(labels, weaknesses)
            )
        ):
            return []
        ys = [y + (109 if terminal else 15) / 1080 for y, _ in weaknesses]
        if (
            any(not 0.24 < y < 0.86 for y in ys)
            or any(not 0.113 < b - a < 0.24 for a, b in zip(ys, ys[1:]))
            or any(min(abs(c - y) for y in ys) > 0.01 for c in centers)
        ):
            return []
        rows = []
        for lane, y in zip(layout, ys):
            marker = next((c for c in centers if abs(c - y) < 0.01), None)
            x, py = 1484 if terminal else 1616, round(y * 1080)
            slot = image[py - 40 : py + 40, x - 40 : x + 40, :3]
            occupied = np.std(slot.mean(axis=2)) > 18 and np.quantile(slot, 0.93) > 140
            state = "empty" if marker else "occupied" if occupied else "unknown"
            rows.append(Row(lane, marker or y, state, terminal))
        return rows
    if not 1 <= len(centers) <= 3 or any(
        not 0.113 < b - a < 0.24 for a, b in zip(centers, centers[1:])
    ):
        return []
    layout = LAYOUTS[len(centers) - 1]
    if labels and tuple(lane for _, lane in labels) != layout:
        return []
    # A missing lower / upper marker must not silently turn a multi-row team into a solo.
    if len(centers) == 1 and not labels:
        if abs(centers[0] - 0.575) > 0.032 or np.quantile(image[743:839, 760:1450], 0.95) > 100:
            return []
    if len(centers) == 2 and not labels and abs(centers[0] - 0.575) > 0.04:
        return []
    return [Row(lane, y, "empty") for lane, y in zip(layout, centers)]


def focused_terminal_lane(image, rows: list[Row]) -> Lane | None:
    """The active strip turns silver. Pink outlines indicate mouse hover only."""
    selected = []
    for row in rows:
        if not row.terminal:
            return None
        y = round(row.y * 1080)
        if not 110 < y < 980:
            return None
        # Clear space between the ticket edge, resonance icon and portraits.
        if all(image[y - 45 : y + 45, x - 3 : x + 3, :3].mean() > 148 for x in (677, 838)):
            selected.append(row.lane)
    return selected[0] if len(selected) == 1 else None


def lane_info(row: Row, hits: list[TextHit], image=None) -> LaneInfo:
    center = row.y - (109 / 1080 if row.terminal else 0)
    neighborhood = [
        normalized_text(h.text)
        for h in hits
        if 0.29 < h.x < 0.94 and abs(h.y - center) < 0.077 and h.score >= 0.82
    ]
    traits = []
    weaknesses = []
    record = None
    for hit in hits:
        if hit.score < 0.85:
            continue
        if (
            row.terminal
            and abs(hit.x * 1920 - 740) < 45
            and abs((hit.y - row.y) * 1080 - 43) < 12
            or not row.terminal
            and abs(hit.x * 1920 - 344) < 45
            and abs(hit.y * 1080 - 583) < 12
        ):
            if re.fullmatch(r"[\u4e00-\u9fff]{2,12}", name := normalized_text(hit.text)):
                traits.append(name)
    if image is not None and "怪物弱点" in neighborhood:
        weaknesses.extend(weakness_icons(image, row))
    for line in neighborhood:
        if match := re.search(r"(?:异境共鸣|关卡加成)[:：]?(.{1,48})", line):
            traits.append(match[1])
        if "弱点" in line:
            weaknesses.extend(e for e in "光灵咒暗魂相" if e in line)
        if match := re.fullmatch(r"通关用时(\d{1,2}):{1,2}([0-5]\d)", line):
            record = int(match[1]) * 60 + int(match[2])
    return LaneInfo(
        supply_slot=row.supply_slot,
        weaknesses=list(dict.fromkeys(weaknesses)),
        resonance=traits,
        boss=any("首领" in line for line in neighborhood),
        record_seconds=record,
    )


def weakness_icons(image, row: Row) -> list[str]:
    """Classify just the tinted centers of the reference-width weakness icons."""
    import cv2
    import numpy as np

    y = round(row.y * 1080) + (-109 if row.terminal else 30)
    first = 977 if row.terminal else 743
    result = []
    for x in range(first, first + (144 if row.terminal else 96), 48):
        h, s, v = cv2.split(
            cv2.cvtColor(image[y - 15 : y + 15, x - 15 : x + 15, :3], cv2.COLOR_BGR2HSV)
        )
        if np.count_nonzero(v > 150) < 58 or np.ptp(v) < 70:
            continue
        colors = {
            "灵": (h >= 68) & (h < 93) & (s > 65),
            "咒": ((h > 165) | (h < 5)) & (s > 86),
            "暗": (h >= 114) & (h < 146) & (s > 39),
            "魂": (h >= 94) & (h < 111) & (s > 65),
            "相": (h >= 19) & (h < 35) & (s > 82),
            "光": (s < 57) & (v > 165),
        }
        votes = sorted((int((mask & (v > 110)).sum()), name) for name, mask in colors.items())
        if votes[-1][0] >= 55 and votes[-1][0] - votes[-2][0] > 24:
            result.append(votes[-1][1])
    return result


def supply_items(hits: list[TextHit]) -> list[SupplyItem]:
    """Only report cards with both a known name and an unambiguous status on that row."""
    cards = []
    for hit in hits:
        name = normalized_text(hit.text)
        if hit.score < 0.86 or name not in SUPPLY_IDS:
            continue
        nearby = [
            normalized_text(h.text)
            for h in hits
            if h.score >= 0.84 and abs(h.y - hit.y) < 0.047 and abs(h.x - hit.x) < 0.16
        ]
        if any(text in SUPPLY_IDS and text != name for text in nearby):
            continue
        owners = [
            lane
            for lane, label in LANE_LABELS.items()
            if any(re.fullmatch(rf"{label}线?(?:已)?装备中?", text) for text in nearby)
        ]
        if not owners and any("装备" in text and "未装备" not in text for text in nearby):
            continue
        kinds = [kind for kind in ("特异激活", "常态增益", "被动加持") if kind in nearby]
        prices = [
            int(m[1]) for t in nearby if (m := re.fullmatch(r"幽翎羽[×x:]?([1-9]\d{0,3})", t))
        ]
        owned = bool(owners or "已拥有" in nearby)
        if len(owners) > 1 or len(kinds) != 1 or len(prices) > 1 or owned == bool(prices):
            continue
        cards.append(
            SupplyItem(
                name=name,
                owned=owned,
                equipped=owners[0] if owners else None,
                kind=kinds[0],
                locked=any(text in {"已锁定", "未解锁", "不可用"} for text in nearby),
                price=prices[0] if prices else None,
                currency="幽翎羽" if prices else None,
            )
        )
    return cards


@dataclass
class Scan:
    frame: GameFrame
    hits: list[TextHit]

    def text(self, region=FULL):
        return "".join(normalized_text(hit.text) for hit in self.hits if inside(hit, region))

    def one(self, label: str, region=FULL, *, contains=False) -> TextHit | None:
        matches = [
            h
            for h in self.hits
            if inside(h, region)
            and (label in normalized_text(h.text) if contains else label == normalized_text(h.text))
        ]
        return matches[0] if len(matches) == 1 else None

    def guard(self):
        if self.frame.stale:
            raise TaskError("trackless_stale", "画面已过期，未发送输入")
        # A real F1 activity card reads “累计消耗180点本性像素”. Ignore
        # ONLY that family of task descriptions in its row on the activity page.
        activity = self.one("探索指南", GUIDE) and self.one("活跃度", (0.13, 0.2, 0.19, 0.1))
        text = "".join(
            normalized_text(h.text)
            for h in self.hits
            if inside(h, CENTER)
            # A failed swap can briefly show this non-interactive arena toast.
            and not (
                0.20 < h.y < 0.28
                and re.fullmatch(
                    r"(?:由于挑战限制)?[目自]?前?无法使用复活道具", normalized_text(h.text)
                )
            )
            and not (
                activity
                and 0.58 < h.y < 0.64
                and re.fullmatch(r"累计消耗\d+点(?:本性像素|都市活力)", normalized_text(h.text))
            )
        )
        if any(
            token in text
            for token in (
                "确认记录",
                "覆盖",
                "替换成绩",
                "挑战成绩",
                "是否",
                "支付",
                "消耗",
                "确定要",
                "取消",
                "复活",
                "购买",
                "温馨提示",
                "网络异常",
                "重新连接",
            )
        ):
            raise TaskError("trackless_dialog", "画面有待核实的弹窗或成绩确认，已停在原页")
        if any(
            re.fullmatch(r"(?:确认|确定|知道了|继续|我知道了)(?:\(\d+\))?", normalized_text(h.text))
            for h in self.hits
            if inside(h, CENTER)
        ):
            raise TaskError("trackless_dialog", "未识别的确认框，未点击或返回")

    def evidence_id(self) -> int:
        return (
            self.frame.video_frames
            if self.frame.video_frames is not None
            else int(self.frame.captured_at * 1e6)
        )


@dataclass(frozen=True)
class RecordPrompt:
    route: str
    station: int
    original: int | None
    result: int | None
    cancel: tuple[float, float]
    confirm: tuple[float, float] | None
    lane: Lane | None = None
    original_seconds: int | None = None
    result_seconds: int | None = None


def terminal_grade(seconds: int) -> int:
    """Each of the independently timed final lanes starts with 05:00."""
    return 1 + int(300 - seconds > 90) + int(300 - seconds > 150)


def _terminal_record(screen: Scan):
    lanes = [
        key
        for key, label in LANE_LABELS.items()
        if screen.one(label + "线", (0.112, 0.398, 0.088, 0.07))
        and screen.one(label + "线", (0.61, 0.398, 0.088, 0.07))
    ]
    if len(lanes) != 1:
        return None
    times = []
    for label, x in (("原", 0.225), ("新", 0.725)):
        text = screen.text((x, 0.398, 0.116, 0.07))
        match = re.fullmatch(rf"{label}[纪记]录(0[0-4]):([0-5]\d)", text)
        if not match:
            return None
        times.append(int(match[1]) * 60 + int(match[2]))
    return lanes[0], *times


def _comparison_route(frame: GameFrame, route: str) -> str | None:
    """Check the first amber glyph when OCR drops 缄 in the comparison question."""
    if route not in {"默环线", "绒默环线", "纸默环线"}:
        return route if ROUTE_RE.fullmatch(route) else None
    import cv2
    import numpy as np

    line = reference_pixels(frame)[228:260, 826:900, :3]
    amber = cv2.inRange(cv2.cvtColor(line, cv2.COLOR_BGR2HSV), (4, 147, 143), (22, 255, 255))
    columns = np.flatnonzero((amber > 0).sum(axis=0) >= 8)
    if not columns.size:
        return None
    # Two-digit station numbers shift the whole question left. Locate the
    # first colored stroke before checking the four bars and enclosed 口.
    x = int(columns[0])
    if not 16 <= x <= 34:
        return None
    for dx in (-1, 0, 1):
        stripe = line[:, x + dx + 12 : x + dx + 16, 2].mean(axis=1)
        for offset in (-1, 0, 1):
            bars = stripe[np.array([8, 13, 18, 24]) + offset]
            gaps = stripe[np.array([11, 15]) + offset]
            if (
                min(bars) - max(gaps) >= 55
                and min(bars[2:]) - stripe[21 + offset] >= 22
                and (amber[5:28, x : x + 23] > 0).mean() > 0.5
            ):
                return "缄默环线"
    return None


def record_prompt(screen: Scan) -> RecordPrompt | None:
    """Recognize this specific side-by-side comparison. This never presses either button."""
    if not screen.one("确认记录", (0.42, 0.09, 0.16, 0.07)):
        return None
    request = screen.one("是否覆盖", (0.26, 0.19, 0.48, 0.08), contains=True)
    if not request or request.score < 0.92:
        return None
    match = re.fullmatch(
        r"是否覆盖([\u4e00-\u9fff]{1,6}环线)第0?([1-9]|1[0-2])站的挑战成绩",
        normalized_text(request.text),
    )
    cancel = screen.one("取消", (0.36, 0.764, 0.11, 0.065))
    confirm = screen.one("确认", (0.53, 0.764, 0.11, 0.065))
    if not match or not cancel or not confirm or min(cancel.score, confirm.score) < 0.92:
        return None
    if any(
        any(
            s in normalized_text(h.text)
            for s in ("重置", "购买", "消耗", "支付", "兑换", "领取", "连接", "复活")
        )
        for h in screen.hits
    ):
        return None
    image = reference_pixels(screen.frame)
    times = _terminal_record(screen)
    ordinary = bool(
        re.fullmatch(r"原[纪记]录", screen.text((0.269, 0.33, 0.068, 0.055)))
        and re.fullmatch(r"新[纪记]录", screen.text((0.769, 0.33, 0.065, 0.055)))
    )
    if bool(times) == ordinary:
        return None
    y = 467 if times else 387
    old = _marks(image, (676, 730, 783), y)
    new = _marks(image, (1639, 1694, 1748), y)
    route = _comparison_route(screen.frame, match[1])
    if old is None or new is None or not route:
        return None
    if times and (terminal_grade(times[1]), terminal_grade(times[2])) != (old, new):
        return None
    return RecordPrompt(
        route, int(match[2]), old, new, (cancel.x, cancel.y), (confirm.x, confirm.y), *(times or ())
    )


def comparison_dialog(screen: Scan) -> RecordPrompt | None:
    """An unreadable comparison still has a safe exit at its own cancel button."""
    if prompt := record_prompt(screen):
        return prompt
    question = screen.text((0.26, 0.19, 0.48, 0.08))
    if not (
        screen.one("确认记录", (0.42, 0.09, 0.16, 0.07))
        or ("是否覆盖" in question and "挑战成绩" in question)
    ):
        return None
    cancel = screen.one("取消", (0.36, 0.764, 0.11, 0.065))
    if not cancel or any(word in question for word in ("重置", "兑换", "支付", "购买", "领取")):
        return None
    return RecordPrompt("", 0, None, None, (cancel.x, cancel.y), None)


async def scan(game, *, result=False, retries=2) -> Scan:
    if getattr(game.ctx, "cancel_requested", None) and game.ctx.cancel_requested():
        raise TaskError("trackless_cancelled", "收到停止信号")
    frame = await game.frame(fresh=True)
    if frame.stale:
        raise TaskError("trackless_stale", "未取得新画面")
    hits = await game.texts(FULL)
    await stop_if_account_in_use(game, hits)
    screen = Scan(frame, [h for h in hits if h.score >= 0.78])
    if result and comparison_dialog(screen):
        return screen
    try:
        screen.guard()
    except TaskError as exc:
        # While the record panel slides in, the title can precede its
        # buttons by a frame or two. Do not feed any input through the fade.
        if not result or not retries or exc.code != "trackless_dialog":
            raise
        await asyncio.sleep(0.24)
        return await scan(game, result=True, retries=retries - 1)
    if (
        screen.one("探索指南", GUIDE)
        and screen.one("轨外之境", RAIL_TAB)
        and any("当前站序" in normalized_text(hit.text) for hit in screen.hits)
    ):
        # Full-frame OCR drops the first glyph of 缄默环线. Re-read both
        # route labels, station ordinals and countdown together on this frame.
        cards = await game.texts(GUIDE_CARDS)
        screen.hits = [h for h in screen.hits if not inside(h, GUIDE_CARDS)]
        screen.hits.extend(
            label for hit in cards if hit.score >= 0.78 and (label := guide_label(frame, hit))
        )
        screen.guard()
    if screen.one("养成指南", (0.77, 0.02, 0.14, 0.08)) and screen.one(
        "角色列表", (0.17, 0.78, 0.13, 0.1)
    ):
        # A tight nameplate crop resolves rare glyphs such as 曳. Do not
        # replace names by a guessed alias or lower the acceptance threshold.
        names = [h for h in await game.texts(PROFILE_NAME) if h.score >= 0.9]
        if len(names) == 1:
            screen.hits = [h for h in screen.hits if not inside(h, PROFILE_NAME)]
            screen.hits.extend(names)
    return screen
