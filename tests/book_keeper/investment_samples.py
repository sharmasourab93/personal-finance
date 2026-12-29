"""Synthetic contract notes and consolidated account statements.

A page is a list of printed items in order: a string is a line of text and a
list of rows is a ruled table. ``None`` marks a cell merged into the one on
its left. Tests change one printed value and expect the reader to notice.
"""

from __future__ import annotations

from copy import deepcopy
from io import BytesIO
from unittest.mock import Mock

from pdfplumber.table import Table

from tests.book_keeper.samples import context_of, page_for

FIRST = "1234567800000001"
EMPTY = "1234567800000002"
ACTIVE = "1234567800000003"
BONDS = "IN12345600000004"
UNUSED = "IN12345600000005"

_PERIOD = "FROM 01-09-2026 TO 30-09-2026"
_MOVED = "STATEMENT OF TRANSACTIONS FOR THE PERIOD " + _PERIOD
_HELD = "HOLDING STATEMENT AS ON 30-09-2026"
_QUIET = "No Transaction during the period"
_BANNER = [
    "Synthetic banner",
    [
        [
            "Summary of\nInvestments",
            "Account\nDetails",
            "CDSL",
            "NSDL",
            "MF",
            "Notes",
            "About",
        ]
    ],
    "TEST HOLDER",
]
_CDSL = [
    "ISIN",
    "Security",
    "Current\nBal",
    "Frozen\nBal",
    "Pledge\nBal",
    "Pledge\nSetup\nBal",
    "Free Bal",
    "Market\nPrice /\nFace\nValue",
    "Value (`)",
]
_NSDL = [
    [
        "ISIN",
        "Security",
        "a) Current\nBal",
        "a) Frozen\nBal",
        "a) Locked\nin Bal",
        "a) Remat\nBal",
        "a) Remat\nLocked in\nBal",
        "Free bal",
        "Market\nPrice /\nFace\nValue",
        "Value(`)",
    ],
    [
        None,
        None,
        "b) Pledge\nTransit",
        "b) Pledge\nConfirmed",
        "b) Pledged\nlocked in",
        "b) Pledge\nLocked in",
        "b) Pending\nDemat",
        None,
        None,
        None,
    ],
]
_MOVES = [
    "ISIN",
    "Security",
    "Transaction\nParticulars",
    "Date",
    "Op. Bal",
    "Credit",
    "Debit",
    "Cl. Bal",
    "Stamp\nDuty\n(`)",
]


def _held(code, units, price, value):
    blank = ["--"] * 3
    return [code, "Synthetic\nsecurity", units, *blank, units, price, value]


def _total(value, width=9):
    text = f"Portfolio Value ` {value} as on 30-09-2026"
    return [text] + [None] * (width - 1)


def _account(kind, name, key, count, value):
    details = f"{name}\nDP Id: {key[:8]} Client Id :{key[8:]}"
    return [f"{kind} Demat Account", details, count, value]


def _funds(wide):
    title = "MUTUAL FUND UNITS HELD AS ON 30-09-2026"
    if not wide:
        header = [
            "Scheme Name",
            "ISIN",
            "Folio No.",
            "Closing\nBal\n(Units)",
            "NAV (`)",
            "Cumulative\nAmount",
            "Valuation (`)",
            "Unrealised\nProfit/Loss",
            "Profit/\nLoss(%)",
        ]
        fund = ["Synthetic\nfund", "INF000D010\n12", "12345/1", "4.000"]
        fund += ["25.000", "90.00", "100.00", "10.00", "11.11"]
        total = ["Grand Total", *[""] * 4, "90.00", "100.00", "", ""]
        return [[[title] + [None] * 8, header, fund, total]]
    header = [
        "Scheme Name",
        "ISIN",
        "Folio No.",
        "ARN Code",
        "Closing\nBal",
        "NAV (`)",
        "Cumulative\nAmount",
        "Valuation (`)",
        "Expense\nRatio",
        None,
        "Commission",
        "Profit",
        "Loss",
    ]
    second = ["", "", "", "", "(Units)", "", "Invested", ""]
    second += ["Regular", "Direct", "(in INR)", "Loss", "(%)"]
    fund = ["Synthetic\nfund", "INF000D01012", "12345/1", "DIRECT", "4.000"]
    fund += ["25.000", "90.00", "100.00", "0", ".50", "0", "10.00", "11.11"]
    total = ["Grand Total", *[""] * 5, "90.00", "100.00", *[""] * 5]
    return [title, [header, second, fund, total]]


