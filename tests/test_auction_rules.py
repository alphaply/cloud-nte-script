import pytest

from cloud_nte.game.modules.auction.config import HALLS
from cloud_nte.game.modules.auction.rules import net_result, resolve


def tied_through(n):
    previous = None
    for _ in range(n):
        previous = resolve((100, 100, 100, 100), previous)
    return previous


@pytest.mark.parametrize(
    ("number", "threshold"), [(1, 200000), (2, 160000), (3, 130000), (4, 110000)]
)
def test_early_hammer_needs_strict_excess(number, threshold):
    previous = tied_through(number - 1)
    for high in (threshold - 1, threshold):
        assert not resolve((high, 100000, 80, 1), previous).finished
    won = resolve((100000, threshold + 1, 25, 70), previous)
    assert won.finished and won.winner == 1 and won.price == threshold + 1
    with pytest.raises(ValueError):
        resolve((1, 1, 1, 1), won)


def test_fifth_round_tie_restricts_sixth_and_repeated_tie_is_unsold():
    previous = tied_through(4)
    won = resolve((102, 102, 104, 105), previous)
    assert won.winner == 3 and won.price == 105
    tie = resolve((105, 98, 105, 100), previous)
    assert tie.eligible_next == (0, 2)
    with pytest.raises(ValueError, match="资格"):
        resolve((105, 106, 107, None), tie)
    with pytest.raises(ValueError, match="第五轮"):
        resolve((104, None, 107, None), tie)
    sixth = resolve((105, None, 105, None), tie)
    assert sixth.finished and sixth.winner is None and sixth.price == 0
    assert resolve((106, None, 105, None), tie).winner == 0


def test_withdrawal_eliminates_and_unknown_bids_are_not_zero():
    first = resolve((0, 50, 50, 0))
    assert first.eligible_next == (1, 2)
    with pytest.raises(ValueError):
        resolve((30, 50, 50, None), first)
    assert resolve((None, 0, 50, None), first).winner == 2
    with pytest.raises(ValueError):
        resolve((None, 0, 0, 0))
    assert resolve((0, 0, 0, 0)).finished


def test_costs_accumulate_even_on_loss_and_unsold():
    assert [(hall.minimum_assets, hall.entry_fee) for hall in HALLS.values()] == [
        (0, 0),
        (1_000_000, 5_000),
        (5_000_000, 20_000),
    ]
    costs = dict(fee=5000, instruments=3000, value=150000)
    assert net_result(won=True, price=140000, reward=0, **costs) == 2000
    assert net_result(won=False, price=170000, reward=2000, **costs) == -6000
    assert net_result(won=False, price=0, reward=0, **costs) == -8000
    with pytest.raises(ValueError):
        net_result(won=True, price=140000, reward=5000, **costs)
    with pytest.raises(ValueError):
        net_result(won=False, price=140000, reward=None, **costs)
