"""Canonical transaction model for all financial statement readers.

Core algorithm:
1. Bank-specific readers parse their native PDF structure into raw values.
2. Readers normalize those values into this stable data contract.
3. The API serializes this model into dictionaries without leaking parser
   internals or requiring downstream consumers to know the source format.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any, Literal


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

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-safe dictionary for API responses."""

        return {
            "source_uri": self.source_uri,
            "source_type": self.source_type,
            "institution": self.institution,
            "institution_key": self.institution_key,
            "account_identifier": self.account_identifier,
            "transaction_date": self.transaction_date.isoformat(),
            "posted_date": self.posted_date.isoformat()
            if self.posted_date
            else None,
            "description": self.description,
            "amount": str(self.amount),
            "currency": self.currency,
            "direction": self.direction,
            "signed_amount": str(self.signed_amount),
            "category": self.category,
            "reward_points": self.reward_points,
            "reference_number": self.reference_number,
            "asset_name": self.asset_name,
            "isin": self.isin,
            "units": str(self.units) if self.units is not None else None,
            "nav": str(self.nav) if self.nav is not None else None,
            "metadata": self.metadata,
        }
