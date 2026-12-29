"""The NPS layout seen in November 2026, with one table for each scheme.

It prints no NAV date, and no total for a charge. The reader compares the
charges with the investment summary instead.
"""

from book_keeper.statement_readers.readers.investment_pdf import (
    clean,
    number,
    printed_date,
    require,
)
from book_keeper.statement_readers.readers.nps_statement_rows import (
    SCHEME,
    read_holding,
    read_movement,
    read_schemes,
)

_COLUMNS = ["Date", "Description", "Amount", "NAV", "Units"]


def is_holdings(head):
    return (
        len(head) == 4
        and head[0] == "Particulars"
        and head[1].startswith("Scheme wise Value of your Holdings")
        and head[1].endswith("( E = U * N)")
        and head[2:] == ["Total Units ( U )", "NAV ( N )"]
    )


def is_scheme_table(table):
    head = [clean(cell) for cell in table[0]]
    return (
        len(head) == 5
        and SCHEME.fullmatch(head[0]) is not None
        and not any(head[1:])
        and len(table) > 1
        and [clean(cell) for cell in table[1]] == _COLUMNS
    )


def read_2026_holdings(table, tier, end, frequency):
    schemes = read_schemes([row[0] for row in table[1:]], tier)
    holdings = [
        read_holding(row[1:], scheme, tier, end, frequency)
        for row, scheme in zip(table[1:], schemes, strict=True)
    ]
    return schemes, holdings


def _units(row, label, day):
    require(
        clean(row[1]).lower() == label
        and printed_date(clean(row[0]), "%d-%b-%y") == day
        and not any(map(clean, row[2:4])),
        "pension_balance",
    )
    units = number(row[4])
    require(units >= 0, "pension_balance")
    return units


def read_2026_transactions(tables, schemes, tier, start, end, frequency):
    """Return the units and the movements, grouped as in the older layout."""
    require(
        read_schemes([table[0][0] for table in tables], tier) == schemes,
        "pension_scheme",
    )
    opening, closing, columns = {}, {}, []
    for table, scheme in zip(tables, schemes, strict=True):
        rows = table[2:]
        require(
            len(rows) >= 2 and all(len(row) == 5 for row in rows),
            "pension_movement",
        )
        opening[scheme[0]] = _units(rows[0], "opening balance", start)
        closing[scheme[0]] = _units(rows[-1], "closing balance", end)
        entries = []
        previous = start
        for row in rows[1:-1]:
            day = printed_date(clean(row[0]), "%d-%b-%y")
            require(previous <= day <= end, "pension_movement")
            previous = day
            _, text, amount, nav, units = row
            entries.append(
                read_movement(
                    (text, amount, units, nav),
                    scheme,
                    tier,
                    day,
                    frequency,
                    row,
                )
            )
        columns.append(entries)
    # Every movement is split over all schemes, in the same order.
    moves = [[(e.as_of, e.description) for e in col] for col in columns]
    require(all(m == moves[0] for m in moves), "pension_movement")
    return opening, list(zip(*columns, strict=True)), closing
