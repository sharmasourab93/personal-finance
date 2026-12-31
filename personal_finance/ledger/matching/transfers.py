"""Find both sides of card bills and of transfers between own accounts."""

import logging
import re
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from types import MappingProxyType

from ledger.logs import log_event
from ledger.matching.pairs import unique_pairs
from ledger.models import Transaction

logger = logging.getLogger(__name__)

DAYS_TO_CARD = 5
DAYS_TO_BANK = 3
# Better evidence than any number of days.
_SAME_REFERENCE = -1
# Shorter numbers can be dates, amounts or branch codes.
_REFERENCE = re.compile(r"\d{9,}")


@dataclass(frozen=True, slots=True)
class Transfer:
    paid: Transaction
    received: Transaction
    same_reference: bool = False

    @property
    def reason(self) -> str:
        if self.same_reference:
            return "Same reference and amount"
        return f"Same amount, {_days(self.paid, self.received)} days apart"


def match_transfers(
    transactions: Iterable[Transaction],
    rejected: frozenset[tuple[int, int]] = frozenset(),
    text_says: Mapping[int, bool] = MappingProxyType({}),
) -> list[Transfer]:
    """Pair bank payments with card credits first, then with bank credits.

    The same reference number on both sides comes first, and no text can
    speak against it. After that the closest day is the best evidence.

    A pair that a person rejected is never suggested again. ``text_says`` tells
    for some rows whether their description is a transfer. When it is something
    else, such as interest, the other side must say that it is a transfer.
    """

    def is_likely(paid: Transaction, received: Transaction) -> bool:
        said = {
            text_says.get(paid.transaction_id),
            text_says.get(received.transaction_id),
        }
        return False not in said or True in said

    rows = list(transactions)
    payments = [
        row
        for row in rows
        if row.statement_type == "bank_account" and row.direction == "debit"
    ]
    credits = [row for row in rows if row.direction == "credit"]
    to_cards = _match(
        payments,
        [row for row in credits if row.statement_type == "credit_card"],
        DAYS_TO_CARD,
        rejected,
        is_likely,
    )
    used = {pair.paid.transaction_id for pair in to_cards}
    to_banks = _match(
        [row for row in payments if row.transaction_id not in used],
        [row for row in credits if row.statement_type == "bank_account"],
        DAYS_TO_BANK,
        rejected,
        is_likely,
        lambda paid, received: (
            paid.institution_code != received.institution_code
        ),
    )
    log_event(
        logger,
        "transfers_compared",
        payments=len(payments),
        credits=len(credits),
        rejected_before=len(rejected),
        card_payments=len(to_cards),
        own_transfers=len(to_banks),
        same_reference=sum(
            pair.same_reference for pair in to_cards + to_banks
        ),
    )
    return to_cards + to_banks


def _match(
    payments: list[Transaction],
    credits: list[Transaction],
    days: int,
    rejected: frozenset[tuple[int, int]],
    is_likely: Callable[[Transaction, Transaction], bool],
    may_pair: Callable[[Transaction, Transaction], bool] = (
        lambda paid, received: True
    ),
) -> list[Transfer]:
    by_amount = defaultdict(list)
    for row in credits:
        by_amount[row.amount, row.currency].append(row)
    references = {
        row.transaction_id: set(_REFERENCE.findall(row.description))
        for row in [*payments, *credits]
    }

    def rank(paid: Transaction, received: Transaction) -> int | None:
        if (
            _days(paid, received) > days
            or not may_pair(paid, received)
            or (paid.transaction_id, received.transaction_id) in rejected
        ):
            return None
        if (
            references[paid.transaction_id]
            & references[received.transaction_id]
        ):
            return _SAME_REFERENCE
        return _days(paid, received) if is_likely(paid, received) else None

    candidates = {
        paid.transaction_id: [
            (received.transaction_id, found)
            for received in by_amount[paid.amount, paid.currency]
            if (found := rank(paid, received)) is not None
        ]
        for paid in payments
        if paid.amount
    }
    by_id = {row.transaction_id: row for row in [*payments, *credits]}
    return [
        Transfer(by_id[paid], by_id[received], found == _SAME_REFERENCE)
        for paid, (received, found) in unique_pairs(candidates).items()
    ]


def _days(paid: Transaction, received: Transaction) -> int:
    return abs((paid.transaction_date - received.transaction_date).days)
