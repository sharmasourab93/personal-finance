"""Find the bank row of each loan instalment, and split it."""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from ledger.matching.pairs import unique_pairs
from ledger.models import Transaction

# The bank can take a little on top of the schedule. More is not a fee.
_LARGEST_FEE = Decimal("0.01")

PRINCIPAL = ("loan repayment", "Loan", "Principal")
EXTRA = ("loan repayment", "Loan", "Extra repayment")
INTEREST = ("expense", "Loan cost", "Interest")
FEE = ("expense", "Loan cost", "Fee")

Part = tuple[tuple[str, str, str], Decimal]
"""A category and its share of the payment."""


@dataclass(frozen=True, slots=True)
class Instalment:
    key: str
    month: date
    payment: Decimal
    principal: Decimal
    interest: Decimal
    extra: Decimal
    # The bank row that a person named, if there is one.
    source_record_id: int | None = None


def match_instalments(
    instalments: Iterable[Instalment],
    rows: Mapping[int, Transaction],
) -> dict[str, Transaction]:
    """Use the row that the schedule names, then the only one of the month.

    ``rows`` holds the whole payments to a loan by their statement row.
    """
    instalments = list(instalments)
    found = {
        item.key: rows[item.source_record_id]
        for item in instalments
        if item.source_record_id in rows
    }
    used = {row.transaction_id for row in found.values()}
    pairs = unique_pairs(
        {
            item.key: [
                (row, 0)
                for row in rows.values()
                if row.transaction_id not in used
                and (row.transaction_date.year, row.transaction_date.month)
                == (item.month.year, item.month.month)
                and parts_of(item, row.amount) is not None
            ]
            for item in instalments
            if item.source_record_id is None
        }
    )
    return found | {key: row for key, (row, _) in pairs.items()}


def parts_of(item: Instalment, paid: Decimal) -> list[Part] | None:
    """The parts of a payment. None when the schedule does not explain it."""
    rest = paid - item.payment
    extra = item.extra if item.extra <= rest else Decimal(0)
    fee = rest - extra
    if not 0 <= fee <= item.payment * _LARGEST_FEE:
        return None
    return [
        (category, amount)
        for category, amount in (
            (PRINCIPAL, item.principal),
            (EXTRA, extra),
            (INTEREST, item.interest),
            (FEE, fee),
        )
        if amount
    ]
