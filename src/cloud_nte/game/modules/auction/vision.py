"""Read-only screen classification from one VisualGame capture.

Full-frame labels are candidates for observation, never calibrated click targets.
Numbers must belong to a label or a uniquely identified panel and value box.
"""

import math
import re
import unicodedata
from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal

from cloud_nte.game.common.parsing import integer_amount
from cloud_nte.game.common.visual import TextHit, normalized_text, pixel_roi
from cloud_nte.game.modules.auction.config import FIELDS, HALLS, MAX_AMOUNT
from cloud_nte.game.modules.daily.pearls import ASSETS, INCOME_TITLE, TITLE

SETTLEMENT = re.compile(
    r"结算|竞拍结束|实际价值|出售价值|奖励金获取|成交价|流拍|跳过动画|退出\(\d+[s秒]\)"
)
BLOCKED = re.compile(
    r"断开连接|连接中断|网络断开|网络异常|重新连接|正在重连|已断线|确认购买|确认兑换|确认出售|确认放弃"
)
ROUND = re.compile(r"第([1-6一二三四五六])(?:回合|轮)")
TIMER = re.compile(r"(?:倒计时|剩余时间):?([0-9]{1,3})(?:s|秒)")
MIN_SCORE = 0.85
MONEY_SCORE = 0.88
# In the fixed bottom navigation the game font sometimes yields 入回 for 入口.
EXCHANGE_NAV = {"兑换入口", "兑换入回"}
WAREHOUSE_LABELS = (
    ((0.04, 0.02, 0.12, 0.075), "藏品仓库"),
    ((0.65, 0.02, 0.10, 0.08), "我的资产"),
    ((0.72, 0.15, 0.09, 0.08), "仓库价值"),
    ((0.06, 0.84, 0.10, 0.08), "展柜价值"),
    ((0.46, 0.16, 0.10, 0.09), "领取收益"),
    ((0.91, 0.89, 0.06, 0.06), "出售"),
)
WAREHOUSE_ASSETS = (0.797, 0.026, 0.118, 0.075)


@dataclass(frozen=True)
class HistoryRow:
    record_time: str
    venue: str
    outcome: str
    actual_value: int | None = None
    highest_bid: int | None = None
    reported_income: int | None = None


@dataclass(frozen=True)
class Screen:
    phase: str
    reason: str
    round_no: int | None = None
    estimate: int | None = None
    balance: int | None = None
    entered: int | None = None
    seconds: int | None = None
    venue: str | None = None
    field: str | None = None
    assets: int | None = None
    quoted_fee: int | None = None
    lot: str | None = None
    sale_price: int | None = None
    actual_value: int | None = None
    reward: int | None = None
    displayed_bid: int | None = None
    rank: int | None = None
    seat_no: int | None = None
    records: tuple[HistoryRow, ...] | None = None


def same_turn(view: Screen, board: Screen) -> bool:
    return (
        view.phase == "bidding"
        and (view.seat_no, view.assets, view.round_no, view.field, view.lot)
        == (board.seat_no, board.assets, board.round_no, board.field, board.lot)
        and view.seconds is not None
        and 0 < view.seconds <= board.seconds
    )


def amount(text: str, *, exact_digits=False) -> int | None:
    """Accept exact integers only. Never silently join digits or guess a lost unit."""
    raw = unicodedata.normalize("NFKC", text).strip()
    if re.fullmatch(r"(?:0|[1-9][0-9]{0,8}|[1-9][0-9]{0,2}(?:,[0-9]{3}){1,2})", raw):
        return integer_amount(raw)
    if not exact_digits and re.fullmatch(r"(?:0|[1-9][0-9]{0,4})(?:\.[0-9]{1,4})?万", raw):
        value = int(Decimal(raw[:-1]) * 10_000)
        return value if value <= MAX_AMOUNT else None
    return None


def reliable(hit: TextHit, *, minimum=MIN_SCORE) -> bool:
    return (
        minimum <= hit.score <= 1
        and 0 < hit.width < 1
        and 0 < hit.height < 1
        and hit.width / 2 < hit.x < 1 - hit.width / 2
        and hit.height / 2 < hit.y < 1 - hit.height / 2
    )


def labelled_amount(hits: list[TextHit], label: str) -> int | None:
    labels = [hit for hit in hits if normalized_text(hit.text).startswith(label)]
    if len(labels) != 1 or not reliable(labels[0]):
        return None
    anchor = labels[0]
    suffix = unicodedata.normalize("NFKC", anchor.text).strip().removeprefix(label)
    suffix = suffix.strip().removeprefix(":").strip()
    right = anchor.x + anchor.width / 2
    neighbours = [
        hit
        for hit in hits
        if hit is not anchor
        and abs(hit.y - anchor.y) <= min(hit.height, anchor.height) * 0.4
        and 0 <= hit.x - hit.width / 2 - right <= anchor.width
        and re.search(r"[\d万]", hit.text)
    ]
    if suffix:
        if neighbours or anchor.score < MONEY_SCORE:
            return None
        return amount(suffix, exact_digits=label == "输入金额")
    if len(neighbours) != 1 or not reliable(neighbours[0], minimum=MONEY_SCORE):
        return None
    return amount(neighbours[0].text, exact_digits=label == "输入金额")


