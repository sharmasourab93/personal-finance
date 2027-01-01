"""First bought, first sold, in each demat account or folio."""

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal

from ledger.models import SourceKey

# Costs are split with twelve decimals, and the last part takes the rest. So
# the parts always add up to what was paid.
_EXACT = Decimal("0.000000000001")
# Sources print units with three decimals or more.
SAME_UNITS = Decimal("0.001")


@dataclass(frozen=True, slots=True)
class Trade:
    """A purchase, or a sale with units below zero."""

    asset_id: int
    account: str | None
    on: date
    units: Decimal
    # What was paid or received, after all fees. None is not known.
    money: Decimal | None
    # None is a trade from before the ledger starts.
    entry_id: int | None = None
    source: SourceKey | None = None
    # Only the total cost is known, and not when it was bought.
    is_opening: bool = False


@dataclass(frozen=True, slots=True)
class Move:
    """Units that went to another own account. This is not a sale."""

    asset_id: int
    on: date
    units: Decimal
    from_account: str
    to_account: str


@dataclass(frozen=True, slots=True)
class Demerger:
    """New shares take a part of the cost, and keep the purchase date."""

    asset_id: int
    on: date
    # Asset, units and cost of each new share.
    parts: tuple[tuple[int, Decimal, Decimal], ...]


Event = Trade | Move | Demerger


@dataclass(frozen=True, slots=True)
class Lot:
    """A part of one purchase that is still held, or that one sale used."""

    asset_id: int
    account: str | None
    units: Decimal
    cost: Decimal | None
    bought_on: date | None
    bought_entry_id: int | None = None
    bought_source: SourceKey | None = None
    sold_entry_id: int | None = None
    sold_on: date | None = None
    received: Decimal | None = None


@dataclass(slots=True)
class Lots:
    held: list[Lot] = field(default_factory=list)
    # Only the sales that have an entry in the ledger.
    sold: list[Lot] = field(default_factory=list)
    # Sales that have more units than were bought in the account.
    without_units: set[int] = field(default_factory=set)
    # Accounts of an asset in which units were missing.
    broken: set[tuple[int, str | None]] = field(default_factory=set)


def match_lots(events: Iterable[Event]) -> Lots:
    """Use the oldest units of the account for each sale and each move."""
    result = Lots()
    held: dict[tuple[int, str | None], list[Lot]] = defaultdict(list)
    for event in sorted(events, key=_order):
        if isinstance(event, Demerger):
            _demerge(event, held)
        elif isinstance(event, Move):
            source = event.asset_id, event.from_account
            target = event.asset_id, event.to_account
            taken = _take(held, source, event.units, result.broken)
            if taken is None:
                result.broken.add(target)
                continue
            held[target] = sorted(
                held[target]
                + [replace(lot, account=event.to_account) for lot in taken],
                key=lambda lot: lot.bought_on or date.min,
            )
        elif event.units > 0:
            held[event.asset_id, event.account].append(
                Lot(
                    event.asset_id,
                    event.account,
                    event.units,
                    event.money,
                    None if event.is_opening else event.on,
                    event.entry_id,
                    event.source,
                )
            )
        else:
            _sell(event, held, result)
    result.held = [
        lot
        for key, lots in held.items()
        if key not in result.broken
        for lot in lots
    ]
    return result


def _order(event: Event) -> tuple[date, int]:
    """On one day: purchases, moves, demergers, and then sales."""
    if isinstance(event, Trade):
        return event.on, 0 if event.units > 0 else 3
    return event.on, 1 if isinstance(event, Move) else 2


def _sell(
    sale: Trade,
    held: dict[tuple[int, str | None], list[Lot]],
    result: Lots,
) -> None:
    key = sale.asset_id, sale.account
    taken = _take(held, key, -sale.units, result.broken)
    if sale.entry_id is None:
        return
    if taken is None:
        result.without_units.add(sale.entry_id)
        return
    left = sale.money
    for number, lot in enumerate(taken, 1):
        received = None
        if left is not None:
            received = (
                left
                if number == len(taken)
                else _part(sale.money, lot.units, -sale.units)
            )
            left -= received
        result.sold.append(
            replace(
                lot,
                sold_entry_id=sale.entry_id,
                sold_on=sale.on,
                received=received,
            )
        )


def _take(
    held: dict[tuple[int, str | None], list[Lot]],
    key: tuple[int, str | None],
    units: Decimal,
    broken: set[tuple[int, str | None]],
) -> list[Lot] | None:
    """Take the oldest units. Without enough of them, nothing is certain."""
    lots = held[key]
    if key in broken or sum(lot.units for lot in lots) < units:
        broken.add(key)
        return None
    taken = []
    while units:
        lot = lots[0]
        if lot.units <= units:
            taken.append(lots.pop(0))
            units -= lot.units
            continue
        cost = None if lot.cost is None else _part(lot.cost, units, lot.units)
        taken.append(replace(lot, units=units, cost=cost))
        lots[0] = replace(
            lot,
            units=lot.units - units,
            cost=None if cost is None else lot.cost - cost,
        )
        break
    return taken


def _demerge(
    event: Demerger, held: dict[tuple[int, str | None], list[Lot]]
) -> None:
    """Split by units and by cost. An unknown cost stays unknown."""
    old = [
        (lots, place)
        for (asset_id, _), lots in list(held.items())
        if asset_id == event.asset_id
        for place in range(len(lots))
    ]
    if not old:
        # The sale of a new share then says that its units are missing.
        return
    parents = [lots[place] for lots, place in old]
    all_units = sum(lot.units for lot in parents)
    is_known = all(lot.cost is not None for lot in parents)
    all_cost = sum(lot.cost for lot in parents) if is_known else None
    for asset_id, units, cost in event.parts:
        units_left, cost_left = units, cost
        for lot, (lots, place) in zip(parents, old, strict=True):
            is_last = lot is parents[-1]
            new_units = (
                units_left if is_last else _part(units, lot.units, all_units)
            )
            units_left -= new_units
            new_cost = None
            if is_known:
                new_cost = (
                    cost_left if is_last else _part(cost, lot.cost, all_cost)
                )
                cost_left -= new_cost
            held[asset_id, lot.account].append(
                replace(lot, asset_id=asset_id, units=new_units, cost=new_cost)
            )
            lots[place] = replace(
                lots[place],
                cost=lots[place].cost - new_cost if is_known else None,
            )


def _part(whole: Decimal, units: Decimal, of_units: Decimal) -> Decimal:
    return (whole * units / of_units).quantize(_EXACT)
