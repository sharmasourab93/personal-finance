"""Read the movements and holdings of one demat account."""

import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from book_keeper.investments.assets import UnitSummary
from book_keeper.investments.records import Asset
from book_keeper.statement_readers.readers.cdsl_cas.layout import (
    COMMISSION,
    DATE,
    DATE_FORMAT,
    LEGEND,
    Period,
    Row,
    check_value,
    has_columns,
    joined_columns,
    line_across,
    marked_isin,
    raw_cells,
    required_text,
    units_or_none,
)
from book_keeper.statement_readers.readers.investment_pdf import (
    clean,
    number,
    printed_date,
    require,
)

HOLDINGS = re.compile(rf"HOLDING STATEMENT AS ON {DATE}( \(Other Details\))?")
_TOTAL = re.compile(rf"Portfolio Value ([0-9,.]+) as on {DATE}")
_BOND_TOTAL = re.compile(
    rf"Portfolio Value for Bonds? ([0-9,.]+) as on {DATE}", re.IGNORECASE
)
_BOND_COLUMNS = (
    "isin",
    "isin name",
    "coupon / rate / frequency",
    "maturity date",
    "quantity",
    "face value per",
    "market value per",
    "value in",
)
# A pledge changes the pledge balance only, so the units stay in the account.
_PLEDGE = re.compile(
    r"MP (?:Acpt|Setp|Unpledge Acpt):.+ (?:CR|DR) (?:PB|PSB) .+"
    r"|CA-.+ (?:Cr|Db) Pledge Balance"
)


