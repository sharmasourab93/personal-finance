"""Invented sweeps: how much of a returned amount is interest."""

from datetime import date, timedelta
from decimal import Decimal

import pytest

from ledger.matching.deposits import DepositMove, estimate_interest

START = date(2025, 6, 1)


def move(key, kind, amount, days=0, *, interest=None, emergency=True):
    return DepositMove(
        source=("source_tracker", key),
        account=("example_bank", emergency),
        transaction_date=START + timedelta(days=days),
        kind=kind,
        amount=Decimal(amount),
        interest=None if interest is None else Decimal(interest),
    )


def interest(*moves):
    found = estimate_interest(moves).interest
    return {key: amount for (_, key), amount in found.items()}


@pytest.mark.parametrize(
    ("amount", "expected"),
    [
        ("20150", 150),  # In fives of thousands.
        ("41200", 1200),  # More than one thousand, and still believable.
        ("8240", 240),  # 3,240 on 5,000 is not, so thousands are used.
        ("50000", 0),
        ("20150.50", "150.50"),
    ],
)
def test_round_amount_without_a_known_deposit(amount, expected):
    assert interest(move("r", "returned", amount)) == {"r": Decimal(expected)}


@pytest.mark.parametrize("amount", ["700", "1900"])
def test_unclear_amount_is_left_to_a_person(amount):
    result = estimate_interest([move("r", "returned", amount)])
    assert result.interest == {("source_tracker", "r"): None}
    assert result.found_by == {"unclear": 1}


def test_whole_deposit_wins_over_the_round_amount():
    result = estimate_interest(
        [
            move("p", "placed", 200000),
            # The round amount would give 2,000.
            move("r", "returned", 212000, 365),
        ]
    )
    assert result.interest == {("source_tracker", "r"): Decimal(12000)}
    assert result.found_by == {"deposit": 1}


def test_the_rest_of_a_deposit_is_known_after_a_part_came_back():
    assert interest(
        move("p", "placed", 90000),
        move("r1", "returned", 40500, 100),
        # The round amount would give the same, but not know the deposit.
        move("r2", "returned", 53200, 365),
    ) == {"r1": Decimal(500), "r2": Decimal(3200)}


def test_two_deposits_that_fit_are_not_a_proof():
    # 100,000 and 101,000 are both believable, so the round amount decides.
    result = estimate_interest(
        [
            move("p1", "placed", 100000),
            move("p2", "placed", 101000),
            move("r", "returned", 106000, 365),
        ]
    )
    assert result.found_by == {"round_amount": 1}


def test_typed_interest_is_used_but_never_estimated():
    result = estimate_interest(
        [
            move("p", "placed", 50000),
            move("r1", "returned", 20900, 200, interest=900),
            # What is left is 30,000 only because the typed amount counted.
            move("r2", "returned", 31800, 365),
        ]
    )
    assert result.interest == {("source_tracker", "r2"): Decimal(1800)}
    assert result.found_by == {"typed": 1, "deposit": 1}


def test_other_money_is_not_mixed_in():
    result = estimate_interest(
        [
            move("p", "placed", 200000, emergency=False),
            move("r", "returned", 212000, 365),
        ]
    )
    assert result.found_by == {"round_amount": 1}


def test_order_of_the_rows_does_not_matter():
    moves = [
        move("p", "placed", 60000),
        move("r1", "returned", 20200, 90),
        move("r2", "returned", 41500, 300),
    ]
    assert interest(*moves) == interest(*reversed(moves))
