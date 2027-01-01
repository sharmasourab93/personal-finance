"""Follow the sections of the statement and refuse anything unexpected."""

import re

from book_keeper.statement_readers.readers.cdsl_cas.demat import (
    HOLDINGS,
    DematAccount,
)
from book_keeper.statement_readers.readers.cdsl_cas.funds import (
    FUND_HOLDINGS,
    FUND_ROW,
    FundSection,
)
from book_keeper.statement_readers.readers.cdsl_cas.layout import (
    COMMISSION,
    DATE,
    DATE_FORMAT,
    LEGEND,
    Period,
    Row,
    has_columns,
    joined,
    label,
    raw_cells,
    undouble,
)
from book_keeper.statement_readers.readers.cdsl_cas.summary import Summary
from book_keeper.statement_readers.readers.investment_pdf import (
    clean,
    isin,
    printed_date,
    require,
)

# The kinds of section. A demat section is named after its depository.
_DEPOSITORIES = ("CDSL", "NSDL")
_FUNDS = "FUNDS"
_COMMISSION = "COMMISSION"
_PROSE = "PROSE"
SECTIONS = {
    "DEMAT ACCOUNTS HELD WITH CDSL": "CDSL",
    "DEMAT ACCOUNTS HELD WITH NSDL": "NSDL",
    "MUTUAL FUND UNITS HELD WITH MF/RTA": _FUNDS,
}

_ACCOUNT = re.compile(r"DP Name : .+ (?:BO ID|DPID) : ([A-Z0-9]+)")
_PERIOD = re.compile(
    rf"STATEMENT OF TRANSACTIONS FOR THE PERIOD FROM {DATE} TO {DATE}"
)
_BONDS = re.compile(rf"HOLDING STATEMENT OF BONDS AS ON {DATE}")
_NO_MOVEMENTS = "No Transaction during the period"
_NO_PLEDGES = "No Margin Re-Pledge Transaction during the period"
_NO_HOLDINGS = "Nil Holding"
_QUERIES = "For any queries regarding demat account statement,"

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
_COMMISSION_COLUMNS = ("bo id", "isin", "scheme name", "arn code")


