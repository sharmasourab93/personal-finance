"""Cells, columns and checks that every table of the statement shares."""

import re
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from book_keeper.statement_readers.readers.investment_pdf import (
    clean,
    isin,
    number,
    printed_date,
    require,
)

type Row = list[str | None]

DATE = r"([0-9]{2}-[0-9]{2}-[0-9]{4})"
DATE_FORMAT = "%d-%m-%Y"
COMMISSION = "TER & COMMISSION DETAILS FOR MF UNITS HELD IN CDSL"
# The printed key to the marks after an ISIN. It is accepted whole or line by
# line.
LEGEND = (
    "Note: * ISIN Frozen for Debit < BO ISIN Frozen for Debit Partial "
    "> BO ISIN Frozen for Debit Full $ ISIN Frozen for Credit "
    "^ BO ISIN Frozen for Credit Full @ ISIN Frozen for both Debit and Credit "
    "~ BO ISIN Frozen for Debit and credit Full "
    "** Under Liquidation / Winding Up $$ Reference BIFR "
    "@@ Listed ISIN - Defaulted In Redemption "
    "!!Valuation has been derived on the face value of the ISIN as the "
    "Traded Price or NAV is not ## Unlisted ISIN - Defaulted In Redemption "
    "available or reported by the Stock Exchange / "
    "AMFI for a period beyond one year."
)
# Printed after an ISIN and explained in the legend below the holdings.
_ISIN_MARK = re.compile(r"([*<>$^@~!#])\1?$")


@dataclass(frozen=True)
class Period:
    """The days that the statement covers."""

    start: date
    end: date

    def require_end(self, printed: str) -> None:
        """Holdings must be those of the last day."""
        require(printed_date(printed, DATE_FORMAT) == self.end, "cas_as_of")

    def require_inside(self, day: date) -> None:
        require(self.start <= day <= self.end, "cas_period")

    def isoformat(self) -> list[str]:
        return [self.start.isoformat(), self.end.isoformat()]


def undouble(word: str) -> str:
    """Undo a word printed with every character doubled."""
    return word[::2] if len(word) > 1 and word[::2] == word[1::2] else word


def label(cell: str | None) -> str:
    """Compare headings without currency glyphs or doubled characters."""
    text = re.sub("[\u20b9`\u00ad]", "", cell or "")
    return " ".join(map(undouble, text.split())).lower()


def has_columns(row: Row, labels: tuple[str, ...]) -> bool:
    return len(row) >= len(labels) and all(
        label(cell).startswith(start) for cell, start in zip(row, labels)
    )


def joined_columns(rows: list[Row], sample: int) -> list[Row]:
    """Drop the columns that a joined table added, judged by one full row."""
    keep = [i for i, cell in enumerate(rows[sample]) if cell is not None]
    return [[row[i] for i in keep] for row in rows]


def line_across(row: Row, code: str) -> str | None:
    """Read a line that fills the whole table, or None for a normal row."""
    if row[1] is not None:
        return None
    require(not any(row[1:]), code)
    return clean(re.sub("[\u20b9`]", "", row[0] or ""))


def joined(cell: str | None) -> str:
    """Join an identifier that was wrapped, with or without a hyphen."""
    return "".join((cell or "").replace("\u00ad", "").split())


def required_text(cell: str | None) -> str:
    text = clean((cell or "").replace("\u00ad\n", ""))
    require(text, "cas_missing_text")
    return text


def marked_isin(cell: str | None) -> str:
    """Read an ISIN without its footnote mark. The cell keeps the mark."""
    return isin(_ISIN_MARK.sub("", joined(cell)))


def units_or_none(cell: str | None) -> Decimal | None:
    """A dash means that nothing is printed. It is not stored as zero."""
    if clean(cell) == "--":
        return None
    value = number(cell)
    require(value >= 0, "cas_negative_units")
    return value


def raw_cells(row: Row) -> tuple[str, ...]:
    return tuple(cell or "" for cell in row)


def check_value(units: Decimal | None, price: Decimal, value: Decimal) -> None:
    """Units times price must equal the printed value once rounded to it."""
    expected = (units or Decimal(0)) * price
    require(
        expected.quantize(value, rounding=ROUND_HALF_UP) == value,
        "cas_valuation",
    )
