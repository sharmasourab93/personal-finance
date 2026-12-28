"""Synthetic statements and events shared by the BookKeeper tests."""

from __future__ import annotations

from unittest.mock import Mock

import pdfplumber
from pdfplumber.page import Page
from pdfplumber.table import Table

from book_keeper.statement_readers.models.statement_context import (
    StatementContext,
)
from book_keeper.statement_readers.models.statement_input import StatementInput
from book_keeper.statement_readers.pdf.pdf_document import PdfDocument

SCAPIA = """Scapia Federal Credit Card
XXXXXXXXXXXX1234 01 Sep 2026 - 30 Sep 2026
Previous balance ₹100.00
Payments and refunds -₹100.00
Transactions +₹120.00
Cash withdrawal +₹0.00
Fees and interest +₹0.00
New balance ₹120.00
Your Transactions
10-09-2026 · 10:30 Synthetic merchant ₹120.00
11-09-2026 · 09:15 Synthetic payment Payment +₹100.00
"""

SBI_CARD_TRANSACTIONS = """Date Transaction Details Amount ( ` )
for Statement Period: 01 Sep 26 to 30 Sep 26
03 Sep 26 PAYMENT RECEIVED TEST123 100.00 C
TRANSACTIONS FOR TEST HOLDER
10 Sep 26 Synthetic merchant 10.00 D
11 Sep 26 Synthetic merchant 10.00 D
"""

SBI_CARD_SUMMARY = """SBI Card
Credit Card Number
XXXX XXXX XXXX XX12
ACCOUNT SUMMARY
Additions
Payments,
Previous Balance Reversals & other Purchases & Other Fee, Taxes & Total Outstanding
( ` ) Credits ( ` ) Debits ( ` ) Interest Charges ( ` ) ( ` )
100.05 100.00 20.00 0.00 20.00
REWARD SUMMARY
Previous Balance Earned Redeemed/Expired Closing Balance Points Expiry Details
/Reversed
1,000 20 10 1,010 NA
"""


def document(key="statements/example.pdf", version="v1"):
    """Build one S3 notification record."""
    return {
        "eventSource": "aws:s3",
        "eventName": "ObjectCreated:Put",
        "s3": {
            "bucket": {"name": "synthetic-bucket"},
            "object": {"key": key, "versionId": version},
        },
    }


def page_for(
    text: str = "", tables: list | None = None, words: list | None = None
) -> Mock:
    """Construct one page that supports only real pdfplumber operations."""
    page = Mock(spec=Page)
    page.extract_text.return_value = text
    page.extract_tables.return_value = tables or []
    page.extract_words.return_value = words or []
    page.chars = []
    page.filter.return_value = page
    page.dedupe_chars.return_value = page
    return page


def context_of(
    *pages: Mock, source_uri: str = "renamed.pdf"
) -> StatementContext:
    """Construct an opened document from its pages."""
    pdf = Mock(spec=pdfplumber.PDF)
    pdf.pages = list(pages)
    pdf.doc = Mock(encryption=None)
    return StatementContext(StatementInput(source_uri, b""), PdfDocument(pdf))


def context_for(
    text: str, tables: list | None = None, words: list | None = None
) -> StatementContext:
    """Construct a one-page document using only synthetic content."""
    return context_of(page_for(text, tables, words))


def ruled_page(
    text: str,
    header: list[str],
    rows: list[list[str]],
    words: list[dict] | None = None,
) -> Mock:
    """Lay out a six-column ruled table, 50 points wide and 20 high a cell."""
    page = page_for(text)
    cells = [(x, 0, x + 50, 10) for x in range(0, 300, 50)]
    table = Mock(spec=Table, rows=[Mock(cells=cells)])
    table.extract.return_value = [header]
    page.find_tables.return_value = [table]
    page.horizontal_edges = [
        {"x0": 0, "top": 10 + 20 * index} for index in range(len(rows) + 1)
    ]
    page.extract_words.return_value = words or [
        dict(x0=1, x1=48, top=13 + 20 * i, bottom=20 + 20 * i, text=row[0])
        for i, row in enumerate(rows)
    ]

    def crop(bounds):
        left, top, _, _ = bounds
        cell = Mock(spec=Page)
        cell.extract_text.return_value = rows[(top - 10) // 20][
            int(left // 50)
        ]
        return cell

    page.crop.side_effect = crop
    return page


def sbi_card_context(
    table_text: str = SBI_CARD_TRANSACTIONS,
    summary: str = SBI_CARD_SUMMARY,
    source_uri: str = "renamed.pdf",
) -> StatementContext:
    """Supply an SBI table and its surrounding document as separate doubles."""
    page = page_for(summary + table_text)
    table = Mock(spec=Table, bbox=(0, 0, 500, 500))
    table.extract.return_value = [
        [
            "Date",
            "Transaction Details\nfor Statement Period: 01 Sep 26 to 30 Sep 26",
            "Amount ( ` )",
        ]
    ]
    page.find_tables.return_value = [table]
    page.crop.return_value = page_for(table_text)
    return context_of(page, source_uri=source_uri)


def funds_context(
    cash=None,
    pending=None,
    *,
    start="2026-09-07",
    end="2026-09-12",
    heading="Zerodha Broking",
    account="TEST01",
):
    """Build both ruled tables with independent synthetic headings."""
    header = (
        "Transaction Date|Settlement Date|Clearing\nCorporation/Clearing Member|"
        "Segment Type|Settlement No|Bill/Chq No.|Transaction Type|"
        "Particulars/Narration|Voucher No.|Debit (Rs)|Credit (Rs.)|Balance (Rs.)"
    ).split("|")
    title = f"""{heading}
UCC: {account}
From Date: {start}
To Date: {end}
Statement of Accounts of Funds for the period from {start} to {end}:
Statement of Account reflecting clear balance as on the last date of statement:
Pending Obligations/Uncleared Cheques as on {end}:"""
    if cash is None:
        cash = [["NA"] * 11 + ["100.00"]]
    if pending is None:
        pending = [["NA"] * 12]
    return context_for(title, [[header, *cash], [list(header), *pending]])


def funds_row(
    day="2026-09-10",
    debit="10.00",
    credit="0.00",
    balance="90.00",
    text="Synthetic movement",
):
    return [
        day,
        "",
        "Member",
        "Segment",
        "",
        "Bill",
        "Type",
        text,
        "V1",
        debit,
        credit,
        balance,
    ]
