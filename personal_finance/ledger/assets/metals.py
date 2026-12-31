"""Physical gold and silver, from the list of items and their bills."""

from collections import defaultdict
from collections.abc import Iterable
from decimal import Decimal

from ledger.assets.entries import (
    Bill,
    Entry,
    Found,
    Row,
    day,
    number,
    share_out,
)
from ledger.models import FIRST_DAY

_ITEMS, _BILLS = "metal_items", "metal_purchases"
_ZERO = Decimal(0)


def read_metals(items: Iterable[Row], purchases: Iterable[Row]) -> Found:
    """Count grams by item, and take the cost from the bill."""
    found = Found()
    bills = {row["purchase_id"]: row for row in purchases}
    held: dict[int, list[Row]] = defaultdict(list)
    for item in items:
        if not number(item["weight"]):
            # It is held, but nobody knows how much of it there is.
            found.problems[_ITEMS, item["item_code"]] = "weight_missing"
        elif item["purchase_id"] is None or _is_old(
            bills[item["purchase_id"]]
        ):
            found.entries.append(
                Entry(
                    asset=_asset(item),
                    source=(_ITEMS, item["item_code"]),
                    entry_date=FIRST_DAY,
                    kind="opening",
                    units=number(item["weight"]),
                    # Empty for an inherited item.
                    amount=_not_negative(number(item["invested"])),
                )
            )
        else:
            held[item["purchase_id"]].append(item)
    for key, bill in sorted(bills.items()):
        if not _is_old(bill):
            _add_bill(found, bill, held.get(key, []))
    return found


def _add_bill(found: Found, bill: Row, items: list[Row]) -> None:
    source = (_BILLS, str(bill["purchase_id"]))
    metal_cost = number(bill["metal_cost"])
    if metal_cost is None or metal_cost <= 0:
        found.problems[source] = "bill_incomplete"
        return

    def part(name: str) -> Decimal:
        return number(bill[name]) or _ZERO

    # The total of a bill can leave out the tax or the making charge, so its
    # parts are added up instead.
    cost = metal_cost + part("stone_cost") - part("discount")
    charges = part("making_charges") + part("tax")
    parts: list[tuple[Entry | None, Decimal]] = []
    if items:
        weights = [number(item["weight"]) for item in items]
        for item, own_cost, own_charges in zip(
            items,
            share_out(cost, weights),
            share_out(charges, weights),
            strict=True,
        ):
            entry = Entry(
                asset=_asset(item),
                source=(_ITEMS, item["item_code"]),
                entry_date=day(bill["purchased_on"]),
                kind="buy",
                units=number(item["weight"]),
                amount=own_cost,
                charges=own_charges,
                paid_from="payment",
            )
            found.entries.append(entry)
            parts.append((entry, own_cost + own_charges))
    else:
        found.problems[source] = "item_missing"
        parts.append((None, cost + charges))
    found.bills.append(
        Bill(source, bill["metal"], day(bill["purchased_on"]), tuple(parts))
    )


def _is_old(bill: Row) -> bool:
    """Bills without a real date are all from before the ledger."""
    return (
        bill["purchased_on"] is None or day(bill["purchased_on"]) < FIRST_DAY
    )


def _asset(item: Row) -> str:
    return f"metal:{item['metal']}:{item['purity'] or 'unknown'}"


def _not_negative(amount: Decimal | None) -> Decimal | None:
    return None if amount is None or amount < 0 else amount