def _in(hit: TextHit, region: tuple) -> bool:
    x, y, w, h = region
    return x <= hit.x <= x + w and y <= hit.y <= y + h


def unique_hit(hits, region, pattern, *, minimum=MIN_SCORE):
    matches = [h for h in hits if _in(h, region) and re.fullmatch(pattern, normalized_text(h.text))]
    return matches[0] if len(matches) == 1 and reliable(matches[0], minimum=minimum) else None


def _number(hits, region):
    candidates = [h for h in hits if _in(h, region) and re.search(r"\d", h.text)]
    if len(candidates) == 1 and reliable(candidates[0], minimum=MONEY_SCORE):
        return amount(candidates[0].text, exact_digits=True)
    return None


def _history(hits):
    """Read complete visible rows only. Highest bid is never our own bid receipt."""
    incomplete = Screen("unknown", "竞拍记录缺列、错位或金额不完整")
    outcomes = sorted(
        [
            h
            for h in hits
            if _in(h, (0.38, 0.23, 0.15, 0.60))
            and normalized_text(h.text) in {"竞拍失败", "退出竞拍", "竞拍成功"}
        ],
        key=lambda h: h.y,
    )
    # A fifth row's headings can peek out under the bottom clipping mask.
    # Missing cells in any of the four fully visible rows still veto the read.
    if not outcomes or len(outcomes) != sum(
        normalized_text(h.text) == "最高出价" and h.y < 0.81 for h in hits
    ):
        return incomplete
    records = []
    for status in outcomes:
        y = status.y
        date = unique_hit(hits, (0.09, y - 0.033, 0.10, 0.035), r"\d{4}/\d{2}/\d{2}")
        clock = unique_hit(hits, (0.09, y + 0.004, 0.10, 0.035), r"\d{2}:\d{2}:\d{2}")
        venue = unique_hit(hits, (0.26, y - 0.03, 0.11, 0.06), "|".join(HALLS))
        if not (date and clock and venue and reliable(status)):
            return incomplete
        try:
            stamp = datetime.strptime(
                f"{normalized_text(date.text)} {normalized_text(clock.text)}", "%Y/%m/%d %H:%M:%S"
            ).isoformat(sep=" ")
        except ValueError:
            return incomplete
        if records and stamp >= records[-1].record_time:
            return incomplete
        outcome = normalized_text(status.text)
        values = []
        for x, label in ((0.63, "藏品总价值"), (0.748, "最高出价"), (0.857, "收益")):
            if not unique_hit(hits, (x - 0.05, y - 0.04, 0.10, 0.035), label):
                return incomplete
            cells = [h for h in hits if _in(h, (x - 0.05, y, 0.10, 0.037))]
            if outcome == "退出竞拍":
                if any(normalized_text(h.text) != "/" for h in cells):
                    return incomplete
                continue
            if len(cells) != 1 or not reliable(cells[0], minimum=MONEY_SCORE):
                return incomplete
            raw = unicodedata.normalize("NFKC", cells[0].text).strip()
            negative = label == "收益" and raw.startswith("-")
            value = amount(raw[1:] if negative else raw, exact_digits=True)
            if value is None:
                return incomplete
            values.append(-value if negative else value)
        records.append(HistoryRow(stamp, normalized_text(venue.text), outcome, *values))
    return Screen("history", "已核对可见竞拍记录，不自动入账或重试", records=tuple(records))


def _lobby(hits, words):
    if any("出价" in w or "回合" in w or ROUND.search(w) or "匹配中" in w for w in words):
        return None
    if not unique_hit(hits, INCOME_TITLE, "展览柜收益") or "我的资产" not in words:
        return None
    venue_hits = [h for h in hits if normalized_text(h.text).startswith("当前:")]
    if not venue_hits and not any(
        w in {"选择会场", "开始匹配"} or w in EXCHANGE_NAV for w in words
    ):
        if unique_hit(hits, TITLE, "即刻落槌") and any(
            w == "我的资产" and reliable(h) for h, w in zip(hits, words)
        ):
            return Screen("lobby", "已识别即刻落槌大厅，不自动匹配")
        return None
    if not (
        len(venue_hits) == 1
        and reliable(venue_hits[0])
        and _in(venue_hits[0], (0.65, 0.55, 0.12, 0.05))
        and unique_hit(hits, (0.55, 0.03, 0.08, 0.055), "我的资产")
        and unique_hit(hits, (0.87, 0.60, 0.09, 0.07), "选择会场")
        and unique_hit(hits, (0.76, 0.89, 0.21, 0.065), "开始匹配")
    ):
        return None
    # The stylized title scores about .84 on the CN lobby. Relax only this
    # non-interactive heading after confirming the other four spatial anchors.
    if not unique_hit(hits, TITLE, "即刻落槌", minimum=0.80):
        return None
    venue = normalized_text(venue_hits[0].text).removeprefix("当前:")
    assets = _number(hits, ASSETS)
    if venue in HALLS and assets is not None:
        return Screen(
            "lobby", f"已核对{venue}，大厅资产 {assets:,}，未匹配", venue=venue, assets=assets
        )
    return None


