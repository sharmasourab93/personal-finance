"""HDFC savings statements with tabular rows and a reconciliation summary."""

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
from book_keeper.statement_readers.utils.money import parse_money
from book_keeper.statement_readers.utils.statement_pdf import (
    MONEY_PATTERN,
    document_text,
    money_cell,
    require_match,
)
from book_keeper.statement_readers.utils.text import first_match


class HdfcBankStatementReader:
    """Extract and reconcile HDFC bank account transaction tables."""

    @property
    def reader_key(self) -> str:
        """Return the stable output grouping key."""

        return "hdfc_bank_account"

    def can_read(self, context: StatementContext) -> bool:
        """Identify HDFC savings tables without claiming card statements."""

        text = document_text(context)
        return (
            bool(re.search(r"\bHDFC(?:\s+Bank|\d{7})", text, re.I))
            and "Savings Account Details" in text
            and "Withdrawals" in text
        )

    def read(self, context: StatementContext) -> StatementResult:
        """Read transactions and reconcile summary totals and counts."""

        text = document_text(context)
        period = require_match(
            r"Statement From\s*:\s*(\d{2}/\d{2}/\d{4})\s+To\s+(\d{2}/\d{2}/\d{4})",
            text,
            "HDFC statement period",
        )
        builder = BankStatementBuilder(
            context,
            self.reader_key,
            "HDFC",
            first_match(r"Account Number\s*:\s*([\dX]+)", text),
            tuple(parse_date(value) for value in period.groups()),
        )
        summary = require_match(
            rf"Opening Balance\s+Debit Amount\s+Credit Amount\s+Closing Balance\s+({MONEY_PATTERN})\s+({MONEY_PATTERN})\s+({MONEY_PATTERN})\s+({MONEY_PATTERN})",
            text,
            "HDFC reconciliation summary",
        )
        opening, debits, credits, closing = map(parse_money, summary.groups())
        builder.opening(opening)
        parsed_count = 0
        anchor_count = 0
        table_count = 0
        for page_number, page in enumerate(context.pdf_document.pdf.pages, 1):
            page_text = page.extract_text(x_tolerance=1, y_tolerance=3) or ""
            if "Txn Date" not in page_text:
                continue
            for word in page.extract_words():
                if word["x0"] < 100 and re.fullmatch(
                    r"\d{2}/\d{2}/\d{4}", word["text"]
                ):
                    anchor_count += 1
            for table in page.extract_tables():
                if not table or table[0] != [
                    "Txn Date",
                    "Narration",
                    "Withdrawals",
                    "Deposits",
                    "Closing Balance",
                ]:
                    continue
                table_count += 1
                for row in table[1:]:
                    if len(row) != 5 or not re.fullmatch(
                        r"\d{2}/\d{2}/\d{4}", row[0] or ""
                    ):
                        raise ExtractionError(
                            "Invalid HDFC bank transaction row"
                        )
                    value_date = re.search(
                        r"Value (?:Dt\.?|Date)\s*(\d{2}/\d{2}/\d{4})",
                        row[1] or "",
                        re.I,
                    )
                    builder.add(
                        parse_date(row[0]),
                        row[1] or "",
                        money_cell(row[2]),
                        money_cell(row[3]),
                        money_cell(row[4]),
                        page_number,
                        value_date=(
                            parse_date(value_date[1]) if value_date else None
                        ),
                    )
                    parsed_count += 1
        if not table_count or parsed_count != anchor_count:
            raise ExtractionError(
                "HDFC bank transaction table coverage mismatch"
            )
        counts = re.search(r"Debit Count\s+Credit Count\s+(\d+)\s+(\d+)", text)
        return builder.finish(
            closing,
            debits,
            credits,
            int(counts[1]) if counts else None,
            int(counts[2]) if counts else None,
        )
