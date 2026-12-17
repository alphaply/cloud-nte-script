"""Live sealed-bid policy. Every input predates the offer being computed."""

from dataclasses import dataclass

from cloud_nte.game.modules.auction.config import HALLS, LIVE_MODES, MAX_AMOUNT, AuctionConfig
from cloud_nte.game.modules.auction.rules import MULTIPLIERS, winning_threshold
from cloud_nte.game.modules.auction.strategy import Funds, sea_price
from cloud_nte.game.modules.auction.templates import TARGETS, priced_targets


@dataclass(frozen=True)
class Offer:
    amount: int
    ceiling: int
    value: int
    reason: str
    rival: int | None = None
    target: int | None = None


@dataclass(frozen=True)
class Risk:
    defense: tuple[int, int]  # pearl, coral
    raises: tuple[int, ...]  # cumulative percentage points from round one
    ratios: tuple[int, ...]
    heart: int
    wave: int
    late_discount: int
    heart_floor: int
    wave_floor: int


RISKS = {
    "profit": Risk(
        (450_000, 180_000),
        (0, 2, 4, 7, 12),
        (95, 94, 85, 75, 50, 32),
        150_000,
        600_000,
        200_000,
        95,
        60,
    ),
    "red": Risk(
        (600_000, 220_000),
        (0, 2, 4, 8, 14),
        (108, 103, 90, 80, 55, 35),
        250_000,
        990_000,
        0,
        103,
        70,
    ),
}
HALL_MARGIN = {"珊瑚场": 280_000, "真珠场": 700_000}


def ruleset_for(settings):
    if settings.mode not in LIVE_MODES:
        return "fixed-2"
    if settings.hall == "真珠场":
        if settings.red_scout:
            return "pearl-16"
        return "pearl-8" if settings.mode == "red" else "pearl-7"
    return "coral-4"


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
    if settings.red_policy == "sell_all" and settings.red_target:
        return "含红全卖无法保留红品，请取消红品目标或改选留红方式"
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


def tier(value):
    return sum(value >= n for n in (1_000_000, 2_000_000, 5_000_000, 10_000_000)) + (
        value > 20_000_000
    )


