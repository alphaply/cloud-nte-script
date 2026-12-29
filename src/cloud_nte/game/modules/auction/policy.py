"""Live sealed-bid policy. Every input predates the offer being computed."""

from dataclasses import dataclass

from cloud_nte.game.modules.auction.config import HALLS, LIVE_MODES, MAX_AMOUNT, AuctionConfig
from cloud_nte.game.modules.auction.strategy import Funds, sea_price
from cloud_nte.game.modules.auction.templates import TARGETS, priced_targets
from cloud_nte.game.modules.auction.xiaozhi import deep_lot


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
    heart_floor: int
    wave_floor: int


RISKS = {
    "profit": Risk(
        (450_000, 180_000),
        (0, 2, 4, 7, 12),
        (95, 94, 85, 75, 50, 32),
        150_000,
        600_000,
        95,
        60,
    ),
    "red": Risk(
        (600_000, 220_000),
        (0, 2, 4, 8, 14),
        (108, 103, 90, 80, 55, 35),
        250_000,
        990_000,
        103,
        70,
    ),
}
HALL_MARGIN = {"珊瑚场": 280_000, "真珠场": 700_000}


def ruleset_for(settings):
    if settings.dividend_bid:
        return "dividend-10k"
    if settings.mode not in LIVE_MODES:
        return "fixed-2"
    if settings.hall == "真珠场":
        if settings.xiaozhi_red:
            return "pearl-27"
        return "pearl-21" if settings.mode == "red" else "pearl-20"
    return "coral-6"


def stop_reason(
    settings: AuctionConfig,
    *,
    matches: int,
    elapsed: float,
    reds: int,
    assets: int,
    spent: int,
    remaining: float | None = None,
    recover_cash: bool = False,
) -> str | None:
    if settings.red_policy == "sell_all" and settings.red_target:
        return "出售普通藏品时请取消红品目标或改选留红方式"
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
    if not recover_cash and assets < hall.minimum_assets:
        return "资产低于所选会场门槛"
    minimum = settings.dividend_bid or hall.entry_fee + (1 if settings.mode in LIVE_MODES else 0)
    if not recover_cash and assets - (settings.balance_floor or 0) < minimum:
        return "进场后无法保留设置的余额"
    if settings.spend_limit and settings.spend_limit - spent < max(minimum, 1000):
        return "剩余支出额度不足"
    return None


def spendable(settings: AuctionConfig, assets: int, spent: int) -> int:
    # The balance floor is a stop target checked before the next match. It is
    # deliberately not reserved during a live bid, so a high-value lot can be
    # pursued with the actual wallet and the run can stop after settlement.
    # A user-set spend limit remains a gross-charge cap. Resales and rewards
    # never replenish it.
    wallet = assets
    if settings.dividend_bid:
        wallet = min(settings.dividend_bid, assets - (settings.balance_floor or 0))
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


def _pearl_margin(mode, board, last, reds, gold):
    """Price unseen goods from our own consecutive observations only."""
    margin = HALL_MARGIN["真珠场"]
    if not last or reds is None or gold is None:
        return margin, False
    prior_red, prior_estimate = last.get("visible_red"), last.get("estimate")
    flat = (
        board.round_no >= 3
        and prior_estimate is not None
        and 0 <= board.estimate - prior_estimate < 50_000
        and prior_red is not None
        and reds <= prior_red
    )
    # Count only the reds seen on both turns. No premium from one busy frame.
    repeated = min(reds, prior_red or 0)
    if mode == "red" and repeated >= 4:
        return margin + min(3, repeated - 3) * 100_000, False
    support = 350_000 + reds * 100_000 + min(gold, 3) * 50_000
    if flat:
        support -= 100_000
    return min(margin, max(board.estimate, support)), flat and board.estimate < 500_000