def _prompt(hits, pattern):
    """Require all four labels of the CN modal. Background labels can survive OCR."""
    body = unique_hit(hits, (0.40, 0.46, 0.20, 0.08), pattern, minimum=MONEY_SCORE)
    if (
        body
        and unique_hit(hits, (0.46, 0.31, 0.08, 0.07), "提示")
        and unique_hit(hits, (0.34, 0.63, 0.11, 0.06), "取消")
        and unique_hit(hits, (0.55, 0.63, 0.11, 0.06), "确认")
    ):
        return body
    return None


HIGH_BID = re.compile(r"检测到当前出价([0-9,]+)疑似异常过高,是否确认出价\?")


def modal_conflict(hits, fields, *, withdrawal=None):
    """Ignore background noise, never another action or a line inside the dialog."""
    return any(
        (h is not withdrawal and BLOCKED.search(h.text))
        or re.search(
            "断开|断线|重连|离线|异地登录|下线|连接失败|付费|时长|充值|支付",
            normalized_text(h.text),
        )
        or (
            not any(h is field for field in fields)
            and (
                _in(h, (0.28, 0.28, 0.44, 0.44))
                or re.search("确认|取消|购买|扣款|兑换|竞拍结束", h.text)
            )
        )
        for h in hits
    )


def _modal_fields(hits):
    return [
        unique_hit(hits, (0.46, 0.31, 0.08, 0.07), "提示"),
        unique_hit(hits, (0.40, 0.46, 0.20, 0.08), r".+", minimum=MONEY_SCORE),
        unique_hit(hits, (0.34, 0.63, 0.11, 0.06), "取消"),
        unique_hit(hits, (0.55, 0.63, 0.11, 0.06), "确认"),
    ]


def modal_only(hits, *, withdrawal=None):
    fields = _modal_fields(hits)
    return all(fields) and not modal_conflict(hits, fields, withdrawal=withdrawal)


def partial_admission(hits, fee):
    """The expected fee line can appear before the controls. Only wait here."""
    fields = _modal_fields(hits)
    body = fields[1]
    return (
        body is not None
        and normalized_text(body.text) == f"匹配成功后将扣除入场费{fee:,},是否继续?"
        and not modal_conflict(hits, fields)
    )


def same_admission(sample, fee, venue, assets):
    """Check the exact unpaid prompt, including any legible background evidence."""
    hits = sample.hits
    if not modal_only(hits) or not partial_admission(hits, fee):
        return False
    for hit in hits:
        word = normalized_text(hit.text)
        if _in(hit, ASSETS) and amount(word) not in (None, assets):
            return False
        if word.startswith("当前:") and word != f"当前:{venue}":
            return False
        if "扣除入场费" not in word and re.search(
            r"取消匹配|匹配进行中|匹配成功|匹配中|回合|出价|已扣|进入游戏", word
        ):
            return False
    return (sample.numbers or {}).get("hall") in (None, assets)


def high_bid_amount(hits):
    """Only the four foreground labels of the CN price warning. No other prompts."""
    if not modal_only(hits) or not (body := _prompt(hits, HIGH_BID)):
        return None
    match = HIGH_BID.fullmatch(unicodedata.normalize("NFKC", body.text).strip())
    return amount(match[1], exact_digits=True) if match else None


def _admission(hits):
    if body := _prompt(hits, r"匹配成功后将扣除入场费[0-9,]+,是否继续\?"):
        raw = unicodedata.normalize("NFKC", body.text).strip()
        fee = amount(
            raw.removeprefix("匹配成功后将扣除入场费").removesuffix(",是否继续?"), exact_digits=True
        )
        if fee is not None:
            return Screen("admission", f"匹配成功将扣除入场费 {fee:,}，尚未确认", quoted_fee=fee)
    return Screen("blocked", "入场费提示不完整，停止操作")


def _board_assets(hits):
    if unique_hit(hits, (0.73, 0.03, 0.08, 0.06), "我的资产"):
        return _number(hits, (0.85, 0.03, 0.14, 0.06))
    return None


def _final_card(hits):
    # The apparent value keeps increasing during the reveal, even though the
    # wallet already changed. Only the final card has the timed exit button.
    return bool(
        unique_hit(hits, (0.04, 0.12, 0.12, 0.08), "竞拍结束")
        and unique_hit(hits, (0.05, 0.42, 0.11, 0.055), "最终成交价")
        and unique_hit(hits, (0.24, 0.42, 0.11, 0.055), "实际价值")
        and unique_hit(hits, (0.85, 0.89, 0.12, 0.075), r"退出\(\d+[s秒]\)", minimum=0.90)
    )


