"""Read the mutual fund units held with the fund houses."""

import re
from dataclasses import dataclass, field, replace
from decimal import Decimal

from book_keeper.investments.records import Asset
from book_keeper.statement_readers.readers.cdsl_cas.layout import (
    DATE,
    DATE_FORMAT,
    Period,
    Row,
    check_value,
    has_columns,
    joined,
    label,
    raw_cells,
    required_text,
    units_or_none,
)
from book_keeper.statement_readers.readers.cdsl_cas.summary import FundSummary
from book_keeper.statement_readers.readers.investment_pdf import (
    clean,
    isin,
    number,
    printed_date,
    require,
    single,
)

FUND_HOLDINGS = re.compile(rf"MUTUAL FUND UNITS HELD AS ON {DATE}")
# A transaction outside a table was not read, so it is never plain text.
FUND_ROW = re.compile(
    r"\d{2}-\d{2}-\d{4}|ISIN ?:|Folio No|(?:Opening|Closing) Balance"
)
_MOVEMENT_COLUMNS = (
    "date",
    "transaction description",
    "amount",
    "nav",
    "price",
    "units",
    "stamp duty",
)
_TAXES = ("STT", "Total Tax")
_HOLDING_COLUMNS = (
    "scheme name",
    "isin",
    "folio no.",
    "closing bal",
    "nav",
    "cumulative amount",
    "valuation",
)


def _amount(cell: str | None) -> Decimal:
    """Read a number that may be printed without a leading zero."""
    return number(re.sub(r"^(-?)\.", r"\g<1>0.", clean(cell)))


@dataclass
class _SchemeStatement:
    """The transactions of one scheme, between its printed balances."""

    isin: str
    # None if no folio is printed, and empty if it cannot be read.
    folio: str | None
    period: Period
    balance: Decimal | None = None
    rows: list[Asset] = field(default_factory=list)
    closed: bool = False

    def read_row(self, row: Row) -> None:
        if clean(row[0]):
            self._add_movement(row)
        elif clean(row[1]) in _TAXES:
            self._add_tax(row)
        else:
            self._read_balance(row)

    def _add_movement(self, row: Row) -> None:
        day = printed_date(clean(row[0]), DATE_FORMAT)
        self.period.require_inside(day)
        opening = self.balance
        amount, nav, price, units = map(_amount, row[2:6])
        for cell in row[6:]:
            if clean(cell):
                _amount(cell)
        require(
            opening is not None
            and units
            and nav > 0
            and price > 0
            and (amount > 0) == (units > 0)
            and opening + units >= 0,
            "cas_fund_movement",
        )
        self.balance = opening + units
        self.rows.append(
            Asset(
                kind="fund_movement",
                account="",
                isin=self.isin,
                security=self.isin,
                as_of=day,
                price=price,
                valuation=abs(amount),
                opening=opening,
                credit=units if units > 0 else None,
                debit=-units if units < 0 else None,
                closing=self.balance,
                reason=required_text(row[1]),
                raw_cells=raw_cells(row),
            )
        )

    def _add_tax(self, row: Row) -> None:
        """Keep a tax with the transaction above it."""
        require(
            self.rows
            and _amount(row[2]) >= 0
            and not any(map(clean, row[3:])),
            "cas_fund_movement",
        )
        last = self.rows[-1]
        self.rows[-1] = replace(
            last, raw_cells=last.raw_cells + raw_cells(row)
        )

    def _read_balance(self, row: Row) -> None:
        require(
            not any(map(clean, (*row[2:5], *row[6:]))), "cas_fund_movement"
        )
        name, units = clean(row[1]), _amount(row[5])
        if self.balance is None:
            require(name == "Opening Balance", "cas_fund_movement")
            self.balance = units
        else:
            require(
                name == "Closing Balance" and units == self.balance,
                "cas_fund_movement",
            )
            self.closed = True


