"""Read the page that lists every account with its count and value."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal
from typing import TYPE_CHECKING, NamedTuple

from book_keeper.statement_readers.readers.cdsl_cas.layout import has_columns
from book_keeper.statement_readers.readers.investment_pdf import (
    clean,
    number,
    require,
    single,
)

if TYPE_CHECKING:
    from pdfplumber.page import Page

_COLUMNS = (
    "account type",
    "account details",
    "no. of isins/ schemes",
    "value in",
)
_DEMAT_ACCOUNTS = {
    "CDSL Demat Account": "CDSL",
    "NSDL Demat Account": "NSDL",
}


class AccountSummary(NamedTuple):
    depository: str
    holdings: int
    value: Decimal


class FundSummary(NamedTuple):
    folios: int
    holdings: int
    value: Decimal


@dataclass
class Summary:
    """The printed totals that every section must agree with."""

    holder: str
    accounts: dict[str, AccountSummary] = field(default_factory=dict)
    funds: FundSummary | None = None
    total: Decimal = Decimal(0)


def read_summary(page: Page) -> Summary:
    """Read the printed count and value of every account."""
    tables = page.extract_tables()
    require(len(tables) == 1 and len(tables[0]) > 4, "cas_summary")
    rows = tables[0]
    require(
        all(len(row) == 4 for row in rows)
        and has_columns(rows[1], _COLUMNS)
        and not any(map(clean, rows[2])),
        "cas_summary_columns",
    )
    # Joint holders and a second group of accounts have not been seen.
    holder = single(
        r"In the single name of (.+?) ?\( ?PAN ?:[^()]*\)$", clean(rows[0][0])
    )
    summary = Summary(holder)
    for row in rows[3:-2]:
        _read_account(summary, row)
    _read_total(summary, *rows[-2:])
    return summary


def _read_account(summary: Summary, row: list[str | None]) -> None:
    kind, details, count, value = map(clean, row)
    require(re.fullmatch("[0-9]+", count), "cas_summary_count")
    if kind == "Mutual Fund Folios":
        folios = single(r"^([0-9]+) Folios?$", details)
        require(summary.funds is None, "cas_summary_folios")
        summary.funds = FundSummary(int(folios), int(count), number(value))
        return
    require(kind in _DEMAT_ACCOUNTS, "cas_summary_account")
    dp, client = single(
        r"DP Id: ?((?:IN)?[0-9]+) Client Id ?: ?([0-9]+)$", details
    )
    require(dp + client not in summary.accounts, "cas_summary_repeat")
    summary.accounts[dp + client] = AccountSummary(
        _DEMAT_ACCOUNTS[kind], int(count), number(value)
    )


def _read_total(
    summary: Summary, total: list[str | None], grand: list[str | None]
) -> None:
    require(
        clean(total[2]) == "Total" and clean(grand[2]) == "Grand Total",
        "cas_summary_total",
    )
    summary.total = number(grand[3])
    values = [account.value for account in summary.accounts.values()]
    if summary.funds:
        values.append(summary.funds.value)
    require(
        number(total[3]) == summary.total == sum(values, Decimal(0)),
        "cas_summary_total",
    )
