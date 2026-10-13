"""Money parsing helpers for statement readers.

The helpers keep all monetary values as ``Decimal`` to avoid floating point
rounding errors in financial data.
"""

from __future__ import annotations

from decimal import Decimal


def parse_money(value: str) -> Decimal:
    """Parse a statement amount into a ``Decimal``."""

    sanitized = (
        value.replace(",", "")
        .replace("₹", "")
        .replace("`", "")
        .strip()
    )
    return Decimal(sanitized)


def signed_amount(amount: Decimal, direction: str) -> Decimal:
    """Return debit-positive and credit-negative signed amounts."""

    return -amount if direction == "credit" else amount