def _red_scan_margin(board, previous, rows, reds, gold, margin):
    # Stitched rows measure confirmed coverage, not the warehouse capacity.
    # A single failed overlap cannot establish that the lot is small.
    prior = max((t.get("scanned_rows") or 0 for t in previous), default=0)
    depth = max(prior, rows)
    fade = max(0, 1_000_000 - board.estimate)
    if prior and depth <= 16 and fade:
        return margin - min(180_000, fade), "两次读盘均不超过 16 行，收紧估值"
    if (depth >= 21 and reds >= 3 and gold >= 5) or (depth >= 23 and reds >= 2):
        # The base count stops at ten. Value only the next five colours here.
        extra = min(5, max(0, reds + gold - 10))
        return max(900_000 + extra * 50_000, margin), "已核实多行且多红，按盘面争取"
    last = previous[-1]
    if (
        board.round_no >= 4
        and margin > 700_000
        and fade
        and last.get("estimate") is not None
        and 0 <= board.estimate - last["estimate"] < 100_000
        and reds <= (last.get("visible_red") or 0)
    ):
        return margin - min(margin - 700_000, fade), "未增红且估价趋稳，收回额外加价"
    return margin, None


def _last_round(previous, rd):
    return previous[-1] if previous and previous[-1].get("round_no") == rd - 1 else {}


