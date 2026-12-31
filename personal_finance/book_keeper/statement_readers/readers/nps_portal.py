"""Read the four-page Tier I year-to-date export from the NPS portal."""

import re
from datetime import date, timedelta
from decimal import localcontext

from book_keeper.investments.pension import (
    check_receipts,
    check_totals,
    check_units,
)
from book_keeper.statement_readers.readers.investment_pdf import (
    clean,
    number,
    printed_date,
    require,
    single,
)
from book_keeper.statement_readers.readers.nps_statement_rows import (
    read_holding,
    read_movement,
    read_schemes,
)


def _day(value):
    return printed_date(clean(value), "%d-%b-%Y")


def _summary(text, labels):
    """The column codes have borders, the values below them do not."""
    require(
        labels == [["(A)", "", "(B)", "(C)", "D=(A-B)+C", "E"]],
        "pension_summary",
    )
    block = text.partition("Investment Summary\n")[2].partition(
        "Investment Details"
    )[0]
    require(
        "Total Notional" in block and "intermediary" in block,
        "pension_summary",
    )
    values = block.strip().splitlines()[-1].split()
    require(
        len(values) == 11
        and [values[j] for j in (0, 3, 5, 7, 9)] == ["₹"] * 5,
        "pension_summary",
    )
    names = (
        "value",
        "contribution_count",
        "contributed",
        "withdrawn",
        "gain",
        "charges",
    )
    return {
        k: number(values[j])
        for k, j in zip(names, (1, 2, 4, 6, 8, 10), strict=True)
    }


def _position(row, label, expected):
    require(
        _day(row[0]) == expected
        and clean(row[1]).lower() == label
        and not any(map(clean, row[2:4])),
        "pension_balance",
    )
    units = number(row[4])
    require(units >= 0, "pension_balance")
    return units


def _movements(tables, schemes, start, end, frequency="ytd", closed=None):
    """Read the rows of each scheme, and group those of the same event.

    `closed` names a scheme that was moved into another one, and the day. Only
    that scheme may have no rows after it.
    """
    opening, closing, columns = {}, {}, []
    for table, scheme in zip(tables, schemes, strict=True):
        require(
            len(table) >= 3
            and all(len(row) == 5 for row in table)
            and list(map(clean, table[0]))
            == ["Date", "Description", "Amount (in ₹)", "NAV", "Units"],
            "pension_transaction_head",
        )
        opening[scheme[0]] = _position(table[1], "opening balance", start)
        closing[scheme[0]] = _position(table[-1], "closing balance", end)
        entries = []
        previous = start
        for row in table[2:-1]:
            day = _day(row[0])
            require(previous <= day <= end, "pension_movement")
            previous = day
            _, label, amount, nav, units = row
            entries.append(
                read_movement(
                    (label, amount, units, nav),
                    scheme,
                    1,
                    day,
                    frequency,
                    row,
                )
            )
        columns.append(entries)
    longest = max(columns, key=len)
    for column, scheme in zip(columns, schemes, strict=True):
        missing = longest[len(column) :]
        require(
            not missing
            or (
                closed is not None
                and scheme[0] == closed[0]
                and all(entry.as_of > closed[1] for entry in missing)
            ),
            "pension_movement",
        )
    groups = [
        tuple(column[i] for column in columns if i < len(column))
        for i in range(len(longest))
    ]
    for group in groups:
        require(
            len({(e.as_of, e.description) for e in group}) == 1,
            "pension_movement",
        )
    return opening, groups, closing


def read_portal(pages, read_receipts):
    """Validate printed evidence before constructing a statement result."""
    require(len(pages) == 4, "pension_layout")
    texts = [page.extract_text() or "" for page in pages]
    raw = [page.extract_tables() for page in pages]
    require(
        list(map(len, raw)) == [4, 1, 3, 1]
        and texts[3].startswith("Notes")
        and len(raw[3][0]) == 4
        and all(len(row) == 2 for row in raw[3][0])
        and clean(raw[3][0][-1][0]) == "View More",
        "pension_layout",
    )
    identity, preferences, labels, held = raw[0]
    require(
        "NPS Transaction Statement for Tier I Account" in clean(texts[0])
        and "Tier II" not in texts[0]
        and len(identity[0]) == 5
        and list(map(clean, identity[0][-2:])) == ["Tier I Status", "Active"],
        "pension_tier_status",
    )
    account = single(r"\bPRAN\s+(\d{12})\b", texts[0])
    dates = single(r"([a-z]+ \d{2}, \d{4}) to ([a-z]+ \d{2}, \d{4})", texts[0])
    start, end = [printed_date(d, "%B %d, %Y") for d in dates]
    require(
        start == date(start.year, 4, 1)
        and start < end < date(start.year + 1, 3, 31),
        "pension_period",
    )
    require(
        len(held) == 4
        and all(len(row) == 4 for row in held)
        and list(map(clean, held[0][:3]))
        == [
            "Particulars",
            "Scheme wise Value of your Holdings(Investments) (in ₹) (E = U * N)",
            "Total Units ( U )",
        ],
        "pension_holdings",
    )
    nav_day = _day(single(r"^NAV as on (\S+) \( N \)$", clean(held[0][3])))
    require(end - timedelta(days=7) <= nav_day <= end, "pension_nav_date")
    schemes = read_schemes([row[0] for row in held[1:]], 1)
    require(
        len(preferences) == len(schemes)
        and all(len(row) == 3 for row in preferences)
        and read_schemes([row[1] for row in preferences], 1) == schemes,
        "pension_preference",
    )
    require(
        texts[2].startswith("Transaction Details")
        and [clean(line) for line in texts[2].splitlines() if "SCHEME" in line]
        == [name for _, name in schemes],
        "pension_scheme",
    )
    require(
        clean(texts[1]).startswith(
            "Changes made during the selected period No change affected in "
            "this period Contribution/Redemption Details during the selected "
            "period Contribution Date Particulars Uploaded By Employee "
            "Employer's Total Contribution Contribution"
        ),
        "pension_changes",
    )
    with localcontext() as ctx:
        ctx.prec = 64
        receipts = read_receipts(raw[1][0], 1, start, end, "ytd", portal=True)
        holdings = [
            read_holding(row[1:], scheme, 1, end, "ytd")
            for row, scheme in zip(held[1:], schemes, strict=True)
        ]
        opening, groups, closing = _movements(raw[2], schemes, start, end)
        movements = [e for group in groups for e in group]
        check_units(opening, movements, closing, holdings)
        check_receipts(
            receipts, [g for g in groups if g[0].kind == "allotment"]
        )
        summary = _summary(texts[0], labels)
        require(
            -sum(e.amount for e in movements if e.kind == "charge")
            == summary["charges"],
            "pension_charge_total",
        )
        check_totals(
            summary["value"],
            summary["contributed"],
            summary["withdrawn"],
            summary["gain"],
            holdings,
        )
    details = {
        "tier": 1,
        "nav_date": nav_day.isoformat(),
        "summary": {k: str(v) for k, v in summary.items()},
        "opening_units": {k: str(v) for k, v in opening.items()},
        "preference": [list(map(clean, row[1:])) for row in preferences],
        "changes": [],
    }
    return account, start, end, [*receipts, *movements, *holdings], details
