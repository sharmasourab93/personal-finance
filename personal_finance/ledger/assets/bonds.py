"""Gold bonds and corporate bonds."""

from collections import defaultdict
from collections.abc import Iterable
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
)

_BONDS, _TABLE = "bonds", "bond_transactions"
# A platform can add a small fee or give one back.
_FEE = Decimal("0.005")
# The last interest is paid together with the principal.
_LAST_INTEREST = Decimal("0.05")


def read_bonds(bonds: Iterable[Row], rows: Iterable[Row]) -> Found:
    """Interest is income and changes no units, so it is not an entry."""
    found = Found()
    entries = bond_trades(rows, found)
    left: dict[str, Decimal] = defaultdict(Decimal)
    for entry in entries:
        left[entry.asset] += entry.units
    for bond in bonds:
        asset = f"bond:{bond['bond_code']}"
        if bond["status"] == "closed" and left[asset]:
            # It was repaid, but nobody typed when and how much.
            found.problems[_BONDS, bond["bond_code"]] = "repayment_missing"
    found.entries = from_the_start(entries, found.problems)
    return found


def bond_trades(rows: Iterable[Row], found: Found) -> list[Entry]:
    """Every purchase and repayment, also from before the ledger starts."""
    entries = []
    for row in rows:
        if row["kind"] == "interest":
            continue
        source = (_TABLE, str(row["transaction_id"]))
        units = number(row["units"])
        if units is None:
            # A part of the principal came back, and the units stayed.
            found.problems[source] = "units_missing"
            continue
        paid = number(row["amount"])
        charges = number(row["charges"]) or Decimal(0)
        price = number(row["price"])
        is_buy = row["kind"] == "buy"
        # Some amounts already contain the charges.
        contains = bool(
            charges and price and abs(units * price + charges - paid) < 1
        )
        cost = paid - charges if contains else paid
        when = day(row["transaction_date"])
        entries.append(
            Entry(
                asset=f"bond:{row['bond_code']}",
                source=source,
                entry_date=when,
                kind="buy" if is_buy else "sell",
                units=units if is_buy else -units,
                amount=cost,
                charges=charges or None,
                paid_from="payment",
                payment=Payment(
                    cost + charges if is_buy else paid,
                    *(
                        around(when, before=3, after=3)
                        if is_buy
                        else around(when, before=1, after=7)
                    ),
                    row["bank_record_id"],
                    needs_rule=is_buy,
                    tolerance=_FEE,
                    interest=Decimal(0) if is_buy else _LAST_INTEREST,
                ),
            )
        )
    return entries
