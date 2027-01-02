"""Find the purchase that a refund gives back."""

import re
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass

from ledger.matching.pairs import unique_pairs
from ledger.models import Category, Transaction, are_two_accounts

DAYS_TO_REFUND = 180
_WORD = re.compile("[A-Z]{4,}")
# They say how the money moved, not who sent it.
_NOT_A_NAME = {
    "ACHCR",
    "ACHDR",
    "BILL",
    "ECOM",
    "FROM",
    "HDFC",
    "ICICI",
    "IMPS",
    "NEFT",
    "ONLINE",
    "PAYMENT",
    "PAYMENTS",
    "REFUND",
    "RTGS",
    "SBIN",
    "TRANSFER",
    "TRXN",
    "UTIB",
    "YESB",
}


@dataclass(frozen=True, slots=True)
class Refund:
    credit: Transaction
    purchase: Transaction

    @property
    def reason(self) -> str:
        days = (
            self.credit.transaction_date - self.purchase.transaction_date
        ).days
        return f"Same amount and name, {days} days later"


def match_refunds(
    credits: Iterable[Transaction],
    purchases: Iterable[Transaction],
    category_of: Callable[[Transaction], Category | None],
    rejected: frozenset[tuple[int, int]] = frozenset(),
) -> list[Refund]:
    """Pair a refund with the closest earlier purchase of the same amount.

    Both are in one account and name the same shop. Money that comes back
    without a name stays open, because friends return equal amounts too.
    """
    by_amount = defaultdict(list)
    for row in purchases:
        if _is_purchase(row, category_of(row)):
            by_amount[row.institution_code, row.amount, row.currency].append(
                row
            )
    credits = [row for row in credits if row.amount]
    pairs = unique_pairs(
        {
            row.transaction_id: [
                (purchase.transaction_id, days)
                for purchase in by_amount[
                    row.institution_code, row.amount, row.currency
                ]
                if 0
                <= (
                    days := (
                        row.transaction_date - purchase.transaction_date
                    ).days
                )
                <= DAYS_TO_REFUND
                and not are_two_accounts(row, purchase)
                and _same_shop(row, purchase)
                and (row.transaction_id, purchase.transaction_id)
                not in rejected
            ]
            for row in credits
        }
    )
    by_id = {
        row.transaction_id: row for rows in by_amount.values() for row in rows
    }
    return [
        Refund(row, by_id[pairs[row.transaction_id][0]])
        for row in credits
        if row.transaction_id in pairs
    ]


def _is_purchase(row: Transaction, category: Category | None) -> bool:
    if category is None:
        # In a bank account only a rule or a person knows what a shop is.
        return row.statement_type == "credit_card"
    return (
        category.type == "expense"
        and category.sub_category != "Family support"
    )


def _same_shop(credit: Transaction, purchase: Transaction) -> bool:
    name = _names(credit)[:1]
    names = _names(purchase)
    if purchase.statement_type == "credit_card":
        # A card row begins with the shop. Its last words are only a city.
        names = names[:1]
    return any(
        one.startswith(other) or other.startswith(one)
        for one in name
        for other in names
    )


def _names(row: Transaction) -> list[str]:
    return [
        word
        for word in _WORD.findall(row.description.upper())
        if word not in _NOT_A_NAME
    ]
