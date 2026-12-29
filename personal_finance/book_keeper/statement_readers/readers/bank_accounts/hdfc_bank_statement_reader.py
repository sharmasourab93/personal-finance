"""HDFC savings statements with tabular rows and a reconciliation summary."""

from __future__ import annotations

import re
from bisect import bisect_right
from collections.abc import Iterator
from decimal import Decimal

from pdfplumber.page import Page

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

# A month without transactions prints no table, only these counts.
_NO_TRANSACTIONS = re.compile(r"Debit Count\s+Credit Count\s+0\s+0\b")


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
            and ("Withdrawals" in text or bool(_NO_TRANSACTIONS.search(text)))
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
            for table_index, table in enumerate(page.extract_tables()):
                if not table or table[0] != [
                    "Txn Date",
                    "Narration",
                    "Withdrawals",
                    "Deposits",
                    "Closing Balance",
                ]:
                    continue
                table_count += 1
                for row in _transaction_rows(page, table_index, table):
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
                        _balance(row[4]),
                        page_number,
                        value_date=(
                            parse_date(value_date[1]) if value_date else None
                        ),
                    )
                    parsed_count += 1
        quiet = "Txn Date" not in text and _NO_TRANSACTIONS.search(text)
        if not (table_count or quiet) or parsed_count != anchor_count:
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


def _balance(value: str | None) -> Decimal:
    """Read a running balance, which is negative when overdrawn."""
    value = (value or "").strip()
    if value.startswith("-") and value[1:2].isdigit():
        return -money_cell(value[1:])
    return money_cell(value)


def _transaction_rows(
    page: Page, table_index: int, table: list[list[str | None]]
) -> Iterator[list[str | None]]:
    """Split merged rows by the date column, preserving wrapped narration."""
    for index, row in enumerate(table[1:], start=1):
        if len(row) != 5 or "\n" not in (row[0] or ""):
            yield row
            continue

        # Only the merged layout needs the cell coordinates. A narration may
        # span several lines even though every amount occupies just one.
        cells = page.find_tables()[table_index].rows[index].cells
        if any(cell is None for cell in cells):
            raise ExtractionError("Incomplete HDFC transaction cells")
        dates = page.crop(cells[0]).extract_words()
        anchors = [word["top"] for word in dates]
        columns = [(cell or "").splitlines() for cell in row[2:]]
        if (
            [word["text"] for word in dates] != row[0].splitlines()
            or any(len(values) != len(dates) for values in columns)
            or any(b <= a for a, b in zip(anchors, anchors[1:]))
        ):
            raise ExtractionError("Misaligned HDFC transaction columns")

        descriptions = [[] for _ in dates]
        for word in page.crop(cells[1]).extract_words():
            # Allow for sub-point differences between text baselines.
            position = bisect_right(anchors, word["top"] + 1) - 1
            if position < 0:
                raise ExtractionError("Unmatched HDFC transaction narration")
            descriptions[position].append(word["text"])
        for i, word in enumerate(dates):
            yield [
                word["text"],
                " ".join(descriptions[i]),
                *(values[i] for values in columns),
            ]
