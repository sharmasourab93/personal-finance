"""Reader result model returned by all statement readers.

Each reader emits canonical transactions plus statement-level metadata. The
service layer uses ``reader_key`` to group transactions in the final dictionary.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from book_keeper.investments.order import FundOrder
from book_keeper.investments.records import (
    Asset,
    Charge,
    PassbookEntry,
    PensionEntry,
    SalaryEntry,
    Trade,
    UsTransaction,
)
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
    # Set only by readers whose documents cannot be identified by filename.
    document_key: str | None = None
    orders: tuple[FundOrder, ...] = field(default=(), repr=False)

    trades: tuple[Trade, ...] = field(default=(), repr=False)
    charges: tuple[Charge, ...] = field(default=(), repr=False)
    assets: tuple[Asset, ...] = field(default=(), repr=False)
    pensions: tuple[PensionEntry, ...] = field(default=(), repr=False)
    salaries: tuple[SalaryEntry, ...] = field(default=(), repr=False)
    us_transactions: tuple[UsTransaction, ...] = field(default=(), repr=False)
    passbook_entries: tuple[PassbookEntry, ...] = field(default=(), repr=False)

    def to_grouped_dict(self) -> dict[str, list[dict[str, Any]]]:
        """Return this result using the API grouping contract."""

        if (
            self.trades
            or self.assets
            or self.pensions
            or self.salaries
            or self.us_transactions
            or self.passbook_entries
        ):
            return {
                self.reader_key: [
                    {"record_type": kind, **asdict(record)}
                    for kind, rows in (
                        ("trade", self.trades),
                        ("charge", self.charges),
                        ("asset", self.assets),
                        ("pension", self.pensions),
                        ("salary", self.salaries),
                        ("us_transaction", self.us_transactions),
                        ("passbook_entry", self.passbook_entries),
                    )
                    for record in rows
                ]
            }
        return {
            self.reader_key: [
                transaction.to_dict() for transaction in self.transactions
            ]
        }