def _reward(hits):
    line = [h for h in hits if _in(h, (0.36, 0.90, 0.28, 0.07))]
    if len(line) == 2:
        title, number = sorted(line, key=lambda h: h.x)
        duplicate = re.fullmatch(r"奖励金获取:([0-9])", normalized_text(title.text))
        if duplicate:
            # The label may include the first italic digit as well as the
            # complete neighbouring crop. Never accept that digit by itself.
            gap = number.x - number.width / 2 - title.x - title.width / 2
            raw = normalized_text(number.text)
            if (
                reliable(title)
                and reliable(number, minimum=MONEY_SCORE)
                and abs(number.y - title.y) < 0.01
                and -0.015 <= gap < 0
                and raw.startswith(duplicate[1])
                and re.fullmatch(r"[1-9][0-9]{0,2}(?:,[0-9]{3}){1,2}", raw)
            ):
                return amount(raw, exact_digits=True)
            return None
    reward = labelled_amount(line, "奖励金获取")
    # The italic reward may overlap its label by a few pixels on a 1920px frame.
    if reward is None and len(line) == 2:
        title, number = sorted(line, key=lambda h: h.x)
        if (
            reliable(title)
            and reliable(number, minimum=MONEY_SCORE)
            and normalized_text(title.text) == "奖励金获取:"
            and abs(number.y - title.y) < 0.01
            and -0.009 <= number.x - number.width / 2 - title.x - title.width / 2 <= 0.018
        ):
            reward = amount(number.text, exact_digits=True)
    return reward


def loss_wallet(pair, opening, *, for_history=False):
    """Verify a timed loss card. A missing dividend only permits a history check."""
    balances = []
    for sample in pair:
        hits = sample.hits
        if not _final_card(hits):
            return None
        assets = _board_assets(hits)
        reward = _reward(hits)
        if assets is None:
            return None
        if reward is None:
            if not for_history or assets <= opening:
                return None
        elif opening + reward != assets:
            return None
        # A loss can still show the passive sale-value label. A positive
        # dividend and all six unchecked filters distinguish it from a win.
        label = unique_hit(hits, (0.67, 0.78, 0.14, 0.07), "出售价值")
        if any("出售" in h.text and h is not label for h in hits):
            return None
        if label and (
            assets <= opening
            or sample.filters != (False,) * 6
            or any(
                _in(h, (0.766, 0.785, 0.122, 0.055)) and normalized_text(h.text) != "0"
                for h in hits
            )
        ):
            return None
        if (sample.numbers or {}).get("wallet", assets) != assets:
            return None
        balances.append(assets)
    return balances[0] if len(balances) == 2 and balances[0] == balances[1] else None


def _settlement(hits):
    pending = Screen("settlement", "发现结算或退出信号，禁止报价，不据此确认盈亏")
    if not _final_card(hits):
        return pending
    price = _number(hits, (0.048, 0.48, 0.15, 0.055))
    value = _number(hits, (0.24, 0.48, 0.15, 0.055))
    assets = _board_assets(hits)
    reward = _reward(hits)
    if not price or value is None or assets is None:
        return pending
    return Screen(
        "settlement",
        "已读到成交价和藏品价值，待回大厅核对资产",
        assets=assets,
        sale_price=price,
        actual_value=value,
        reward=reward,
    )


def highlighted_seat(frame) -> int | None:
    """Return the 1-based row of the unique orange nameplate, never a player name."""
    if frame.pixels is None or frame.width * 9 != frame.height * 16:
        return None
    rows = []
    for index in range(4):
        region = (0.082, 0.175 + index * 0.148, 0.086, 0.026)
        x, y, w, h = pixel_roi(region, frame.width, frame.height)
        strip = frame.pixels[y : y + h, x : x + w]
        if not strip.size:
            return None
        blue, green, red = (strip[:, :, channel] for channel in range(3))
        orange = ((red > 200) & (green > 60) & (green < 200) & (blue < 85)).mean()
        if orange >= 0.55:
            rows.append(index + 1)
        elif orange > 0.10:
            return None
    return rows[0] if len(rows) == 1 else None


def revealed_rivals(pair, seat_no):
    """Read only unveiled full integers, never prior-round thumbnails, names or K badges."""
    if seat_no is None or any(sample.seat_no != seat_no for sample in pair):
        return {}
    rivals = {}
    for number in range(1, 5):
        if number == seat_no:
            continue
        region = (0.10, 0.223 + (number - 1) * 0.148, 0.125, 0.05)
        left, right = (_number(sample.hits, region) for sample in pair)
        visual = [(s.numbers or {}).get(f"seat_{number}") for s in pair]
        if any(n is not None and v is not None and n != v for n, v in zip((left, right), visual)):
            continue
        # A withdrawn seat may be a single zero below the OCR detector's
        # text width. Require two matching isolated amber zero glyphs.
        if visual == [0, 0] and left in (None, 0) and right in (None, 0):
            if not any(
                _in(h, region) and normalized_text(h.text) != "0" for s in pair for h in s.hits
            ):
                left = right = 0
        if left is not None and left == right:
            rivals[str(number)] = left
    return rivals


def _revealed_bid(hits, seat_no):
    # A K abbreviation alone is lossy. Only expose the *displayed* amount if
    # the highlighted row agrees with the replacement of the bid button.
    if seat_no is None:
        return None
    total = _number(hits, (0.10, 0.223 + (seat_no - 1) * 0.148, 0.125, 0.05))
    return total if matching_badge(hits, total) else None


