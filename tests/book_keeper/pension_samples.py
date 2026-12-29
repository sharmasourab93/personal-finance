"""Invented pension statements in the printed layout. No real values.

The PostgreSQL checks also use this module, and they run without pytest.
"""

from tests.book_keeper.investment_samples import change

ACCOUNT = "123456789012"
PERSON = "SYNTHETIC PERSON"
MANAGER = "NPS TRUST- A/C SAMPLE\nPENSION FUND"


def scheme(letter, tier):
    return f"{MANAGER}\nSCHEME {letter} - TIER {tier}"


def _header(tier, second):
    status = "Active" if second else "Not Activated"
    return [
        "NPS TRANSACTION STATEMENT\n"
        "Jan 01, 2026 To Jan 31, 2026\n"
        "Statement Generation Date:February 05, 2026 10:00 AM\n"
        f"NPS Transaction Statement for Tier {tier} Account",
        [
            ["PRAN", ACCOUNT, "Registration Date", "01-Jan-20"],
            ["Subscriber Name", PERSON, "Tier I Status", "ACTIVE"],
            ["Address", "SYNTHETIC STREET", "Tier II Status", status],
        ],
        [[f"Tier {tier} Nominee Name/s", "Percentage"], [PERSON, "100%"]],
    ]


def _overview(tier, letters, totals, holdings, charges=None):
    """Print the choice of schemes, the totals and the units held."""
    heads = [
        "Value of your Holdings\n(Investments) as on\nJan 31, 2026 (in Rs)\n(A)",
        "No of Contributions",
        "Total Contribution\nas on Jan 31, 2026\n(in Rs)\n(B)",
        "Total Withdrawal\nas on Jan 31, 2026\n(in Rs)\n(C)",
        "Total Notional\nGain/Loss as on\nJan 31, 2026 (in Rs)\nD=(A-B)+C",
    ]
    values = list(totals)
    if charges:
        heads.append(
            "Withdrawal/ deduction\nin units towards\n"
            "intermediary charges\n(in Rs)\n(E)"
        )
        values.append(charges)
    names = [scheme(letter, tier) for letter in letters]
    return [
        [
            ["Scheme Choice : ACTIVE CHOICE", None, None],
            ["Investment Option", "Scheme Details", "Percentage"],
            *[
                [f"Scheme {n}", name, "50.00%"]
                for n, name in enumerate(names, 1)
            ],
        ],
        [
            [*heads, "Return on Investment\n(XIRR)", "-1.25%"],
            [*values, "", ""],
        ],
        [
            ["Particulars", "References", *names],
            ["Scheme wise Value of your\nHoldings", "E=U*N", *holdings[0]],
            ["Total Units", "U", *holdings[1]],
            ["NAV as on 30-Jan-26", "N", *holdings[2]],
        ],
    ]


def _contributions(*rows):
    return [
        ["Date", "Particulars", "Uploaded By", "Contribution", None, None],
        [
            None,
            None,
            None,
            "Employee\nContribution (Rs)",
            "Employer's\nContribution (Rs)",
            "Total\n(Rs)",
        ],
        *(rows or [["No change affected in this period.", *[None] * 5]]),
    ]


def _transactions(tier, letters, rows, charges=False):
    blank = [None] * (3 if charges else 2)
    head = ["Date", "Particulars"]
    if charges:
        head.append(
            "Withdrawal/ deduction\nin units towards\n"
            "intermediary charges\n(Rs)"
        )
    for letter in letters:
        head += [scheme(letter, tier), None]
    return [
        head,
        blank + ["Amount (Rs)", "Units"] * len(letters),
        blank + ["NAV (Rs)", None] * len(letters),
        *rows,
    ]