def _commission():
    title = "TER & COMMISSION DETAILS FOR MF UNITS HELD IN CDSL"
    header = ["BO ID", "ISIN", "Scheme Name", "ARN Code", "Expense Ratio"]
    return [
        [title] + [None] * 6,
        [*header, None, "Gross Commission"],
        ["", "", "", "", "Regular", "Direct", "(in INR)"],
        [ACTIVE, "INF000B01028", "Synthetic\nfund", "DIRECT", "", ".50", ""],
    ]


def cas_pages(*, wide=False, commission=False):
    """Print five accounts and one folio, with two tables split by a page."""
    doubled = "".join(character * 2 for character in FIRST)
    summary = [
        ["Your Demat Account and Mutual Fund Folios\nIn the single name of\n"]
        + [None] * 3,
        [
            "Account Type",
            "Account Details",
            "No. of ISINs/\nSchemes",
            "Value in `",
        ],
        ["", "", "", ""],
        _account("CDSL", "FIRST LIMITED", FIRST, "2", "50.00"),
        _account("CDSL", "EMPTY LIMITED", EMPTY, "0", "0.00"),
        _account("CDSL", "ACTIVE LIMITED", ACTIVE, "2", "405.00"),
        _account("NSDL", "BOND LIMITED", BONDS, "1", "2,000.00"),
        _account("NSDL", "UNUSED LIMITED", UNUSED, "0", "0.00"),
        ["Mutual Fund Folios", "1 Folios", "1", "100.00"],
        ["", "", "Total", "2,555.00"],
        ["", "", "Grand Total", "2,555.00"],
    ]
    summary[0][0] += "TEST HOLDER ( PAN :TEST )"
    pages = [
        [
            "Central Depository Services (India) Limited",
            "CONSOLIDATED ACCOUNT STATEMENT (CAS) FOR SECURITIES",
        ],
        [
            "CAS ID: TEST0001",
            "Statement for the period from 01-Sep-2026 to 30-Sep-2026",
            summary,
        ],
        [
            *_BANNER,
            "DEMAT ACCOUNTS HELD WITH CDSL",
            f"DP Name : FIRST LIMITED BO ID : {doubled}",
            _MOVED,
            _QUIET,
            _HELD,
            [_CDSL, _held("INF000A01011", "1.000", "10.0000", "10.00")],
        ],
        [
            *_BANNER,
            [
                _CDSL,
                _held("INF000A01029", "2.000", "20.0000", "40.00"),
                _total("50.00"),
            ],
            f"DP Name : EMPTY LIMITED BO ID : {EMPTY}",
            _MOVED,
            _QUIET,
            "Nil Holding",
            f"DP Name : ACTIVE LIMITED BO ID : {ACTIVE}",
            _MOVED,
            [
                _MOVES,
                ["INE000B01012", "Synthetic\nshare", "EP-DR\nTxn:1"]
                + ["04-09-2026", "5.000", "--", "5.000", "0.000", "0"],
                ["INF000B01028", "Synthetic\nfund", "PAYOUT-CR"]
                + ["05-09-2026", "10.000", "2.500", "--", "12.500", "0"],
            ],
        ],
        [
            *_BANNER,
            [
                _MOVES,
                ["INF000B01028", "Synthetic\nfund", "PAYOUT-CR"]
                + ["12-09-2026", "12.500", "1.000", "--", "13.500", "0"],
            ],
            _HELD,
            [
                _CDSL,
                _held("INE000B01012", "--", "100.0000", "0.00"),
                _held("INF000B01028", "13.500", "30.0000", "405.00"),
                _total("405.00"),
            ],
        ],
        [
            *_BANNER,
            "DEMAT ACCOUNTS HELD WITH NSDL",
            f"DP Name : BOND LIMITED DPID : {BONDS}",
            _MOVED,
            [
                _MOVES,
                ["INE000C07014", "Synthetic\nbond", "To\nRedemption:1"]
                + ["10-09-0026", "3", "--", "1", "2", ""],
            ],
            _HELD,
            [
                *_NSDL,
                ["INE000C07014", "Synthetic\nbond", "2\n--"]
                + ["--\n--"] * 4
                + ["2", "1000", "2,000.00"],
                _total("2,000.00", 10),
            ],
            "No Margin Re-Pledge Transaction during the period",
            f"DP Name : UNUSED LIMITED DPID : {UNUSED}",
            _MOVED,
            [[_QUIET], ["Nil Holding"]],
            "No Margin Re-Pledge Transaction during the period",
            "For any queries regarding demat account statement, ask them.",
        ],
        [
            *_BANNER,
            "MUTUAL FUND UNITS HELD WITH MF/RTA",
            *_funds(wide),
            [["Synthetic load"], ["Synthetic scheme"], ["Notes: synthetic"]],
        ],
        [*_BANNER, "NOTES TO CAS", "Synthetic closing notes"],
    ]
    if commission:
        pages.insert(5, [*_BANNER, _commission(), "Synthetic footnote"])
    for index, page in enumerate(pages[1:], start=1):
        page.append(f"Page {index} of {len(pages) - 1}")
    return deepcopy(pages)


