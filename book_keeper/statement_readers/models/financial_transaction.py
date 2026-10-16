"""Canonical transaction model for all financial statement readers.

Core algorithm:
1. Bank-specific readers parse their native PDF structure into raw values.
2. Readers normalize those values into this stable data contract.
3. The API serializes this model into dictionaries without leaking parser
   internals or requiring downstream consumers to know the source format.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from math import isfinite
from typing import Any, Literal

from book_keeper.statement_readers.exceptions import StatementValidationError

TransactionDirection = Literal["credit", "debit", "investment", "unknown"]


@dataclass(frozen=True, slots=True)
class FinancialTransaction:
    """Represents one normalized financial transaction."""

    source_uri: str
    source_type: str
    institution: str
    institution_key: str
    transaction_date: date
    description: str
    amount: Decimal
    currency: str
    direction: TransactionDirection
    signed_amount: Decimal
    account_identifier: str | None = None
    posted_date: date | None = None
    category: str | None = None
    reward_points: int | None = None
    reference_number: str | None = None
    asset_name: str | None = None
    isin: str | None = None
    units: Decimal | None = None
    nav: Decimal | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        """Enforce date and exact monetary types before serialization."""

        if not isinstance(self.transaction_date, date) or isinstance(
            self.transaction_date, datetime
        ):
            raise StatementValidationError("transaction_date must be a date")
        for field_name in ("amount", "signed_amount"):
            value = getattr(self, field_name)
            if not isinstance(value, Decimal) or not value.is_finite():
                raise StatementValidationError(
                    f"{field_name} must be a finite Decimal"
                )

    def to_dict(self) -> dict[str, Any]:
        """Return ISO date strings and float amounts at the payload boundary."""

        return {
            "source_uri": self.source_uri,
            "source_type": self.source_type,
            "institution": self.institution,
            "institution_key": self.institution_key,
            "account_identifier": self.account_identifier,
            "transaction_date": self.transaction_date.isoformat(),
            "posted_date": (
                self.posted_date.isoformat() if self.posted_date else None
            ),
            "description": self.description,
            "amount": self._payload_amount(self.amount, "amount"),
            "currency": self.currency,
            "direction": self.direction,
            "signed_amount": self._payload_amount(
                self.signed_amount, "signed_amount"
            ),
            "category": self.category,
            "reward_points": self.reward_points,
            "reference_number": self.reference_number,
            "asset_name": self.asset_name,
            "isin": self.isin,
            "units": str(self.units) if self.units is not None else None,
            "nav": str(self.nav) if self.nav is not None else None,
            "metadata": self.metadata,
        }

    @staticmethod
    def _payload_amount(value: Decimal, field_name: str) -> float:
        """Convert exact money into a finite JSON number without changing it."""

        result = float(value)
        if not isfinite(result):
            raise StatementValidationError(
                f"{field_name} cannot be represented as a finite payload float"
            )
        return result
