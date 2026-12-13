"""Causal, integer-only auction decisions. No input driver or settlement data here."""

from dataclasses import dataclass
from math import isfinite
from typing import Literal

from cloud_nte.game.modules.auction.config import ASSISTANTS, FIELDS, HALLS, MAX_AMOUNT, VERSION
from cloud_nte.game.modules.auction.rules import MULTIPLIERS


@dataclass(frozen=True)
class Match:
    account: str
    match_id: str
    lot: str
    seat: int
    venue: str
    field: str
    assistant: str
    version: str
    currency: str

    @property
    def known(self):
        return (
            all(isinstance(k, str) and k.strip() for k in (self.account, self.match_id, self.lot))
            and type(self.seat) is int
            and 0 <= self.seat < 4
            and self.version == VERSION
            and self.currency == "金贝铢"
            and self.venue in HALLS
            and self.field in FIELDS
            and self.assistant in ASSISTANTS
        )


@dataclass(frozen=True)
class Funds:
    starting: int
    limit: int
    spent: int
    balance: int
    committed: int = 0
    reserve: int = 0

    def available(self, extra: int = 0) -> int:
        keep = max(0, self.starting - self.limit, self.reserve)
        return min(self.balance - keep, self.limit - self.spent) - self.committed - extra


@dataclass(frozen=True)
class Fact:
    """One visible item or a constraint over one mutually exclusive quality group."""

    match_id: str
    round_no: int
    seen_at: float
    source: str
    quality: str
    kind: Literal["item", "count", "mean", "total", "rare_count", "cells"]
    value: int
    position: str = ""
    basis: Literal["adjusted", "catalogue", "unknown"] = "adjusted"
    unit: str = "金贝铢"


@dataclass(frozen=True)
class History:
    """Verified previous round. Rivals excludes our own seat, eliminated seats and hidden bids."""

    round_no: int
    own: int
    no_sale: bool
    rivals: tuple[int, ...] = ()
    complete: bool = False
    tied_highest: bool = False
    comparable: bool = False


@dataclass(frozen=True)
class Instrument:
    """A single already-owned unit. No gain estimate without comparable replays."""

    name: str
    slot: int
    stock: int
    unit_cost: int
    observed_cost: int
    verified: bool
    fills_gap: bool
    validated_gain: int | None = None

    def useful(self):
        return (
            self.verified is True
            and self.fills_gap is True
            and self.name
            and money(
                self.slot, self.stock, self.unit_cost, self.observed_cost, self.validated_gain
            )
            and self.stock > 0
            and self.validated_gain > self.unit_cost == self.observed_cost
        )


@dataclass(frozen=True)
class Snapshot:
    match: Match
    round_no: int
    frame_id: int
    captured_at: float
    seconds: int
    eligible: bool
    balance: int
    minimum: int
    maximum: int
    step: int
    winner_fee: int
    estimate: int | None
    verified: bool
    phase: str = "bidding"
    amount: int | None = None
    history: History | None = None
    overtime: bool = False
    facts: tuple[Fact, ...] = ()
    ev: int | None = None  # Diagnostic only. Never used to compute a ceiling.
    instrument: Instrument | None = None


@dataclass(frozen=True)
class Decision:
    action: Literal["observe", "pause", "bid", "withdraw", "use_instrument"]
    reason: str
    bid: int | None = None
    ceiling: int | None = None
    lower: int | None = None
    confidence: str = "低"
    shadow: int | None = None
    expires: float = 0
    evidence: tuple[str, ...] = ()


def money(*values):
    return all(type(x) is int and 0 <= x <= MAX_AMOUNT for x in values)


def valid_time(value) -> bool:
    return type(value) in (int, float) and isfinite(value) and value >= 0


def base_price(lower: int) -> int:
    return lower * 90 // 100


def instrument_plan(view: Snapshot, plan: Decision, *, now: float, latency: float) -> Decision:
    item = view.instrument
    if (
        not item
        or not item.useful()
        or view.overtime
        or view.match.field == "紧迫危机"
        or plan.action not in {"bid", "withdraw"}
        or now + latency + 2 >= plan.expires
    ):
        return plan
    return Decision(
        "use_instrument",
        f"已有{item.name}可补缺项，分摊成本 {item.unit_cost:,}，复读后重算",
        expires=plan.expires - latency - 2,
        evidence=plan.evidence,
    )