def older_cas_pages():
    """Print the features found only in some months since March 2024."""
    pages = cas_pages()
    for page in pages:
        for index, item in enumerate(page):
            if isinstance(item, list) and item[0][0].startswith("Summary of"):
                page[index] = [item[0][:-1]]
    summary = pages[1][2]
    summary[5][2:] = ["3", "2,405.00"]
    summary[9][3] = summary[10][3] = "4,555.00"

    # Details of the account, then a group of rows that names its fund once.
    active = pages[3]
    place = active.index(f"DP Name : ACTIVE LIMITED BO ID : {ACTIVE}")
    active[place + 1 : place + 1] = ["Nominee Name : SYNTHETIC", "BSDA : NO"]
    active[-2] += [
        ["", "", "MP Acpt:1 CTRBO\n2 CR PB SG AL\nEX 3"]
        + ["06-09-2026", "12.500", "3.000", "--", "12.500", ""],
        ["", "", "BSECH-CR 1"]
        + ["07-09-2026", "", "0.500", "--", "13.000", ""],
    ]
    pages[4][3][1][4:6] = ["13.000", "0.500"]

    # Footnote marks, locked units and a separate table of bonds.
    held = pages[4][5]
    held[2][0] += "\n!!"
    total = held.pop()[0]
    pages[4][6:6] = [
        _HELD + " (Other Details)",
        [
            ["ISIN", "Security", "Date", "Balance\nDescription", "Lockin"]
            + ["Pending\nDemat", "Pending\nRemat"],
            ["INF000B01028", "Synthetic\nfund", "01-04-2027", "Lock-in"]
            + ["1.500", "--", "--"],
            [total] + [None] * 6,
        ],
        "Note:",
        "* ISIN Frozen for Debit < BO ISIN Frozen for Debit Partial "
        "> BO ISIN Frozen for Debit Full",
        "HOLDING STATEMENT OF BONDS AS ON 30-09-2026",
        [
            ["ISIN", "ISIN Name", "Coupon /\nRate /\nFrequency"]
            + ["Maturity\nDate", "Quantity", "Face Value\nper Bond\n(in `)"]
            + ["Market\nValue per\nBond(in `)", "Value in (`)"],
            ["INE000B07020", "Synthetic bond", "10.00", "01012030"]
            + ["2.00", "1,000.00", "1,000.00", "2,000.00"],
            ["Portfolio Value for Bonds ` 2,000.00 as on 30-09-2026"]
            + [None] * 7,
        ],
    ]
    # A bond without a market price is valued at its face value.
    pages[5][8][2][8] = "0.0000"

    heading = [
        ["Folio No : 12345/1 Mode of Holding : SINGLE"] + [None] * 8,
        ["ISIN : INF000D01012 UCC : TEST"] + [None] * 8,
    ]
    columns = ["Date", "Transaction\nDescription", "Amount (`)", "NAV (`)"]
    columns += ["Price (`)", "Units", "Stamp\nDuty (`)", "Income", "Capital"]
    funds = pages[6]
    funds[4:5] = [
        [
            ["MUTUAL FUND UNITS HELD WITH MF/RTA"],
            [_MOVED],
        ],
        "Synthetic Mutual Fund",
        "D1 - Synthetic fund",
        [
            *heading,
            columns,
            ["", "Opening Balance", *[""] * 3, "3.500", *[""] * 3],
            ["02-09-2026", "Purchase", "25.00", "25.0000", "25.0000"]
            + ["1.000", ".01", "0", "0"],
        ],
        f"Page 6 of {len(pages) - 1}",
    ]
    del funds[3]
    last = [
        *_BANNER[:1],
        [_BANNER[1][0][:-1]],
        _BANNER[2],
        [
            ["03-09-2026", "Redemption", "-12.50", "25.0000", "25.0000"]
            + ["-.500", "0", "0", "0"],
            ["", "STT", ".01", *[""] * 6],
            ["", "Closing Balance", *[""] * 3, "4.000", *[""] * 3],
        ],
        "Quiet Mutual Fund",
        "Q1 - Quiet fund",
        [
            ["Folio No : 67890 Mode of Holding : SINGLE"],
            ["ISIN : INF000D01020 UCC : TEST"],
        ],
        _QUIET,
        [
            ["MUTUAL FUND UNITS HELD AS ON 30-09-2026"] + [None] * 6,
            ["Scheme Name", "ISIN", "Folio No.", "Closing\nBal\n(Units)"]
            + ["NAV (`)", "Cumulative\nAmount", "Valuation (`)"],
            # The first letter of the ISIN is lost at the edge of the cell.
            ["Synthetic\nfund", "NF000D01012", "12345/1", "4.000"]
            + ["25.000", "90.00", "100.00"],
            ["Grand Total", *[""] * 4, "90.00", "100.00"],
        ],
        [["Synthetic load"]],
    ]
    del funds[funds.index(f"Page 6 of {len(pages) - 1}") :]
    pages.insert(7, last)
    for index, page in enumerate(pages[1:], start=1):
        if isinstance(page[-1], str) and page[-1].startswith("Page "):
            page.pop()
        page.append(f"Page {index} of {len(pages) - 1}")
    return deepcopy(pages)


