"""Tier I portal export of a completed financial year.

The tables can continue on the next page. A scheme can close during the year,
when it is merged into another one.
"""

import re
from datetime import date, timedelta
from decimal import localcontext

from book_keeper.investments.checks import check_sum
from book_keeper.investments.pension import (
    check_receipts,
    check_totals,
    check_units,
)
from book_keeper.statement_readers.readers.investment_pdf import (
    clean,
    printed_date,
    require,
    single,
)
from book_keeper.statement_readers.readers.nps_portal import (
    _day,
    _movements,
    _summary,
)
from book_keeper.statement_readers.readers.nps_portal_tier_two import _leg
from book_keeper.statement_readers.readers.nps_statement_rows import (
    read_holding,
    read_schemes,
)

_HEAD = ["Date", "Description", "Amount (in ₹)", "NAV", "Units"]
_PERIOD = r"([a-z]+ \d{2}, \d{4}) to ([a-z]+ \d{2}, \d{4})"
_MERGED = re.compile(
    r"(Transfer of units|Units credited) due to merger of"
    r" Scheme ([ECGA]) with Scheme ([ECGA])"
)
_WEEK = timedelta(days=7)
_NO_CHANGE = "No change affected in this period"
# Moving to another employer changes no units.
_SHIFT = re.compile(
    r"(\d{2}-[A-Z][a-z]{2}-\d{4}) (Tier-1) (Subscriber Shifting)"
    r" From ::\w+ To :=>\w+\."
)


def _period(text):
    return [printed_date(d, "%B %d, %Y") for d in single(_PERIOD, text)]


def covers_a_year(pages):
    start, end = _period(pages[0].extract_text() or "")
    return (start.month, start.day, end) == (
        4,
        1,
        date(start.year + 1, 3, 31),
    )


def _changes(text, start, end):
    part = clean(
        text.partition("Changes made during the selected period")[2].partition(
            "Contribution/Redemption Details"
        )[0]
    )
    if part == _NO_CHANGE:
        return []
    heading = "Date Tier Type Transaction Type SUBSCRIBER SHIFT "
    rows = _SHIFT.findall(part)
    require(
        part.startswith(heading)
        and rows
        and not _SHIFT.sub("", part.removeprefix(heading)).strip()
        and all(start <= _day(row[0]) <= end for row in rows),
        "pension_changes",
    )
    return [list(row) for row in rows]


def _tables(tables):
    """Return the contributions and one table for each scheme."""
    receipts, schemes = [], []
    require(
        len(tables) > 2
        and len(tables[-1]) == 4
        and all(len(row) == 2 for row in tables[-1])
        and clean(tables[-1][-1][0]) == "View More",
        "pension_layout",
    )
    for table in tables[:-1]:
        rows = list(table)
        # The border of a table that reaches the end of a page adds empty rows.
        while rows and not any(map(clean, rows[-1])):
            rows.pop()
        if not rows:
            continue
        widths = {len(row) for row in rows}
        if widths == {6}:
            require(not schemes, "pension_layout")
            receipts += rows
            continue
        require(widths == {5}, "pension_layout")
        if list(map(clean, rows[0])) == _HEAD:
            schemes.append(rows)
            continue
        # Only a table without its last row can continue.
        require(
            schemes and clean(schemes[-1][-1][1]).lower() != "closing balance",
            "pension_continued",
        )
        schemes[-1] += rows
    require(receipts and schemes, "pension_layout")
    return receipts, schemes


def _take_merger(tables, schemes):
    """Take out the two rows that move a scheme into another one."""
    legs, rest = {}, []
    for table, scheme in zip(tables, schemes, strict=True):
        kept = []
        for row in table:
            match = _MERGED.fullmatch(clean(row[1]))
            if match is None:
                kept.append(row)
                continue
            outgoing = match[1] == "Transfer of units"
            require(
                outgoing not in legs
                and match[2] != match[3]
                and scheme[0] == match[2 if outgoing else 3],
                "pension_movement",
            )
            legs[outgoing] = (
                match.groups()[1:],
                _leg(row, scheme, outgoing, 1, "annual"),
            )
        rest.append(kept)
    if not legs:
        return rest, []
    require(len(legs) == 2, "pension_movement")
    (names, left), (same_names, right) = legs[True], legs[False]
    require(
        names == same_names
        and left.amount == -right.amount
        and left.as_of <= right.as_of <= left.as_of + _WEEK,
        "pension_movement",
    )
    return rest, [left, right]


def _check_closed(opening, movements, closing, holdings, merger):
    """A scheme that is not held any more was moved out completely."""
    held = {entry.scheme for entry in holdings}
    gone = {merger[0].scheme} - held if merger else set()
    require(closing.keys() - held == gone, "pension_holding_units")
    for scheme in gone:
        require(closing[scheme] == 0, "pension_holding_units")
        check_sum(
            [
                opening[scheme],
                *(e.units for e in movements if e.scheme == scheme),
            ],
            closing[scheme],
        )
    check_units(
        {k: v for k, v in opening.items() if k not in gone},
        [e for e in movements if e.scheme not in gone],
        {k: v for k, v in closing.items() if k not in gone},
        holdings,
    )


def read_portal_year(pages, read_receipts):
    """Validate a whole year before constructing a statement result."""
    texts = [page.extract_text() or "" for page in pages]
    raw = [page.extract_tables() for page in pages]
    require(len(pages) > 1 and len(raw[0]) == 4, "pension_layout")
    identity, preferences, labels, held = raw[0]
    first, whole = clean(texts[0]), "\n".join(texts)
    require(
        "NPS Transaction Statement for Tier I Account" in first
        and "Tier II" not in first
        and list(map(clean, identity[0][-2:])) == ["Tier I Status", "Active"],
        "pension_tier_status",
    )
    account = single(r"\bPRAN\s+(\d{12})\b", texts[0])
    start, end = _period(texts[0])
    require(
        len(held) > 1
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
    require(end - _WEEK <= nav_day <= end, "pension_nav_date")
    # This is the choice of today, so it can differ from what was held.
    require(all(len(row) == 3 for row in preferences), "pension_preference")
    read_schemes([row[1] for row in preferences], 1)
    receipt_rows, tables = _tables([t for page in raw[1:] for t in page])
    headings = [
        clean(line)
        for line in whole.partition("Transaction Details")[2].splitlines()
        if " SCHEME " in line
    ]
    require(len(headings) == len(tables), "pension_scheme")
    schemes = read_schemes(headings, 1)
    names = dict(schemes)
    with localcontext() as ctx:
        ctx.prec = 64
        receipts = read_receipts(
            receipt_rows, 1, start, end, "annual", portal=True
        )
        holdings = [
            read_holding(row[1:], scheme, 1, end, "annual")
            for row, scheme in zip(
                held[1:],
                read_schemes([row[0] for row in held[1:]], 1),
                strict=True,
            )
        ]
        require(
            all(names.get(e.scheme) == e.scheme_name for e in holdings),
            "pension_scheme",
        )
        tables, merger = _take_merger(tables, schemes)
        opening, groups, closing = _movements(
            tables,
            schemes,
            start,
            end,
            "annual",
            (merger[0].scheme, merger[0].as_of) if merger else None,
        )
        movements = [e for group in groups for e in group] + merger
        require(
            all(start <= e.as_of <= end for e in merger), "pension_movement"
        )
        _check_closed(opening, movements, closing, holdings, merger)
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
        "changes": _changes(whole, start, end),
    }
    return account, start, end, [*receipts, *movements, *holdings], details
