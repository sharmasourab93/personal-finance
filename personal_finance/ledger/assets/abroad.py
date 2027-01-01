"""The US account, and shares from the employer."""

import re
from collections import defaultdict
from collections.abc import Iterable

from ledger.assets.entries import (
    Entry,
    Found,
    Payment,
    Row,
    around,
    day,
    from_the_start,
    number,
)
from ledger.models import FIRST_DAY

_US = "us_transactions"
_PLAN = "share_plan_transactions"
# How each kind changes the cash of the account.
_CASH = {
    "deposit": ("deposit", 1),
    "withdrawal": ("withdrawal", -1),
    "buy": ("withdrawal", -1),
    "sell": ("deposit", 1),
    "dividend": ("interest", 1),
    "interest": ("interest", 1),
    "lending": ("interest", 1),
    "tax": ("charge", -1),
}


def read_us_account(rows: Iterable[Row]) -> Found:
    """A purchase takes cash and adds units, so one row has two entries."""
    rows = list(rows)
    found = Found()
    entries = us_entries(rows, found)
    found.entries = from_the_start(entries, found.problems)
    old = {
        (_US, row["source_key"])
        for row in rows
        if day(row["transaction_date"]) < FIRST_DAY
    }
    found.problems = {
        source: reason
        for source, reason in found.problems.items()
        if source not in old
    }
    return found


def us_entries(rows: Iterable[Row], found: Found) -> list[Entry]:
    """Every entry, also from before the ledger starts."""
    rows = list(rows)
    symbols = _symbols(rows)
    entries = []
    for row in rows:
        source = (_US, row["source_key"])
        when, amount = day(row["transaction_date"]), number(row["amount"])
        kind, sign = _CASH[row["kind"]]
        trade = row["kind"] in ("buy", "sell")
        symbol = row["symbol"] or symbols.get(_plain(row["name"]))
        if trade:
            if symbol is None:
                found.problems[source] = "symbol_missing"
                continue
            entries.append(
                Entry(
                    asset=f"us:{symbol}",
                    source=source,
                    entry_date=when,
                    kind=row["kind"],
                    units=number(row["units"]) * -sign,
                    amount=amount,
                    paid_from="invested cash",
                )
            )
        rupees = number(row["bank_amount"])
        from_bank = row["kind"] == "deposit"
        entries.append(
            Entry(
                asset=f"us:cash:{row['currency']}",
                source=source,
                entry_date=when,
                kind=kind,
                units=amount * sign,
                amount=amount,
                exchange_rate=(
                    round(rupees / amount, 4) if rupees and from_bank else None
                ),
                paid_from=(
                    "payment"
                    if from_bank or row["kind"] == "withdrawal"
                    else "invested cash" if trade else "nothing"
                ),
                part_no=2,
                # Without the bank row the rupees are unknown.
                payment=(
                    Payment(
                        rupees,
                        *around(when, before=5, after=5),
                        row["bank_record_id"],
                    )
                    if rupees and from_bank
                    else None
                ),
            )
        )
        if from_bank and not rupees:
            found.problems[source] = "payment_missing"
    return entries


def read_share_plan(rows: Iterable[Row]) -> Found:
    """The employee and the employer buy apart. A dividend is income."""
    found = Found()
    entries = []
    for row in rows:
        if row["kind"] == "dividend":
            continue
        source = (_PLAN, str(row["transaction_id"]))
        if row["salary_month"] and not row["salary_statement_uuid"]:
            found.problems[source] = "payslip_missing"
            continue
        units = number(row["units"])
        if units is None:
            found.problems[source] = "units_missing"
            continue
        is_buy = row["kind"] == "buy"
        entries.append(
            Entry(
                asset=f"plan:{row['symbol']}:{row['share']}",
                source=source,
                entry_date=day(row["transaction_date"]),
                kind=row["kind"],
                units=units if is_buy else -units,
                amount=number(row["amount"]),
                exchange_rate=number(row["exchange_rate"]),
                paid_from=(
                    "nothing"
                    if not is_buy
                    else "salary" if row["share"] == "employee" else "employer"
                ),
            )
        )
    found.entries = from_the_start(entries, found.problems)
    return found


def _symbols(rows: list[Row]) -> dict[str, str]:
    """A repeated order prints only the name of the fund."""
    names = defaultdict(set)
    for row in rows:
        if row["symbol"] and row["name"]:
            names[_plain(row["name"])].add(row["symbol"])
    return {
        name: next(iter(symbols))
        for name, symbols in names.items()
        if len(symbols) == 1
    }


def _plain(name: str | None) -> str:
    return re.sub("[^A-Z0-9]", "", (name or "").upper())
