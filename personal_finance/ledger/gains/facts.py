"""What is known about each purchase and sale, and which source proves it."""

from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from itertools import combinations

from ledger.assets.entries import cents, share_out
from ledger.gains.lots import SAME_UNITS
from ledger.models import SourceKey

Prices = Mapping[date, Decimal]

# An email or CDSL can be some days later than the trade.
_DAYS = 10
# CDSL has the units of a fund within this many days of its price.
_DAYS_OF_PRICE = 6
_SMALLEST = Decimal("0.01")
# Stamp duty of each purchase, and securities tax of a sale of an equity fund.
_STAMP_DUTY = Decimal("0.00005")
_SECURITIES_TAX = Decimal("0.00001")
# Purchases that CDSL prints in parts, or a broker reports together.
_MOST_PARTS = 4


@dataclass(frozen=True, slots=True)
class Event:
    """A purchase or sale in ledger.asset_entries."""

    entry_id: int
    asset_id: int
    # The ISIN, or the identifier of a bond or a US share.
    name: str
    source: SourceKey | None
    entry_date: date
    units: Decimal
    amount: Decimal | None
    charges: Decimal | None
    # What its confirmed payments add up to.
    bank: Decimal | None


@dataclass(frozen=True, slots=True)
class Typed:
    """A row of source.investment_transactions."""

    transaction_id: int
    isin: str
    account: str | None
    on: date
    # Below zero for a sale.
    units: Decimal
    price: Decimal | None
    money: Decimal
    stamp_duty: Decimal | None = None
    securities_tax: Decimal | None = None
    other_fees: Decimal | None = None
    is_opening: bool = False


@dataclass(frozen=True, slots=True)
class Fact:
    """One row of ledger.entry_details. None is always not known."""

    entry_id: int
    trade_date: date
    account: str | None = None
    price: Decimal | None = None
    # What was paid or received, after the fees.
    money: Decimal | None = None
    stamp_duty: Decimal | None = None
    securities_tax: Decimal | None = None
    exit_load: Decimal | None = None
    other_fees: Decimal | None = None
    unexplained: Decimal = Decimal(0)
    units_proof: str | None = None
    date_proof: str | None = None
    money_proof: str | None = None
    reason_code: str | None = None


def pair_typed(
    events: Collection[Event], typed: Iterable[Typed]
) -> tuple[dict[int, Typed], list[Typed]]:
    """Give each entry its typed row, and return the rows that are left.

    One order can be two entries, and one entry can be two typed rows.
    """
    found: dict[int, Typed] = {}
    free = {event.entry_id: event for event in events}
    left = []
    for row in sorted(typed, key=lambda row: (row.on, row.transaction_id)):
        fits = _closest(
            row,
            [
                (event,)
                for event in free.values()
                if abs(event.units - row.units) <= SAME_UNITS
            ],
        )
        if row.is_opening or not fits:
            left.append(row)
            continue
        found[fits[0].entry_id] = row
        del free[fits[0].entry_id]
    for row in list(left):
        parts = (
            None
            if row.is_opening
            else _closest(
                row, _groups(free.values(), row.units, lambda e: e.entry_date)
            )
        )
        if parts:
            left.remove(row)
            for event, part in zip(parts, _split(row, parts), strict=True):
                found[event.entry_id] = part
                del free[event.entry_id]
    for event in list(free.values()):
        rows = [
            group
            for group in _groups(
                (row for row in left if not row.is_opening),
                event.units,
                lambda row: row.on,
            )
            if _is_near(group[0], event)
        ]
        if rows:
            found[event.entry_id] = _join(rows[0])
            del free[event.entry_id]
            for row in rows[0]:
                left.remove(row)
    return found, left


def _is_near(row: Typed, event: Event) -> bool:
    # A typed date can be a few days late.
    days = (event.entry_date - row.on).days
    return row.isin == event.name and -3 <= days <= _DAYS


def _closest(
    row: Typed, groups: Iterable[tuple[Event, ...]]
) -> tuple[Event, ...] | None:
    return min(
        (group for group in groups if _is_near(row, group[0])),
        key=lambda group: (
            abs((group[0].entry_date - row.on).days),
            group[0].entry_id,
        ),
        default=None,
    )


