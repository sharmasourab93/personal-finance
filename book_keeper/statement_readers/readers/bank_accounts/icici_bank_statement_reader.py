"""ICICI savings statements with independent deposit and withdrawal totals."""

from __future__ import annotations

from book_keeper.statement_readers.exceptions import ExtractionError
from book_keeper.statement_readers.models.statement_context import (
    StatementContext,
)
from book_keeper.statement_readers.models.statement_result import (
    StatementResult,
)
from book_keeper.statement_readers.readers.bank_accounts.bank_statement_builder import (
    BankStatementBuilder,
)
from book_keeper.statement_readers.utils.dates import parse_date
from book_keeper.statement_readers.utils.money import parse_money
from book_keeper.statement_readers.utils.statement_pdf import (
    MONEY_PATTERN,
    document_text,
    money_cell,
    period_from_text,
    require_match,
    ruled_bank_rows,
)
from book_keeper.statement_readers.utils.text import first_match


class IciciBankStatementReader:
    """Read savings movements, excluding fixed-deposit account summaries."""

    @property
    def reader_key(self) -> str:
        """Return the stable output grouping key."""

        return "icici_bank_account"

    def can_read(self, context: StatementContext) -> bool:
        """Identify the savings table using institution and product markers."""

        text = document_text(context)
        return (
            "ICICI BANK" in text.upper()
            and "Statement of Transactions in Savings Account" in text
            and "WITHDRAWALS" in text
        )

    def read(self, context: StatementContext) -> StatementResult:
        """Read multiline rows and validate deposits, withdrawals, and balances."""

        text = document_text(context)
        builder = BankStatementBuilder(
            context,
            self.reader_key,
            "ICICI",
            first_match(r"Savings Account\s+([\dX]+)\s+in INR", text),
            period_from_text(text),
        )
        totals = require_match(
            rf"Total:\s*({MONEY_PATTERN})\s+({MONEY_PATTERN})\s+({MONEY_PATTERN})",
            text,
            "ICICI bank totals",
        )
        credits, debits, closing = map(parse_money, totals.groups())
        row_count = 0
        for page_number, page in enumerate(context.pdf_document.pdf.pages, 1):
            for row in ruled_bank_rows(page, "PARTICULARS"):
                date_text, reference, narration, credit, debit, balance = row
                if narration.strip() in {"B/F", "Brought Forward"}:
                    builder.opening(money_cell(balance))
                else:
                    builder.add(
                        parse_date(date_text, "%d-%m-%Y"),
                        narration,
                        money_cell(debit),
                        money_cell(credit),
                        money_cell(balance),
                        page_number,
                        reference or None,
                    )
                row_count += 1
        if not row_count:
            raise ExtractionError("Missing ICICI bank transaction table")
        return builder.finish(closing, debits, credits)
