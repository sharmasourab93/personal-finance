"""Hold every statement reader to the same standard.

Each builder prints the same two movements in one bank's layout: a debit of
10.00 and a credit of 20.00. A case changes the statement in one way, and the
reader must refuse it.
"""

from dataclasses import dataclass, replace
from decimal import Decimal

import pytest

from book_keeper.statement_readers.api import build_default_service
from book_keeper.statement_readers.exceptions import (
    ExtractionError,
    StatementValidationError,
)
from tests.book_keeper.samples import (
    SBI_CARD_SUMMARY,
    context_for,
    context_of,
    funds_context,
    funds_row,
    page_for,
    ruled_page,
    sbi_card_context,
)


@dataclass(frozen=True)
class Row:
    day: str = "10"
    month: str = "09"
    debit: str = ""
    credit: str = ""
    balance: str = ""
    text: str = "Synthetic movement"

    def dated(self, separator, year="2026"):
        return separator.join((self.day, self.month, year))

    @property
    def amount(self):
        return self.debit or self.credit


@dataclass(frozen=True)
class Statement:
    rows: tuple[Row, ...] = (
        Row(debit="10.00", balance="90.00"),
        Row(day="11", credit="20.00", balance="110.00"),
    )
    debits: str = "10.00"
    credits: str = "20.00"
    bank_closing: str = "110.00"
    card_closing: str = "90.00"


def bob_bank(data):
    rows = [["01-09-2026", "Opening Balance", "", "", "", "100.00 Cr"]]
    rows += [
        [r.dated("-"), r.text, "REF1", r.debit, r.credit, r.balance + " Cr"]
        for r in data.rows
    ]
    closing = data.bank_closing + " Cr"
    rows.append(["30-09-2026", "Closing Balance", "", "", "", closing])
    header = ["DATE", "NARRATION", "CHQ.NO.", "WITHDRAWAL (DR)"]
    text = (
        "Bank of Baroda\nSavings Account XXXX1234 in INR for the period "
        "September 1, 2026 - September 30, 2026\n"
        "WITHDRAWAL (DR) DEPOSIT (CR)"
    )
    return context_of(
        ruled_page(text, [*header, "DEPOSIT (CR)", "BALANCE"], rows)
    )


def icici_bank(data):
    rows = [["01-09-2026", "", "B/F", "", "", "100.00"]]
    rows += [
        [r.dated("-"), "REF1", r.text, r.credit, r.debit, r.balance]
        for r in data.rows
    ]
    header = ["DATE", "MODE", "PARTICULARS", "DEPOSITS", "WITHDRAWALS"]
    text = (
        "ICICI BANK\nStatement of Transactions in Savings Account XXXX1234 "
        "in INR for the period September 1, 2026 - September 30, 2026\n"
        f"WITHDRAWALS\nTotal: {data.credits} {data.debits} {data.bank_closing}"
    )
    return context_of(ruled_page(text, [*header, "BALANCE"], rows))


def hdfc_bank(data):
    header = ["Txn Date", "Narration", "Withdrawals", "Deposits"]
    table = [[*header, "Closing Balance"]]
    table += [
        [r.dated("/"), r.text, r.debit, r.credit, r.balance] for r in data.rows
    ]
    text = f"""HDFC Bank Savings Account Details
Account Number : XXXX1234
Statement From : 01/09/2026 To 30/09/2026
Txn Date Narration Withdrawals Deposits Closing Balance
Opening Balance Debit Amount Credit Amount Closing Balance
100.00 {data.debits} {data.credits} {data.bank_closing}
Debit Count Credit Count
1 1
"""
    words = [{"x0": 50, "text": r.dated("/")} for r in data.rows]
    return context_for(text, [table], words)


def sbi_bank(data):
    table = [["Date", "Transaction Reference", "Credit", "Debit", "Balance"]]
    table += [
        [r.dated("-", "26"), r.text, r.credit, r.debit, r.balance]
        for r in data.rows
    ]
    text = f"""SBIN0000001 TRANSACTION DETAILS
Transaction Reference
Your Opening Balance on 01-09-26: 100.00
Your Closing Balance on 30-09-26: {data.bank_closing}"""
    words = [{"x0": 20, "text": r.dated("-", "26")} for r in data.rows]
    return context_for(text, [table], words)


