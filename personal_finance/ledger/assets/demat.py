"""Units in the demat accounts, as CDSL prints them.

Two statements can print the same movement, and one statement can hold two
equal ones. So each statement is counted alone, and the highest count is right.
"""

from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from ledger.assets.entries import Row, day, number
from ledger.errors import LedgerError
from ledger.models import FIRST_DAY

_OWN_TRANSFER = "OF-"
START = FIRST_DAY - timedelta(days=1)


@dataclass(frozen=True, slots=True)
class Movement:
    isin: str
    moved_on: date
    units: Decimal
    # The amount of a fund that is held outside the demat account.
    amount: Decimal | None
    number: int

    @property
    def key(self) -> str:
        return f"{self.isin}/{self.moved_on}/{self.units}/{self.number}"


class Demat:
    def __init__(self, rows: Iterable[Row]) -> None:
        held: dict[tuple[str, date], dict[str, Decimal]] = defaultdict(dict)
        counted: dict[tuple, Counter[str]] = defaultdict(Counter)
        for row in rows:
            when = day(row["as_of"])
            if row["kind"] in ("holding", "fund_holding"):
                held[row["isin"], when][row["account"]] = _units(row)
            elif row["kind"] in ("movement", "fund_movement"):
                units = number(row["credit"]) or -number(row["debit"])
                is_fund = row["kind"] == "fund_movement"
                counted[
                    row["isin"],
                    when,
                    units,
                    number(row["valuation"]) if is_fund else None,
                    row["account"],
                    (row["reason"] or "").startswith(_OWN_TRANSFER),
                ][row["statement_uuid"]] += 1
        self._held = {key: sum(of.values()) for key, of in held.items()}
        # The last statement that prints any holding. What it leaves out is
        # not held any more.
        self.last_day = max((when for _, when in held), default=None)
        self.movements = _movements(counted)

    def at_start(self, isin: str) -> Decimal:
        return self._held.get((isin, START), Decimal(0))

    def now(self, isin: str) -> Decimal:
        return self._held.get((isin, self.last_day), Decimal(0))

    def isins(self) -> set[str]:
        """Everything that was held at the start, now, or moved between."""
        return {
            isin
            for (isin, when), units in self._held.items()
            if units and when in (START, self.last_day)
        } | {move.isin for move in self.movements}


def _units(row: Row) -> Decimal:
    """CDSL prints dashes and a value of zero after everything was sold."""
    if row["units"] is not None:
        return number(row["units"])
    if number(row["valuation"]):
        raise LedgerError("holding_without_units")
    return Decimal(0)


def _movements(counted: dict[tuple, Counter[str]]) -> list[Movement]:
    own: dict[tuple[str, date], Decimal] = defaultdict(Decimal)
    outside: Counter[tuple] = Counter()
    for (isin, when, units, amount, _, is_own), statements in counted.items():
        if when < FIRST_DAY:
            continue
        times = max(statements.values())
        if is_own:
            own[isin, when] += units * times
        else:
            outside[isin, when, units, amount] += times
    # A transfer between two own accounts leaves nothing.
    for (isin, when), units in own.items():
        if units:
            outside[isin, when, units, None] += 1
    numbers: Counter[tuple] = Counter()
    movements = []
    for (isin, when, units, amount), times in sorted(
        outside.items(), key=lambda item: (*item[0][:3], item[0][3] or 0)
    ):
        for _ in range(times):
            numbers[isin, when, units] += 1
            movements.append(
                Movement(isin, when, units, amount, numbers[isin, when, units])
            )
    return movements
