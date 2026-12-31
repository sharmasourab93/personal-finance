"""Mutual funds, from the Coin reports and the units in CDSL."""

import re
from collections.abc import Iterable, Mapping
from decimal import Decimal

from ledger.assets.demat import Demat, Movement
from ledger.assets.entries import (
    Entry,
    Found,
    Payment,
    Row,
    around,
    day,
    number,
    opening,
)

_REPORTS, _UNITS = "investment_source_tracker", "asset_source_tracker"
# The email and CDSL can be some days apart.
_DAYS = 10
# CDSL can leave out the last decimals of a unit.
_SAME_UNITS = Decimal("0.01")


def plain_name(fund: str) -> str:
    """Emails write one fund in several ways, and once as Python bytes."""
    text = re.sub(r"^b'(.*)'$", r"\1", fund, flags=re.IGNORECASE)
    return re.sub("[^A-Z0-9]", "", text.upper())


def read_funds(
    reports: Iterable[Row], demat: Demat, funds: Mapping[str, str]
) -> Found:
    """``funds`` gives the ISIN of each plain name, and of each ISIN itself."""
    found = Found()
    isins = set(funds.values())
    for isin in sorted(isins):
        if units := demat.at_start(isin):
            found.entries.append(opening(isin, units, None))
    left = [move for move in demat.movements if move.isin in isins]
    for report in sorted(
        reports, key=lambda row: (row["received_on"], row["source_key"])
    ):
        source = (_REPORTS, report["source_key"])
        isin = funds.get(plain_name(report["fund"]))
        if isin is None:
            found.problems[source] = "asset_missing"
            continue
        entry = _from_report(report, source, isin)
        found.entries.append(entry)
        same = _same_movement(entry, left)
        if same is not None:
            left.remove(same)
    for move in left:
        # A report comes within days, and CDSL prints the units once a month.
        # So a report that is still missing here was never sent.
        found.entries.append(_from_units(move, (_UNITS, move.key)))
    if demat.last_day:
        found.printed = {
            isin: (demat.last_day, demat.now(isin)) for isin in isins
        }
    return found


def _from_report(report: Row, source: tuple[str, str], isin: str) -> Entry:
    is_buy = report["report_type"] == "allotment"
    when = day(report["received_on"])
    amount, units = number(report["amount"]), number(report["units"])
    charges = sum(
        (
            number(report[name]) or Decimal(0)
            for name in ("stamp_duty", "exit_load", "stt")
        ),
        Decimal(0),
    )
    return Entry(
        asset=isin,
        source=source,
        entry_date=when,
        kind="buy" if is_buy else "sell",
        units=units if is_buy else -units,
        amount=amount,
        charges=charges or None,
        paid_from="payment",
        note="The day the report arrived",
        # The report of a sale shows what reaches the bank.
        payment=(
            Payment(amount + charges, *around(when, before=7, after=0))
            if is_buy
            else Payment(
                amount, *around(when, before=1, after=7), needs_rule=False
            )
        ),
    )


def _from_units(move: Movement, source: tuple[str, str]) -> Entry:
    is_buy = move.units > 0
    return Entry(
        asset=move.isin,
        source=source,
        entry_date=move.moved_on,
        kind="buy" if is_buy else "sell",
        units=move.units,
        amount=move.amount,
        paid_from="payment",
        note=None if move.amount else "Only the units are known",
        payment=(
            Payment(
                move.amount,
                *around(move.moved_on, before=1, after=7),
                needs_rule=False,
                # The tax on the sale is taken from it.
                tolerance=Decimal("0.0001"),
            )
            if move.amount and not is_buy
            else None
        ),
    )


def _same_movement(entry: Entry, moves: list[Movement]) -> Movement | None:
    fits = [
        move
        for move in moves
        if move.isin == entry.asset
        and abs(move.units - entry.units) <= _SAME_UNITS
        and abs((move.moved_on - entry.entry_date).days) <= _DAYS
    ]
    return min(
        fits,
        key=lambda move: abs((move.moved_on - entry.entry_date).days),
        default=None,
    )
