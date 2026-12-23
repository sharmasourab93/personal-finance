"""SBI consolidated statements: extract savings movements, not deposit holdings."""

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


class SbiBankStatementReader:
    """Read SBI's consolidated monthly transaction table."""

    @property
    def reader_key(self) -> str:
        """Return the stable output grouping key."""

        return "sbi_bank_account"

    def can_read(self, context: StatementContext) -> bool:
        """Identify SBI's IFSC marker and savings transaction table."""

        text = document_text(context)
        return (
            bool(re.search(r"\bSBIN\d{7}\b", text))
            and "TRANSACTION DETAILS" in text
            and "Transaction Reference" in text
        )

    def read(self, context: StatementContext) -> StatementResult:
        """Read savings movements and reconcile opening through closing balance."""

        text = document_text(context)
        builder = BankStatementBuilder(
            context,
            self.reader_key,
            "SBI",
            first_match(r"TRANSACTION DETAILS\s+[^\n]+\s+([X\d]+)\b", text),
        )
        # This SBI export overlays literal 'null' glyphs on the opening label.
        # Retain the dated label boundary and reconcile its printed amount.
        opening = require_match(
            rf"^Your(?! Closing)[^\n]*?on\s+\d{{2}}-\d{{2}}-\d{{2}}:\s*({MONEY_PATTERN})",
            text,
            "SBI opening balance",
            re.I | re.M,
        )
        closing = require_match(
            rf"Your Closing Balance on\s+(\d{{2}}-\d{{2}}-\d{{2}}):\s*({MONEY_PATTERN})",
            text,
            "SBI closing balance",
        )
        builder.opening(parse_money(opening[1]))
        as_of = parse_date(closing[1], "%d-%m-%y")
        parsed_count = 0
        anchor_count = 0
        table_count = 0
        for page_number, page in enumerate(context.pdf_document.pdf.pages, 1):
            page_text = page.extract_text() or ""
            if "Transaction Reference" not in page_text:
                continue
            anchor_count += sum(
                word["x0"] < 60
                and bool(re.fullmatch(r"\d{2}-\d{2}-\d{2}", word["text"]))
                for word in page.extract_words()
            )
            for table in page.extract_tables():
                if (
                    not table
                    or not table[0]
                    or table[0][0] != "Date"
                    or "Transaction Reference" not in table[0]
                ):
                    continue
                table_count += 1
                ref_column = (
                    table[0].index("Ref.No./Chq.No.")
                    if "Ref.No./Chq.No." in table[0]
                    else None
                )
                for index, row in enumerate(table[1:], 1):
                    cell = row[0] or ""
                    # Some page borders include the bank contact footer.
                    if (
                        index == len(table) - 1
                        and not any(row[1:])
                        and re.fullmatch(
                            r"(?:Visit\s*)?https?://sbi\.co\.in\b.*\b\d+\s+of\s+\d+",
                            cell.strip(),
                            re.I | re.S,
                        )
                        and not re.search(
                            r"\d{2}-\d{2}-\d{2}|\d+\.\d{2}", cell
                        )
                    ):
                        continue
                    if re.fullmatch(r"\d{2}-\d{2}-\d{2}", cell):
                        transaction_date = parse_date(cell, "%d-%m-%y")
                        if transaction_date > as_of:
                            raise ExtractionError(
                                "SBI transaction after closing date"
                            )
                        reference = (
                            (row[ref_column] or "").strip()
                            if ref_column is not None
                            else ""
                        )
                        builder.add(
                            transaction_date,
                            row[1] or "",
                            money_cell(row[-2]),
                            money_cell(row[-3]),
                            money_cell(row[-1]),
                            page_number,
                            reference_number=(
                                reference if reference.strip("-") else None
                            ),
                        )
                        parsed_count += 1
                    elif not re.search(
                        r"Your.*on\s+\d{2}-\d{2}-\d{2}:",
                        " ".join(value or "" for value in row),
                        re.I,
                    ):
                        raise ExtractionError(
                            "Unrecognized SBI transaction table row"
                        )
        if not table_count or parsed_count != anchor_count:
            raise ExtractionError("SBI transaction table coverage mismatch")
        return builder.finish(parse_money(closing[2]))
