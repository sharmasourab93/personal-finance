"""Shares and ETFs, and the cash that waits at the broker."""

import re
from collections import defaultdict
from collections.abc import Collection, Iterable
from datetime import date
from decimal import Decimal

from ledger.assets.demat import Demat
from ledger.assets.entries import (
    Entry,
    Found,
    Payment,
    Row,
    around,
    cents,
    day,
    number,
    opening,
    share_out,
)
from ledger.models import FIRST_DAY

_TRADES, _CHANGES = "trade_source_tracker", "holding_changes"
_CASH = "source_tracker"
BROKER = "broker:zerodha"
# The balance is rounded, and the amounts are not.
_ROUNDING = Decimal("0.05")
_OPTIONS = "Futures and Options"


def read_shares(
    trades: Iterable[Row],
    charges: Iterable[Row],
    changes: Iterable[Row],
    demat: Demat,
    isins: Collection[str],
) -> Found:
    """The trades of a share on one day and side are one entry."""
    found = Found()
    changes = list(changes)
    typed = {row["isin"] for row in changes if row["kind"] == "opening"}
    for isin in sorted(set(isins) - typed):
        # Nobody typed the cost of these.
        if units := demat.at_start(isin):
            found.entries.append(opening(isin, units, None))
    for row in changes:
        source = (_CHANGES, str(row["change_id"]))
        if row["isin"] not in isins:
            found.problems[source] = "asset_missing"
            continue
        units, cost = number(row["units"]), number(row["cost"])
        found.entries.append(
            Entry(
                asset=row["isin"],
                source=source,
                entry_date=day(row["change_date"]),
                kind="opening" if row["kind"] == "opening" else "change",
                units=units,
                amount=cost,
            )
        )
    found.entries += _trades(trades, charges, isins, found)
    if demat.last_day:
        found.printed = {
            isin: (demat.last_day, demat.now(isin)) for isin in isins
        }
    return found


def _trades(
    trades: Iterable[Row],
    charges: Iterable[Row],
    isins: Collection[str],
    found: Found,
) -> list[Entry]:
    notes: dict[str, list[Row]] = defaultdict(list)
    for trade in trades:
        # A future or an option has no ISIN. Its result is income.
        if trade["isin"] and day(trade["trade_date"]) >= FIRST_DAY:
            notes[trade["statement_uuid"]].append(trade)
    total_charges: dict[str, Decimal] = defaultdict(Decimal)
    for charge in charges:
        if charge["segment"] != _OPTIONS:
            total_charges[charge["statement_uuid"]] -= number(charge["amount"])
    sums: dict[tuple, list[Decimal]] = defaultdict(lambda: [Decimal(0)] * 3)
    for statement, rows in sorted(notes.items()):
        # A contract note prints its charges once for all trades.
        costs = share_out(
            total_charges[statement],
            [abs(number(row["net_value"])) for row in rows],
        )
        for row, cost in zip(rows, costs, strict=True):
            key = row["trade_date"], row["isin"], row["side"]
            units, value, charged = sums[key]
            sums[key] = [
                units + number(row["quantity"]),
                value + abs(number(row["net_value"])),
                charged + cost,
            ]
    entries = []
    for (when, isin, side), (units, value, charged) in sorted(sums.items()):
        source = (_TRADES, f"{when}/{isin}/{side}")
        if isin not in isins:
            found.problems[source] = "asset_missing"
            continue
        entries.append(
            Entry(
                asset=isin,
                source=source,
                entry_date=day(when),
                kind="buy" if side == "B" else "sell",
                units=units if side == "B" else -units,
                amount=value,
                charges=cents(charged) or None,
                paid_from="invested cash",
            )
        )
    return entries


def read_broker_cash(rows: Iterable[Row]) -> Found:
    """Follow the Funds Ledger, which prints the balance of each row."""
    found = Found()
    held: Decimal | None = None
    is_open = False
    for row in sorted(
        rows, key=lambda r: (r["transaction_date"], r["source_record_id"])
    ):
        when = day(row["transaction_date"])
        balance = number(row["running_balance"])
        if when < FIRST_DAY:
            held = balance
            continue
        if not is_open:
            is_open = True
            if held:
                found.entries.append(_cash_at_start(held))
        source = (_CASH, str(row["source_record_id"]))
        amount = number(row["amount"])
        signed = amount if row["direction"] == "credit" else -amount
        gap = cents(balance - signed - (held or Decimal(0)))
        if gap:
            if abs(gap) > _ROUNDING:
                # The weekly statement before this row was never received.
                found.problems[source] = "statement_missing"
            found.entries.append(
                Entry(
                    asset=BROKER,
                    source=source,
                    entry_date=when,
                    kind="change",
                    units=gap,
                    note="From the printed balance",
                    part_no=2,
                )
            )
        found.entries.append(_cash_entry(row, source, when, signed))
        held = balance
    return found


def _cash_at_start(held: Decimal) -> Entry:
    if held > 0:
        return opening(BROKER, held, held)
    # Unpaid charges can leave less than nothing.
    return Entry(
        asset=BROKER,
        source=("ledger.assets", BROKER),
        entry_date=FIRST_DAY,
        kind="change",
        units=held,
    )


def _cash_entry(
    row: Row, source: tuple[str, str], when: date, signed: Decimal
) -> Entry:
    amount, kind = abs(signed), _cash_kind(row)
    is_moved = kind in ("deposit", "withdrawal")
    payment = None
    if is_moved:
        is_deposit = kind == "deposit"
        payment = Payment(
            # The broker counts parts of a paisa, and the bank does not.
            cents(amount),
            *around(
                when,
                before=3 if is_deposit else 1,
                after=1 if is_deposit else 5,
            ),
            needs_rule=is_deposit,
        )
    return Entry(
        asset=BROKER,
        source=source,
        entry_date=when,
        kind=kind,
        units=signed,
        amount=None if kind == "change" else amount,
        paid_from=(
            "payment"
            if is_moved
            else "nothing" if kind == "charge" else "invested cash"
        ),
        payment=payment,
    )


def _cash_kind(row: Row) -> str:
    text = re.sub("[^A-Z ]", "", row["description"].upper())
    if row["direction"] == "credit":
        return "deposit" if text.startswith("FUNDS ADDED") else "change"
    if text.startswith(("FUNDS TRANSFERRED BACK", "FUNDS AUTO", "PAYOUT")):
        return "withdrawal"
    if "CHARGES" in text or "AMC" in text:
        return "charge"
    return "change"
