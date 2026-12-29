"""Rows that every layout of the NPS statement shares."""

import re

from book_keeper.investments.pension import check_priced
from book_keeper.investments.records import PensionEntry
from book_keeper.statement_readers.readers.investment_pdf import (
    clean,
    number,
    require,
)

TIERS = {"I": 1, "II": 2}
MONTH = (
    r"(?:January|February|March|April|May|June|July|August|September|October"
    r"|November|December), ?[0-9]{4}"
)
# A withdrawal, switch or correction matches neither of these and is refused.
ALLOTMENT = re.compile(
    rf"By Contribution for {MONTH}|By Voluntary Contributions"
    r"|Tier-2 Contribution"
)
CHARGE = re.compile(r"Billing for Q[1-4], [0-9]{4}-[0-9]{4}")
# Since 2026 the name ends with the way the units are bought.
SCHEME = re.compile(
    r"\S.* SCHEME ([ECGA]) - TIER (I{1,2})(?: (?:POP|DIRECT))?"
)


def read_schemes(cells, tier):
    """Read each scheme heading as its letter and printed name."""
    schemes = []
    for cell in cells:
        name = clean(cell)
        match = SCHEME.fullmatch(name)
        require(match and TIERS[match[2]] == tier, "pension_scheme")
        schemes.append((match[1], name))
    letters = [letter for letter, _ in schemes]
    require(letters and len(set(letters)) == len(letters), "pension_scheme")
    return schemes


def read_holding(cells, scheme, tier, end, frequency):
    """Read the printed value, units and NAV of one scheme."""
    value, units, nav = map(number, cells)
    require(value >= 0 and units >= 0 and nav > 0, "pension_holdings")
    entry = PensionEntry(
        kind="holding",
        frequency=frequency,
        tier=tier,
        scheme=scheme[0],
        scheme_name=scheme[1],
        as_of=end,
        amount=value,
        nav=nav,
        units=units,
        raw_cells=tuple(cells),
    )
    check_priced(entry)
    return entry


def read_movement(cells, scheme, tier, day, frequency, raw):
    """Read the description, amount, units and NAV of one movement."""
    text = clean(cells[0])
    charge = CHARGE.fullmatch(text) is not None
    require(charge or ALLOTMENT.fullmatch(text), "pension_movement")
    amount, units, nav = map(number, cells[1:])
    require(
        nav > 0
        and (max(amount, units) <= 0 if charge else min(amount, units) >= 0),
        "pension_direction",
    )
    entry = PensionEntry(
        kind="charge" if charge else "allotment",
        frequency=frequency,
        tier=tier,
        scheme=scheme[0],
        scheme_name=scheme[1],
        as_of=day,
        description=text,
        amount=amount,
        nav=nav,
        units=units,
        raw_cells=tuple(raw),
    )
    check_priced(entry)
    return entry