def proven_value(view: Snapshot) -> tuple[int, str, tuple[str, ...]]:
    """Intersect overlapping constraints. Never add a group to its own members or S."""
    groups = {}
    positions = {}
    sources = set()
    rare_count = None
    for f in view.facts:
        if f.match_id != view.match.match_id:
            continue
        if not valid_time(f.seen_at) or type(f.round_no) is not int:
            raise ValueError("情报时间或轮次未知")
        if f.round_no > view.round_no or f.seen_at > view.captured_at:
            continue
        if not (f.source and 1 <= f.round_no <= 6 and money(f.value)):
            raise ValueError("情报缺少有效来源或数值")
        if f.kind == "rare_count":
            if rare_count is not None and rare_count != f.value:
                raise ValueError("紫金红总数冲突")
            rare_count = f.value
            continue
        if f.quality not in ("白", "绿", "蓝", "紫", "金", "红"):
            continue  # Grey/unknown and incomplete outlines add no speculative premium.
        group = groups.setdefault(f.quality, {})
        if f.kind in ("count", "cells"):
            data = f.value
        else:
            if f.unit != view.match.currency or f.basis not in ("catalogue", "adjusted"):
                raise ValueError("金额单位或场地加成口径不明")
            doubled = f.basis == "catalogue" and view.match.field == f.quality + "色加倍"
            data = (f.value * (2 if doubled else 1), 2 if doubled else 1)
            if f.kind == "total":
                data = data[0]
        if f.kind == "item":
            item = f.quality, data[0]
            if not f.position or positions.setdefault(f.position, item) != item:
                raise ValueError("同一位置的品质或价格不一致")
        elif f.kind in ("count", "mean", "total", "cells"):
            if group.setdefault(f.kind, data) != data:
                raise ValueError("同一品质的数量或金额冲突")
        else:
            raise ValueError("未知情报类型")
        sources.add(f.source)

    independent = 0
    rare_min = 0
    for quality, group in groups.items():
        items = [v for q, v in positions.values() if q == quality]
        n = group.get("count")
        if (
            "cells" in group
            and n is not None
            and (n > group["cells"] or (not n and group["cells"]))
        ):
            raise ValueError("藏品件数与占格冲突")
        if n is not None and n < len(items):
            raise ValueError("已知藏品多于总件数")
        # A positive mean proves the group is non-empty, even when its
        # population is hidden. Only an exact count provides an upper bound.
        minimum = max(len(items), int(group.get("mean", (0,))[0] > 0 or group.get("total", 0) > 0))
        if n is not None and n < minimum:
            raise ValueError("零件数与金额冲突")
        if quality in ("紫", "金", "红"):
            rare_min += n if n is not None else minimum
        low = sum(items)
        high = low if n == len(items) else MAX_AMOUNT
        if "mean" in group:
            mean, factor = group["mean"]
            low = max(low, (minimum if n is None else n) * mean)
            if n:
                high = min(high, n * (mean + factor) - factor)
        if "total" in group:
            total = group["total"]
            low, high = max(low, total), min(high, total)
        if low > high:
            raise ValueError("均价、总额与已知物品矛盾")
        independent += low
    if rare_count is not None and (
        rare_min > rare_count
        or (all("count" in groups.get(q, {}) for q in "紫金红") and rare_min != rare_count)
    ):
        raise ValueError("紫金红合计与分项矛盾")
    system = view.estimate
    if system is not None:
        sources.add("系统估价")
    if not money(independent) or (system is not None and not money(system)):
        raise ValueError("估价超出有效范围")
    if system is None and not independent:
        raise ValueError("没有可靠估价或独立价值下限")
    if (
        system is not None
        and all("total" in groups.get(q, {}) for q in "白绿蓝紫金红")
        and system > independent
    ):
        raise ValueError("估价超过已核实整仓总额")
    return (
        max(system or 0, independent),
        "高" if independent and system is not None else "中",
        tuple(sorted(sources)),
    )


