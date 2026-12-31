"""The entries that every reader returns, and what was held at the start."""

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from ledger.models import FIRST_DAY, SourceKey

Row = Mapping[str, Any]
_CENT = Decimal("0.01")


@dataclass(frozen=True, slots=True)
class Payment:
    """What the bank, card or cash row of an entry must look like."""

    amount: Decimal
    first_day: date
    last_day: date
    # The bank row, when the source already names it.
    source_record_id: int | None = None
    # The rules must call it an investment. Without this, the exact amount is
    # enough, because the text of a redemption is often only a reference.
    needs_rule: bool = True
    # Fees or cashback can change the amount by this part of it.
    tolerance: Decimal = Decimal(0)
    # A repayment can arrive together with this much interest.
    interest: Decimal = Decimal(0)


@dataclass(frozen=True, slots=True)
class Entry:
    """One row of ledger.asset_entries. The asset is named by an identifier."""

    asset: str
    source: SourceKey
    entry_date: date
    kind: str
    units: Decimal
    amount: Decimal | None = None
    charges: Decimal | None = None
    exchange_rate: Decimal | None = None
    paid_from: str = "nothing"
    note: str | None = None
    part_no: int = 1
    payment: Payment | None = None

    @property
    def key(self) -> tuple[str, str, int]:
        return *self.source, self.part_no


@dataclass(frozen=True, slots=True)
class Bill:
    """A purchase that can have several payments, and several entries."""

    source: SourceKey
    metal: str
    bill_date: date
    # What was paid for each entry. None is a part that has no entry.
    parts: tuple[tuple[Entry | None, Decimal], ...]

    @property
    def amount(self) -> Decimal:
        return sum((due for _, due in self.parts), Decimal(0))


@dataclass(slots=True)
class Found:
    """What a reader found in its source rows."""

    entries: list[Entry] = field(default_factory=list)
    # Records that wait, with a fixed reason.
    problems: dict[SourceKey, str] = field(default_factory=dict)
    bills: list[Bill] = field(default_factory=list)
    # The units that a statement prints for an asset on a day.
    printed: dict[str, tuple[date, Decimal]] = field(default_factory=dict)


def day(value: str) -> date:
    return date.fromisoformat(value[:10])


def number(value: object) -> Decimal | None:
    return None if value is None else Decimal(str(value))


def cents(value: Decimal) -> Decimal:
    return value.quantize(_CENT)


def around(when: date, *, before: int, after: int) -> tuple[date, date]:
    return when - timedelta(days=before), when + timedelta(days=after)


def share_out(total: Decimal, weights: list[Decimal]) -> list[Decimal]:
    """Split an amount by weight. The last part takes what rounding leaves."""
    whole = sum(weights, Decimal(0))
    if not whole:
        raise ValueError("Nothing to share by")
    parts = [cents(total * weight / whole) for weight in weights[:-1]]
    return [*parts, total - sum(parts, Decimal(0))]


def from_the_start(
    entries: Iterable[Entry], problems: dict[SourceKey, str]
) -> list[Entry]:
    """Turn everything before the ledger begins into one opening entry.

    A sale takes its part of the average cost with it. The cost is unknown when
    one purchase has none.
    """
    later: list[Entry] = []
    held: dict[str, list[Decimal | None]] = defaultdict(
        lambda: [Decimal(0), Decimal(0)]
    )
    for entry in sorted(entries, key=lambda e: (e.entry_date, e.units < 0)):
        if entry.entry_date >= FIRST_DAY:
            later.append(entry)
            continue
        units, cost = held[entry.asset]
        if entry.units < 0:
            if cost is not None and units:
                cost += cost * entry.units / units
        elif cost is not None:
            cost = None if entry.amount is None else cost + entry.amount
        held[entry.asset] = [units + entry.units, cost]
    openings = []
    for asset, (units, cost) in sorted(held.items()):
        if units < 0:
            problems["ledger.assets", asset] = "opening_below_zero"
        elif units:
            openings.append(
                opening(asset, units, None if cost is None else cents(cost))
            )
    return openings + later


def opening(asset: str, units: Decimal, amount: Decimal | None) -> Entry:
    return Entry(
        asset=asset,
        source=("ledger.assets", asset),
        entry_date=FIRST_DAY,
        kind="opening",
        units=units,
        amount=amount,
    )