_SIDE = ["Quantity", "WAP (Weighted\nAverage Price)", "Brokerage\nper share"]
_SIDE.append("WAP (across\nexchanges)")
_FEES = {
    "Pay in/Pay out obligation": "-502.00",
    "Taxable value of supply (Brokerage)": "0.00",
    "Exchange transaction charges": "(0.02)",
    "Clearing charges": "0.00",
    "CGST": "(0.01)",
    "SGST": "(0.01)",
    "IGST": None,
    "Securities transaction tax": "(1.00)",
    "SEBI turnover fees": "0.00",
    "Stamp duty": "(0.10)",
    "Net amount receivable/(payable by client)": "(503.14)",
}


def _fill(trade, code, side, quantity, rate, value):
    row = ["1001", "10:00:00", trade, "10:00:01", f"SYNTHETIC/\n{code}", side]
    return [*row, "NSE", quantity, "0.00", rate, "", value, ""]


def note_pages():
    """Print three buys, two of them equal, and one sale."""
    identity = [
        ["Contract note no:", "TEST/1", "", "NCL-Cash", "NCL-F&O"],
        ["Invoice Reference Number (IRN)", "TEST/1", "", "", ""],
        ["Trade date:", "10/09/2026", "Settlement no:", "2026001", ""],
        ["", "", "Settlement date:", "11/09/2026", ""],
        ["", "", "", "", ""],
    ]
    summary = [
        ["Security\ndescription", None, "BUY", None, None, None, None]
        + ["SELL", None, None, None, None, "Net obligation\nfor ISIN", None],
        ["ISIN", "Security name", *_SIDE, "Total BUY\nvalue after\nbrokerage"]
        + [*_SIDE, "Total SELL\nvalue after\nbrokerage"]
        + ["Net quantity", "Net obligation\nfor ISIN"],
        ["INE000A01010", "ONE", "7", "100.4286", "0.0000", "100.4286"]
        + ["703.00", "0", "0.0000", "0.0000", "0.0000", "0.00"]
        + ["7", "(703.00)"],
        ["INE000A01028", "TWO", "0", "0.0000", "0.0000", "0.0000", "0.00"]
        + ["4", "50.2500", "0.0000", "50.2500", "201.00", "-4", "201.00"],
    ]
    fees = [["", "NCL-Cash", "NCL-F&O", "Net total"]]
    for label, value in _FEES.items():
        total = label.startswith(("Pay in", "Net amount"))
        fees.append([label, value, "0.00" if total else None, value])
    header = [
        "Order no.",
        "Order time",
        "Trade no.",
        "Trade time",
        "Security /\nContract\ndescription",
        "Buy(B) /\nSell(S)",
        "Exchange",
        "Quantity",
        "Brokerage\nper unit",
        "Net rate\nper unit",
        "Closing rate\nper unit",
        "Net total\n(before\nlevies)",
        "Remarks",
    ]
    fills = [
        header,
        _fill("1", "INE000A01010", "B", "2", "100.0000", "(200.00)"),
        _fill("1", "INE000A01010", "B", "2", "100.0000", "(200.00)"),
        _fill("2", "INE000A01010", "B", "3", "101.0000", "(303.00)"),
        _fill("3", "INE000A01028", "S", "4", "50.2500", "201.00"),
    ]
    heading = "Zerodha Broking\nContract note cum tax invoice\nUCC: TEST01"
    return [
        [heading, [["Synthetic"], ["Synthetic"]], identity],
        [summary],
        [fees],
        [[["Synthetic", "Synthetic"]] * 5],
        ["Annexure A\nEquity", fills],
    ]