def federal_card(data):
    rows = [
        f"{r.dated('-')} · 10:30 {r.text} {'+' if r.credit else ''}₹{r.amount}"
        for r in data.rows
    ]
    header = f"""Scapia Federal Credit Card
XXXXXXXXXXXX1234 01 Sep 2026 - 30 Sep 2026
Previous balance ₹100.00
Payments and refunds -₹{data.credits}
Transactions +₹{data.debits}
Cash withdrawal +₹0.00
Fees and interest +₹0.00
New balance ₹{data.card_closing}
Your Transactions"""
    return context_for("\n".join([header, *rows]))


def hdfc_card(data):
    rows = [
        f"{r.dated('/')}| 10:30 {r.text} {'+ ' if r.credit else ''}C {r.amount}"
        for r in data.rows
    ]
    figures = ("100.00", data.credits, data.debits, "0.00", data.card_closing)
    words = [{"text": "PREVIOUS", "top": 10, "bottom": 20, "x0": 0}]
    words += [
        {"text": f"C{value}", "top": 30, "bottom": 40, "x0": index * 100}
        for index, value in enumerate(figures)
    ]
    header = "HDFC Bank Credit Card Statement\nCredit Card No. XXXX1234"
    return context_for("\n".join([header, *rows]), words=words)


def icici_card(data):
    header = "Date SerNo. Transaction Details Reward Points Amount"
    cover = page_for(
        "ICICI Bank Credit Card Reward Points\n"
        "Previous Balance Purchases / Charges Cash Advances "
        "Payments / Credits\n"
        f"100.00 {data.debits} 0.00 {data.credits}\n"
        f"SPENDS OVERVIEW {header}\nTotal Points earned* 0\n"
    )
    lines = [
        f"{r.dated('/')} 12345678 {r.text} 0 {r.amount}"
        + (" CR" if r.credit else "")
        for r in data.rows
    ]
    words = [{"text": r.amount, "x0": 530, "x1": 555} for r in data.rows]
    cover.crop.return_value = page_for(
        "\n".join([header, *lines]), words=words
    )
    return context_of(cover)


def sbi_card(data):
    months = {"09": "Sep", "10": "Oct"}
    rows = [
        f"{r.day} {months[r.month]} 26 {r.text} {r.amount} "
        + ("C" if r.credit else "D")
        for r in data.rows
    ]
    header = (
        "Date Transaction Details Amount ( ` )\n"
        "for Statement Period: 01 Sep 26 to 30 Sep 26\n"
    )
    summary = SBI_CARD_SUMMARY.replace(
        "100.05 100.00 20.00 0.00 20.00",
        f"100.00 {data.credits} {data.debits} 0.00 {data.card_closing}",
    )
    return sbi_card_context(header + "\n".join(rows) + "\n", summary)


def zerodha_funds(data):
    return funds_context(
        [
            funds_row(
                f"2026-{r.month}-{r.day}",
                r.debit or "0.00",
                r.credit or "0.00",
                r.balance,
                r.text,
            )
            for r in data.rows
        ]
    )


BUILDERS = {
    "zerodha_broker_ledger": zerodha_funds,
    "bob_bank_account": bob_bank,
    "hdfc_bank_account": hdfc_bank,
    "icici_bank_account": icici_bank,
    "sbi_bank_account": sbi_bank,
    "federal_credit_card": federal_card,
    "hdfc_credit_card": hdfc_card,
    "icici_credit_card": icici_card,
    "sbi_credit_card": sbi_card,
}
VALID = Statement()
DEBIT, CREDIT = VALID.rows

# Each case changes one thing that the statement prints.
CASES = {
    "missing row": replace(VALID, rows=(DEBIT,)),
    "repeated row": replace(VALID, rows=(DEBIT, DEBIT, CREDIT)),
    "changed amount": replace(
        VALID, rows=(replace(DEBIT, debit="11.00"), CREDIT)
    ),
    "swapped direction": replace(
        VALID,
        rows=(DEBIT, replace(CREDIT, credit="", debit="20.00")),
    ),
    "unreadable amount": replace(
        VALID, rows=(replace(DEBIT, debit="1O.00"), CREDIT)
    ),
    "wrong debit total": replace(VALID, debits="11.00"),
    "wrong credit total": replace(VALID, credits="21.00"),
    "wrong closing balance": replace(
        VALID, bank_closing="111.00", card_closing="95.00"
    ),
    "date outside the period": replace(
        VALID, rows=(DEBIT, replace(CREDIT, month="10"))
    ),
}