def _groups[Item: (Event, Typed)](
    items: Iterable[Item], units: Decimal, day_of: Callable[[Item], date]
) -> list[tuple[Item, ...]]:
    """Rows of one day and one side that add up to the units."""
    items = [item for item in items if (item.units > 0) == (units > 0)]
    return [
        group
        for size in range(2, _MOST_PARTS + 1)
        for group in combinations(items, size)
        if len({day_of(item) for item in group}) == 1
        and abs(sum(item.units for item in group) - units) <= SAME_UNITS
    ]


def _split(row: Typed, parts: tuple[Event, ...]) -> list[Typed]:
    """An order is a whole rupee amount, which its units and price give."""
    weights = [abs(event.units) for event in parts]
    amounts = [
        (weight * (row.price or 0) * (1 + _STAMP_DUTY)).quantize(Decimal(1))
        for weight in weights
    ]
    if row.units < 0 or sum(amounts) != row.money:
        amounts = share_out(row.money, weights)
    fees = [
        share_out(fee, weights) if fee is not None else [None] * len(parts)
        for fee in (row.stamp_duty, row.securities_tax, row.other_fees)
    ]
    return [
        replace(
            row,
            units=event.units,
            money=amount,
            stamp_duty=stamp_duty,
            securities_tax=tax,
            other_fees=other,
        )
        for event, amount, stamp_duty, tax, other in zip(
            parts, amounts, *fees, strict=True
        )
    ]


def _join(rows: tuple[Typed, ...]) -> Typed:
    def total(name: str) -> Decimal | None:
        values = [getattr(row, name) for row in rows]
        return None if None in values else sum(values)

    units = total("units")
    return replace(
        rows[0],
        units=units,
        # The average, because each part can have its own price.
        price=(
            sum(row.price * row.units for row in rows) / units
            if total("price")
            else None
        ),
        money=total("money"),
        stamp_duty=total("stamp_duty"),
        securities_tax=total("securities_tax"),
        other_fees=total("other_fees"),
    )


def fund_fact(
    event: Event,
    typed: Typed | None,
    arrived_on: date | None,
    prices: Prices,
) -> Fact:
    """The official price proves the day, and the bank proves the money."""
    is_report = event.source[0] == "investment_source_tracker"
    money, proof, reason = _money(
        event, typed, "report" if is_report else None
    )
    last_day = arrived_on or event.entry_date
    fees = _typed_fees(typed)
    on, price = None, None
    if money is not None:
        days = [
            day
            for day in (
                last_day - timedelta(number)
                for number in range(_DAYS_OF_PRICE + 1)
            )
            if day in prices and _fits(event.units, money, prices[day], fees)
        ]
        if typed and typed.on in days:
            on = typed.on
        elif len(days) == 1:
            on = days[0]
    if on is not None:
        price, date_proof = prices[on], "official price"
    elif typed and typed.on <= last_day:
        on, price, date_proof = typed.on, typed.price, "typed"
    else:
        # The price of a tiny sale fits many days.
        on, date_proof = last_day, "cdsl" if arrived_on else "report"
        reason = reason or "date_not_exact"
    fact = Fact(
        event.entry_id,
        on,
        price=price,
        money=money,
        money_proof=proof,
        units_proof=(
            "cdsl" if arrived_on else "report" if is_report else "typed"
        ),
        date_proof=date_proof,
        reason_code=reason,
    )
    if money is None or price is None:
        return fact
    return _with_fees(fact, event.units, fees)


def _typed_fees(typed: Typed | None) -> Decimal | None:
    """The known fees of a typed sale."""
    if typed is None or typed.units > 0:
        return None
    return (typed.securities_tax or Decimal(0)) + (
        typed.other_fees or Decimal(0)
    )


def _money(
    event: Event, typed: Typed | None, proof_of_amount: str | None
) -> tuple[Decimal | None, str | None, str | None]:
    """The best source of the money. Two sources that differ are a finding."""
    known = []
    if event.bank is not None:
        known.append((event.bank, "bank"))
    if event.amount is not None:
        # A purchase costs its charges too, and a sale is already net.
        charges = (event.charges or 0) if event.units > 0 else 0
        known.append((event.amount + charges, proof_of_amount or "report"))
    if typed is not None:
        known.append((typed.money, "typed"))
    if not known:
        return None, None, "money_missing"
    money, proof = known[0]
    is_same = all(abs(other - money) <= _SMALLEST for other, _ in known)
    return money, proof, None if is_same else "money_differs"


