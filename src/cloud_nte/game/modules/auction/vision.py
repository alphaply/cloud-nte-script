"""Read-only screen classification from one VisualGame capture.

Full-frame labels are candidates for observation, never calibrated click targets.
Numbers must be part of a label or its unique right-hand neighbour.
"""

import re
import unicodedata
from dataclasses import dataclass, replace
from decimal import Decimal

from cloud_nte.game.common.parsing import integer_amount
from cloud_nte.game.common.visual import TextHit, normalized_text
from cloud_nte.game.modules.auction.config import FIELDS, HALLS, MAX_AMOUNT
from cloud_nte.game.modules.daily.pearls import INCOME_TITLE, TITLE

SETTLEMENT = re.compile(r"结算|实际价值|出售价值|奖励金获取|成交价|流拍|跳过动画|退出\(\d+[s秒]\)")
BLOCKED = re.compile(
    r"断开连接|连接中断|网络异常|重新连接|正在重连|已断线|确认购买|确认兑换|确认出售|确认放弃"
)
ROUND = re.compile(r"第([1-6一二三四五六])(?:回合|轮)")
TIMER = re.compile(r"(?:倒计时|剩余时间):?([0-9]{1,3})(?:s|秒)")
MIN_SCORE = 0.94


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


def amount(text: str, *, exact_digits=False) -> int | None:
    """Accept exact integers only. Never silently join digits or guess a lost unit."""
    raw = unicodedata.normalize("NFKC", text).strip()
    if re.fullmatch(r"(?:0|[1-9][0-9]{0,8}|[1-9][0-9]{0,2}(?:,[0-9]{3}){1,2})", raw):
        return integer_amount(raw)
    if not exact_digits and re.fullmatch(r"(?:0|[1-9][0-9]{0,4})(?:\.[0-9]{1,4})?万", raw):
        value = int(Decimal(raw[:-1]) * 10_000)
        return value if value <= MAX_AMOUNT else None
    return None


def reliable(hit: TextHit) -> bool:
    return (
        MIN_SCORE <= hit.score <= 1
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
        return None if neighbours else amount(suffix, exact_digits=label == "输入金额")
    if len(neighbours) != 1 or not reliable(neighbours[0]):
        return None
    return amount(neighbours[0].text, exact_digits=label == "输入金额")


def _in(hit: TextHit, region: tuple) -> bool:
    x, y, w, h = region
    return x <= hit.x <= x + w and y <= hit.y <= y + h


def classify(hits: list[TextHit]) -> Screen:
    # Vetoes intentionally also look at low-confidence words. The result animation
    # can still show an estimate, assets and a countdown over the bidding board.
    words = [normalized_text(h.text) for h in hits]
    if any(SETTLEMENT.search(w) for w in words):
        return Screen("settlement", "发现结算或退出信号，禁止报价，不据此确认盈亏")
    if any(BLOCKED.search(w) for w in words):
        return Screen("blocked", "检测到网络提示或消费、确认弹窗，停止操作")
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
    if (
        any(w == "即刻落槌" and _in(h, TITLE) for h, w in good)
        and any(w == "展览柜收益" and _in(h, INCOME_TITLE) for h, w in good)
        and "我的资产" in labels
        and not any("出价" in w or "回合" in w or ROUND.search(w) for w in words)
    ):
        return Screen("lobby", "已识别即刻落槌大厅，不自动匹配")
    if any(re.search(r"购买|补全|兑换|出售", w) for w in words):
        return Screen("blocked", "存在额外交易控件，停止操作")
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


def classify_pair(first: Sample, second: Sample) -> Screen:
    """Live observation and OCR replay use the same checks, with no click path."""
    previous, current = classify(first.hits), classify(second.hits)
    if (
        first.video_frames is None
        or second.video_frames is None
        or second.video_frames <= first.video_frames
        or second.captured_at <= first.captured_at
        or (first.digest == second.digest and current.phase != "lobby")
    ):
        return Screen("unknown", "视频帧未更新，无法交叉确认")
    if current.phase in {"unknown", "settlement", "blocked", "timeout", "expired", "out", "locked"}:
        return current
    if replace(previous, seconds=current.seconds) != current:
        return Screen("unknown", "两帧状态或金额不一致")
    if previous.seconds is not None and (
        current.seconds is None or current.seconds > previous.seconds
    ):
        return Screen("unknown", "倒计时回跳")
    return current