# These layouts give the reader no figure to compare, or it does not use one.
NOT_CHECKED = {
    # No opening, closing summary or totals in the weekly layout.
    "zerodha_broker_ledger": {
        "missing row",
        "changed amount",
        "wrong debit total",
        "wrong credit total",
        "wrong closing balance",
    },
    "bob_bank_account": {"wrong debit total", "wrong credit total"},
    "sbi_bank_account": {"wrong debit total", "wrong credit total"},
    "hdfc_credit_card": {"date outside the period"},
    "icici_credit_card": {"wrong closing balance", "date outside the period"},
}


@pytest.fixture(scope="module")
def registry():
    return build_default_service()._reader_registry


def test_every_registered_reader_has_a_sample(registry):
    # Investment documents hold no cash rows, so they have their own cases
    # in test_investment_readers.py.
    keys = {reader.reader_key for reader in registry._readers}
    assert keys == {
        *BUILDERS,
        "zerodha_contract_note",
        "cdsl_cas",
        "nps_statement",
        "salary_slip",
        "epf_passbook",
    }


@pytest.mark.parametrize("key", BUILDERS)
def test_valid_statement_is_routed_and_read_exactly(registry, key):
    context = BUILDERS[key](VALID)
    reader = registry.resolve(context)
    assert reader.reader_key == key

    result = reader.read(context)

    assert result.reader_key == key
    assert result.source_type == key.split("_", 1)[1]
    assert [row.signed_amount for row in result.transactions] == [
        Decimal("10.00"),
        Decimal("-20.00"),
    ]
    assert [row.direction for row in result.transactions] == [
        "debit",
        "credit",
    ]
    assert [
        row.transaction_date.isoformat() for row in result.transactions
    ] == [
        "2026-09-10",
        "2026-09-11",
    ]
    for row in result.transactions:
        assert isinstance(row.amount, Decimal)
        assert row.description == "Synthetic movement"
        assert row.institution_key == key
        assert row.metadata["page_number"] == 1


@pytest.mark.parametrize(
    ("key", "case"),
    [
        (key, case)
        for key in BUILDERS
        for case in CASES
        if case not in NOT_CHECKED.get(key, ())
    ],
)
def test_altered_statement_is_rejected(registry, key, case):
    context = BUILDERS[key](CASES[case])
    reader = registry.resolve(context)
    with pytest.raises((ExtractionError, StatementValidationError)):
        reader.read(context)


@pytest.mark.parametrize(
    ("key", "case"),
    [(key, case) for key, cases in NOT_CHECKED.items() for case in cases],
)
def test_known_gaps_are_still_gaps(registry, key, case):
    """Fail when a reader gains a check, so NOT_CHECKED stays accurate."""
    context = BUILDERS[key](CASES[case])
    registry.resolve(context).read(context)


def bob_rows(*rows):
    page = bob_bank(VALID).pdf_document.pdf.pages[0]
    header = page.find_tables()[0].extract()[0]
    return context_of(ruled_page(page.extract_text(), header, list(rows)))


def test_bob_reads_an_overdrawn_balance(registry):
    context = bob_rows(
        ["01-09-2026", "Opening Balance", "", "", "", "5.00 Cr"],
        ["10-09-2026", "Wrapped\nnarration", "", "8.00", "", "3.00 Dr"],
        ["30-09-2026", "Closing Balance", "", "", "", "3.00 Dr"],
    )
    result = registry.resolve(context).read(context)
    assert result.metadata["closing_balance"] == "-3.00"
    assert result.transactions[0].description == "Wrapped narration"
    assert result.transactions[0].reference_number is None


@pytest.mark.parametrize(
    "last_rows",
    [
        [],
        [
            ["11-09-2026", "Closing Balance", "", "", "", "90.00 Cr"],
            ["12-09-2026", "Late", "", "1.00", "", "89.00 Cr"],
        ],
    ],
    ids=["missing closing balance", "row after closing balance"],
)
def test_bob_requires_the_closing_balance_to_be_last(registry, last_rows):
    context = bob_rows(
        ["01-09-2026", "Opening Balance", "", "", "", "100.00 Cr"],
        ["10-09-2026", "Purchase", "", "10.00", "", "90.00 Cr"],
        *last_rows,
    )
    with pytest.raises(ExtractionError, match="closing balance"):
        registry.resolve(context).read(context)


