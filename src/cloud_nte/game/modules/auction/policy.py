"""Live sealed-bid policy. Every input predates the offer being computed."""

from dataclasses import dataclass

from cloud_nte.game.modules.auction.config import HALLS, LIVE_MODES, AuctionConfig
from cloud_nte.game.modules.auction.rules import MULTIPLIERS, winning_threshold
from cloud_nte.game.modules.auction.strategy import Funds, sea_price


@dataclass(frozen=True)
class Offer:
    amount: int
    ceiling: int
    value: int
    reason: str
    rival: int | None = None
    target: int | None = None


# These are fixed, versioned strategy weights, not measured catalogue values.
RULESET = "fixed-2"
PEARL_RULESET = "pearl-1"
HALL_MARGIN = {"珊瑚场": 280_000, "真珠场": 700_000}
ROUND_PERCENT = (0, 35, 75, 65, 55, 55)

# Reference outlay in units of 10,000, BEFORE the ticket and consumed tools.
# The first sample of 22 completed pearl lots had a median sale of 1.22M
# and median final value of 1.33M. These are fixed, testable bidding choices.
PEARL_RED = (
    (56, 73, 85, 88, 90),  # no visible red yet
    (66, 86, 103, 112, 115),
    (72, 95, 115, 126, 132),
    (78, 104, 123, 133, 139),  # at least three visible
)
# Retained reds generate no cash. The two initial won lots sold 571k/692k
# of non-red items. Leave room for poorer lots and any consumables.
PEARL_PROFIT = (35, 42, 48, 50, 52)


def ruleset_for(settings):
    return PEARL_RULESET if settings.hall == "真珠场" and settings.mode in LIVE_MODES else RULESET


def pearl_reference(settings, board, history, reds, gold):
    """Return a round-specific reference outlay and a descriptive label."""
    rd = board.round_no
    if reds is None or not (board.estimate or reds or gold):
        return 0, ""
    rd = min(rd, 5)
    if settings.mode == "profit":
        return PEARL_PROFIT[rd - 1] * 10_000, "真珠场可售档"
    # Never sum the same collectibles across rounds. Earlier verified
    # evidence survives a smaller visible window later in this lot.
    seen = max([reds, *(t.get("visible_red") or 0 for t in history if t.get("verified"))])
    tier = min(3, seen)
    units = PEARL_RED[tier][rd - 1] + min(3, max(0, (gold or 0) - 2)) * 2
    last = history[-1] if history else {}
    if (
        board.field == "天黑了"
        and last.get("round_no") == rd - 1
        and last.get("verified")
        and last.get("rank") in (3, 4)
    ):
        units += 4
    label = ("未见红", "一红", "双红", "三红以上")[tier]
    return units * 10_000, f"真珠场{label}档"


def stop_reason(
    settings: AuctionConfig,
    *,
    matches: int,
    elapsed: float,
    reds: int,
    assets: int,
    spent: int,
    remaining: float | None = None,
) -> str | None:
    if settings.red_target and reds >= settings.red_target:
        return f"本次已获得 {reds} 件红品"
    if settings.balance_floor is not None and assets <= settings.balance_floor:
        return "余额已到下限"
    if settings.balance_goal and assets >= settings.balance_goal:
        return "余额已达目标"
    if settings.run_by == "matches" and matches >= settings.max_matches:
        return "已达到运行局数"
    if settings.run_by == "time" and elapsed >= settings.minutes * 60:
        return "已达到运行时长"
    if remaining is not None and remaining < 360:
        return "任务剩余时间不足以安全完成下一局"
    hall = HALLS[settings.hall]
    if assets < hall.minimum_assets:
        return "资产低于所选会场门槛"
    minimum = hall.entry_fee + (1 if settings.mode in LIVE_MODES else 0)
    if assets - (settings.balance_floor or 0) < minimum:
        return "进场后无法保留设置的余额"
    if settings.spend_limit and settings.spend_limit - spent < max(minimum, 1000):
        return "剩余支出额度不足"
    return None


def spendable(settings: AuctionConfig, assets: int, spent: int) -> int:
    # A user-set limit is on gross charges. Resales/rewards never replenish it.
    wallet = assets - (settings.balance_floor or 0)
    if settings.spend_limit is not None:
        wallet = min(wallet, settings.spend_limit - spent)
    return max(0, wallet)


def previous_rival(history: list[dict], field: str, rd: int) -> int | None:
    """Only the latest publicly revealed full amounts, never the current sealed bids."""
    if (
        not history
        or field == "天黑了"
        or rd <= 1
        or history[-1].get("round_no") != rd - 1
        or not history[-1].get("verified")
    ):
        return None
    rivals = history[-1].get("rivals") or {}
    # Seats reveal in succession. A single early row is not the maximum.
    if len(rivals) != 3 or any(type(n) is not int or n < 0 for n in rivals.values()):
        return None
    return max(rivals.values()) or None