def pension_pages(second=True, split=False, contributed=True):
    """Print Tier I, with a charge, and Tier II unless it is not active.

    ``split`` moves the last rows of a table to the next page, between the two
    rows of a movement.
    """
    rows = [
        ["01-Jan-26", "Opening balance", "", "", "100.0000", "", "40.0000"],
        [
            "09-Jan-26",
            "By Contribution for December,2025",
            "",
            "750.00",
            "50.0000",
            "250.00",
            "10.0000",
        ],
        [None, None, None, "15.0000", None, "25.0000", None],
        [
            "20-Jan-26",
            "Billing for Q3, 2025-2026",
            "(4.00)",
            "(3.00)",
            "(0.2000)",
            "(1.00)",
            "(0.0400)",
        ],
        [None, None, None, "15.0000", None, "25.0000", None],
        ["31-Jan-26", "Closing Balance", "", "", "149.8000", "", "49.9600"],
    ]
    table = _transactions("I", "EC", rows, charges=True)
    rest = []
    if split:
        table, rest = table[:-2], [[table[-2:]]]
    pages = [
        [
            *_header("I", second),
            *_overview(
                "I",
                "EC",
                ("3695.76", "4", "3000.00", "0.00", "695.76"),
                (
                    ("2396.80", "1298.96"),
                    ("149.8000", "49.9600"),
                    ("16.0000", "26.0000"),
                ),
                charges="4.00",
            ),
        ],
        [
            "Changes made during the selected period\n"
            "No change affected in this period.\n"
            "Contribution/Redemption Details during the selected period",
            _contributions(
                [
                    "09-Jan-26",
                    "For December, 2025",
                    "Sample Company",
                    "0.00",
                    "1000.00",
                    "1000.00",
                ]
            ),
            "Transaction Details",
            table,
        ],
        *rest,
        ["Notes\nThis page explains the statement."],
        [[["Intermediary", "Charge"], ["CRA", "Synthetic fee"]]],
    ]
    if not second:
        return pages
    receipt = [
        "12-Jan-26",
        "Tier-2 Contribution",
        "eNPS - Online",
        "500.00",
        "0.00",
        "500.00",
    ]
    movement = [
        ["12-Jan-26", "Tier-2 Contribution", "500.00", "25.0000"],
        [None, None, "20.0000", None],
    ]
    units, value = ("25.0000", "475.00") if contributed else ("0.0000", "0.00")
    totals = (
        (value, "1", "500.00", "0.00", "(25.00)")
        if contributed
        else (value, "0", "0.00", "0.00", "0.00")
    )
    return [
        *pages,
        [
            *_header("II", second),
            *_overview("II", "E", totals, ((value,), (units,), ("19.0000",))),
        ],
        [
            "Changes made during the selected period",
            [
                ["Date", "Tier Type", "Transaction Type"],
                ["15-Jan-26", "Tier-2", "SUBSCRIBER SHIFT"],
            ],
            "Contribution/Redemption Details during the selected period",
            _contributions(*([receipt] if contributed else [])),
            "Transaction Details",
            _transactions(
                "II",
                "E",
                [
                    ["01-Jan-26", "Opening balance", "", "0.0000"],
                    *(movement if contributed else []),
                    ["31-Jan-26", "Closing Balance", "", units],
                ],
            ),
        ],
        ["Notes\nThis page explains the statement."],
        [[["Intermediary", "Charge"], ["CRA", "Synthetic fee"]]],
    ]


def alter(pages, old, new, *, every=False):
    """Replace a whole cell, or else the first text that contains ``old``."""
    if not every:
        try:
            return change(pages, old, new)
        except IndexError:
            pass
    count = 0

    def swap(value):
        nonlocal count
        if isinstance(value, (list, tuple)):
            return [swap(item) for item in value]
        if value is None or old not in value or (count and not every):
            return value
        count += 1
        return value.replace(old, new)

    result = swap(pages)
    assert count
    return result


def annual(pages):
    """Print the same rows as the statement of a financial year."""
    for old, new in (
        ("Jan 01, 2026 To Jan 31, 2026", "Apr 01, 2025 To Mar 31, 2026"),
        ("01-Jan-26", "01-Apr-25"),
        ("31-Jan-26", "31-Mar-26"),
        ("NAV as on 30-Jan-26", "NAV as on 31-Mar-26"),
        ("Jan 31, 2026", "Mar 31, 2026"),
    ):
        pages = alter(pages, old, new, every=True)
    return pages