_GROSS = "2Gross Rate/\nTrade Price\nPer Unit(Rs)"
_OPTION = "SMP24AUG1CE"
_CODES = [
    ["", "Equity", "Futures and\nOptions"],
    ["*Trading/Back Office\nCode (if different from UCC)", "TEST01", "TEST01"],
]
# Two buys and a sale of a security, and an option bought and sold in parts.
_OLDER_FILLS = [
    ("SAMPLE-EQ/\nINE000A01010", "B", "NSE", "2", "100.00", "(200.00)"),
    ("SAMPLE-EQ/\nINE000A01010", "B", "BSE", "1", "100.10", "(100.10)"),
    ("SAMPLE-EQ/\nINE000A01010", "S", "NSE", "1", "101.00", "101.00"),
    (_OPTION, "B", "NSE", "50", "2.05", "(102.50)"),
    (_OPTION, "S", "NSE", "25", "3.00", "75.00"),
    (_OPTION, "S", "NSE", "25", "3.10", "77.50"),
]


def _older_header():
    return [
        "Order No.",
        "Order\nTime",
        "Trade No.",
        "Trade\nTime",
        "Security /\nContract\nDescription",
        "Buy(B) /\nSell(S)",
        "Exchange",
        "Quantity",
        _GROSS,
        "Brokerage\nper Unit\n(Rs)",
        "Net Rate per\nUnit (Rs)",
        "Closing Rate\nper Unit (only\nfor\nDerivatives)",
        "Net Total\n(Before\nLevies) (Rs)",
        "Remarks",
    ]


def _older_rows(fills):
    return [
        ["1001", "10:00:00", str(i), "10:00:01", name, side, exchange]
        + [quantity, rate, "", rate, "", value, ""]
        for i, (name, side, exchange, quantity, rate, value) in enumerate(
            fills, 1
        )
    ]


def _older_total(label, quantity, value):
    return [""] * 4 + [label, "", "", quantity, "", "", "", "", value, ""]


def _older_charges():
    """Charge brokerage in both segments. The last total is one paisa off."""
    return [
        ["", "Equity", "Futures and\nOptions", "NET TOTAL"],
        ["Pay in/Pay out obligation", "(199.10)", "50.00", "(149.10)"],
        ["Taxable value of Supply (Brokerage)2", "(0.10)", "(40.00)"]
        + ["(40.10)"],
        ["Exchange transaction charges4", "(0.01)", "(0.13)", "(0.14)"],
        ["Clearing charges", "", "", ""],
        ["CGST (@9%)3", "", "", ""],
        ["SGST (@9%)3", "", "", ""],
        ["IGST (@18%)3", "(0.02)", "(7.22)", "(7.24)"],
        ["Securities transaction tax", "(0.40)", "(0.10)", "(0.50)"],
        ["SEBI turnover fees", "", "0.00", "0.00"],
        ["Stamp duty", "(0.05)", "", "(0.05)"],
        ["Net amount receivable/\n(payable by client)", "(199.68)", "2.55"]
        + ["(197.13)"],
    ]