def fixed_offer(settings, board, *, starting, spent, history, reds, gold, instruments=0):
    """Same offer for the same panel and prior round, regardless of the account history."""
    step, total, gold_value, extra = 1, board.estimate, 0, 0
    reference, label = 0, ""
    rd = board.round_no
    if settings.mode in LIVE_MODES:
        if not 1 <= rd <= 6 or board.estimate is None:
            raise ValueError("未核对轮次和估价")
        if settings.hall == "真珠场" and not (board.estimate or reds or gold):
            return Offer(0, 0, 0, "未见可估值的拍品")
        pct = ROUND_PERCENT[rd - 1]
        if reds:
            pct = 50 if rd <= 2 else min(100, 70 + 10 * reds)
        extra = HALL_MARGIN[settings.hall] * pct // 100
        # Count gold origins only. No OCR of descriptions, individual items,
        # assistants' text or player names. A retained red does not count as cash.
        gold_value = (gold or 0) * 50_000
        total = max(board.estimate + extra, gold_value)
        if ruleset_for(settings) == PEARL_RULESET:
            reference, label = pearl_reference(settings, board, history, reds, gold)
        if reference and rd != 6:
            step = 10_000 if board.field == "天黑了" else 1000
        elif rd != 6:
            if board.field == "天黑了":
                step = (
                    10_000
                    if board.estimate >= 500_000
                    else 1000
                    if board.estimate >= 100_000
                    else 10
                )
            elif board.estimate >= 100_000:
                step = 1000
    return plan_offer(
        settings,
        board,
        starting=starting,
        spent=spent,
        history=history,
        reds=reds,
        instruments=instruments,
        valuation=total,
        nonred=gold_value,
        cash_bonus=extra // 2,
        step=step,
        reference=reference,
        label=label,
    )


def grid_price(amount: int, step: int) -> int:
    return max(0, amount // step * step)


def sale_estimate(estimate, reds, history, bonus):
    """The warehouse estimate can include a red even after it scrolls out of view."""
    before_red = 0
    for turn in history:
        if not turn.get("verified"):
            continue
        if turn.get("visible_red"):
            return max(before_red, bonus)
        if turn.get("visible_red") == 0:
            before_red = max(before_red, turn.get("estimate") or 0)
    return estimate + bonus if reds == 0 else max(before_red, bonus)


def plan_offer(
    settings: AuctionConfig,
    board,
    *,
    starting: int,
    spent: int,
    history: list[dict],
    reds: int | None,
    instruments: int = 0,
    valuation: int = 0,
    nonred: int = 0,
    cash_bonus: int = 0,
    step: int = 1,
    reference: int = 0,
    label: str = "",
) -> Offer:
    rd, estimate = board.round_no, board.estimate
    if settings.mode not in LIVE_MODES:
        funds = Funds(
            starting,
            settings.spend_limit or 0,
            spent,
            board.assets,
            reserve=settings.balance_floor or 0,
        )
        amount = sea_price(settings.mode, rd, estimate, funds)
        return Offer(amount, amount, estimate, "海贝场报价" if amount else "放弃并等结算")
    if not (1 <= rd <= 6 and estimate >= 0 and step > 0):
        raise ValueError("未核对轮次、估价或步长")
    costs = HALLS[settings.hall].entry_fee + instruments
    available = spendable(settings, board.assets, spent)
    total = max(estimate, valuation)
    cash = min(total, max(nonred, sale_estimate(estimate, reds, history, cash_bonus)))
    collecting = settings.mode == "red" and bool(reds)
    if collecting:
        cap = total + min(total // 20, 100_000) - costs
    else:
        cap = cash * 9 // 10 - costs
    # The ticket is already paid. A small positive bid keeps access to the
    # assistant's next reveal while risking less than liquid evidence alone.
    if rd <= 2 and cap < step and not collecting:
        cap = min(cash // 2, 10_000)
    if reference:
        # Both approaches include the same ticket and tool cost. The user
        # budget is a hard ceiling even if the room reference is higher.
        cap = max(cap, reference - costs)
        total = max(total, reference)
    ceiling = grid_price(min(available, cap), step)
    rival = previous_rival(history, board.field, rd)
    if rd == 6:
        last = history[-1] if history else {}
        own = last.get("bid", 0)
        tied = own and rival == own
        if last.get("round_no") != 5 or not last.get("verified") or not tied:
            return Offer(0, ceiling, total, "加赛资格未核实")
        amount = own + step if own + step <= ceiling else 0
        return Offer(amount, ceiling, total, "并列加赛" if amount else "加赛超过上限", rival)
    if not ceiling:
        return Offer(0, 0, total, "当前可变现价值不足或无剩余额度", rival)
    if reference:
        # Avoid following one low sealed bid all the way down. A complete
        # previous reveal can save money, but cannot raise the ceiling.
        if rival is not None:
            target = winning_threshold(rd, rival, step)
            reserve = grid_price(
                min(reference - costs, ceiling) * (80 if rd < 4 else 90) // 100, step
            )
            amount = min(ceiling, max(target, reserve))
            return Offer(amount, ceiling, total, label, rival, target)
        return Offer(ceiling, ceiling, total, label)
    if rival is not None:
        target = winning_threshold(rd, rival, step)
        if target <= ceiling:
            return Offer(target, ceiling, total, "争取本轮落槌", rival, target)
        if rd < 5:
            ratio = MULTIPLIERS[rd - 1]
            hold = ((rival * 10 + ratio * step - 1) // (ratio * step)) * step
            if hold <= ceiling:
                return Offer(hold, ceiling, total, "争取下一轮情报", rival, target)
        # The current round is sealed. They can cut their bids or withdraw.
        return Offer(ceiling, ceiling, total, "按可承受价格竞争", rival, target)
    fraction = (75, 85, 100, 100, 100)[rd - 1] if not collecting else 100
    amount = max(step, grid_price(ceiling * fraction // 100, step))
    return Offer(amount, ceiling, total, "红品优先" if collecting else "按可变现价值竞价")
