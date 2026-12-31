"""Tier II portal export with a complete POP to DIRECT scheme conversion."""

import re
from datetime import date, timedelta
from decimal import localcontext

from book_keeper.investments.pension import check_priced, check_totals
from book_keeper.investments.records import PensionEntry
from book_keeper.statement_readers.readers.investment_pdf import (
    clean,
    number,
    printed_date,
    require,
    single,
)
from book_keeper.statement_readers.readers.nps_portal import (
    _day,
    _position,
    _summary,
)
from book_keeper.statement_readers.readers.nps_statement_rows import (
    read_holding,
    read_movement,
    read_schemes,
)


def _leg(row, scheme, outgoing, tier=2, frequency="ytd"):
    day, text, amount, nav, units = map(clean, row)
    entry = PensionEntry(
        kind="switch_out" if outgoing else "switch_in",
        frequency=frequency,
        tier=tier,
        scheme=scheme[0],
        scheme_name=scheme[1],
        as_of=_day(day),
        description=text,
        amount=number(amount),
        nav=number(nav),
        units=number(units),
        raw_cells=tuple(row),
    )
    sign = -1 if outgoing else 1
    require(
        entry.nav > 0 and entry.units * sign > 0 and entry.amount * sign > 0,
        "pension_direction",
    )
    check_priced(entry)
    return entry


def _table(table, scheme, start, end, outgoing):
    """Validate each scheme separately since the two NAVs can differ."""
    require(
        len(table) == 5
        and all(len(row) == 5 for row in table)
        and list(map(clean, table[0]))
        == ["Date", "Description", "Amount (in ₹)", "NAV", "Units"],
        "pension_transaction_head",
    )
    opening = _position(table[1], "opening balance", start)
    closing = _position(table[-1], "closing balance", end)
    fee, transfer = (table[2], table[3]) if outgoing else (table[3], table[2])
    charge = read_movement(
        (fee[1], fee[2], fee[4], fee[3]), scheme, 2, _day(fee[0]), "ytd", fee
    )
    require(charge.kind == "charge", "pension_charge")
    leg = _leg(transfer, scheme, outgoing)
    entries = [charge, leg] if outgoing else [leg, charge]
    require(
        start <= entries[0].as_of <= entries[1].as_of <= end,
        "pension_movement",
    )
    require(
        opening + charge.units + leg.units == closing
        and (closing if outgoing else opening) == 0,
        "pension_balance",
    )
    return opening, entries, closing


def _check_switch(outgoing, incoming):
    # Both tables must give the same reason, date and cash value.
    debit = single(
        r"^Scheme change as per ([a-z]+ [a-z]+) \(([a-z]+)\)$",
        outgoing.description,
    )
    credit = single(
        r"^Credit of units in Direct scheme Credit of units as per ([a-z]+ [a-z]+) ([a-z]+)$",
        incoming.description,
    )
    require(
        outgoing.as_of == incoming.as_of
        and outgoing.amount == -incoming.amount
        and tuple(x.lower() for x in debit)
        == tuple(x.lower() for x in credit),
        "pension_movement",
    )


def read_tier_two(pages):
    """Accept the two-page export only with explicit evidence of no receipts."""
    require(len(pages) == 2, "pension_layout")
    first, second = [p.extract_text() or "" for p in pages]
    tables = [p.extract_tables() for p in pages]
    require(list(map(len, tables)) == [3, 3], "pension_layout")
    (identity, labels, held), (old, new, notes) = tables
    require(
        "NPS Transaction Statement for Tier II Account" in clean(first)
        and "Tier I Account" not in clean(first)
        and len(identity[0]) == 6
        and list(map(clean, identity[0][3:]))
        == ["Tier II Status", "Active", ""],
        "pension_tier_status",
    )
    account = single(r"\bPRAN\s+(\d{12})\b", first)
    dates = single(r"([a-z]+ \d{2}, \d{4}) to ([a-z]+ \d{2}, \d{4})", first)
    start, end = [printed_date(d, "%B %d, %Y") for d in dates]
    require(
        start == date(start.year, 4, 1)
        and start < end < date(start.year + 1, 3, 31),
        "pension_period",
    )
    require(
        clean(first).endswith(
            "Changes made during the selected period No change affected in this period"
        )
        and clean(second.partition("Transaction Details")[0])
        == "Contribution/Redemption Details during the selected period Contribution "
        "Date Particulars Uploaded By Employee Employer's Total Contribution "
        "Contribution (₹) (₹) (₹) No change affected in this period"
        and len(notes) == 4
        and all(len(r) == 2 for r in notes)
        and clean(notes[-1][0]) == "View More",
        "pension_layout",
    )
    require(
        len(held) == 2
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
    headings = [
        clean(line) for line in second.splitlines() if "SCHEME" in line
    ]
    require(
        len(headings) == 2
        and headings[0].endswith(" POP")
        and headings[1] == headings[0].removesuffix(" POP") + " DIRECT"
        and headings[1] == clean(held[1][0])
        and "Scheme 1 " + headings[1] + " 100.00%" in clean(first),
        "pension_scheme",
    )
    src, dst = [read_schemes([h], 2)[0] for h in headings]
    with localcontext() as ctx:
        ctx.prec = 64
        opening, left, _ = _table(old, src, start, end, True)
        _, right, closing = _table(new, dst, start, end, False)
        _check_switch(left[1], right[0])
        holding = read_holding(held[1][1:], dst, 2, end, "ytd")
        require(holding.units == closing, "pension_holding_units")
        summary = _summary(first, labels)
        require(
            -left[0].amount - right[1].amount == summary["charges"],
            "pension_charge_total",
        )
        check_totals(
            summary["value"],
            summary["contributed"],
            summary["withdrawn"],
            summary["gain"],
            [holding],
        )
    details = {
        "tier": 2,
        "nav_date": nav_day.isoformat(),
        "summary": {k: str(v) for k, v in summary.items()},
        "opening_units": {src[0]: str(opening)},
        "preference": [[dst[1], "100.00%"]],
        "changes": [],
    }
    return account, start, end, [*left, *right, holding], details
