"""Read units held and moved from a CDSL Consolidated Account Statement.

The summary page lists every account with its number of securities and value.
Each account section must agree with it, so a missing row, page or section
rejects the document. Holdings are never turned into purchases.

pages.py lists what is printed, in order. sections.py passes each line and
table on: demat.py reads the accounts, and funds.py the mutual funds.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from book_keeper.statement_readers.models.statement_context import (
    StatementContext,
)
from book_keeper.statement_readers.models.statement_result import (
    StatementResult,
)
from book_keeper.statement_readers.readers.cdsl_cas.layout import Period
from book_keeper.statement_readers.readers.cdsl_cas.pages import (
    english,
    printed_items,
)
from book_keeper.statement_readers.readers.cdsl_cas.sections import (
    SECTIONS,
    Sections,
)
from book_keeper.statement_readers.readers.cdsl_cas.summary import read_summary
from book_keeper.statement_readers.readers.investment_pdf import (
    clean,
    printed_date,
    require,
    single,
)
from book_keeper.statement_readers.utils.document_identity import document_key

if TYPE_CHECKING:
    from pdfplumber.page import Page

_NOTES = "NOTES TO CAS"
# Derived from the stored holdings, so these are left out by name.
_NOT_STORED = ("portfolio_history", "asset_class_summary", "account_details")


class CdslCasReader:
    """Store each holding and movement under the account that printed it."""

    reader_key = "cdsl_cas"

    def can_read(self, context: StatementContext) -> bool:
        pages = context.pdf_document.pdf.pages
        text = clean(english(pages[0]).extract_text()).lower() if pages else ""
        return (
            "central depository services (india) limited" in text
            and "consolidated account statement (cas)" in text
        )

    def read(self, context: StatementContext) -> StatementResult:
        pages = context.pdf_document.pdf.pages
        require(len(pages) > 2 and self.can_read(context), "cas_layout")
        overview = english(pages[1])
        identity, period = self._read_header(overview.extract_text() or "")
        summary = read_summary(overview)
        sections = Sections(summary, period)
        self._read_sections(pages, sections)
        sections.finish()

        accounts = sections.accounts
        return StatementResult(
            reader_key=self.reader_key,
            institution="CDSL",
            source_type="cas",
            source_uri=context.statement_input.source_uri,
            account_identifier=identity,
            transactions=[],
            metadata={
                "statement_period": period.isoformat(),
                "accounts": [
                    {
                        "account": account.key,
                        "depository": account.depository,
                        "holdings": len(account.holdings),
                        "movements": len(account.movements),
                        "value": str(account.value),
                    }
                    for account in accounts
                ],
                "reported_total": str(summary.total),
                "commission_rows": sections.commission,
                "other_detail_rows": [
                    row
                    for account in accounts
                    for row in account.other_detail_rows
                ],
                "unpriced_holdings": sum(
                    account.unpriced_holdings for account in accounts
                ),
                "restored_dates": sum(
                    account.restored_dates for account in accounts
                ),
                "continued_rows": sum(
                    account.continued_rows for account in accounts
                ),
                "not_stored": _NOT_STORED,
                "reported_check": "MATCHED",
            },
            document_key=document_key(
                self.reader_key, identity, *period.isoformat()
            ),
            # Print order is kept, so a row position identifies one record.
            assets=(
                *(
                    row
                    for account in accounts
                    for row in (*account.movements, *account.holdings)
                ),
                *sections.funds.movements(),
                *(sections.funds.holdings or ()),
            ),
        )

    @staticmethod
    def _read_header(text: str) -> tuple[str, Period]:
        identity = single(r"(?m)^CAS ID: *([A-Z0-9]+)$", text)
        printed = single(
            r"(?m)^Statement for the period from "
            r"([0-9]{2}-[a-z]{3}-[0-9]{4}) to ([0-9]{2}-[a-z]{3}-[0-9]{4})$",
            text,
        )
        period = Period(*(printed_date(day, "%d-%b-%Y") for day in printed))
        require(period.start <= period.end, "cas_period")
        return identity, period

    @staticmethod
    def _read_sections(pages: list[Page], sections: Sections) -> None:
        """Read from the first account section up to the closing notes."""
        started = False
        for kind, content in printed_items(pages):
            if not started:
                # The pages before the first section only repeat totals.
                if kind == "table" or content not in SECTIONS:
                    continue
                started = True
            if kind == "table":
                sections.table(content)
            elif content == _NOTES:
                return
            elif not sections.line(content):
                require(sections.allows(content), "cas_unknown_text")
        require(False, "cas_missing_section")