def early_2024_note_pages():
    """Print executions with subtotals, as until July 2024."""
    heading = (
        "Zerodha Broking\nContract note cum tax invoice\n"
        "Contract Note No: TEST/1\nTrade Date: 01/07/2024\nUCC: TEST01"
    )
    settlement = [
        ["", "NSE-CM", "BSE-CM"],
        ["Settlement No:", "2024001", ""],
        ["Settlement Date:", "2024-07-02", ""],
    ]
    rows = _older_rows(_OLDER_FILLS)
    equity = [
        _older_header(),
        *rows[:3],
        _older_total("Sub Total", "2", "(199.10)"),
        _older_total("Net Total", "", "(199.10)"),
    ]
    options = [
        _older_header(),
        *rows[3:],
        _older_total("Sub Total", "0", "50.00"),
        _older_total("Net Total", "", "50.00"),
    ]
    return deepcopy(
        [
            [heading, _CODES, settlement],
            ["Equity", equity],
            ["Derivatives", options],
            [_older_charges()],
            ["Notes"],
        ]
    )


def late_2024_note_pages():
    """Print a summary and Annexure A, as from August 2024.

    The options continue on another page without a heading row.
    """
    identity = [
        ["Contract Note No:", "TEST/2", "", "NSE-CM", "BSE-CM"],
        ["Invoice Reference Number (IRN)", "TEST/2", "", "", ""],
        ["Trade Date:", "01/08/2024", "Settlement No:", "2024002", ""],
        ["", "", "Settlement Date:", "02/08/2024", ""],
        ["", "", "", "", ""],
    ]
    side = [
        "Quantity",
        "WAP\n(Weighted\nAverage Price)\n(across\nexchanges)#",
        "Brokerage\nper Share(Rs)",
        "WAP (across\nexchanges)\nafter\nbrokerage",
    ]
    securities = [
        ["Security\nDescription", None, "Buy", None, None, None, None]
        + ["Sell", None, None, None, None]
        + ["Net Obligation\nfor ISIN", None],
        ["ISIN", "Security Name\n/ Symbol", *side]
        + ["Total Buy Value\nafter\nBrokerage", "Quantity"]
        + ["WAP (across\nexchanges)", *side[2:]]
        + ["Total Sell\nValue after\nBrokerage", "Net Quantity"]
        + ["Net Obligation\nfor ISIN"],
        ["INE000A01010", "SAMPLE", "3", "100.03", "", "100.03", "300.10"]
        + ["1", "101.00", "", "101.00", "101.00", "2", "\u2212199.10"],
    ]
    contracts = [
        [
            "Contract\nDescription",
            "Buy(B)/Sell(S)/\nBF/CF",
            "Quantity",
            "WAP (Weighted Average\nPrice) Per Unit 1#",
            "Brokerage Per\nUnit (Rs)",
            "WAP Per unit after\nbrokerage (Rs)",
            "Closing Rate\nper Unit",
            "Net Total (Before\nLevies) (Rs)",
            "Remarks",
        ],
        [f"{_OPTION}\n- NSE", "B", "50", "2.05", "", "2.05", ""]
        + ["\u2212102.50", ""],
        [f"{_OPTION}\n- NSE", "S", "50", "3.05", "", "3.05", ""]
        + ["152.50", ""],
    ]
    rows = _older_rows(_OLDER_FILLS)
    heading = "Zerodha Broking\nCONTRACT NOTE CUM TAX INVOICE\nUCC: TEST01"
    return deepcopy(
        [
            [heading, [["Synthetic"], ["Synthetic"]], identity],
            [_CODES, "Equity", securities, "Derivatives", contracts],
            [_older_charges()],
            [[["Synthetic", "Synthetic"]] * 5],
            ["Annexure A\nEquity", [_older_header(), *rows[:3]]]
            + ["Derivatives", [_older_header(), *rows[3:5]]],
            [rows[5:]],
        ]
    )


def change(pages, old, new, *, nth=0):
    """Replace one printed cell or line, chosen by its exact text."""
    pages = deepcopy(pages)
    places = []
    for page in pages:
        for index, item in enumerate(page):
            if item == old:
                places.append((page, index))
            elif isinstance(item, list):
                places += [
                    (row, column)
                    for row in item
                    for column, cell in enumerate(row)
                    if cell == old
                ]
    holder, index = places[nth]
    holder[index] = new
    return pages


