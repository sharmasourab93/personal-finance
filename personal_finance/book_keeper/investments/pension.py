"""Check the rows of one pension tier against each other. No layout here."""

from decimal import Decimal

from book_keeper.investments.checks import check_sum
from book_keeper.investments.records import PensionEntry
from book_keeper.statement_readers.exceptions import StatementValidationError

# Printed values are rounded, so units times NAV can differ by one paisa.
PAISA = Decimal("0.01")


def _require(condition: bool, code: str) -> None:
    if not condition:
        raise StatementValidationError(code)


def check_priced(entry: PensionEntry) -> None:
    """An amount is its units at the printed NAV."""
    _require(
        abs(entry.amount - entry.units * entry.nav) <= PAISA, "pension_price"
    )


def check_units(
    opening: dict[str, Decimal],
    movements: list[PensionEntry],
    closing: dict[str, Decimal],
    holdings: list[PensionEntry],
) -> None:
    """Follow every scheme from its opening units to its holding."""
    parts = {scheme: [units] for scheme, units in opening.items()}
    for entry in movements:
        _require(entry.scheme in parts, "pension_scheme")
        parts[entry.scheme].append(entry.units)
    held = {entry.scheme: entry.units for entry in holdings}
    _require(
        len(held) == len(holdings) and parts.keys() == closing.keys(),
        "pension_scheme",
    )
    _require(held == closing, "pension_holding_units")
    for scheme, units in parts.items():
        check_sum(units, closing[scheme])


def check_receipts(
    receipts: list[PensionEntry],
    allotted: list[tuple[PensionEntry, ...]],
) -> None:
    """Every contribution was split between the schemes, and nothing else."""
    for receipt in receipts:
        check_sum(
            [receipt.employee_amount, receipt.employer_amount], receipt.amount
        )
    expected = sorted(
        (row.as_of, _month(row.description), row.amount) for row in receipts
    )
    printed = sorted(
        (
            rows[0].as_of,
            _month(rows[0].description),
            sum((row.amount for row in rows), Decimal(0)),
        )
        for rows in allotted
    )
    _require(expected == printed, "pension_receipts")


def _month(description: str) -> str:
    """Both tables name a contribution, with a small difference in wording."""
    text = "".join(description.split()).lower()
    return text.removeprefix("bycontribution")


def check_totals(
    value: Decimal,
    contributed: Decimal,
    withdrawn: Decimal,
    gain: Decimal,
    holdings: list[PensionEntry],
) -> None:
    check_sum([row.amount for row in holdings], value)
    check_sum([value, -contributed, withdrawn], gain)
