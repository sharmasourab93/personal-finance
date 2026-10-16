"""Bank of Baroda savings statements with wrapped narration and balance suffixes."""

from __future__ import annotations

import re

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
from book_keeper.statement_readers.utils.statement_pdf import (
    balance_cell,
    document_text,
    money_cell,
    period_from_text,
    ruled_bank_rows,
)
from book_keeper.statement_readers.utils.text import first_match


class BobBankStatementReader:
    """Read Bank of Baroda transaction columns and validate every balance."""

    @property
    def reader_key(self) -> str:
        """Return the stable output grouping key."""

        return "bob_bank_account"

    def can_read(self, context: StatementContext) -> bool:
        """Identify BOB savings columns using document content."""

        text = document_text(context)
        return (
            bool(
                re.search(
                    r"\bBARB0\w{6}\b|bankofbaroda|Bank of Baroda", text, re.I
                )
            )
            and "WITHDRAWAL (DR)" in text
            and "DEPOSIT (CR)" in text
        )

    def read(self, context: StatementContext) -> StatementResult:
        """Extract wrapped rows and reconcile the printed balances."""

        text = document_text(context)
        builder = BankStatementBuilder(
            context,
            self.reader_key,
            "BOB",
            first_match(r"Savings Account\s+([\dX]+)\s+in INR", text),
            period_from_text(text),
        )
        closing = None
        for page_number, page in enumerate(context.pdf_document.pdf.pages, 1):
            for row in ruled_bank_rows(page, "NARRATION"):
                date_text, narration, reference, debit, credit, balance = row
                if "Opening Balance" in narration:
                    builder.opening(balance_cell(balance))
                elif "Closing Balance" in narration:
                    closing = balance_cell(balance)
                else:
                    if closing is not None:
                        raise ExtractionError(
                            "BOB transactions after closing balance"
                        )
                    builder.add(
                        parse_date(date_text, "%d-%m-%Y"),
                        narration,
                        money_cell(debit),
                        money_cell(credit),
                        balance_cell(balance),
                        page_number,
                        reference or None,
                    )
        if closing is None:
            raise ExtractionError("Missing BOB closing balance")
        return builder.finish(closing)