def recent_pages(split=False, charged=True):
    """Print the layout of November 2026, with one table for each scheme.

    The numbers are those of ``pension_pages``. ``split`` moves the last rows
    of the second scheme to the next page.
    """

    def name(letter, tier, way):
        return f"NPS TRUST- A/C SAMPLE\nSCHEME {letter} - TIER {tier} {way}"

    def scheme_table(title, rows):
        return [
            [title, None, None, None, None],
            ["Date", "Description", "Amount", "NAV", "Units"],
            *rows,
        ]

    def section(tier, holdings, tables, receipts, summary):
        header = _header(tier, True)
        # Each section prints only the status of its own tier.
        other = "Tier II Status" if tier == "I" else "Tier I Status"
        header[1] = [
            ["", "", "", ""] if row[2] == other else row for row in header[1]
        ]
        preference, totals, _ = _overview(tier, "E", *summary)
        head = [
            "Particulars",
            "Scheme wise Value of your\nHoldings(Investments) (in Rs) "
            "( E = U * N)",
            "Total Units ( U )",
            "NAV ( N )",
        ]
        return [
            [*header, preference, totals],
            [
                "Investment Details - Scheme Wise Summary",
                [head, *holdings],
                "Changes made during the selected period\n"
                "No change affected in this period.\n"
                "Contribution/Redemption Details during the selected period",
                _contributions(*receipts),
                "Transaction Details",
                *tables,
            ],
        ]

    first, second = name("E", "I", "POP"), name("C", "I", "POP")
    third = name("E", "II", "DIRECT")
    equity, debt = [
        scheme_table(
            title,
            [
                ["01-Jan-26", "Opening Balance", "", "", opening],
                [
                    "09-Jan-26",
                    "By Contribution for December,2025",
                    amount,
                    nav,
                    units,
                ],
                *(
                    [["20-Jan-26", "Billing for Q3, 2025-2026", *fee]]
                    if charged
                    else []
                ),
                ["31-Jan-26", "Closing Balance", "", "", closing],
            ],
        )
        for title, opening, amount, nav, units, fee, closing in (
            (
                first,
                "100.0000" if charged else "99.8000",
                "750.00",
                "15.0000",
                "50.0000",
                ("(3.00)", "15.0000", "(0.2000)"),
                "149.8000",
            ),
            (
                second,
                "40.0000" if charged else "39.9600",
                "250.00",
                "25.0000",
                "10.0000",
                ("(1.00)", "25.0000", "(0.0400)"),
                "49.9600",
            ),
        )
    ]
    rest = []
    if split:
        debt, rest = debt[:-2], [[debt[-2:]]]
    unused = (("0",), ("0",), ("0",))
    return [
        *section(
            "I",
            [
                [first, "2,396.80", "149.8000", "16.0000"],
                [second, "1,298.96", "49.9600", "26.0000"],
            ],
            [equity, debt],
            [
                [
                    "09-Jan-26",
                    "For December, 2025",
                    "Sample Company",
                    "0.00",
                    "1,000.00",
                    "1,000.00",
                ]
            ],
            (
                ("3,695.76", "4", "3,000.00", "0.00", "695.76"),
                unused,
                "4.00" if charged else None,
            ),
        ),
        *rest,
        *section(
            "II",
            [[third, "475.00", "25.0000", "19.0000"]],
            [
                scheme_table(
                    third,
                    [
                        ["01-Jan-26", "Opening Balance", "", "", "25.0000"],
                        ["31-Jan-26", "Closing Balance", "", "", "25.0000"],
                    ],
                )
            ],
            [],
            (("475.00", "1", "500.00", "0.00", "(25.00)"), unused),
        ),
        ["Notes\nThis page explains the statement."],
        [[["Intermediary", "Charge"], ["CRA", "Synthetic fee"]]],
    ]
