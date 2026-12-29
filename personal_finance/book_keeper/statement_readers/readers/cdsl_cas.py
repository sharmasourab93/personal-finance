"""Read units held and moved from a CDSL Consolidated Account Statement.

The summary page lists every account with its number of securities and value.
Each account section must agree with it, so a missing row, page or section
rejects the document. Holdings are never turned into purchases.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import TYPE_CHECKING

from book_keeper.investments.assets import UnitSummary
from book_keeper.investments.records import Asset
from book_keeper.statement_readers.models.statement_context import (
    StatementContext,
)
from book_keeper.statement_readers.models.statement_result import (
    StatementResult,
)
from book_keeper.statement_readers.readers.investment_pdf import (
    clean,
    isin,
    number,
    printed_date,
    require,
    single,
)
from book_keeper.statement_readers.utils.document_identity import document_key

if TYPE_CHECKING:
    from pdfplumber.page import Page

_DATE = r"([0-9]{2}-[0-9]{2}-[0-9]{4})"
_ACCOUNT = re.compile(r"DP Name : .+ (?:BO ID|DPID) : ([A-Z0-9]+)")
_PERIOD = re.compile(
    rf"STATEMENT OF TRANSACTIONS FOR THE PERIOD FROM {_DATE} TO {_DATE}"
)
_HOLDINGS = re.compile(
    rf"HOLDING STATEMENT AS ON {_DATE}( \(Other Details\))?"
)
_BONDS = re.compile(rf"HOLDING STATEMENT OF BONDS AS ON {_DATE}")
_BOND_TOTAL = re.compile(
    rf"Portfolio Value for Bonds? ([0-9,.]+) as on {_DATE}", re.IGNORECASE
)
_FUNDS = re.compile(rf"MUTUAL FUND UNITS HELD AS ON {_DATE}")
_TOTAL = re.compile(rf"Portfolio Value ([0-9,.]+) as on {_DATE}")
_DEMAT = {
    "DEMAT ACCOUNTS HELD WITH CDSL": "CDSL",
    "DEMAT ACCOUNTS HELD WITH NSDL": "NSDL",
}
_FUND_SECTION = "MUTUAL FUND UNITS HELD WITH MF/RTA"
_SECTIONS = (*_DEMAT, _FUND_SECTION)
_COMMISSION = "TER & COMMISSION DETAILS FOR MF UNITS HELD IN CDSL"
_NO_MOVEMENTS = "No Transaction during the period"
_NO_PLEDGES = "No Margin Re-Pledge Transaction during the period"
_NO_HOLDINGS = "Nil Holding"
_QUERIES = "For any queries regarding demat account statement,"
_NOTES = "NOTES TO CAS"

_SUMMARY_COLUMNS = (
    "account type",
    "account details",
    "no. of isins/ schemes",
    "value in",
)
_MOVEMENT_COLUMNS = (
    "isin",
    "security",
    "transaction particulars",
    "date",
    "op. bal",
    "credit",
    "debit",
    "cl. bal",
    "stamp",
)
_CDSL_COLUMNS = (
    "isin",
    "security",
    "current bal",
    "frozen bal",
    "pledge bal",
    "pledge setup bal",
    "free bal",
    "market price / face value",
    "value",
)
_NSDL_COLUMNS = (
    "isin",
    "security",
    "a) current bal",
    "a) frozen bal",
    "a) locked in bal",
    "a) remat bal",
    "a) remat locked in bal",
    "free bal",
    "market price / face value",
    "value",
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
# The dated balances behind a holding, such as units locked in until a date.
_OTHER_COLUMNS = (
    "isin",
    "security",
    "date",
    "balance description",
    "lockin",
    "pending demat",
    "pending remat",
)
_FUND_MOVEMENT_COLUMNS = (
    "date",
    "transaction description",
    "amount",
    "nav",
    "price",
    "units",
    "stamp duty",
)
# A transaction outside a table was not read, so it is never plain text.
_FUND_ROW = re.compile(
    r"\d{2}-\d{2}-\d{4}|ISIN ?:|Folio No|(?:Opening|Closing) Balance"
)
_FUND_TAXES = ("STT", "Total Tax")
_FUND_COLUMNS = (
    "scheme name",
    "isin",
    "folio no.",
    "closing bal",
    "nav",
    "cumulative amount",
    "valuation",
)
_COMMISSION_COLUMNS = ("bo id", "isin", "scheme name", "arn code")
# A pledge changes the pledge balance only, so the units stay in the account.
_PLEDGE = re.compile(
    r"MP (?:Acpt|Setp|Unpledge Acpt):.+ (?:CR|DR) (?:PB|PSB) .+"
    r"|CA-.+ (?:Cr|Db) Pledge Balance"
)
# Printed after an ISIN and explained in the note below the holdings.
_ISIN_MARK = re.compile(r"([*<>$^@~!#])\1?$")
# The printed key to those marks. It is accepted whole or line by line.
_LEGEND = (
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
# Derived from the stored holdings, so these are left out by name.
_NOT_STORED = ("portfolio_history", "asset_class_summary", "account_details")


@dataclass
class _Account:
    """One demat account, with None for a part that has not been printed."""

    key: str
    depository: str
    movements: list[Asset] | None = None
    holdings: list[Asset] | None = None
    value: Decimal | None = None
    dated: bool = False
    other_details: bool = False
    bonds: bool = False


@dataclass
class _FundStatement:
    """The transactions of one scheme, between its printed balances."""

    isin: str
    folio: str | None
    balance: Decimal | None = None
    rows: list[Asset] = field(default_factory=list)


@dataclass
class _Summary:
    holder: str
    accounts: dict[str, tuple[str, int, Decimal]] = field(default_factory=dict)
    folios: tuple[int, int, Decimal] | None = None
    total: Decimal = Decimal(0)


def _once(word: str) -> str:
    """Undo a word printed with every character doubled."""
    return word[::2] if len(word) > 1 and word[::2] == word[1::2] else word


def _label(cell: str | None) -> str:
    """Compare headings without currency glyphs or doubled characters."""
    text = re.sub("[\u20b9`\u00ad]", "", cell or "")
    return " ".join(map(_once, text.split())).lower()


def _has_columns(row: list[str | None], labels: tuple[str, ...]) -> bool:
    return len(row) >= len(labels) and all(
        _label(cell).startswith(label) for cell, label in zip(row, labels)
    )


def _joined(cell: str | None) -> str:
    """Join an identifier that was wrapped, with or without a hyphen."""
    return "".join((cell or "").replace("\u00ad", "").split())


def _text(cell: str | None) -> str:
    text = clean((cell or "").replace("\u00ad\n", ""))
    require(text, "cas_missing_text")
    return text


def _units(cell: str | None) -> Decimal | None:
    """A dash means that nothing is printed. It is not stored as zero."""
    if clean(cell) == "--":
        return None
    value = number(cell)
    require(value >= 0, "cas_negative_units")
    return value


def _amount(cell: str | None) -> Decimal:
    """Read a number that may be printed without a leading zero."""
    return number(re.sub(r"^(-?)\.", r"\g<1>0.", clean(cell)))


def _joined_columns(
    rows: list[list[str | None]], sample: int
) -> list[list[str | None]]:
    """Drop the columns that a joined table added, judged by one full row."""
    keep = [i for i, cell in enumerate(rows[sample]) if cell is not None]
    return [[row[i] for i in keep] for row in rows]


def _marked_isin(cell: str | None) -> str:
    """Read an ISIN without its footnote mark. The cell keeps the mark."""
    return isin(_ISIN_MARK.sub("", _joined(cell)))


def _cells(row: list[str | None]) -> tuple[str, ...]:
    return tuple(cell or "" for cell in row)


def _check_value(units: Decimal | None, price: Decimal, value: Decimal):
    """Units times price must equal the printed value once rounded to it."""
    expected = (units or Decimal(0)) * price
    require(
        expected.quantize(value, rounding=ROUND_HALF_UP) == value,
        "cas_valuation",
    )


def _english(page: Page) -> Page:
    """Drop the Hindi text, which is printed over the English text."""
    return page.filter(
        lambda item: item["object_type"] != "char"
        or "Mangal" not in item.get("fontname", "")
    )


def _events(page: Page) -> list[tuple[float, str, object]]:
    """List tables and the lines between them in printed order."""
    tables = page.find_tables()
    events = [(table.bbox[1], "table", table.extract()) for table in tables]
    for line in page.extract_text_lines():
        middle = (line["top"] + line["bottom"]) / 2
        if not any(t.bbox[1] <= middle <= t.bbox[3] for t in tables):
            events.append((line["top"], "line", clean(line["text"])))
    return sorted(events, key=lambda event: event[0])


def _below_banner(
    events: list[tuple[float, str, object]],
) -> list[tuple[str, object]]:
    """Leave out the banner, which ends with the navigation table."""
    for index, (_, kind, content) in enumerate(events):
        if (
            kind == "table"
            and len(content[0]) in (6, 7)
            and _label(content[0][0]).startswith("summary of")
        ):
            return [event[1:] for event in events[index + 1 :]]
    # Earlier pages have no navigation table. No section starts there.
    return [event[1:] for event in events]


def _read_summary(page: Page) -> _Summary:
    """Read the printed count and value of every account."""
    tables = page.extract_tables()
    require(len(tables) == 1 and len(tables[0]) > 4, "cas_summary")
    rows = tables[0]
    require(
        all(len(row) == 4 for row in rows)
        and _has_columns(rows[1], _SUMMARY_COLUMNS)
        and not any(map(clean, rows[2])),
        "cas_summary_columns",
    )
    # Joint holders and a second group of accounts have not been seen.
    holder = single(
        r"In the single name of (.+?) ?\( ?PAN ?:[^()]*\)$", clean(rows[0][0])
    )
    summary = _Summary(holder)
    for kind, details, count, value in rows[3:-2]:
        require(re.fullmatch("[0-9]+", clean(count)), "cas_summary_count")
        kind, held = clean(kind), int(clean(count))
        if kind == "Mutual Fund Folios":
            folios = single(r"^([0-9]+) Folios?$", clean(details))
            require(summary.folios is None, "cas_summary_folios")
            summary.folios = (int(folios), held, number(value))
        else:
            require(
                kind in ("CDSL Demat Account", "NSDL Demat Account"),
                "cas_summary_account",
            )
            dp, client = single(
                r"DP Id: ?((?:IN)?[0-9]+) Client Id ?: ?([0-9]+)$",
                clean(details),
            )
            require(dp + client not in summary.accounts, "cas_summary_repeat")
            summary.accounts[dp + client] = (kind[:4], held, number(value))
    total, grand = rows[-2:]
    require(
        clean(total[2]) == "Total" and clean(grand[2]) == "Grand Total",
        "cas_summary_total",
    )
    summary.total = number(grand[3])
    values = [value for _, _, value in summary.accounts.values()]
    if summary.folios:
        values.append(summary.folios[2])
    require(
        number(total[3]) == summary.total == sum(values, Decimal(0)),
        "cas_summary_total",
    )
    return summary


class _Sections:
    """Follow the account sections and refuse anything unexpected."""

    def __init__(self, summary: _Summary, period: tuple[date, date]) -> None:
        self._summary = summary
        self._period = period
        self._section = ""
        self._account: _Account | None = None
        self.accounts: list[_Account] = []
        self.funds: list[Asset] | None = None
        self._funds_done = False
        self._fund_statement: _FundStatement | None = None
        self._fund_statements: list[_FundStatement] = []
        self._fund_codes: set[str] = set()
        self.restored_dates = 0
        self.continued_rows = 0
        self.unpriced_holdings = 0
        self.other_details: list[tuple[str, ...]] = []
        self.commission: list[tuple[str, ...]] = []

    def line(self, text: str) -> bool:
        """Apply one line. Return False if it is not a known heading."""
        if text in _SECTIONS:
            self._close()
            self._section = _DEMAT.get(text, "FUNDS")
        elif text.startswith("DP Name :"):
            self._open(text)
        elif match := _PERIOD.fullmatch(text):
            dates = tuple(printed_date(d, "%d-%m-%Y") for d in match.groups())
            require(dates == self._period, "cas_period")
            if self._section == "FUNDS":
                require(self.funds is None, "cas_section_order")
                return True
            require(not self._current().dated, "cas_repeated_section")
            self._current().dated = True
        elif match := _HOLDINGS.fullmatch(text):
            account = self._current()
            self._require_end(match[1])
            if match[2]:
                require(
                    account.holdings
                    and account.value is None
                    and not account.other_details,
                    "cas_section_order",
                )
                account.other_details = True
                return True
            require(
                account.movements is not None and account.holdings is None,
                "cas_section_order",
            )
            account.holdings = []
        elif match := _BONDS.fullmatch(text):
            account = self._current()
            self._require_end(match[1])
            require(
                account.value is not None and not account.bonds,
                "cas_section_order",
            )
            account.bonds = True
        elif match := _FUNDS.fullmatch(text):
            self._start_funds(match[1])
        elif text == _NO_MOVEMENTS and self._section == "FUNDS":
            statement, self._fund_statement = self._fund_statement, None
            require(
                self.funds is None
                and (statement is None or statement.balance is None),
                "cas_section_order",
            )
        elif text == _NO_MOVEMENTS:
            account = self._current()
            require(
                account.dated and account.movements is None,
                "cas_section_order",
            )
            account.movements = []
        elif text == _NO_HOLDINGS:
            account = self._current()
            require(
                account.movements is not None and account.holdings is None,
                "cas_section_order",
            )
            account.holdings, account.value = [], Decimal(0)
        elif text == _NO_PLEDGES:
            require(
                self._current().depository == "NSDL"
                and self._current().value is not None,
                "cas_section_order",
            )
        elif text.startswith(_QUERIES):
            self._close()
            self._section = "PROSE"
        else:
            return False
        return True

    def allows(self, text: str) -> bool:
        """Accept names, account details and footnotes where they belong.

        A missed heading cannot hide here, because every account must still
        show its movements, its holdings and a matching total.
        """
        return (
            text == self._summary.holder
            or text in _LEGEND
            # Account details, up to the heading of the transactions.
            or (self._account is not None and not self._account.dated)
            # The fund house and scheme name above a transaction table.
            or (
                self._section == "FUNDS"
                and self.funds is None
                and not _FUND_ROW.match(text)
            )
            or re.fullmatch(r"Page \d+ of \d+", text) is not None
            or self._section in ("COMMISSION", "PROSE")
            or self._funds_done
        )

    def table(self, rows: list[list[str | None]]) -> None:
        """Apply one table after identifying it by its headings."""
        head = rows[0]
        if len(head) == 1:
            if not self._funds_done:
                if self._section == "FUNDS" and any(
                    "ISIN :" in clean(row[0]) for row in rows
                ):
                    # The table follows on the next page, or there were no
                    # transactions.
                    require(self._fund_statement is None, "cas_section_order")
                    self._read_fund_movements(rows)
                    return
                for row in rows:
                    text = clean(row[0])
                    require(
                        text in _LEGEND or self.line(text),
                        "cas_unknown_table",
                    )
        elif _has_columns(head, _MOVEMENT_COLUMNS) and len(head) == 9:
            self._read_movements(rows[1:])
        elif _has_columns(head, _CDSL_COLUMNS) and len(head) == 9:
            self._read_holdings(rows[1:], "CDSL")
        elif _has_columns(head, _NSDL_COLUMNS) and len(head) == 10:
            require(
                len(rows) > 1
                and not any(rows[1][:2])
                and _label(rows[1][2]).startswith("b) pledge"),
                "cas_columns",
            )
            self._read_holdings(rows[2:], "NSDL")
        elif len(head) == 7 and _has_columns(head, _OTHER_COLUMNS):
            self._read_other_details(rows[1:])
        elif _label(head[1]) == "isin name":
            self._read_bonds(rows)
        elif (
            self._section == "FUNDS"
            and self.funds is None
            and len(head) == 9
            and not _FUNDS.fullmatch(clean(head[0]))
        ):
            self._read_fund_movements(rows)
        elif len(head) == 7 and (
            clean(head[0]) == _COMMISSION or self._section == "COMMISSION"
        ):
            self._read_commission(rows)
        elif self._section == "FUNDS" and len(head) in (7, 9, 11, 13):
            if match := _FUNDS.fullmatch(clean(head[0])):
                self._start_funds(match[1])
                rows = rows[1:]
            self._read_funds(rows)
        else:
            require(False, "cas_unknown_table")

    def finish(self) -> None:
        """Compare every section with the printed summary."""
        self._close()
        summary = self._summary
        found = {account.key: account for account in self.accounts}
        require(
            len(found) == len(self.accounts)
            and found.keys() == summary.accounts.keys(),
            "cas_accounts",
        )
        for key, (depository, count, value) in summary.accounts.items():
            account = found[key]
            require(account.depository == depository, "cas_accounts")
            require(len(account.holdings) == count, "cas_holding_count")
            require(account.value == value, "cas_account_value")
        if summary.folios is None:
            require(self.funds is None, "cas_funds")
        else:
            folios, count, value = summary.folios
            require(self._funds_done and len(self.funds) == count, "cas_funds")
            # The summary counts a folio once for every scheme it holds.
            require(
                len({(f.account, f.isin) for f in self.funds}) == folios
                and sum(fund.valuation for fund in self.funds) == value,
                "cas_funds",
            )

    def fund_movements(self) -> list[Asset]:
        """Name the folio of each transaction and check the units held."""
        result = []
        for statement in self._fund_statements:
            held = [
                fund
                for fund in self.funds or ()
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

    def _current(self) -> _Account:
        require(self._account is not None, "cas_no_account")
        return self._account

    def _open(self, text: str) -> None:
        match = _ACCOUNT.fullmatch(text)
        require(match and self._section in _DEMAT.values(), "cas_account")
        self._close()
        # Accept a doubled identifier only if it names a summary account.
        printed = match[1]
        keys = {printed, _once(printed)} & self._summary.accounts.keys()
        require(len(keys) == 1, "cas_account")
        self._account = _Account(keys.pop(), self._section)

    def _close(self) -> None:
        account, self._account = self._account, None
        if account is None:
            return
        require(
            account.movements is not None and account.value is not None,
            "cas_incomplete_account",
        )
        held = {row.isin: row.units for row in account.holdings}
        require(len(held) == len(account.holdings), "cas_repeated_holding")
        closing = {}
        for row in account.movements:
            before = closing.get(row.isin, row.opening)
            require(row.opening == before, "cas_movement_chain")
            closing[row.isin] = row.closing
        for code, units in closing.items():
            require(
                units == (held.get(code) or Decimal(0)), "cas_closing_units"
            )
        self.accounts.append(account)

    def _require_end(self, value: str) -> None:
        require(
            printed_date(value, "%d-%m-%Y") == self._period[1], "cas_as_of"
        )

    def _movement_date(self, printed: str) -> date:
        """Read a date, which must fall inside the statement period.

        Some NSDL rows print the year 2025 as 0025. Restore the century only
        then, and only if the period confirms it. The cell keeps the original.
        """
        restored = re.sub(r"-00([0-9]{2})$", r"-20\1", printed)
        day = printed_date(restored, "%d-%m-%Y")
        require(self._period[0] <= day <= self._period[1], "cas_period")
        self.restored_dates += restored != printed
        return day

    def _read_movements(self, rows: list[list[str | None]]) -> None:
        account = self._current()
        require(
            account.dated and account.holdings is None and rows,
            "cas_section_order",
        )
        # An explicit "no transaction" line cannot be followed by rows.
        require(account.movements != [], "cas_section_order")
        account.movements = account.movements or []
        for row in rows:
            require(len(row) == 9, "cas_movement")
            day = self._movement_date(clean(row[3]))
            if clean(row[0]) or clean(row[1]):
                code, name = _marked_isin(row[0]), _text(row[1])
                opening = _units(row[4])
            else:
                # The security and opening balance are printed once for a
                # group. The next row continues from the last closing balance,
                # and the arithmetic below must confirm it.
                require(account.movements, "cas_movement")
                last = account.movements[-1]
                code, name = last.isin, last.security
                opening = _units(row[4]) if clean(row[4]) else last.closing
                self.continued_rows += 1
            credit, debit, closing = map(_units, row[5:8])
            require(
                opening is not None
                and closing is not None
                and (credit is None) != (debit is None)
                and (credit or debit),
                "cas_movement",
            )
            reason = _text(row[2])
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
            account.movements.append(
                Asset(
                    kind="pledge" if pledge else "movement",
                    account=account.key,
                    isin=code,
                    security=name,
                    as_of=day,
                    opening=opening,
                    credit=credit,
                    debit=debit,
                    closing=closing,
                    reason=reason,
                    raw_cells=_cells(row),
                )
            )

    def _read_holdings(
        self, rows: list[list[str | None]], depository: str
    ) -> None:
        account = self._current()
        require(
            account.depository == depository
            and account.holdings is not None
            and account.value is None
            and rows,
            "cas_section_order",
        )
        for row in rows:
            require(account.value is None, "cas_row_after_total")
            if row[1] is None:
                text = clean(re.sub("[\u20b9`]", "", row[0] or ""))
                require(not any(row[1:]), "cas_holding")
                if not (_HOLDINGS.fullmatch(text) and self.line(text)):
                    self._read_total(text)
                continue
            require(not account.other_details, "cas_section_order")
            if row[6] == "-" and (row[7] or "").startswith("- "):
                # The dash of the free balance runs into the price column.
                row = [*row[:6], "--", row[7][2:], *row[8:]]
            current = row[2] or ""
            if depository == "NSDL":
                # Each cell prints the a) balance above the b) balance.
                pairs = [(cell or "").split("\n") for cell in row[2:7]]
                require(all(len(pair) == 2 for pair in pairs), "cas_holding")
                for pair in pairs:
                    list(map(_units, pair))
                current = pairs[0][0]
            else:
                list(map(_units, row[3:7]))
            units = _units(current)
            price, value = number(row[-2]), number(row[-1])
            require(price >= 0 and value >= 0, "cas_holding")
            if units and price == 0 and value > 0:
                # Some bonds print no market price. The value still counts
                # towards the account total, which is checked below.
                self.unpriced_holdings += 1
            else:
                _check_value(units, price, value)
            account.holdings.append(
                Asset(
                    kind="holding",
                    account=account.key,
                    isin=_marked_isin(row[0]),
                    security=_text(row[1]),
                    as_of=self._period[1],
                    units=units,
                    price=price,
                    valuation=value,
                    raw_cells=_cells(row),
                )
            )

    def _read_total(self, text: str) -> None:
        """Compare the printed account value with its holdings."""
        account = self._current()
        match = _TOTAL.fullmatch(text)
        require(match, "cas_holding")
        self._require_end(match[2])
        account.value = number(match[1])
        total = sum((r.valuation for r in account.holdings), Decimal(0))
        require(total == account.value, "cas_portfolio_value")

    def _read_bonds(self, rows: list[list[str | None]]) -> None:
        """Read the bonds that are valued apart from the other holdings."""
        account = self._current()
        require(account.bonds and len(rows) > 2, "cas_section_order")
        for index, row in enumerate(rows):
            if clean(row[0]) == _COMMISSION:
                # The next table can be joined to this one, which splits the
                # columns of both.
                rows, joined = rows[:index], rows[index:]
                require(len(joined) > 2, "cas_unknown_table")
                self._read_bonds(rows)
                self._read_commission(_joined_columns(joined, 2))
                return
        rows = _joined_columns(rows, 1)
        require(
            len(rows[0]) == 8 and _has_columns(rows[0], _BOND_COLUMNS),
            "cas_columns",
        )
        bonds = []
        total = None
        for row in rows[1:]:
            if row[1] is None:
                require(not any(row[1:]), "cas_bond")
                text = clean(re.sub("[\u20b9`]", "", row[0] or ""))
                if total is not None:
                    require(text in _LEGEND, "cas_bond")
                    continue
                match = _BOND_TOTAL.fullmatch(text)
                require(match, "cas_bond")
                self._require_end(match[2])
                total = sum((bond.valuation for bond in bonds), Decimal(0))
                require(total == number(match[1]), "cas_portfolio_value")
                continue
            require(total is None, "cas_row_after_total")
            units, _, price, value = map(number, row[4:])
            require(units >= 0 and price >= 0 and value >= 0, "cas_bond")
            _check_value(units, price, value)
            bonds.append(
                Asset(
                    kind="holding",
                    account=account.key,
                    isin=_marked_isin(row[0]),
                    security=_text(row[1]),
                    as_of=self._period[1],
                    units=units,
                    price=price,
                    valuation=value,
                    raw_cells=_cells(row),
                )
            )
        require(total is not None, "cas_bond")
        account.value += total
        account.holdings += bonds

    def _read_other_details(self, rows: list[list[str | None]]) -> None:
        """Keep the dated balances as evidence. The holding has the units."""
        account = self._current()
        require(
            account.other_details and account.value is None and rows,
            "cas_section_order",
        )
        held = {holding.isin for holding in account.holdings}
        for row in rows:
            require(account.value is None, "cas_row_after_total")
            if row[1] is None:
                require(not any(row[1:]), "cas_other_details")
                self._read_total(clean(re.sub("[\u20b9`]", "", row[0] or "")))
                continue
            require(_marked_isin(row[0]) in held, "cas_other_details")
            printed_date(clean(row[2]), "%d-%m-%Y")
            list(map(_units, row[4:]))
            self.other_details.append(_cells(row))

    def _read_fund_movements(self, rows: list[list[str | None]]) -> None:
        """Read one scheme from its opening to its closing balance."""
        if (statement := self._fund_statement) is None:
            heading = []
            while rows and not _has_columns(rows[0], _FUND_MOVEMENT_COLUMNS):
                require(not any(rows[0][1:]), "cas_fund_movement")
                heading.append(clean(rows[0][0]))
                rows = rows[1:]
            text = " ".join(heading)
            code = isin(single(r"ISIN ?: ?([A-Z0-9]{12})(?= |$)", text))
            folio = None
            if "Folio No" in text:
                # An unreadable folio stays empty, which fund_movements
                # refuses. It does not matter without transactions.
                match = re.search(r"Folio No ?: ?(\d+(?:/\d+)?)(?= |$)", text)
                folio = match[1] if match else ""
            statement = _FundStatement(code, folio)
            self._fund_codes.add(code)
            self._fund_statement = statement
        if rows and _has_columns(rows[0], _FUND_MOVEMENT_COLUMNS):
            rows = rows[1:]
        for index, row in enumerate(rows):
            if self._fund_statement is None:
                # One table can hold several schemes, each with its heading.
                self._read_fund_movements(rows[index:])
                return
            name = clean(row[1])
            if clean(row[0]):
                self._add_fund_movement(statement, row)
            elif name in _FUND_TAXES:
                require(
                    statement.rows
                    and _amount(row[2]) >= 0
                    and not any(map(clean, row[3:])),
                    "cas_fund_movement",
                )
                last = statement.rows[-1]
                statement.rows[-1] = replace(
                    last, raw_cells=last.raw_cells + _cells(row)
                )
            else:
                require(
                    not any(map(clean, (*row[2:5], *row[6:]))),
                    "cas_fund_movement",
                )
                units = _amount(row[5])
                if statement.balance is None:
                    require(name == "Opening Balance", "cas_fund_movement")
                    statement.balance = units
                else:
                    require(
                        name == "Closing Balance"
                        and units == statement.balance,
                        "cas_fund_movement",
                    )
                    self._fund_statements.append(statement)
                    self._fund_statement = None

    def _add_fund_movement(
        self, statement: _FundStatement, row: list[str | None]
    ) -> None:
        day = printed_date(clean(row[0]), "%d-%m-%Y")
        require(self._period[0] <= day <= self._period[1], "cas_period")
        opening = statement.balance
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
        statement.balance = opening + units
        statement.rows.append(
            Asset(
                kind="fund_movement",
                account="",
                isin=statement.isin,
                security=statement.isin,
                as_of=day,
                price=price,
                valuation=abs(amount),
                opening=opening,
                credit=units if units > 0 else None,
                debit=-units if units < 0 else None,
                closing=statement.balance,
                reason=_text(row[1]),
                raw_cells=_cells(row),
            )
        )

    def _start_funds(self, value: str) -> None:
        require(
            self._section == "FUNDS"
            and self.funds is None
            and self._fund_statement is None,
            "cas_section_order",
        )
        self._require_end(value)
        self.funds = []

    def _read_funds(self, rows: list[list[str | None]]) -> None:
        require(
            self.funds is not None and not self._funds_done and len(rows) > 1,
            "cas_section_order",
        )
        # The wider layout adds the ARN code after the folio.
        wide = len(rows[0]) in (11, 13)
        columns = [0, 1, 2, *(range(4, 8) if wide else range(3, 7))]
        require(
            _has_columns([rows[0][i] for i in columns], _FUND_COLUMNS)
            and (not wide or _label(rows[0][3]) == "arn code"),
            "cas_columns",
        )
        rows = rows[1:]
        if wide:
            # The headings continue on a second row.
            require(
                not any(map(clean, rows[0][:4]))
                and _label(rows[0][4]) == "(units)",
                "cas_columns",
            )
            rows = rows[1:]
        for row in rows:
            require(not self._funds_done, "cas_row_after_total")
            name, code, folio, units, nav, invested, value = (
                row[i] for i in columns
            )
            number(invested)
            if clean(name) == "Grand Total":
                total = sum((f.valuation for f in self.funds), Decimal(0))
                require(number(value) == total, "cas_fund_total")
                self._funds_done = True
                continue
            units, nav, value = _units(units), number(nav), number(value)
            require(_joined(folio) and nav >= 0 and value >= 0, "cas_fund")
            _check_value(units, nav, value)
            self.funds.append(
                Asset(
                    kind="fund_holding",
                    account=_joined(folio),
                    isin=self._fund_isin(code),
                    security=_text(name),
                    as_of=self._period[1],
                    units=units,
                    price=nav,
                    valuation=value,
                    raw_cells=_cells(row),
                )
            )

    def _fund_isin(self, cell: str | None) -> str:
        """Read a fund's ISIN, which can lose its first letter.

        Some layouts print the letter across the cell border. The complete
        ISIN is then taken from the heading of the scheme's transactions.
        """
        code = _joined(cell)
        if len(code) == 11:
            full = [known for known in self._fund_codes if known[1:] == code]
            require(len(full) == 1, "investment_isin")
            code = full[0]
        return isin(code)

    def _read_commission(self, rows: list[list[str | None]]) -> None:
        """Keep the disclosure as evidence. It is not a charge or a holding."""
        self._close()
        self._section = "COMMISSION"
        if clean(rows[0][0]) == _COMMISSION:
            rows = rows[1:]
        require(
            len(rows) > 2
            and _has_columns(rows[0], _COMMISSION_COLUMNS)
            and not any(map(clean, rows[1][:4])),
            "cas_columns",
        )
        for row in rows[2:]:
            require(
                len(row) == 7
                and {_joined(row[0]), _once(_joined(row[0]))}
                & self._summary.accounts.keys(),
                "cas_commission",
            )
            isin(_joined(row[1]))
            self.commission.append(_cells(row))


class CdslCasReader:
    """Store each holding and movement under the account that printed it."""

    reader_key = "cdsl_cas"

    def can_read(self, context: StatementContext) -> bool:
        pages = context.pdf_document.pdf.pages
        text = (
            clean(_english(pages[0]).extract_text()).lower() if pages else ""
        )
        return (
            "central depository services (india) limited" in text
            and "consolidated account statement (cas)" in text
        )

    def read(self, context: StatementContext) -> StatementResult:
        pages = context.pdf_document.pdf.pages
        require(len(pages) > 2 and self.can_read(context), "cas_layout")
        overview = _english(pages[1])
        text = overview.extract_text() or ""
        identity = single(r"(?m)^CAS ID: *([A-Z0-9]+)$", text)
        start, end = single(
            r"(?m)^Statement for the period from "
            r"([0-9]{2}-[a-z]{3}-[0-9]{4}) to ([0-9]{2}-[a-z]{3}-[0-9]{4})$",
            text,
        )
        period = (
            printed_date(start, "%d-%b-%Y"),
            printed_date(end, "%d-%b-%Y"),
        )
        require(period[0] <= period[1], "cas_period")
        summary = _read_summary(overview)
        sections = _Sections(summary, period)
        self._read_sections(pages, sections)
        sections.finish()

        accounts = [
            {
                "account": account.key,
                "depository": account.depository,
                "holdings": len(account.holdings),
                "movements": len(account.movements),
                "value": str(account.value),
            }
            for account in sections.accounts
        ]
        # Print order is kept, so a row position identifies one record.
        assets = [
            row
            for account in sections.accounts
            for row in (*account.movements, *account.holdings)
        ]
        return StatementResult(
            reader_key=self.reader_key,
            institution="CDSL",
            source_type="cas",
            source_uri=context.statement_input.source_uri,
            account_identifier=identity,
            transactions=[],
            metadata={
                "statement_period": [day.isoformat() for day in period],
                "accounts": accounts,
                "reported_total": str(summary.total),
                "commission_rows": sections.commission,
                "other_detail_rows": sections.other_details,
                "unpriced_holdings": sections.unpriced_holdings,
                "restored_dates": sections.restored_dates,
                "continued_rows": sections.continued_rows,
                "not_stored": _NOT_STORED,
                "reported_check": "MATCHED",
            },
            document_key=document_key(
                self.reader_key, identity, *(day.isoformat() for day in period)
            ),
            assets=(
                *assets,
                *sections.fund_movements(),
                *(sections.funds or ()),
            ),
        )

    @staticmethod
    def _read_sections(pages: list[Page], sections: _Sections) -> None:
        """Read from the first account section up to the closing notes."""
        printed = []
        started = finished = False
        for index, page in enumerate(pages[1:], start=1):
            events = _events(_english(page))
            page.close()
            numbers = [
                match.groups()
                for _, kind, text in events
                if kind == "line"
                and (match := re.fullmatch(r"Page (\d+) of (\d+)", text))
            ]
            require(
                numbers == [(str(index), str(len(pages) - 1))],
                "cas_page_number",
            )
            printed.append(events)
        for events in printed:
            for kind, content in _below_banner(events):
                if finished:
                    break
                if not started:
                    # The pages before the first section only repeat totals.
                    if kind == "table" or content not in _SECTIONS:
                        continue
                    started = True
                if kind == "table":
                    sections.table(content)
                elif content == _NOTES:
                    finished = True
                elif not sections.line(content):
                    require(sections.allows(content), "cas_unknown_text")
        require(started and finished, "cas_missing_section")