class FundSection:
    """The transactions of every scheme, and then the units held."""

    def __init__(self, period: Period) -> None:
        self._period = period
        self._open: _SchemeStatement | None = None
        self._statements: list[_SchemeStatement] = []
        self._codes: set[str] = set()
        # None until the heading of the holdings.
        self.holdings: list[Asset] | None = None
        self.done = False

    def start_movements(self) -> None:
        require(self.holdings is None, "cas_section_order")

    def no_movements(self) -> None:
        statement, self._open = self._open, None
        require(
            self.holdings is None
            and (statement is None or statement.balance is None),
            "cas_section_order",
        )

    def read_heading(self, rows: list[Row]) -> None:
        """Read a heading whose table follows on the next page.

        It can also have no table, if there were no transactions.
        """
        require(self._open is None, "cas_section_order")
        self.read_movements(rows)

    def read_movements(self, rows: list[Row]) -> None:
        """Read each scheme from its opening to its closing balance."""
        if self._open is None:
            rows = self._open_statement(rows)
        if rows and has_columns(rows[0], _MOVEMENT_COLUMNS):
            rows = rows[1:]
        for index, row in enumerate(rows):
            if self._open is None:
                # One table can hold several schemes, each with its heading.
                self.read_movements(rows[index:])
                return
            self._open.read_row(row)
            if self._open.closed:
                self._statements.append(self._open)
                self._open = None

    def start_holdings(self, as_of: str) -> None:
        require(
            self.holdings is None and self._open is None, "cas_section_order"
        )
        self._period.require_end(as_of)
        self.holdings = []

    def read_holdings(self, rows: list[Row]) -> None:
        if match := FUND_HOLDINGS.fullmatch(clean(rows[0][0])):
            self.start_holdings(match[1])
            rows = rows[1:]
        require(
            self.holdings is not None and not self.done and len(rows) > 1,
            "cas_section_order",
        )
        rows, columns = self._below_headings(rows)
        for row in rows:
            require(not self.done, "cas_row_after_total")
            self._read_holding(row, columns)

    def check(self, summary: FundSummary | None) -> None:
        """Compare the units held with the printed summary."""
        if summary is None:
            require(self.holdings is None, "cas_funds")
            return
        # The summary counts a folio once for every scheme it holds.
        require(
            self.done
            and len(self.holdings) == summary.holdings
            and len({(f.account, f.isin) for f in self.holdings})
            == summary.folios
            and sum(fund.valuation for fund in self.holdings) == summary.value,
            "cas_funds",
        )

    def movements(self) -> list[Asset]:
        """Name the folio of each transaction and check the units held."""
        result = []
        for statement in self._statements:
            held = [
                fund
                for fund in self.holdings or ()
                if fund.isin == statement.isin
                and statement.folio in (None, fund.account)
            ]
            require(len(held) <= 1, "cas_fund_folio")
            folio = held[0].account if held else statement.folio
            require(folio, "cas_fund_folio")
            units = (held[0].units if held else None) or Decimal(0)
            require(statement.balance == units, "cas_closing_units")
            result += [replace(row, account=folio) for row in statement.rows]
        return result

    def _open_statement(self, rows: list[Row]) -> list[Row]:
        """Read the heading of a scheme, and return the rows below it."""
        heading = []
        while rows and not has_columns(rows[0], _MOVEMENT_COLUMNS):
            require(not any(rows[0][1:]), "cas_fund_movement")
            heading.append(clean(rows[0][0]))
            rows = rows[1:]
        text = " ".join(heading)
        code = isin(single(r"ISIN ?: ?([A-Z0-9]{12})(?= |$)", text))
        folio = None
        if "Folio No" in text:
            # An unreadable folio stays empty, which movements() refuses. It
            # does not matter without transactions.
            match = re.search(r"Folio No ?: ?(\d+(?:/\d+)?)(?= |$)", text)
            folio = match[1] if match else ""
        self._codes.add(code)
        self._open = _SchemeStatement(code, folio, self._period)
        return rows

    @staticmethod
    def _below_headings(rows: list[Row]) -> tuple[list[Row], list[int]]:
        """Return the rows, and where each layout prints the columns."""
        # The wider layout adds the ARN code after the folio.
        wide = len(rows[0]) in (11, 13)
        columns = [0, 1, 2, *(range(4, 8) if wide else range(3, 7))]
        require(
            has_columns([rows[0][i] for i in columns], _HOLDING_COLUMNS)
            and (not wide or label(rows[0][3]) == "arn code"),
            "cas_columns",
        )
        rows = rows[1:]
        if wide:
            # The headings continue on a second row.
            require(
                not any(map(clean, rows[0][:4]))
                and label(rows[0][4]) == "(units)",
                "cas_columns",
            )
            rows = rows[1:]
        return rows, columns

    def _read_holding(self, row: Row, columns: list[int]) -> None:
        name, code, folio, units, nav, invested, value = (
            row[i] for i in columns
        )
        number(invested)
        if clean(name) == "Grand Total":
            total = sum((f.valuation for f in self.holdings), Decimal(0))
            require(number(value) == total, "cas_fund_total")
            self.done = True
            return
        units, nav, value = units_or_none(units), number(nav), number(value)
        require(joined(folio) and nav >= 0 and value >= 0, "cas_fund")
        check_value(units, nav, value)
        self.holdings.append(
            Asset(
                kind="fund_holding",
                account=joined(folio),
                isin=self._isin(code),
                security=required_text(name),
                as_of=self._period.end,
                units=units,
                price=nav,
                valuation=value,
                raw_cells=raw_cells(row),
            )
        )

    def _isin(self, cell: str | None) -> str:
        """Read a fund's ISIN, which can lose its first letter.

        Some layouts print the letter across the cell border. The complete
        ISIN is then taken from the heading of the scheme's transactions.
        """
        code = joined(cell)
        if len(code) == 11:
            full = [known for known in self._codes if known[1:] == code]
            require(len(full) == 1, "investment_isin")
            code = full[0]
        return isin(code)