def price_with_tail(amount, ceiling, rd, dark):
    # A dark hall has no full seat row. Its K/M badge must still represent
    # the exact integer read back on the keypad. Do not infer missing digits.
    if dark:
        step = 10_000 if amount >= 1_000_000 else 10
        badge = min((amount + step - 1) // step, ceiling // step) * step
        if rd >= 3 and step == 10 and badge and badge % 1000 == 0:
            return badge - step
        return badge
    # At .005K the badge can round either way, even on a bare R2 hold.
    # A one-unit adjustment must never override a binding hold or target.
    if (
        rd >= 2
        and 1_000 <= amount < 1_000_000
        and amount % 10 == 5
        and (rd == 2 or amount + 111 > ceiling)
    ):
        return amount + 1 if amount < ceiling else amount - 1
    if rd < 3:
        return amount
    if amount + 111 <= ceiling:
        # Avoid an exact half-step when the UI rounds the small badge to .01K.
        proposed = amount + 111
        if proposed % 1000 == 0 or (proposed < 1_000_000 and proposed % 10 == 5):
            return proposed - 1
        return proposed
    if amount >= 1_000 and amount % 1000 == 0:
        return amount - 1 if amount == ceiling else amount + 1
    return amount


def _weak_lot(board, reds, previous):
    """Avoid paying the full hidden-value premium without corroborating signals."""
    rd, estimate = board.round_no, board.estimate
    if (
        not 3 <= rd <= 5
        or estimate >= 500_000
        or board.field in ("金色加倍", "加倍!!!", "加倍！！！")
        or [p.get("round_no") for p in previous] != list(range(1, rd))
        or any((p.get("estimate") or 0) >= 1_000_000 for p in previous)
    ):
        return False
    prices = (previous[-1].get("rivals") or {}).values()
    revealed = (
        board.field != "天黑了"
        and len(prices) == 3
        and all(type(x) is int and x >= 0 for x in prices)
    )
    if revealed and sorted(prices)[1] >= 700_000:
        return False
    if reds == 0 and all(p.get("visible_red") == 0 for p in previous):
        return True
    earlier = previous[-2].get("estimate")
    return (
        revealed
        and rd >= 4
        and reds in (1, 2)
        and estimate < 250_000
        and earlier is not None
        and 0 <= estimate - earlier < 50_000
    )


def _scout_bid(board, previous, reds, gold, bid, reason, *, rival, hold, bonus, inferred):
    """Trim one bid on a weak board without stacking discounts or raising the ceiling."""
    rd = board.round_no
    dark = board.field == "天黑了"
    stable_pair = (
        board.field == "标准对局"
        and reds == 2
        and rival
        and previous[-1].get("visible_red") == 2
        and rival <= (previous_rival(previous[:-1], board.field, rd - 1) or 0)
    )
    small = (0, 1, 2) if dark or stable_pair else (0, 1)
    if (
        rd not in (3, 4, 5)
        or board.estimate >= 500_000
        or reds not in small
        or [p.get("round_no") for p in previous] != list(range(1, rd))
        or any(
            p.get("visible_red") not in small
            or p.get("estimate") is None
            or p["estimate"] >= 1_000_000
            or p.get("targets")
            for p in previous
        )
    ):
        return bid, reason

    last = previous[-1]
    growth = board.estimate - last["estimate"]
    flat = 0 <= growth < 50_000
    peak = max(reds, *(p["visible_red"] for p in previous))
    if dark and last.get("bid"):
        leading = last.get("rank") == 1
        slipped = rd == 5 and last.get("rank") == 2 and previous[-2].get("rank") == 1
        if rd >= 4 and flat and reds <= last["visible_red"] and (leading or slipped):
            cap = last["bid"] * 95 // 100
            why = "暗场估价停涨，收紧报价"
        elif rd <= 4 and peak <= 1 and leading and 0 <= growth < 150_000:
            cap = last["bid"] + 50_000
            why = "暗场领先，限制加价"
        else:
            return bid, reason
        floor = (bid * 9 + 9) // 10
        step = 10_000 if floor >= 1_000_000 else 10
        floor = (floor + step - 1) // step * step
        if step == 10 and floor % 1000 == 0:
            floor += step
        reduced = max(floor, price_with_tail(cap, cap, rd, True))
    elif hold:
        if bonus and board.estimate < 250_000:
            pct, why = 85, "加倍场低估少红，限制跟价"
        elif bonus and rd <= 4 and inferred and not peak and gold in (0, 1):
            pct, why = 90, "加倍场少货，限制跟价"
        elif not bonus and flat:
            pct, why = 92, "少红估价停涨，限制跟价"
        else:
            return bid, reason
        floor = (bid * pct + 99) // 100
        if floor < 1_000_000 and floor % 10 == 5:
            floor += 1
        reduced = max(floor, price_with_tail(hold, bid, rd, False))
    else:
        return bid, reason
    return (reduced, why) if reduced < bid else (bid, reason)


def _closing_rival(board, history, reds, gold, rival) -> int | None:
    """Project at most one observed increase of the public high bid."""
    if (
        board.round_no != 5
        or board.field != "标准对局"
        or not rival
        or (reds or 0) < 3
        or gold is None
        or reds + gold < 8
        or (history[-1].get("visible_red") or 0) < 3
        or not 0 < (history[-1].get("estimate") or 0) <= board.estimate < 1_000_000
    ):
        return None
    earlier = previous_rival(history[:-1], board.field, 4)
    return rival + (rival - earlier) if earlier and rival > earlier else None


def fixed_offer(
    settings, board, *, starting, spent, history, reds, gold, instruments=0, targets=()
):
    """Use only paired observations and verified earlier turns of this lot."""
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
    if not 1 <= rd <= 6 or estimate is None or estimate < 0 or instruments < 0:
        raise ValueError("未核对轮次、估价或成本")
    if not (estimate or reds or gold):
        return Offer(0, 0, 0, "未见可估值的拍品")

    risk = RISKS[settings.mode]
    pearl = settings.hall == "真珠场"
    previous = [t for t in history if t.get("verified") and t.get("round_no", 0) < rd]
    known = set(priced_targets(targets, estimate))
    for turn in previous:
        known.update(priced_targets(turn.get("targets", ()), turn.get("estimate")))
    large = estimate >= 1_000_000
    decisive = (
        rd >= 3
        or large
        or known
        or any((t.get("estimate") or 0) >= 1_000_000 for t in previous)
        or (settings.helper == "哈尼娅" and (rd >= 2 or reds or estimate >= 500_000))
    )
    rival = previous_rival(history, board.field, rd)
    dark = board.field == "天黑了"
    last = previous[-1] if previous and previous[-1].get("round_no") == rd - 1 else {}
    # When behind on a confirmed heart, fade the allowance for the rest of
    # the lot against its own estimate. The heart itself is still counted once.
    chase_heart = (
        settings.red_scout
        and known == {"永恒之心"}
        and settings.heart_bonus is None
        and 2 <= rd <= 5
        and (last.get("bid") or 0) > 0
        and (last.get("rank") in (2, 3, 4) if dark else (rival or 0) > last["bid"])
    )
    revealed = estimate - TARGETS["永恒之心"][2] if chase_heart else estimate
    margin = HALL_MARGIN[settings.hall]
    span = 1_500_000 if pearl else 600_000
    remaining = min(span, max(0, 1_000_000 + span - revealed))
    depth = min(10, (reds or 0) + (gold or 0)) * 50_000
    value = max(estimate, depth) + margin * remaining // span
    board_value = value
    # Require repeated thin observations. Missing colour counts are not zero.
    thin = (
        settings.red_scout
        and board.field == "标准对局"
        and 3 <= rd <= 5
        and not known
        and not targets
        and estimate < 500_000
        and reds == 0
        and gold in range(4)
        and [p["round_no"] for p in previous] == list(range(1, rd))
        and all(
            p.get("visible_red") in (0, 1)
            and p.get("visible_gold") in range(4)
            and p.get("estimate") is not None
            and p["estimate"] < 500_000
            and not p.get("targets")
            for p in previous
        )
    )
    second = 0
    if pearl and 2 <= rd <= 5 and rival is not None:
        second = sorted(history[-1]["rivals"].values())[1]
        sparse = reds is not None and gold is not None and reds + gold <= 1
        if (
            risk.late_discount
            and rd >= 4
            and not known
            and history[-1].get("estimate") == estimate < 500_000
            and (second == 0 or (sparse and rival < 1_000_000))
        ):
            value -= risk.late_discount
        flat = thin and rd >= 4 and 0 <= estimate - previous[-1]["estimate"] < 50_000
        if (reds or gold) and second >= 700_000 and not flat:
            inferred = min(3_000_000 if reds else 1_800_000, second * 115 // 100)
            if inferred > value:
                value = inferred
                decisive = True
    raise_pct = risk.raises[min(rd, 5) - 1]
    costs = HALLS[settings.hall].entry_fee + instruments
    available = min(MAX_AMOUNT, spendable(settings, board.assets, spent))
    # In the last two regular rounds a single cheap red needs sustained
    # seven-figure competition before we risk a seven-figure payment.
    weak_red = (
        pearl
        and settings.mode == "red"
        and not known
        and rd >= 4
        and reds == 1
        and estimate < 500_000
        and previous
        and previous[-1].get("round_no") == rd - 1
        and previous[-1].get("visible_red") == 1
    )
    if weak_red and not all(
        previous_rival(history[:end], board.field, turn)
        and sorted(history[end - 1]["rivals"].values())[1] >= 1_000_000
        for end, turn in ((len(history), rd), (len(history) - 1, rd - 1))
    ):
        available = min(available, 999_999)
    weak = settings.red_scout and not known and _weak_lot(board, reds, previous)
    if weak:
        available = min(available, 800_000)
        if thin:
            available = min(available, max(600_000, estimate + margin // 2))
    bonus = 0
    if board.field in ("金色加倍", "加倍!!!", "加倍！！！"):
        bonus = 450_000 if pearl else 250_000
    discount = 85 if board.field == "福利多多" and not known and estimate < 5_000_000 else 100
    hold = None
    if rival and rd < 5:
        ratio = MULTIPLIERS[rd - 1]
        hold = (rival * 10 + ratio - 1) // ratio

    if not decisive:
        base = settings.defense_bid or risk.defense[0 if pearl else 1]
        cap = base * (100 + raise_pct) * discount // 10_000 + bonus - costs
        safe = (750_000 if settings.mode == "red" else 650_000) if pearl else 260_000
        safe -= costs
        if hold and cap < hold <= safe:
            cap = min(safe, hold + 111)
        ceiling = max(0, min(cap, available))
        bid = price_with_tail(ceiling, ceiling, rd, dark)
        if hold and hold <= ceiling:
            bid = max(bid, hold)
        return Offer(bid, ceiling, value, "试探防守", rival)

    if dark and last:
        rank = last.get("rank")
        if (rank in (3, 4) and (known or large)) or (
            settings.red_scout and rank == 2 and "碧波天垂" in known
        ):
            raise_pct += 5
    band = tier(value)
    ratio = risk.ratios[band]
    if "永恒之心" in known:
        ratio = max(ratio, risk.heart_floor)
        bonus += risk.heart if settings.heart_bonus is None else settings.heart_bonus
    if "碧波天垂" in known:
        ratio = max(ratio, risk.wave_floor)
        bonus += risk.wave if settings.wave_bonus is None else settings.wave_bonus
    # Avoid a second downward step as the tapered valuation crosses 1M/2M.
    weighted = value * ratio
    if band in (1, 2):
        weighted = max(weighted, band * 1_000_000 * risk.ratios[band - 1])
    gross = weighted * (100 + raise_pct) * discount // 1_000_000
    ceiling = max(0, min(available, gross + bonus - costs))
    if rd == 6:
        own = history[-1].get("bid") if history else None
        if not own or rival != own:
            return Offer(0, ceiling, value, "加赛资格未核实")
        amount = own + 1 if own < ceiling else 0
        return Offer(amount, ceiling, value, "并列加赛" if amount else "加赛超过上限", rival)

    target = None
    amount, reason = ceiling, "估价决胜"
    if rival:
        strong = pearl and (
            known or large or (estimate >= 500_000 and (reds or 0) + (gold or 0) >= 4)
        )
        aggressive = bool(known) or (strong and settings.bid_aggressiveness == "aggressive")
        buffer = 108 if aggressive else 104
        target = winning_threshold(rd, rival * buffer // 100 if rd == 5 else rival)
        if target <= ceiling:
            reserve_pct = (90 if rd < 4 else 96) if aggressive else (80 if rd < 4 else 90)
            reserve = ceiling * reserve_pct // 100
            amount, reason = max(target, reserve), "争取本轮落槌"
        elif hold and hold <= ceiling:
            # R4 has the narrowest margin before the final highest-bid round.
            # Absorb a larger rival increase only within the original valuation.
            growth = 105 if strong else 100
            if aggressive:
                growth = 115 if rd == 4 else 110
            if settings.red_scout and board.field == "标准对局" and reds:
                if (
                    rival >= 1_000_000
                    and second >= 700_000
                    and gold is not None
                    and reds + gold >= 4
                ):
                    growth = 115
                elif reds >= 3:
                    growth = max(growth, 105)
            if growth > 100:
                divisor = MULTIPLIERS[rd - 1] * 10
                hold = min(ceiling, (rival * growth + divisor - 1) // divisor)
            amount, reason = hold, "防绝杀留场"
    if settings.red_scout and known:
        # A high rival offer should not reduce a verified target to a defensive bid.
        amount = ceiling
        reason = "永恒之心落后，按其余藏品估值追价" if chase_heart else "已确认目标，按上限争取"
    elif weak:
        reason = "弱盘限价 · " + reason
    bid = price_with_tail(amount, ceiling, rd, dark)
    if target and target <= ceiling:
        bid = max(bid, target)
    elif hold and hold <= ceiling:
        bid = max(bid, hold)
    if settings.red_scout and not known and not targets:
        if (
            target
            and target <= ceiling
            # Do not pay for the same rivalry in both valuation and projection.
            and value <= board_value
            and (projected := _closing_rival(board, history, reds, gold, rival))
        ):
            # Limit the extra competition premium to one valuation step and
            # one fifth-round increase. Wallet and gross spend still bind.
            increment = risk.raises[rd - 1] - risk.raises[rd - 2]
            limit = min(available, ceiling + 50_000, bid * (100 + increment) // 100)
            aim = winning_threshold(5, projected)
            extra = price_with_tail(min(aim, limit), limit, rd, False)
            if aim > bid and extra > bid:
                return Offer(
                    extra, max(ceiling, extra), value, "末轮多红，按对手涨幅跟价", rival, aim
                )
        # Only trim a winning attempt. Keep the defensive bid if the previous
        # leader already prices the target above the available ceiling.
        if dark or (target and target <= ceiling):
            bid, reason = _scout_bid(
                board,
                previous,
                reds,
                gold,
                bid,
                reason,
                rival=rival,
                hold=rival if rd == 5 else hold,
                bonus=bonus,
                inferred=value > board_value,
            )
    return Offer(bid, ceiling, value, reason, rival, target)
