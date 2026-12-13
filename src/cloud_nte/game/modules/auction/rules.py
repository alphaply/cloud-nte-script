"""Adjudicate *revealed* simultaneous bids. Kept out of the live decision inputs."""

from dataclasses import dataclass

from cloud_nte.game.modules.auction.config import MAX_AMOUNT

# Integer tenths. Equality with the threshold does not win.
MULTIPLIERS = (20, 16, 13, 11)
SEATS = (0, 1, 2, 3)


def winning_threshold(number: int, highest_rival: int, step: int = 1) -> int:
    """Smallest grid price strictly clearing a given rival bid in rounds 1–5."""
    if not 1 <= number <= 5 or highest_rival < 0 or step < 1:
        raise ValueError("竞价轮次、对手价格或报价步长无效")
    ratio = (*MULTIPLIERS, 10)[number - 1]
    return (highest_rival * ratio // (10 * step) + 1) * step


@dataclass(frozen=True)
class RevealedRound:
    number: int
    bids: tuple[int | None, ...]
    eligible_next: tuple[int, ...]
    winner: int | None = None

    @property
    def finished(self) -> bool:
        return not self.eligible_next

    @property
    def price(self) -> int:
        return self.bids[self.winner] if self.winner is not None else 0


def resolve(bids: tuple[int | None, ...], previous: RevealedRound | None = None) -> RevealedRound:
    """None means already out. Zero is the *effect* of confirmed withdrawal only."""
    number = previous.number + 1 if previous else 1
    active = previous.eligible_next if previous else SEATS
    if not active or number > 6 or len(bids) != len(SEATS):
        raise ValueError("回合已结束或座位数不符")
    for seat, bid in enumerate(bids):
        if seat not in active:
            if bid is not None:
                raise ValueError("未获得本轮竞价资格")
        elif type(bid) is not int or not 0 <= bid <= MAX_AMOUNT:
            raise ValueError("出价缺失或金额无效")
        elif number == 6 and bid and bid < previous.bids[seat]:
            raise ValueError("加赛出价不能低于第五轮本人出价")
    ranked = sorted((bid, seat) for seat, bid in enumerate(bids) if bid)
    if not ranked:
        return RevealedRound(number, bids, ())
    high, leader = ranked[-1]
    runner_up = ranked[-2][0] if len(ranked) > 1 else 0
    if number <= 4 and high < winning_threshold(number, runner_up):
        return RevealedRound(number, bids, tuple(i for i in active if bids[i]))
    if number == 5 and high == runner_up:
        return RevealedRound(number, bids, tuple(i for i in active if bids[i] == high))
    return RevealedRound(number, bids, (), leader if high > runner_up else None)


def net_result(
    *, won: bool, value: int, price: int, reward: int, fee: int, instruments: int
) -> int:
    """Value already includes field effects. Reward is credited only if observed."""
    amounts = value, price, reward, fee, instruments
    if type(won) is not bool or any(type(x) is not int or x < 0 for x in amounts):
        raise ValueError("结算金额未核实")
    if (won and (not price or reward)) or (not price and reward):
        raise ValueError("成交与奖励信息冲突")
    return (value - price if won else reward) - fee - instruments
