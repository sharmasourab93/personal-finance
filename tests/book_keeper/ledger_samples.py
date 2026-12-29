"""Draw synthetic 17-column ledgers with the printing faults of real ones."""

from __future__ import annotations

from io import BytesIO

from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

ACCOUNT = "TEST01"
PRIVATE = ("SYNTHETIC HOLDER", "SYNTH0000X")
START, END = "2024-07-01", "2024-07-06"
_HEIGHT, _ROW = 595, 20
_LEFTS = [14, 47, 78, 102, 189, 229, 284, 335, 400, 432, 480, 526, 557, 678.8]
_LEFTS += [726.1, 760.6, 795.1, 828]
HEADER = [
    "Unique\nClient\nCode(UCC).",
    "Charges\ndate",
    "Back\nOffice\nClient\nCode",
    "Client Name",
    "Client PAN",
    "Transaction Date",
    "Settlement Date",
    "Clearing\nCorporation/Clearing\nMember",
    "Segment\nType",
    "Settlement No.",
    "Bill/Chq No.",
    "Transaction\nType",
    "Particulars/Narration",
    "Voucher No.",
    "Debit(Rs.)",
    "Credit(Rs.)",
    "Balance(Rs.)",
]
QUIET = ["NA"] * 7 + [""] + ["NA"] * 8 + ["100.5"]
NOTHING = ["NA"] * 17


def ledger_row(debit, credit, balance, *, day="2024-07-02", settles="None"):
    return [
        ACCOUNT,
        day[:8] + "\n" + day[8:],
        ACCOUNT,
        *PRIVATE,
        day,
        settles,
        "Synthetic Clearing /\nMember",
        "F&O",
        "",
        "DV-24/25-\n1001",
        "Margin",
        "Synthetic movement",
        "DV-24/25-\n1001",
        debit,
        credit,
        balance,
    ]


# Exact amounts, one of which runs over its cell, and rounded balances.
ACTIVE_WEEK = [
    ledger_row("50000.123456", "0", "49999.88"),
    ledger_row("0", "10000.555555", "60000.44"),
    ledger_row("70000", "0", "-9999.56", settles="2024-07-03"),
    ledger_row("0", "0.5", "-9999.06"),
]
PENDING = ledger_row("0", "25.5", "25.5")


class _Page:
    def __init__(self):
        self.drawing = []

    def write(self, x, y, text):
        for old in "\\()":
            text = text.replace(old, "\\" + old)
        self.drawing.append(
            f"BT /F1 5.25 Tf {x} {_HEIGHT - y} Td ({text}) Tj ET"
        )

    def cells(self, top, row, skip=0, count=9):
        for left, cell in zip(_LEFTS, row):
            for i, line in enumerate(cell.split("\n")[skip : skip + count]):
                self.write(left + 4.5, top + 8 + 5.5 * i, line)

    def rule(self, top, bottom, *, closed=True):
        for y in (top, bottom) if closed else (bottom,):
            self.drawing.append(f"14 {_HEIGHT - y} m 828 {_HEIGHT - y} l S")
        for x in _LEFTS:
            self.drawing.append(
                f"{x} {_HEIGHT - top} m {x} {_HEIGHT - bottom} l S"
            )


def ledger_pdf(
    cash,
    pending=(NOTHING,),
    *,
    split=None,
    cut_heading=False,
    move_heading=False,
    header=HEADER,
    title=("Ledger Code: " + ACCOUNT, "Accounts"),
    notes="* Synthetic note",
):
    """Print a week. ``split`` moves the cash rows from there to page two.

    The first of them then has no top border, as in the real documents.
    ``cut_heading`` ends the page inside the heading of the pending table.
    ``move_heading`` ends it just before that heading.
    """
    page = _Page()
    pages = [page]
    code, word = title
    for y, line in (
        (30, "Zerodha Broking Limited"),
        (45, f"{code} From Date: {START}"),
        (60, f"To Date: {END}"),
        (
            75,
            f"Statement of {word} of Funds for the period from {START} to "
            f"{END} (Monday to Saturday):",
        ),
        (
            90,
            "Statement of Account reflecting Clear Balance as on the last "
            "date of statement:",
        ),
    ):
        page.write(14, y, line)
    top = 100
    page.rule(top, top + 32)
    page.cells(top, header)
    top += 32
    for index, row in enumerate(cash):
        if index == split:
            page = _Page()
            pages.append(page)
            page.cells(-4, row)
            page.rule(14, 14, closed=False)
            top = 14
            continue
        page.rule(top, top + _ROW)
        page.cells(top, row)
        top += _ROW
    page.write(
        14,
        top + 20,
        f"Pending Obligations/Uncleared cheques as on {END} "
        "(as on Saturday):",
    )
    top += 30
    if cut_heading:
        page.cells(top, header, count=2)
        page = _Page()
        pages.append(page)
        page.cells(-4, header, skip=2)
        top = 14
    else:
        if move_heading:
            page = _Page()
            pages.append(page)
            top = 0
        page.rule(top, top + 32)
        page.cells(top, header)
        top += 32
    for row in pending:
        page.rule(top, top + _ROW)
        page.cells(top, row)
        top += _ROW
    page.write(14, top + 20, notes)
    return _render(pages)


def _render(pages):
    writer = PdfWriter()
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    for drawn in pages:
        page = writer.add_blank_page(width=842, height=_HEIGHT)
        stream = DecodedStreamObject()
        stream.set_data("\n".join(drawn.drawing).encode("ascii"))
        page.replace_contents(stream)
        page[NameObject("/Resources")] = DictionaryObject(
            {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})}
        )
    out = BytesIO()
    writer.write(out)
    return out.getvalue()