def merged_hdfc_rows(dates=(20, 40), narration=((20, "Shop"), (40, "Refund"))):
    """Put both movements in one table row, as some HDFC pages do."""
    context = hdfc_bank(VALID)
    page = context.pdf_document.pdf.pages[0]
    page.extract_tables.return_value[0][1:] = [
        [
            "10/09/2026\n11/09/2026",
            "Shop\nRefund",
            "10.00\n0.00",
            "0.00\n20.00",
            "90.00\n110.00",
        ]
    ]
    row = ruled_page("", [], []).find_tables()[0].rows[0]
    table = ruled_page("", [], []).find_tables()[0]
    table.rows = [row, row]
    page.find_tables.return_value = [table]
    cells = {
        row.cells[0]: [
            {"text": text, "top": top}
            for text, top in zip(("10/09/2026", "11/09/2026"), dates)
        ],
        row.cells[1]: [{"text": text, "top": top} for top, text in narration],
    }
    page.crop.side_effect = lambda cell: page_for(words=cells[cell])
    return context


def test_hdfc_bank_splits_a_merged_row_by_date(registry):
    context = merged_hdfc_rows(
        narration=((20.5, "Shop"), (30, "wrapped"), (39.5, "Refund"))
    )
    result = registry.resolve(context).read(context)
    assert [
        (row.description, row.signed_amount) for row in result.transactions
    ] == [
        ("Shop wrapped", Decimal("10.00")),
        ("Refund", Decimal("-20.00")),
    ]


@pytest.mark.parametrize(
    "layout",
    [
        {"dates": (40, 20)},
        {"dates": (20,)},
        {"narration": ((5, "Stray"), (20, "Shop"))},
    ],
    ids=["dates out of order", "missing date", "narration above first row"],
)
def test_hdfc_bank_rejects_a_misaligned_merged_row(registry, layout):
    context = merged_hdfc_rows(**layout)
    with pytest.raises(ExtractionError):
        registry.resolve(context).read(context)


def icici_glyphs(amounts, *, fonts=("VartaSet2",), points=3):
    """Print amounts in the bank's custom font over the ordinary text."""
    encode = str.maketrans("0123456789", "QHIJKLMNOP")
    page = page_for(
        "Page 1 of 1\n"
        "Date SerNo. Transaction Details Reward Points Amount\n"
        "6529XXXXXXXX1234\n"
        "10/09/2026 12345678 Shop 3 99.00\n"
        "wrapped name\n"
        "11/09/2026 12345679 Refund 0 99.00 CR\n"
        "ICICI Bank Rewards\n"
        f"Credit Card Total Points earned {points}\n"
    )
    page.chars = [
        {
            "text": character,
            "fontname": fonts[index % len(fonts)],
            "x0": 510 + index * 4,
            "top": 100 + 20 * line,
        }
        for line, amount in enumerate(amounts)
        for index, character in enumerate(amount.translate(encode))
    ]
    return context_of(page)


def test_icici_card_reads_amounts_from_the_visible_font(registry):
    context = icici_glyphs(["10.00", "20.00"])
    result = registry.resolve(context).read(context)
    shop, refund = result.transactions
    assert (shop.signed_amount, refund.signed_amount) == (10, -20)
    assert shop.description == "Shop wrapped name"
    assert shop.account_identifier == "6529XXXXXXXX1234"
    assert shop.reward_points == 3


def test_icici_card_reads_every_digit_of_the_fourth_font(registry):
    context = icici_glyphs(["KBCDE.FG", "HIJ.BK"], fonts=("VartaSet4",))
    result = registry.resolve(context).read(context)
    amounts = [str(row.amount) for row in result.transactions]
    assert amounts == ["1234.56", "789.10"]


@pytest.mark.parametrize(
    ("options", "reason"),
    [
        ({"amounts": ["10.00"]}, "count is lower"),
        ({"amounts": ["10.00", "20.00", "30.00"]}, "3 visible amounts"),
        ({"amounts": ["10.00", "2000"]}, "Invalid ICICI amount"),
        (
            {
                "amounts": ["10.00", "20.00"],
                "fonts": ("VartaSet2", "VartaSet3"),
            },
            "Mixed ICICI amount fonts",
        ),
        ({"amounts": ["10.00", "20.00"], "points": 4}, "reward point total"),
    ],
)
def test_icici_card_rejects_unreliable_visible_amounts(
    registry, options, reason
):
    context = icici_glyphs(**options)
    with pytest.raises(
        (ExtractionError, StatementValidationError), match=reason
    ):
        registry.resolve(context).read(context)