def grid_down(view: Snapshot, value: int) -> int:
    return (
        view.minimum + ((value - view.minimum) // view.step) * view.step
        if value >= view.minimum
        else 0
    )


def next_price(view: Snapshot, value: int) -> int:
    return view.minimum if value < view.minimum else grid_down(view, value) + view.step


def shadow_target(view: Snapshot, value: int, previous_value: int | None) -> int | None:
    history = view.history
    if (
        view.match.field in {"天黑了", "紧迫危机"}
        or not 2 <= view.round_no <= 5
        or not previous_value
        or not history
        or not history.complete
        or not history.comparable
        or not history.rivals
        or len(history.rivals) > 3
        or not money(*history.rivals)
    ):
        return None
    predicted = (max(history.rivals) * value + previous_value - 1) // previous_value
    ratio = (*MULTIPLIERS, 10)[view.round_no - 1]
    return next_price(view, predicted * ratio // 10)


def decide(
    view: Snapshot, funds: Funds, *, now: float, latency: float, previous_value: int | None = None
) -> Decision:
    """No automatic adjustment above the 90% base. Re-evaluate every round."""
    if not view.match.known or view.verified is not True:
        return Decision("pause", "版本、单位、会场、帮手或画面证据未确认")
    if (
        view.phase != "bidding"
        or view.eligible is not True
        or view.amount is not None
        or type(view.round_no) is not int
        or not 1 <= view.round_no <= 6
    ):
        return Decision("pause", "非本人可报价状态或回合无效")
    if (
        not money(
            view.minimum,
            view.step,
            view.maximum,
            view.balance,
            view.winner_fee,
            funds.starting,
            funds.limit,
            funds.spent,
            funds.committed,
            funds.reserve,
        )
        or not view.step
        or not 0 < view.minimum <= view.maximum
        or view.balance != funds.balance
    ):
        return Decision("pause", "金额范围、步长、费用或可用余额不一致")
    if (
        not valid_time(latency)
        or not valid_time(now)
        or not valid_time(view.captured_at)
        or type(view.seconds) is not int
        or not 0 < view.seconds < 1000
    ):
        return Decision("pause", "帧时间、延迟或倒计时无效")
    expires = view.captured_at + view.seconds - latency - 2
    if not view.captured_at <= now < expires or now - view.captured_at > 2:
        return Decision("pause", "报价已过期或剩余时间不足")
    history = view.history
    if (view.round_no == 1 and history is not None) or (
        view.round_no > 1
        and (
            not history
            or type(history.round_no) is not int
            or history.round_no != view.round_no - 1
            or history.no_sale is not True
            or not money(history.own)
        )
    ):
        return Decision("pause", "上轮结果未核对")
    if history and history.complete and view.match.field != "天黑了":
        if not 1 <= len(history.rivals) <= 3 or not money(*history.rivals):
            return Decision("pause", "上轮公开价不完整或金额无效")
        if history.round_no <= 4:
            high, second = sorted((history.own, *history.rivals), reverse=True)[:2]
            if high * 10 > second * MULTIPLIERS[history.round_no - 1]:
                return Decision("pause", "上轮公开价达到成交条件，与续轮提示冲突")
    if view.overtime is not (view.round_no == 6) or (
        view.overtime
        and (
            history.tied_highest is not True
            or not history.own
            or (
                view.match.field != "天黑了"
                and history.complete
                and (max(history.rivals) != history.own)
            )
        )
    ):
        return Decision("pause", "未确认第五轮本人最高并列及加赛资格")
    try:
        value, confidence, evidence = proven_value(view)
    except ValueError as exc:
        return Decision("pause", str(exc))
    if previous_value and not previous_value <= value < previous_value * 10:
        return Decision("pause", "价值下限回退或跨数量级，需复核金额单位及遮挡")
    cap = min(view.maximum, value * 95 // 100 - view.winner_fee)
    if funds.limit:
        cap = min(cap, funds.available(view.winner_fee))
    ceiling = grid_down(view, cap)
    base = grid_down(view, min(ceiling, base_price(value)))
    offer = next_price(view, history.own) if view.overtime else max(view.minimum, base)
    target = shadow_target(view, value, previous_value)
    common = dict(
        ceiling=ceiling,
        lower=value,
        confidence=confidence,
        expires=expires,
        evidence=evidence,
        shadow=target if target and base < target <= ceiling else None,
    )
    if offer > ceiling or offer + view.winner_fee >= value:
        return Decision(
            "withdraw" if funds.limit else "observe", "无安全合法正价，建议放弃", **common
        )
    source = "暗标，仅用本人情报" if view.match.field == "天黑了" else "本轮可证下限"
    if view.overtime:
        source = "加赛，仅提高一档"
    return Decision(
        "bid" if funds.limit else "observe",
        f"{source} {value:,}，建议 {offer:,}，上限 {ceiling:,}",
        bid=offer,
        **common,
    )


# These are conservative policy limits, not inferred probabilities of winning.
SEA_RATES = {"dividend": (), "bargain": (70,), "progressive": (60, 75, 85)}


def sea_price(mode: str, round_no: int, estimate: int, funds: Funds) -> int:
    """Quote only whole thousands so the K badge can corroborate the integer."""
    rates = SEA_RATES.get(mode, ())
    if (
        type(round_no) is not int
        or not 1 <= round_no <= len(rates)
        or not money(
            estimate,
            funds.starting,
            funds.limit,
            funds.spent,
            funds.balance,
            funds.committed,
            funds.reserve,
        )
    ):
        return 0
    cap = min(estimate * rates[round_no - 1] // 100, funds.available(), 999_000)
    return max(0, cap // 1000 * 1000)
