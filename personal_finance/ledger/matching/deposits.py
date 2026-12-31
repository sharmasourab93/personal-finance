"""Estimate how much of a returned sweep deposit is interest.

The bank pays the deposit and its interest back as one amount, and does not say
which deposit it closed. Money goes into sweep deposits in round amounts, so
what is left over is interest.
"""

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from ledger.models import SourceKey

# Sweeps move money in fives of thousands. Older ones used thousands.
_UNITS = (Decimal(5000), Decimal(1000))
# Interest above this part of the deposit is not believable.
_MOST_INTEREST = Decimal("0.10")
# Percent a year. A deposit that is closed early still earns the lower one.
_LOWEST_RATE = Decimal("0.015")
_HIGHEST_RATE = Decimal("0.10")
# A deposit that is closed within a week earns nothing.
_DAYS_WITHOUT_INTEREST = 7


@dataclass(frozen=True, slots=True)
class DepositMove:
    """Money that a bank row moved into or out of a sweep deposit."""

    source: SourceKey
    account: tuple[str, bool]
    transaction_date: date
    kind: str
    amount: Decimal
    # What a person typed. It is always right.
    interest: Decimal | None = None


@dataclass(slots=True)
class _Deposit:
    placed_on: date
    left: Decimal


@dataclass(frozen=True, slots=True)
class InterestEstimates:
    """The interest of each return. None means that a person must look."""

    interest: dict[SourceKey, Decimal | None]
    # How each one was found, for the log.
    found_by: Counter[str]


def estimate_interest(moves: Iterable[DepositMove]) -> InterestEstimates:
    """Leave out the returns whose interest a person typed."""
    deposits: dict[tuple[str, bool], list[_Deposit]] = {}
    interest: dict[SourceKey, Decimal | None] = {}
    found_by: Counter[str] = Counter()
    # What was placed on a day comes before what came back on it.
    for move in sorted(
        moves, key=lambda m: (m.transaction_date, m.kind != "placed", m.source)
    ):
        own = deposits.setdefault(move.account, [])
        if move.kind == "placed":
            own.append(_Deposit(move.transaction_date, move.amount))
            continue
        if move.interest is not None:
            principal, how = move.amount - move.interest, "typed"
        elif (whole := _whole_deposit(move, own)) is not None:
            principal, how = whole, "deposit"
        elif (rounded := _round_amount(move.amount)) is not None:
            principal, how = rounded, "round_amount"
        else:
            interest[move.source] = None
            found_by["unclear"] += 1
            continue
        found_by[how] += 1
        if how != "typed":
            interest[move.source] = move.amount - principal
        _take(move, principal, own)
    return InterestEstimates(interest, found_by)


def _whole_deposit(
    move: DepositMove, deposits: list[_Deposit]
) -> Decimal | None:
    """What was left of one deposit, if only one amount fits."""
    fits = {d.left for d in deposits if d.left and _fits(move, d, d.left)}
    return fits.pop() if len(fits) == 1 else None


def _round_amount(amount: Decimal) -> Decimal | None:
    for unit in _UNITS:
        principal = amount - amount % unit
        if principal and amount - principal <= principal * _MOST_INTEREST:
            return principal
    return None


def _take(
    move: DepositMove, principal: Decimal, deposits: list[_Deposit]
) -> None:
    """Take it from the newest deposit that fits, as banks do.

    None fits when the deposit is older than the ledger.
    """
    for deposit in reversed(deposits):
        if deposit.left >= principal and _fits(move, deposit, principal):
            deposit.left -= principal
            return


def _fits(move: DepositMove, deposit: _Deposit, principal: Decimal) -> bool:
    """Whether the rest is believable interest for the days it was held."""
    interest = move.amount - principal
    days = (move.transaction_date - deposit.placed_on).days
    if interest == 0:
        return 0 <= days <= _DAYS_WITHOUT_INTEREST
    year = principal * days / 365
    # Banks round to the rupee.
    return (
        interest > 0
        and year * _LOWEST_RATE - 1 <= interest <= year * _HIGHEST_RATE + 1
    )