def matching_badge(hits, total):
    """Compare a badge with a known full amount, never derive one from it."""
    badge = unique_hit(
        hits, (0.85, 0.90, 0.12, 0.065), r"[0-9,]+(?:\.\d{1,3})?[KM]?", minimum=MONEY_SCORE
    )
    if total and badge:
        label = normalized_text(badge.text)
        if label.endswith(("K", "M")):
            scale = 1000 if label.endswith("K") else 1_000_000
            if re.fullmatch(r"\d+(?:\.\d{1,3})?", label[:-1]):
                # The small badge rounds to two decimals (e.g. 666.67K).
                # Trailing zeros disappear: 78,096 is shown as 78.1K.
                # Only ever return the full integer on the highlighted row.
                units = Decimal(label[:-1])
                hundredths = (total * 100 + scale // 2) // scale
                return units * scale == total or units * 100 == hundredths
        return total == amount(label, exact_digits=True)
    return False


def _dark_rank(hits, seat_no):
    # Only the dark hall replaces the full reveal with a ranking. Require
    # both our highlighted row and the original badge on the same board.
    if not seat_no or not unique_hit(hits, (0.44, 0.85, 0.13, 0.055), "天黑了"):
        return None
    rank = unique_hit(hits, (0.10, 0.223 + (seat_no - 1) * 0.148, 0.125, 0.05), r"第[1-4]名")
    badge = unique_hit(
        hits, (0.85, 0.90, 0.12, 0.065), r"\d+(?:\.\d{1,2})?[KM]?", minimum=MONEY_SCORE
    )
    if not rank or not badge:
        return None
    raw = normalized_text(badge.text)
    scale = {"K": 1000, "M": 1_000_000}.get(raw[-1], 1)
    value = Decimal(raw[:-1] if scale > 1 else raw) * scale
    if not (0 < value <= MAX_AMOUNT and value == int(value)):
        return None
    return int(normalized_text(rank.text)[1]), int(value)


def keypad_visible(hits):
    """A seat nickname can start with the same words as the keypad hint."""
    for hit in hits:
        word = normalized_text(hit.text)
        if word in {"清空", "确认出价", "上轮出价"} or word.startswith("请输入"):
            if not any(_in(hit, (0.06, 0.167 + i * 0.148, 0.15, 0.042)) for i in range(4)):
                return True
    return False


def _cn_board(hits, words, seat_no):
    """CN game panel. The keypad is an overlay, and can outlive its round."""
    heading = unique_hit(hits, (0.40, 0.14, 0.17, 0.06), r"竞拍第[1-6]回合")
    timer = unique_hit(hits, (0.465, 0.047, 0.08, 0.05), r"0[01]:[0-5][0-9]")
    if not (
        heading
        and timer
        # 小吱's third-round skill refers to the first round in its body.
        and sum(w.startswith("竞拍第") or ROUND.fullmatch(w) is not None for w in words) == 1
        and sum(":" in w and _in(h, (0.465, 0.047, 0.08, 0.05)) for h, w in zip(hits, words)) == 1
    ):
        return Screen("unknown", "未读到唯一的竞拍回合和分秒计时")
    number = int(normalized_text(heading.text)[3])
    minutes, rest = normalized_text(timer.text).split(":")
    seconds = int(minutes) * 60 + int(rest)
    # The server can expose all four bids while the clock reads 00:00.
    # This is a read-only receipt. A keypad or bid button is always expired.
    if not seconds and ("出价" in words or "确认出价" in words):
        return Screen("expired", "计时归零，禁止补交", round_no=number)
    assets = _board_assets(hits)
    region = [h for h in hits if _in(h, (0.77, 0.13, 0.20, 0.055))]
    estimate = labelled_amount(region, "当前估价")
    if estimate is None and len(region) == 2:
        title, value = sorted(region, key=lambda h: h.x)
        if (
            reliable(title)
            and reliable(value, minimum=MONEY_SCORE)
            and normalized_text(title.text) == "当前估价:"
            and abs(title.y - value.y) < 0.01
            and -0.012 <= value.x - value.width / 2 - title.x - title.width / 2 <= 0.02
        ):
            estimate = amount(value.text, exact_digits=True)
    if assets is None:
        return Screen("unknown", "竞拍资产缺失、错位或有歧义")
    if sum(w.startswith("当前估价") for w in words) != 1:
        estimate = None
    info = dict(round_no=number, seconds=seconds, assets=assets, estimate=estimate, seat_no=seat_no)
    # After timeout the old keypad and its confirm button can stay on top of
    # the next round. The original bottom-right bid button has disappeared.
    if not unique_hit(hits, (0.85, 0.90, 0.12, 0.065), "出价"):
        if "确认出价" not in words and "出价" not in words and (dark := _dark_rank(hits, seat_no)):
            return Screen(
                "ranked",
                "天黑了，已核对本方名次和金额标记",
                rank=dark[0],
                displayed_bid=dark[1],
                **info,
            )
        if (
            "确认出价" not in words
            and "出价" not in words
            and (bid := _revealed_bid(hits, seat_no))
        ):
            return Screen(
                "revealed", "橙色席位揭价与右下角金额一致，禁止重复报价", displayed_bid=bid, **info
            )
        if not seconds:
            return Screen("expired", "计时归零，禁止补交", round_no=number)
        return Screen("waiting", "右下角出价按钮不可见，不沿用输入框金额", **info)
    if keypad_visible(hits):
        if not (
            unique_hit(hits, (0.60, 0.56, 0.17, 0.045), "请输入你愿意出的价格")
            and unique_hit(hits, (0.47, 0.86, 0.08, 0.065), "清空")
            and unique_hit(hits, (0.62, 0.86, 0.14, 0.065), "确认出价")
        ):
            return Screen("unknown", "未完整核对竞价键盘")
        # Exclude the recommendation above and the K abbreviation below.
        box = (0.59, 0.695, 0.19, 0.05)
        hint = unique_hit(hits, box, r"可输入范围0~[0-9,]+", minimum=MONEY_SCORE)
        if (
            hint
            and normalized_text(hint.text) == f"可输入范围0~{assets:,}"
            and sum(_in(h, box) for h in hits) == 1
        ):
            return Screen("cleared", "数字键盘显示可输入范围，未填入报价", **info)
        entered = _number(hits, box)
        if not entered or entered > assets:
            return Screen("unknown", "输入金额缺失、越界或有歧义")
        return Screen("editing", "已读到输入框金额，未确认提交", entered=entered, **info)
    if estimate is None:
        return Screen("unknown", "估价缺失、错位或有歧义")
    if not (
        unique_hit(hits, (0.69, 0.90, 0.13, 0.065), "放弃")
        and unique_hit(hits, (0.15, 0.90, 0.12, 0.065), "仪器")
    ):
        return Screen("unknown", "未核对完整的竞拍操作栏")
    # Keep the literal condition. Punctuation cannot determine a quality bonus.
    field = unique_hit(hits, (0.44, 0.85, 0.13, 0.055), "|".join((*FIELDS, r"加倍!{1,3}")))
    lot = unique_hit(hits, (0.40, 0.91, 0.20, 0.055), r"[\u4e00-\u9fff]{2,10}(?:\(.+\))?")
    if not field or not lot:
        return Screen("unknown", "未确认拍品或场地条件")
    return Screen(
        "bidding",
        "已读到竞拍画面，尚未核实本方资格",
        field=normalized_text(field.text),
        lot=normalized_text(lot.text).split("(")[0],
        **info,
    )


def classify(hits: list[TextHit], *, seat_no=None) -> Screen:
    # Vetoes intentionally also look at low-confidence words. The result animation
    # can still show an estimate, assets and a countdown over the bidding board.
    words = [normalized_text(h.text) for h in hits]
    withdrawal = _prompt(hits, r"放弃后将无法出价并被视为放弃本局游戏,是否确认放弃\?")
    if withdrawal and modal_only(hits, withdrawal=withdrawal):
        return Screen("withdrawal", "已核对放弃本局提示，尚未确认")
    if any(BLOCKED.search(w) for w in words):
        return Screen("blocked", "检测到网络提示或消费、确认弹窗，停止操作")
    if value := high_bid_amount(hits):
        return Screen("bid_warning", "已识别高价提示，尚未确认", entered=value)
    # The 福利多多 introduction mentions settlement before the first round.
    # Match both banner anchors. Never weaken the settlement veto on a board.
    if (
        not any(
            re.search(r"退出|跳过动画|竞拍结束|实际价值|成交价|出售|断线|重连|出价|放弃", w)
            for w in words
        )
        and unique_hit(hits, (0.43, 0.42, 0.14, 0.06), "福利多多")
        and unique_hit(hits, (0.39, 0.50, 0.22, 0.08), r"本局结算时,奖励金的获取倍率提升至30%。?")
    ):
        return Screen("intro", "福利多多开场说明，等待首轮")
    if any(SETTLEMENT.search(w) for w in words):
        return _settlement(hits)
    if unique_hit(hits, (0.08, 0.86, 0.20, 0.06), "仅显示最近20条竞拍记录"):
        return _history(hits)
    if any(w in {"已放弃", "已淘汰", "已退出竞拍"} for w in words):
        return Screen("out", "出现弃权或淘汰提示，等待结算")
    if any(w in {"出价超时", "超时未出价"} for w in words):
        return Screen("timeout", "未确认本轮报价，等待竞价资格或结算")
    if "未出价" in words:
        return Screen("unknown", "仅有未出价提示，无法确认超时或本人资格")
    if any(w in {"已出价", "出价成功", "等待其他玩家出价"} for w in words):
        return Screen("locked", "已见提交或等待提示，禁止重复报价")
    good = [(h, w) for h, w in zip(hits, words) if reliable(h)]
    labels = [w for _, w in good]
    storage = unique_hit(
        hits,
        (0.46, 0.48, 0.08, 0.04),
        "当前仓库剩余空间少于200格,请及时清理以免自动出售新藏品。",
    )
    # A missed X leaves the stock toolbar visible. During a transition
    # the footer may outlive the title. Neither button alone identifies it.
    warehouse = "藏品仓库" in words and all(
        unique_hit(hits, *label) for label in WAREHOUSE_LABELS[:2]
    )
    toolbar = None
    if warehouse or ("出售" in words and unique_hit(hits, (0.84, 0.89, 0.065, 0.06), "一键整理")):
        toolbar = unique_hit(hits, *WAREHOUSE_LABELS[-1])
    if any(
        re.search(r"购买|补全|兑换|出售", w)
        and h is not storage
        and h is not toolbar
        and not (w in EXCHANGE_NAV and _in(h, (0.35, 0.935, 0.04, 0.035)))
        for h, w in zip(hits, words)
    ):
        return Screen("blocked", "存在额外交易控件，停止操作")
    if warehouse or toolbar:
        if (
            not warehouse
            or not toolbar
            or not any(unique_hit(hits, *label) for label in WAREHOUSE_LABELS[2:-1])
            or any(
                re.search("提示|确认|取消|获得物品|批量|上架|取下|锁定|开始匹配|入场费", w)
                for w in words
            )
            or EXCHANGE_NAV.intersection(words)
        ):
            return Screen("unknown", "仓库主页尚未稳定")
        return Screen("warehouse", "藏品仓库主页", assets=_number(hits, WAREHOUSE_ASSETS))
    if any("扣除入场费" in w for w in words):
        return _admission(hits)
    if any(re.search(r"取消匹配|匹配进行中|匹配成功|匹配中", w) for w in words):
        return Screen("matching", "正在匹配，禁止重复开局")
    # A paid match can continue server-side after the client returns to the title.
    if unique_hit(hits, (0.45, 0.83, 0.10, 0.06), "进入游戏"):
        return Screen("title", "游戏退回标题画面，请核对竞拍历史和余额")
    if (
        unique_hit(hits, TITLE, "我的信息")
        and unique_hit(hits, (0.60, 0.32, 0.11, 0.07), "个人信息")
        and unique_hit(hits, (0.60, 0.40, 0.11, 0.07), "总竞拍局数")
        and unique_hit(hits, (0.81, 0.84, 0.13, 0.075), "竞拍历史")
    ):
        return Screen("profile", "竞拍个人信息", assets=_number(hits, (0.86, 0.62, 0.12, 0.06)))
    if screen := _lobby(hits, words):
        if storage:
            return Screen("storage_notice", "仓库空位少于 200 格，仓满后游戏可能自动出售新藏品")
        return screen
    if EXCHANGE_NAV.intersection(words):
        return Screen("blocked", "未确认大厅，存在兑换入口，停止操作")
    if unique_hit(hits, (0.40, 0.82, 0.20, 0.06), "请选择一个拍卖场") and all(
        unique_hit(hits, (x - 0.05, 0.71, 0.10, 0.06), venue)
        for x, venue in zip((0.24, 0.50, 0.76), HALLS)
    ):
        return Screen("venues", "选择会场页，未确认选中或扣费")
    if any(w.startswith("竞拍第") for w in words):
        return _cn_board(
            hits, words, seat_no if type(seat_no) is int and 1 <= seat_no <= 4 else None
        )
    rounds = [w for w in words if "回合" in w or ROUND.search(w)]
    timers = [w for w in words if "倒计时" in w or "剩余时间" in w]
    if not (
        len(rounds) == 1
        and rounds[0] in labels
        and (rd := ROUND.fullmatch(rounds[0]))
        and len(timers) == 1
        and timers[0] in labels
        and (timer := TIMER.fullmatch(timers[0]))
    ):
        return Screen("unknown", "回合或竞价倒计时未可靠识别")
    number = int(rd[1].translate(str.maketrans("一二三四五六", "123456")))
    seconds = int(timer[1])
    if not seconds:
        return Screen("expired", "计时归零，尚未确认服务端结果，禁止补交", round_no=number)
    controls = [w for w in labels if w in {"确认出价", "出价"}]
    if len(controls) != 1 or "放弃" not in labels:
        return Screen("unknown", "未同时确认出价和放弃控件")
    estimate = labelled_amount(hits, "当前估价")
    if estimate is None:
        return Screen("unknown", "估价缺失、错位或有歧义")
    venues = [w for w in labels if w in HALLS]
    # The number of exclamation marks alone is not a quality indicator.
    fields = [w for w in labels if w in FIELDS]
    editing = any(w.startswith("输入金额") for w in words)
    return Screen(
        "editing" if editing else "bidding",
        "仅观察候选报价画面，未确认实机布局或竞价资格",
        round_no=number,
        estimate=estimate,
        balance=labelled_amount(hits, "金贝铢"),
        entered=labelled_amount(hits, "输入金额") if editing else None,
        seconds=seconds,
        venue=venues[0] if len(venues) == 1 else None,
        field=fields[0] if len(fields) == 1 else None,
    )


@dataclass(frozen=True)
class Sample:
    video_frames: int | None
    captured_at: float
    digest: str
    hits: list[TextHit]
    seat_no: int | None = None
    red_origins: tuple[tuple[int, int], ...] | None = None
    numbers: dict | None = None
    filters: tuple[bool, ...] | None = None
    full_grid: bool = False
    gold_origins: tuple[tuple[int, int], ...] | None = None
    tool_row: int | None = None
    cropped: bool = False
    icons: tuple[tuple[str, int, int], ...] = ()
    warning_button: bool = False


def animation_panel(hits):
    """The card has a running value and one skip button, no sale or exit controls."""
    return (
        classify(hits).phase == "settlement"
        and not any(
            re.search(r"退出|分享|奖励金|确认|取消|出售|兑换|购买", normalized_text(h.text))
            for h in hits
        )
        and unique_hit(hits, (0.04, 0.12, 0.12, 0.08), "竞拍结束")
        and unique_hit(hits, (0.05, 0.42, 0.11, 0.055), "最终成交价")
        and unique_hit(hits, (0.24, 0.42, 0.11, 0.055), "实际价值")
        and unique_hit(hits, (0.69, 0.89, 0.13, 0.075), "跳过动画") is not None
    )


def can_skip_animation(pair, *, previous=None):
    """A second skip needs the original price and two independently verified rising values."""
    prices = []
    for sample in pair:
        price = _number(sample.hits, (0.048, 0.48, 0.15, 0.055))
        independent = (sample.numbers or {}).get("price")
        if not price or independent not in (None, price) or not animation_panel(sample.hits):
            return False
        prices.append(price)
    if len(prices) != 2 or prices[0] != prices[1]:
        return False
    if previous is None:
        return True
    # The final card can retain a disabled skip label. Never rely on that
    # label or a changing frame counter to prove the animation is playing.
    if prices[0] != _number(previous[-1].hits, (0.048, 0.48, 0.15, 0.055)):
        return False
    values = [_number(s.hits, (0.24, 0.48, 0.15, 0.055)) for s in pair]
    return (
        all(values)
        and values[0] < values[1]
        and all((s.numbers or {}).get("value") == v for s, v in zip(pair, values, strict=True))
    )


def classify_pair(first: Sample, second: Sample) -> Screen:
    """Live observation and OCR replay use the same checks, with no click path."""
    previous = classify(first.hits, seat_no=first.seat_no)
    current = classify(second.hits, seat_no=second.seat_no)
    if (
        type(first.video_frames) is not int
        or type(second.video_frames) is not int
        or not 0 < first.video_frames <= second.video_frames
        or not math.isfinite(first.captured_at)
        or not math.isfinite(second.captured_at)
        or second.captured_at <= first.captured_at
        # A change of bid, rank or timer cannot be proven by a static observation.
        or (
            (first.video_frames == second.video_frames or first.digest == second.digest)
            and (previous != current or current.phase in {"ranked", "revealed"})
        )
    ):
        return Screen("unknown", "视频帧未更新，无法交叉确认")
    # A short-lived capacity toast may appear or fade between two lobby
    # frames. Keep only the warning, never a balance or permission to click.
    if {previous.phase, current.phase} == {"storage_notice", "lobby"}:
        return previous if previous.phase == "storage_notice" else current
    if current.phase == "bid_warning" and any(
        (s.numbers or {}).get("warning") != current.entered for s in (first, second)
    ):
        return Screen("unknown", "高价提示金额未通过独立复读")
    if current.phase == "settlement" and previous != current:
        return Screen("settlement", "结算尚未稳定，禁止报价，不确认盈亏")
    for name, expected in (
        ("hall" if current.phase == "lobby" else "wallet", current.assets),
        ("price", current.sale_price),
        ("value", current.actual_value),
        ("amount", current.entered),
        ("estimate", current.estimate),
        (f"seat_{current.seat_no}", current.displayed_bid if current.phase == "revealed" else None),
    ):
        if expected is not None and any(
            s.numbers and name in s.numbers and s.numbers[name] != expected for s in (first, second)
        ):
            return Screen("unknown", "数字模板与文字识别读数不一致")
    if current.phase in {"unknown", "settlement", "blocked", "timeout", "expired", "out", "locked"}:
        return current
    if (
        previous.phase == "waiting"
        and current.phase == "revealed"
        and not keypad_visible(first.hits)
        and matching_badge(first.hits, current.displayed_bid)
    ):
        # As the four prices turn over, the first frame may contain only
        # the badge. Preserve the waiting state, never certify one visible
        # row. The fast watcher must still collect a new pair of full prices.
        current = replace(current, phase="waiting", reason=previous.reason, displayed_bid=None)
    # The keypad also dims the estimate. Only a complete pair can reprice.
    # The short dark receipt crop deliberately excludes the estimate. A
    # matching full-screen rank can still verify that bid, never a future price.
    if (
        current.phase == previous.phase
        and current.phase in {"ranked", "editing", "cleared"}
        and previous.estimate != current.estimate
        and None in (previous.estimate, current.estimate)
    ):
        estimate = previous.estimate if current.estimate is None else current.estimate
        if any((s.numbers or {}).get("estimate", estimate) != estimate for s in (first, second)):
            return Screen("unknown", "数字模板与文字识别读数不一致")
        previous = replace(previous, estimate=None)
        current = replace(current, estimate=None)
    if current.phase == previous.phase == "revealed" and previous.estimate != current.estimate:
        previous = replace(previous, estimate=None)
        current = replace(current, estimate=None)
    if replace(previous, seconds=current.seconds) != current:
        return Screen("unknown", "两帧状态或金额不一致")
    if previous.seconds is not None and (
        current.seconds is None or current.seconds > previous.seconds
    ):
        return Screen("unknown", "倒计时回跳")
    return current