def investment_context(pages):
    """Open the printed pages without rendering a PDF."""
    return context_of(*map(_page, pages))


def _page(items):
    text = "\n".join(item for item in items if isinstance(item, str))
    tables, lines = [], []
    top = 0
    for item in items:
        if isinstance(item, str):
            lines += [
                {"text": line, "top": top + 10 * i, "bottom": top + 10 * i + 8}
                for i, line in enumerate(item.splitlines())
            ]
            top += 10 * len(item.splitlines()) + 10
            continue
        # A table's own text is also returned as lines, as in pdfplumber.
        lines.append({"text": "table text", "top": top + 1, "bottom": top + 9})
        table = Mock(spec=Table, bbox=(0, top, 500, top + 20 * len(item)))
        table.extract.return_value = item
        tables.append(table)
        top += 20 * len(item) + 10
    page = page_for(text, [t.extract.return_value for t in tables])
    page.find_tables.return_value = tables
    page.extract_text_lines.return_value = lines
    return page


def render_pdf(pages, hindi=False):
    """Draw the same pages, with ruled tables, as a real PDF.

    An account statement also prints a second font over its text.
    """
    from pypdf import PdfWriter
    from pypdf.generic import (
        ArrayObject,
        DecodedStreamObject,
        DictionaryObject,
        NameObject,
        NumberObject,
    )

    def font(name):
        return DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject(name),
                NameObject("/Encoding"): NameObject("/WinAnsiEncoding"),
            }
        )

    overlay = font("/Mangal")
    overlay[NameObject("/FirstChar")] = NumberObject(0)
    overlay[NameObject("/LastChar")] = NumberObject(255)
    overlay[NameObject("/Widths")] = ArrayObject([NumberObject(500)] * 256)
    overlay[NameObject("/FontDescriptor")] = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/FontDescriptor"),
            NameObject("/FontName"): NameObject("/Mangal"),
            NameObject("/Flags"): NumberObject(32),
            NameObject("/FontBBox"): ArrayObject(
                map(NumberObject, (0, -200, 1000, 800))
            ),
        }
    )
    writer = PdfWriter()
    for items in pages:
        page = writer.add_blank_page(width=600, height=840)
        drawing, top = [], 20

        def write(x, y, text, name="F1"):
            text = text.replace("\u2212", "-")
            for old in "\\()":
                text = text.replace(old, "\\" + old)
            drawing.append(f"BT /{name} 5 Tf {x} {840 - y} Td ({text}) Tj ET")

        def rule(x0, y0, x1, y1):
            drawing.append(f"{x0} {840 - y0} m {x1} {840 - y1} l S")

        for item in items:
            if isinstance(item, str):
                for line in item.splitlines():
                    write(20, top + 5, line)
                    if hindi:
                        write(24, top + 5, "overlay", "F2")
                    top += 9
                top += 5
                continue
            width = 560 / len(item[0])
            for row in item:
                height = 6 * max(len((c or "").splitlines()) for c in row) + 6
                for column, cell in enumerate(row):
                    left = 20 + column * width
                    if cell is None:
                        continue
                    end = column + 1
                    while end < len(row) and row[end] is None:
                        end += 1
                    right = 20 + end * width
                    for edge in (left, right):
                        rule(edge, top, edge, top + height)
                    rule(left, top, right, top)
                    rule(left, top + height, right, top + height)
                    for i, line in enumerate(cell.splitlines()):
                        write(left + 1, top + 7 + 6 * i, line)
                top += height
            top += 8
        if top > 830:
            raise ValueError("The sample does not fit on the page")
        stream = DecodedStreamObject()
        stream.set_data("\n".join(drawing).encode("cp1252"))
        page.replace_contents(stream)
        fonts = {"/F1": font("/Helvetica"), "/F2": overlay}
        page[NameObject("/Resources")] = DictionaryObject(
            {
                NameObject("/Font"): DictionaryObject(
                    {NameObject(k): v for k, v in fonts.items()}
                )
            }
        )
    data = BytesIO()
    writer.write(data)
    return data.getvalue()
