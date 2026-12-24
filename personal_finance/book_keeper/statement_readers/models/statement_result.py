"""Reader result model returned by all statement readers.

Each reader emits canonical transactions plus statement-level metadata. The
service layer uses ``reader_key`` to group transactions in the final dictionary.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from book_keeper.statement_readers.models.financial_transaction import (
    FinancialTransaction,
)


@dataclass(frozen=True, slots=True)
class StatementResult:
    """Contains normalized transactions extracted from one statement."""

    reader_key: str
    institution: str
    source_type: str
    source_uri: str
    account_identifier: str | None
    transactions: list[FinancialTransaction]
    metadata: dict[str, Any] = field(default_factory=dict)
    pdf_sha256: str | None = None

    def to_grouped_dict(self) -> dict[str, list[dict[str, Any]]]:
        """Return this result using the API grouping contract."""

        return {
            self.reader_key: [
                transaction.to_dict() for transaction in self.transactions
            ]
        }
