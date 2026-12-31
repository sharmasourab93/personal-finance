"""Synthetic records for the ledger tests."""

from datetime import date
from decimal import Decimal
from itertools import count

from ledger.categories.book import CategoryBook
from ledger.models import Category, Evidence, Transaction

_ids = count(1)
DAY = date(2025, 6, 10)

NAMES = (
    ("expense", "Food: essential", "Ration", False),
    ("expense", "Food: essential", "Milk", False),
    ("expense", "Not sure", "Not sure", False),
    ("expense", "Miscellaneous", "Automatic other expense", False),
    ("income", "Bank interest", "Savings account", False),
    ("other", "Not classified", "Money in", False),
    ("other", "Not classified", "Money out", False),
    ("refund", "Not sure", "Not sure", False),
    ("self transfer", "Card payment", "Card payment", True),
)


def book() -> CategoryBook:
    return CategoryBook(
        Category(number, *name) for number, name in enumerate(NAMES, 1)
    )


def evidence(key, amount=100, day=DAY, reference="", **values) -> Evidence:
    return Evidence(
        **{
            "key": key,
            "institution_code": "bank_a",
            "transaction_date": day,
            "direction": "debit",
            "amount": Decimal(amount),
            "currency": "INR",
            "description": "EXAMPLE",
            "reference": reference,
            **values,
        }
    )


def transaction(amount=100, day=DAY, **values) -> Transaction:
    number = next(_ids)
    return Transaction(
        **{
            "transaction_id": number,
            "institution_code": "bank_a",
            "statement_type": "bank_account",
            "transaction_date": day,
            "direction": "debit",
            "amount": Decimal(amount),
            "currency": "INR",
            "description": "EXAMPLE",
            "match_state": "statement only",
            "source_record_id": number,
            **values,
        }
    )
