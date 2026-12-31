"""PPF, EPF and NPS."""

import re
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal

from ledger.assets.entries import (
    Entry,
    Found,
    Payment,
    Row,
    around,
    day,
    from_the_start,
    number,
    opening,
)
from ledger.models import FIRST_DAY

_FUND = "retirement_transactions"
_NPS = "pension_source_tracker"
_PAID_FROM = {"employee": "salary", "employer": "employer", "self": "payment"}
# The payslip can be slightly higher than what reaches NPS.
_NPS_DIFFERENCE = Decimal("0.005")
_MONTH = re.compile(r"For ([A-Z][a-z]+), ?(\d{4})")


def read_provident_funds(rows: Iterable[Row]) -> Found:
    """PPF and EPF are counted in money."""
    found = Found()
    entries = []
    for row in rows:
        source = (_FUND, str(row["transaction_id"]))
        if row["salary_month"] and not row["salary_statement_uuid"]:
            found.problems[source] = "payslip_missing"
            continue
        amount = number(row["amount"])
        when = day(row["transaction_date"])
        kind = "deposit" if row["kind"] == "transfer" else row["kind"]
        is_paid = kind in ("deposit", "withdrawal")
        from_bank = is_paid and row["account"] == "ppf"
        entries.append(
            Entry(
                asset=f"{row['account']}:{row['share']}",
                source=source,
                entry_date=when,
                kind=kind,
                units=-amount if kind == "withdrawal" else amount,
                amount=amount,
                paid_from=(_PAID_FROM[row["share"]] if is_paid else "nothing"),
                payment=(
                    Payment(
                        amount,
                        *around(when, before=5, after=5),
                        row["bank_record_id"],
                    )
                    if from_bank
                    else None
                ),
            )
        )
    found.entries = from_the_start(entries, found.problems)
    return found


def read_nps(
    movements: Iterable[Row], holdings: Iterable[Row], payslips: Iterable[Row]
) -> Found:
    """Count the units of each scheme. A month waits for its payslip."""
    found = Found()
    holdings = list(holdings)
    printed: dict[tuple[int, date], dict[str, Decimal]] = defaultdict(dict)
    slips: dict[date, set[Decimal]] = defaultdict(set)
    for slip in payslips:
        slips[day(slip["month"])].add(number(slip["amount"]))
    for row in holdings:
        asset, when = _scheme(row), day(row["as_of"])
        if (FIRST_DAY - when).days == 1:
            # Older statements are not all there, so their cost is unknown.
            if number(row["units"]):
                found.entries.append(
                    opening(asset, number(row["units"]), None)
                )
        elif when > FIRST_DAY:
            printed[row["tier"], when][asset] = number(row["units"])
    # A scheme that the last statement leaves out is not held any more.
    last = {
        tier: max(when for t, when in printed if t == tier)
        for tier, _ in printed
    }
    schemes = {_scheme(row): row["tier"] for row in holdings}
    for asset, tier in schemes.items():
        if tier in last:
            when = last[tier]
            found.printed[asset] = when, printed[tier, when].get(
                asset, Decimal(0)
            )
    rows = [row for row in movements if day(row["as_of"]) >= FIRST_DAY]
    receipts: dict[tuple[int, str], Decimal | None] = {
        (row["tier"], row["as_of"]): _slip_amount(row, slips)
        for row in rows
        if row["kind"] == "receipt"
    }
    paid = {
        (row["tier"], row["as_of"]): number(row["amount"])
        for row in rows
        if row["kind"] == "receipt"
    }
    seen: dict[str, int] = defaultdict(int)
    allotments: dict[tuple[int, str], list[Entry]] = defaultdict(list)
    for row in rows:
        units = number(row["units"])
        if row["kind"] == "receipt" or not units:
            continue
        # A monthly statement can replace a yearly one, so the key names the
        # movement and not the statement.
        name = f"{_scheme(row)}/{row['as_of']}/{row['kind']}"
        seen[name] += 1
        entry = Entry(
            asset=_scheme(row),
            source=(_NPS, f"{name}/{seen[name]}"),
            entry_date=day(row["as_of"]),
            kind={"allotment": "buy", "charge": "charge"}.get(
                row["kind"], "change"
            ),
            units=units,
            amount=(
                number(row["amount"])
                if row["kind"].startswith("switch")
                else abs(number(row["amount"]))
            ),
            paid_from=(
                "employer" if row["kind"] == "allotment" else "nothing"
            ),
        )
        if row["kind"] == "allotment":
            allotments[row["tier"], row["as_of"]].append(entry)
        else:
            found.entries.append(entry)
    for key, entries in allotments.items():
        slip = receipts.get(key)
        if slip is None:
            for entry in entries:
                found.problems[entry.source] = "payslip_missing"
            continue
        if abs(slip - paid[key]) > slip * _NPS_DIFFERENCE:
            for entry in entries:
                found.problems[entry.source] = "payslip_differs"
            continue
        # What did not arrive was a charge. It is kept with the largest part.
        entries.sort(key=lambda entry: entry.amount, reverse=True)
        charge = max(slip - paid[key], Decimal(0))
        found.entries += [
            replace(entries[0], charges=charge or None),
            *entries[1:],
        ]
    return found


def _slip_amount(
    receipt: Row, slips: dict[date, set[Decimal]]
) -> Decimal | None:
    """The closest amount on the payslip of the month it was paid for."""
    match = _MONTH.search(receipt["description"] or "")
    if match is None:
        return None
    month = datetime.strptime(" ".join(match.groups()), "%B %Y").date()
    amount = number(receipt["amount"])
    return min(
        slips.get(month, ()), key=lambda slip: abs(slip - amount), default=None
    )


def _scheme(row: Row) -> str:
    return f"nps:{row['tier']}:{row['scheme']}"