def _xiaozhi_offer(settings, board, previous, reds, gold, rows, keepsakes, costs, available):
    """Defend the reveal, then price from this lot's own evidence only."""
    rd, shown = board.round_no, board.estimate
    last = _last_round(previous, rd)
    # Missing colours are not an empty board. Require two consecutive
    # observations before trimming any part of the unseen allowance.
    colors = (reds, gold, last.get("visible_red"), last.get("visible_gold"))
    comparable = (
        rd >= 3
        and not keepsakes
        and 0 < shown < 1_000_000
        and last.get("estimate") is not None
        and 0 <= last["estimate"] <= shown
        and all(type(n) is int and n >= 0 for n in colors)
    )
    sparse = comparable and max(colors) <= 2
    # A seam can fail on a deep board. A pair of short scans never
    # overrides a deeper verified scan from this lot.
    short_pair = (
        comparable
        and rows in (15, 16)
        and rows == last.get("scanned_rows")
        and all((t.get("scanned_rows") or 0) <= 16 for t in previous)
    )
    rows = rows or 0
    reds = reds or 0
    gold = gold or 0
    strong = deep_lot(shown, reds, gold, rows)
    # The estimate after R3 already includes the revealed items. The
    # remaining allowance comes from this lot's own confirmed depth and
    # red/gold count. Closed-lot references stay out of the live quote.
    if shown >= 1_500_000:
        allowance = 800_000
    elif shown >= 1_000_000:
        allowance = 1_100_000 if rows >= 15 and reds >= 2 else 700_000
    elif shown >= 700_000:
        allowance = 900_000 if rows >= 21 and reds >= 2 else 550_000
    elif shown >= 500_000:
        allowance = 900_000 if strong else 650_000 if rows >= 21 and reds >= 2 else 450_000
    else:
        allowance = 450_000 if rows >= 21 and reds >= 2 else 350_000
    # Named targets take the separate premium path in fixed_offer.
    if rd == 3 and not strong and allowance in (900_000, 1_100_000):
        allowance -= 100_000
    # After the reveal, never value a sub-1.5M lot higher than the same
    # board at 1.5M (where the unseen allowance falls to 800k).
    if rd >= 3 and 1_000_000 <= shown < 1_500_000:
        allowance = min(allowance, 2_300_000 - shown)
    if sparse:
        allowance -= 100_000
    discount = 96
    if settings.bid_aggressiveness == "aggressive":
        discount = 100
    elif shown >= 1_000_000 or strong:
        discount = 98
    elif shown >= 700_000:
        discount = 97
    if rd <= 2 and max(shown, last.get("estimate") or 0) < 1_000_000:
        base = settings.defense_bid
        if base is None:
            # Before the reveal, don't pay the red premium for a shallow or unread board.
            profile = "red" if rows >= 21 and reds >= 1 else "profit"
            floor = RISKS[profile].defense[0]
            # In red mode the currently revealed amount is part of the
            # opening defense floor. This keeps the first two rounds
            # competitive while remaining independent of past-lot prices.
            opening_floor = floor + shown if profile == "red" else floor
            base = max(
                opening_floor, min(floor + shown, 1_100_000, (shown + allowance) * 85 // 100)
            )
        gross = base * (100 + RISKS["red"].raises[rd - 1]) // 100
        reason = "小吱守到第三轮揭示"
        if keepsakes:
            # The bowl or suitcase is already inside the revealed value.
            # Use the same independent estimate as a decisive round, once.
            gross = max(gross, (shown + allowance) * discount // 100)
            reason = "已确认" + "、".join(sorted(keepsakes)) + "，提前按本方估价争取"
    else:
        # A field multiplier is not a cash amount. Reprice from the actual
        # reveal each round, without a flat bonus or a ratchet on our last bid.
        stalled = (
            rd >= 4
            and not strong
            and last.get("estimate") is not None
            and 0 <= shown - last["estimate"] < 100_000
        )
        # Two reds just qualify as a deep lot. If another full round
        # yields exactly the same evidence, retire only the depth premium.
        flat_pair = (
            rd >= 4
            and strong
            and not keepsakes
            and shown < 1_000_000
            and shown == last.get("estimate")
            and reds == last.get("visible_red") == 2
            and gold == last.get("visible_gold")
            and rows == last.get("scanned_rows")
        )
        if stalled:
            allowance = min(allowance, 400_000)
        elif flat_pair:
            allowance = min(allowance, HALL_MARGIN["真珠场"])
        reason = "小吱揭示后重估" if rd == 3 else "估价决胜"
        if sparse:
            reason = "连续两轮红金各至多两件，收紧未揭估值"
        if stalled and allowance:
            reason = "小吱后轮收紧未揭估值"
        elif flat_pair:
            reason = "两红深仓连续两轮未变化，收回深仓加价"
        if short_pair:
            limit = 350_000
            if rd >= 4 and shown == last["estimate"] and colors[:2] == colors[2:]:
                # Ease from 350k to 250k without making a higher reveal
                # worth less. The sparse discount never stacks with this cap.
                limit = min(limit, max(250_000, 700_000 - shown))
            if allowance > limit:
                allowance = limit
                reason = f"连续两轮仅核实 {rows} 行，收紧未揭估值"
        gross = (shown + allowance) * discount // 100
        if shown >= 2_000_000:
            reason = "已揭大仓，按货值争取"
    ceiling = max(0, min(available, gross - costs))
    bid = price_with_tail(ceiling, ceiling, rd, board.field == "天黑了")
    return Offer(bid, ceiling, shown + allowance, reason)


def fixed_offer(
    settings,
    board,
    *,
    starting,
    spent,
    history,
    reds,
    gold,
    instruments=0,
    targets=(),
    scanned_rows=None,
    reference=None,
):
    """Use only paired observations and verified earlier turns of this lot."""
    rd, estimate = board.round_no, board.estimate
    if settings.dividend_bid:
        if type(rd) is not int or not 1 <= rd <= 6:
            raise ValueError("未核对分红轮次")
        if spendable(settings, board.assets, spent) < settings.dividend_bid:
            return Offer(0, 0, estimate, "余额或预算不足固定出价")
        return Offer(settings.dividend_bid, settings.dividend_bid, estimate, "海贝场固定出价")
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
    price_keepsakes = settings.xiaozhi_red and rd <= 5
    known = set(priced_targets(targets, estimate, keepsakes=price_keepsakes))
    for turn in previous:
        known.update(
            priced_targets(turn.get("targets", ()), turn.get("estimate"), keepsakes=price_keepsakes)
        )
    large = estimate >= 1_000_000
    decisive = (
        rd >= 3
        or large
        or known
        or any((t.get("estimate") or 0) >= 1_000_000 for t in previous)
        or (settings.helper == "哈尼娅" and (rd >= 2 or reds or estimate >= 500_000))
    )
    dark = board.field == "天黑了"
    costs = HALLS[settings.hall].entry_fee + instruments
    available = min(MAX_AMOUNT, spendable(settings, board.assets, spent))
    if price_keepsakes and known.isdisjoint(TARGETS):
        return _xiaozhi_offer(
            settings, board, previous, reds, gold, scanned_rows, known, costs, available
        )
    # Price even a named target from our own board. Rival bids and rank
    # cannot adjust the valuation, premium or timing of a normal offer.
    last = _last_round(previous, rd)
    margin = HALL_MARGIN[settings.hall]
    flat = False
    scan_reason = None
    if pearl and not known and 2 <= rd <= 5:
        margin, flat = _pearl_margin(settings.mode, board, last, reds, gold)
        if settings.mode == "red" and scanned_rows and last and None not in (reds, gold):
            margin, scan_reason = _red_scan_margin(
                board, previous, scanned_rows, reds, gold, margin
            )
    span = 1_500_000 if pearl else 600_000
    remaining = min(span, max(0, 1_000_000 + span - estimate))
    depth = min(10, (reds or 0) + (gold or 0)) * 50_000
    value = max(estimate, depth) + margin * remaining // span
    raise_pct = risk.raises[min(rd, 5) - 1]
    bonus = 0
    if board.field in ("金色加倍", "加倍!!!", "加倍！！！"):
        bonus = 450_000 if pearl else 250_000
    discount = 85 if board.field == "福利多多" and not known and estimate < 5_000_000 else 100

    if not decisive:
        base = settings.defense_bid or risk.defense[0 if pearl else 1]
        cap = base * (100 + raise_pct) * discount // 10_000 + bonus - costs
        ceiling = max(0, min(cap, available))
        return Offer(price_with_tail(ceiling, ceiling, rd, dark), ceiling, value, "试探防守")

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
    cap = max(0, gross + bonus - costs)
    # Don't discount confirmed valuables below 95% of the revealed value
    # on the 小吱 route unless the user supplied their own premium.
    if (
        settings.xiaozhi_red
        and known
        and ("碧波天垂" not in known or settings.wave_bonus is None)
        and ("永恒之心" not in known or settings.heart_bonus is None)
    ):
        cap = max(cap, estimate * 95 // 100 - costs)
    ceiling = min(available, cap)
    if rd == 6:
        # A verified tie is only an eligibility check. Increment our own bid.
        rival = previous_rival(history, board.field, rd)
        own = history[-1].get("bid") if history else None
        if not own or rival != own:
            return Offer(0, ceiling, value, "加赛资格未核实")
        amount = own + 1 if own < ceiling else 0
        return Offer(amount, ceiling, value, "并列加赛" if amount else "加赛超过上限", rival)

    if known:
        reason = "已确认" + "、".join(sorted(known)) + "，按本方估价争取"
        return Offer(price_with_tail(ceiling, ceiling, rd, dark), ceiling, value, reason)

    # Pace ordinary offers against the intrinsic cap, before applying the
    # wallet. A small wallet is a hard maximum, not another discount.
    pct, reason = 100, "估价决胜"
    if pearl and last:
        strong = large or (estimate >= 500_000 and (reds or 0) >= 3)
        if flat and (reds or 0) <= 3:
            pct, reason = 90, "估价停涨且未增红，收紧报价"
        elif strong:
            if settings.bid_aggressiveness != "aggressive":
                pct = 96 if rd < 4 else 98 if rd == 4 else 100
            reason = "高估价或多红，按盘面争取"
        else:
            pct = 92 if rd < 4 else 96 if rd == 4 else 100
    amount = min(ceiling, cap * pct // 100)
    return Offer(price_with_tail(amount, ceiling, rd, dark), ceiling, value, scan_reason or reason)
