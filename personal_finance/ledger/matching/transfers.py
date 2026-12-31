"""Find both sides of card bills and of transfers between own accounts."""

import logging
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


@dataclass(frozen=True, slots=True)
class Transfer:
    paid: Transaction
    received: Transaction

    @property
    def days(self) -> int:
        return _days(self.paid, self.received)


def match_transfers(
    transactions: Iterable[Transaction],
    rejected: frozenset[tuple[int, int]] = frozenset(),
    text_says: Mapping[int, bool] = MappingProxyType({}),
) -> list[Transfer]:
    """Pair bank payments with card credits first, then with bank credits.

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
        lambda paid, received: (
            paid.institution_code != received.institution_code
            and is_likely(paid, received)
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
    )
    return to_cards + to_banks


def _match(
    payments: list[Transaction],
    credits: list[Transaction],
    days: int,
    rejected: frozenset[tuple[int, int]],
    fits: Callable[[Transaction, Transaction], bool],
) -> list[Transfer]:
    by_amount = defaultdict(list)
    for row in credits:
        by_amount[row.amount, row.currency].append(row)
    candidates = {
        paid.transaction_id: [
            # The closest day is the best evidence.
            (received.transaction_id, _days(paid, received))
            for received in by_amount[paid.amount, paid.currency]
            if _days(paid, received) <= days
            and fits(paid, received)
            and (paid.transaction_id, received.transaction_id) not in rejected
        ]
        for paid in payments
        if paid.amount
    }
    by_id = {row.transaction_id: row for row in [*payments, *credits]}
    return [
        Transfer(by_id[paid], by_id[received])
        for paid, (received, _) in unique_pairs(candidates).items()
    ]


def _days(paid: Transaction, received: Transaction) -> int:
    return abs((paid.transaction_date - received.transaction_date).days)