@dataclass
class DematAccount:
    """One demat account, with None for a part that has not been printed.

    The statement prints the movements, the holdings, their dated balances
    and then the bonds. Each method refuses a part that is out of this order.
    """

    key: str
    depository: str
    period: Period
    movements: list[Asset] | None = None
    holdings: list[Asset] | None = None
    value: Decimal | None = None
    has_period: bool = False
    has_other_details: bool = False
    has_bonds: bool = False
    # Kept as evidence, or counted for the metadata of the statement.
    other_detail_rows: list[tuple[str, ...]] = field(default_factory=list)
    restored_dates: int = 0
    continued_rows: int = 0
    unpriced_holdings: int = 0

    # Headings and lines

    def start_movements(self) -> None:
        require(not self.has_period, "cas_repeated_section")
        self.has_period = True

    def no_movements(self) -> None:
        require(
            self.has_period and self.movements is None, "cas_section_order"
        )
        self.movements = []

    def start_holdings(self, as_of: str) -> None:
        self.period.require_end(as_of)
        require(
            self.movements is not None and self.holdings is None,
            "cas_section_order",
        )
        self.holdings = []

    def start_other_details(self, as_of: str) -> None:
        self.period.require_end(as_of)
        require(
            self.holdings
            and self.value is None
            and not self.has_other_details,
            "cas_section_order",
        )
        self.has_other_details = True

    def start_bonds(self, as_of: str) -> None:
        self.period.require_end(as_of)
        require(
            self.value is not None and not self.has_bonds, "cas_section_order"
        )
        self.has_bonds = True

    def no_holdings(self) -> None:
        require(
            self.movements is not None and self.holdings is None,
            "cas_section_order",
        )
        self.holdings, self.value = [], Decimal(0)

    def no_pledges(self) -> None:
        require(
            self.depository == "NSDL" and self.value is not None,
            "cas_section_order",
        )

    # Tables

    def read_movements(self, rows: list[Row]) -> None:
        # An explicit "no transaction" line cannot be followed by rows.
        require(
            self.has_period
            and self.holdings is None
            and rows
            and self.movements != [],
            "cas_section_order",
        )
        self.movements = self.movements or []
        for row in rows:
            self.movements.append(self._movement(row))

    def read_holdings(self, rows: list[Row], depository: str) -> None:
        require(
            self.depository == depository
            and self.holdings is not None
            and self.value is None
            and rows,
            "cas_section_order",
        )
        for row in rows:
            require(self.value is None, "cas_row_after_total")
            text = line_across(row, "cas_holding")
            if text is None:
                require(not self.has_other_details, "cas_section_order")
                self.holdings.append(self._holding(row))
            elif match := HOLDINGS.fullmatch(text):
                self.read_holdings_heading(match)
            else:
                self._read_total(text)

    def read_holdings_heading(self, match: re.Match[str]) -> None:
        as_of, other_details = match.groups()
        if other_details:
            self.start_other_details(as_of)
        else:
            self.start_holdings(as_of)

    def read_other_details(self, rows: list[Row]) -> None:
        """Keep the dated balances as evidence. The holding has the units."""
        require(
            self.has_other_details and self.value is None and rows,
            "cas_section_order",
        )
        held = {holding.isin for holding in self.holdings}
        for row in rows:
            require(self.value is None, "cas_row_after_total")
            text = line_across(row, "cas_other_details")
            if text is not None:
                self._read_total(text)
                continue
            require(marked_isin(row[0]) in held, "cas_other_details")
            printed_date(clean(row[2]), DATE_FORMAT)
            for cell in row[4:]:
                units_or_none(cell)
            self.other_detail_rows.append(raw_cells(row))

    def read_bonds(self, rows: list[Row]) -> list[Row]:
        """Read the bonds that are valued apart from the other holdings.

        The commission table can be joined to this one, which splits the
        columns of both. Its rows are returned.
        """
        require(self.has_bonds and len(rows) > 2, "cas_section_order")
        end = next(
            (i for i, row in enumerate(rows) if clean(row[0]) == COMMISSION),
            len(rows),
        )
        rows, commission = rows[:end], rows[end:]
        require(not commission or len(commission) > 2, "cas_unknown_table")
        require(len(rows) > 2, "cas_section_order")

        rows = joined_columns(rows, 1)
        require(
            len(rows[0]) == 8 and has_columns(rows[0], _BOND_COLUMNS),
            "cas_columns",
        )
        bonds = []
        total = None
        for row in rows[1:]:
            text = line_across(row, "cas_bond")
            if text is None:
                require(total is None, "cas_row_after_total")
                bonds.append(self._bond(row))
            elif total is None:
                total = self._total(_BOND_TOTAL, text, bonds, "cas_bond")
            else:
                require(text in LEGEND, "cas_bond")
        require(total is not None, "cas_bond")
        self.value += total
        self.holdings += bonds
        return commission and joined_columns(commission, 2)

    def check(self) -> None:
        """Every chain of movements must end at the units held."""
        require(
            self.movements is not None and self.value is not None,
            "cas_incomplete_account",
        )
        held = {row.isin: row.units for row in self.holdings}
        require(len(held) == len(self.holdings), "cas_repeated_holding")
        closing = {}
        for row in self.movements:
            before = closing.get(row.isin, row.opening)
            require(row.opening == before, "cas_movement_chain")
            closing[row.isin] = row.closing
        for code, units in closing.items():
            require(
                units == (held.get(code) or Decimal(0)), "cas_closing_units"
            )

    # Rows

    def _movement(self, row: Row) -> Asset:
        require(len(row) == 9, "cas_movement")
        day = self._movement_date(clean(row[3]))
        if clean(row[0]) or clean(row[1]):
            code, name = marked_isin(row[0]), required_text(row[1])
            opening = units_or_none(row[4])
        else:
            # The security and opening balance are printed once for a group.
            # The next row continues from the last closing balance, and the
            # arithmetic below must confirm it.
            require(self.movements, "cas_movement")
            last = self.movements[-1]
            code, name = last.isin, last.security
            opening = units_or_none(row[4]) if clean(row[4]) else last.closing
            self.continued_rows += 1
        credit, debit, closing = map(units_or_none, row[5:8])
        require(
            opening is not None
            and closing is not None
            and (credit is None) != (debit is None)
            and (credit or debit),
            "cas_movement",
        )
        reason = required_text(row[2])
        pledge = _PLEDGE.fullmatch(reason) is not None
        if pledge:
            require(opening == closing, "cas_pledge")
        else:
            zero = Decimal(0)
            UnitSummary(
                opening, credit or zero, debit or zero, closing
            ).reconcile()
        if clean(row[8]):
            require(number(row[8]) >= 0, "cas_stamp_duty")
        return Asset(
            kind="pledge" if pledge else "movement",
            account=self.key,
            isin=code,
            security=name,
            as_of=day,
            opening=opening,
            credit=credit,
            debit=debit,
            closing=closing,
            reason=reason,
            raw_cells=raw_cells(row),
        )

    def _movement_date(self, printed: str) -> date:
        """Read a date, which must fall inside the statement period.

        Some NSDL rows print the year 2025 as 0025. Restore the century only
        then, and only if the period confirms it. The cell keeps the original.
        """
        restored = re.sub(r"-00([0-9]{2})$", r"-20\1", printed)
        day = printed_date(restored, DATE_FORMAT)
        self.period.require_inside(day)
        self.restored_dates += restored != printed
        return day

    def _holding(self, row: Row) -> Asset:
        if row[6] == "-" and (row[7] or "").startswith("- "):
            # The dash of the free balance runs into the price column.
            row = [*row[:6], "--", row[7][2:], *row[8:]]
        units = self._current_balance(row)
        price, value = number(row[-2]), number(row[-1])
        require(price >= 0 and value >= 0, "cas_holding")
        if units and price == 0 and value > 0:
            # Some bonds print no market price. The value still counts
            # towards the account total, which is checked later.
            self.unpriced_holdings += 1
        else:
            check_value(units, price, value)
        return self._held(row, units, price, value)

    def _current_balance(self, row: Row) -> Decimal | None:
        """Check every balance of a holding, and return the units held."""
        if self.depository == "CDSL":
            for cell in row[3:7]:
                units_or_none(cell)
            return units_or_none(row[2] or "")
        # Each cell prints the a) balance above the b) balance.
        pairs = [(cell or "").split("\n") for cell in row[2:7]]
        require(all(len(pair) == 2 for pair in pairs), "cas_holding")
        balances = [units_or_none(cell) for pair in pairs for cell in pair]
        return balances[0]

    def _bond(self, row: Row) -> Asset:
        units, _, price, value = map(number, row[4:])
        require(units >= 0 and price >= 0 and value >= 0, "cas_bond")
        check_value(units, price, value)
        return self._held(row, units, price, value)

    def _held(
        self, row: Row, units: Decimal | None, price: Decimal, value: Decimal
    ) -> Asset:
        return Asset(
            kind="holding",
            account=self.key,
            isin=marked_isin(row[0]),
            security=required_text(row[1]),
            as_of=self.period.end,
            units=units,
            price=price,
            valuation=value,
            raw_cells=raw_cells(row),
        )

    # Totals

    def _read_total(self, text: str) -> None:
        self.value = self._total(_TOTAL, text, self.holdings, "cas_holding")

    def _total(
        self,
        pattern: re.Pattern[str],
        text: str,
        holdings: list[Asset],
        code: str,
    ) -> Decimal:
        """Compare a printed value with the sum of its holdings."""
        match = pattern.fullmatch(text)
        require(match, code)
        self.period.require_end(match[2])
        total = number(match[1])
        require(
            total == sum((held.valuation for held in holdings), Decimal(0)),
            "cas_portfolio_value",
        )
        return total