def stamp_duty(money: Decimal) -> Decimal:
    """It is part of what was paid, and is rounded to one paisa."""
    return (money / (1 + _STAMP_DUTY) * _STAMP_DUTY).quantize(
        _SMALLEST, ROUND_HALF_UP
    )


def _fits(
    units: Decimal, money: Decimal, price: Decimal, fees: Decimal | None
) -> bool:
    if units > 0:
        exact = (money - stamp_duty(money)) / price
        # Units are rounded, or their last decimals are left out.
        return units - SAME_UNITS / 2 <= exact < units + SAME_UNITS
    gross = -units * price
    if fees is not None:
        return abs(gross - fees - money) <= _SMALLEST * 2
    return (
        0
        <= gross - money + _SMALLEST
        <= gross * _SECURITIES_TAX + 2 * _SMALLEST
    )


def _with_fees(fact: Fact, units: Decimal, fees: Decimal | None) -> Fact:
    """Explain the difference between units x price and the money."""
    if units > 0:
        duty = stamp_duty(fact.money)
        unexplained = fact.money - duty - units * fact.price
        if _fits(units, fact.money, fact.price, None):
            unexplained = Decimal(0)
        fact = replace(fact, stamp_duty=duty)
    else:
        gross = -units * fact.price
        tax = cents(gross * _SECURITIES_TAX)
        missing = gross - fact.money
        # A debt fund pays no securities tax, and neither does a tiny sale.
        if abs(missing) <= _SMALLEST:
            tax = Decimal(0)
        load = Decimal(0) if fees is None else max(fees - tax, Decimal(0))
        load = load if load > _SMALLEST * 2 else Decimal(0)
        unexplained = missing - tax - load
        fact = replace(fact, securities_tax=tax, exit_load=load)
        if abs(unexplained) <= _SMALLEST * 2:
            unexplained = Decimal(0)
    unexplained = cents(unexplained)
    if unexplained:
        fact = replace(
            fact,
            unexplained=unexplained,
            reason_code=fact.reason_code or "fee_unexplained",
        )
    return fact


def share_fact(
    event: Event,
    duty: Decimal,
    tax: Decimal,
    demat_fee: Decimal | None,
    arrived_on: date | None,
) -> Fact:
    """A contract note prints everything but the demat fee of a sale."""
    charges = event.charges or Decimal(0)
    # The note rounds each part, so a part can never exceed the whole.
    tax = min(tax, charges)
    duty = min(duty, charges - tax)
    is_sale = event.units < 0
    money = event.amount + (-charges if is_sale else charges)
    return Fact(
        event.entry_id,
        event.entry_date,
        price=event.amount / abs(event.units),
        money=money - (demat_fee or 0),
        stamp_duty=duty,
        securities_tax=tax,
        other_fees=charges - tax - duty + (demat_fee or 0),
        units_proof="cdsl" if arrived_on else "contract note",
        date_proof="contract note",
        money_proof="contract note",
        reason_code=(
            "demat_fee_missing" if is_sale and demat_fee is None else None
        ),
    )


def other_fact(event: Event, proof: str) -> Fact:
    """A bond, or a share in the US account."""
    money, money_proof, reason = _money(event, None, proof)
    fact = Fact(
        event.entry_id,
        event.entry_date,
        price=(
            None
            if event.amount is None
            else event.amount / abs(event.units) or None
        ),
        money=money,
        other_fees=event.charges,
        money_proof=money_proof,
        units_proof=proof,
        date_proof=proof,
        reason_code=reason,
    )
    if reason == "money_differs":
        charges = (event.charges or 0) if event.units > 0 else 0
        fact = replace(fact, unexplained=money - event.amount - charges)
    return fact


def mark_switches(
    events: Iterable[Event], facts: Mapping[int, Fact]
) -> dict[int, Fact]:
    """The two sides of a switch prove each other. No bank row exists."""
    result = dict(facts)
    alone = [
        event
        for event in events
        if facts[event.entry_id].money_proof == "typed"
    ]
    for sale in alone:
        for buy in alone:
            first, second = facts[sale.entry_id], facts[buy.entry_id]
            if (
                sale.units < 0 < buy.units
                and sale.asset_id != buy.asset_id
                and abs(first.money - second.money) <= _SMALLEST
                and 0 <= (second.trade_date - first.trade_date).days <= 5
            ):
                for event in (sale, buy):
                    result[event.entry_id] = replace(
                        facts[event.entry_id], money_proof="switch"
                    )
    return result