class Sections:
    """Pass each line and table to the account or the funds it belongs to."""

    def __init__(self, summary: Summary, period: Period) -> None:
        self._summary = summary
        self._period = period
        self._section = ""
        self._account: DematAccount | None = None
        self.accounts: list[DematAccount] = []
        self.funds = FundSection(period)
        self.commission: list[tuple[str, ...]] = []

    def line(self, text: str) -> bool:
        """Apply one line. Return False if it is not a known heading."""
        if text in SECTIONS:
            self._close_account()
            self._section = SECTIONS[text]
        elif text.startswith("DP Name :"):
            self._open_account(text)
        elif match := _PERIOD.fullmatch(text):
            self._start_movements(*match.groups())
        elif match := HOLDINGS.fullmatch(text):
            self._current().read_holdings_heading(match)
        elif match := _BONDS.fullmatch(text):
            self._current().start_bonds(match[1])
        elif match := FUND_HOLDINGS.fullmatch(text):
            require(self._section == _FUNDS, "cas_section_order")
            self.funds.start_holdings(match[1])
        elif text == _NO_MOVEMENTS:
            self._movements_owner().no_movements()
        elif text == _NO_HOLDINGS:
            self._current().no_holdings()
        elif text == _NO_PLEDGES:
            self._current().no_pledges()
        elif text.startswith(_QUERIES):
            self._close_account()
            self._section = _PROSE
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
            or text in LEGEND
            # Account details, up to the heading of the transactions.
            or (self._account is not None and not self._account.has_period)
            # The fund house and scheme name above a transaction table.
            or (self._in_fund_movements() and not FUND_ROW.match(text))
            or re.fullmatch(r"Page \d+ of \d+", text) is not None
            or self._section in (_COMMISSION, _PROSE)
            or self.funds.done
        )

    def table(self, rows: list[Row]) -> None:
        """Apply one table after identifying it by its headings."""
        head = rows[0]
        width = len(head)
        if width == 1:
            self._read_single_column(rows)
        elif width == 9 and has_columns(head, _MOVEMENT_COLUMNS):
            self._current().read_movements(rows[1:])
        elif width == 9 and has_columns(head, _CDSL_COLUMNS):
            self._current().read_holdings(rows[1:], "CDSL")
        elif width == 10 and has_columns(head, _NSDL_COLUMNS):
            require(
                len(rows) > 1
                and not any(rows[1][:2])
                and label(rows[1][2]).startswith("b) pledge"),
                "cas_columns",
            )
            self._current().read_holdings(rows[2:], "NSDL")
        elif width == 7 and has_columns(head, _OTHER_COLUMNS):
            self._current().read_other_details(rows[1:])
        elif label(head[1]) == "isin name":
            if commission := self._current().read_bonds(rows):
                self._read_commission(commission)
        elif (
            width == 9
            and self._in_fund_movements()
            and not FUND_HOLDINGS.fullmatch(clean(head[0]))
        ):
            self.funds.read_movements(rows)
        elif width == 7 and (
            clean(head[0]) == COMMISSION or self._section == _COMMISSION
        ):
            self._read_commission(rows)
        elif width in (7, 9, 11, 13) and self._section == _FUNDS:
            self.funds.read_holdings(rows)
        else:
            require(False, "cas_unknown_table")

    def finish(self) -> None:
        """Compare every section with the printed summary."""
        self._close_account()
        expected = self._summary.accounts
        found = {account.key: account for account in self.accounts}
        require(
            len(found) == len(self.accounts)
            and found.keys() == expected.keys(),
            "cas_accounts",
        )
        for key, (depository, holdings, value) in expected.items():
            account = found[key]
            require(account.depository == depository, "cas_accounts")
            require(len(account.holdings) == holdings, "cas_holding_count")
            require(account.value == value, "cas_account_value")
        self.funds.check(self._summary.funds)

    def _current(self) -> DematAccount:
        require(self._account is not None, "cas_no_account")
        return self._account

    def _movements_owner(self) -> DematAccount | FundSection:
        return self.funds if self._section == _FUNDS else self._current()

    def _in_fund_movements(self) -> bool:
        return self._section == _FUNDS and self.funds.holdings is None

    def _open_account(self, text: str) -> None:
        match = _ACCOUNT.fullmatch(text)
        require(match and self._section in _DEPOSITORIES, "cas_account")
        self._close_account()
        # Accept a doubled identifier only if it names a summary account.
        printed = match[1]
        keys = {printed, undouble(printed)} & self._summary.accounts.keys()
        require(len(keys) == 1, "cas_account")
        self._account = DematAccount(keys.pop(), self._section, self._period)

    def _close_account(self) -> None:
        account, self._account = self._account, None
        if account is not None:
            account.check()
            self.accounts.append(account)

    def _start_movements(self, *printed: str) -> None:
        period = Period(*(printed_date(day, DATE_FORMAT) for day in printed))
        require(period == self._period, "cas_period")
        self._movements_owner().start_movements()

    def _read_single_column(self, rows: list[Row]) -> None:
        """Read lines that have a border, so that they look like a table."""
        if self.funds.done:
            return
        if self._section == _FUNDS and any(
            "ISIN :" in clean(row[0]) for row in rows
        ):
            self.funds.read_heading(rows)
            return
        for row in rows:
            text = clean(row[0])
            require(text in LEGEND or self.line(text), "cas_unknown_table")

    def _read_commission(self, rows: list[Row]) -> None:
        """Keep the disclosure as evidence. It is not a charge or a holding."""
        self._close_account()
        self._section = _COMMISSION
        if clean(rows[0][0]) == COMMISSION:
            rows = rows[1:]
        require(
            len(rows) > 2
            and has_columns(rows[0], _COMMISSION_COLUMNS)
            and not any(map(clean, rows[1][:4])),
            "cas_columns",
        )
        for row in rows[2:]:
            require(
                len(row) == 7
                and {joined(row[0]), undouble(joined(row[0]))}
                & self._summary.accounts.keys(),
                "cas_commission",
            )
            isin(joined(row[1]))
            self.commission.append(raw_cells(row))
