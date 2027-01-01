"""Exact investment evidence. Positions are assigned separately per collection."""

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal


@dataclass(frozen=True, repr=False)
class Trade:
    """One execution, in a security or in a derivative.

    A derivative has a ``contract`` instead of an ``isin``, and no settlement
    date. ``brokerage`` is None if the note charges it as one amount.
    """

    trade_date: date
    settlement_date: date | None
    isin: str | None
    contract: str | None
    side: str
    exchange: str
    order_number: str
    order_time: str
    trade_number: str
    trade_time: str
    quantity: Decimal
    rate: Decimal
    brokerage: Decimal | None
    net_value: Decimal
    raw_cells: tuple[str, ...]


@dataclass(frozen=True, repr=False)
class Charge:
    component: str
    scope: str
    segment: str
    amount: Decimal
    raw_cells: tuple[str, ...]


@dataclass(frozen=True, repr=False, kw_only=True)
class Asset:
    """Units held or moved. A field that was not printed stays None.

    ``kind`` is one of these:

    * ``holding`` and ``fund_holding``: units at the end of the period.
    * ``movement``: units that entered or left a depository account.
    * ``pledge``: units pledged or released, which stay in the account.
    * ``fund_movement``: a purchase or redemption in a fund folio.

    ``account`` is the depository account, or the folio of a fund.
    ``price`` is the printed market price, face value or NAV.
    """

    kind: str
    account: str
    isin: str
    security: str
    as_of: date
    units: Decimal | None = None
    price: Decimal | None = None
    valuation: Decimal | None = None
    opening: Decimal | None = None
    credit: Decimal | None = None
    debit: Decimal | None = None
    closing: Decimal | None = None
    reason: str | None = None
    raw_cells: tuple[str, ...]


@dataclass(frozen=True, repr=False, kw_only=True)
class PensionEntry:
    """One printed row of a pension statement, for one scheme if it has one.

    ``kind`` is one of these:

    * ``receipt``: a contribution, before it is split between schemes.
    * ``allotment``: the units that one scheme gave for a receipt.
    * ``charge``: units that one scheme sold for a fee, with negative values.
    * ``switch_out``, ``switch_in``: paired scheme transfers at their own NAVs.
    * ``holding``: the units and value of one scheme on the last day.

    ``scheme`` is the asset class letter. The printed name can change.
    ``frequency`` is ``monthly``, ``annual`` or ``ytd``. Periods can overlap.
    """

    kind: str
    frequency: str
    tier: int
    as_of: date
    amount: Decimal
    scheme: str | None = None
    scheme_name: str | None = None
    description: str | None = None
    employee_amount: Decimal | None = None
    employer_amount: Decimal | None = None
    nav: Decimal | None = None
    units: Decimal | None = None
    raw_cells: tuple[str, ...]


@dataclass(frozen=True, repr=False, kw_only=True)
class SalaryEntry:
    """One printed line of a salary slip.

    ``kind`` is ``earning``, ``deduction`` or ``employer``, for what the
    employer pays apart from the earnings. ``category`` is None when the label
    is not a common one. It is never guessed.
    """

    month: date
    kind: str
    category: str | None
    description: str
    amount: Decimal | None
    year_to_date: Decimal | None
    raw_cells: tuple[str, ...]


@dataclass(frozen=True, repr=False, kw_only=True)
class PassbookEntry:
    """One printed movement of a provident fund passbook.

    ``kind`` is ``deposit``, ``transfer``, ``withdrawal`` or ``interest``. The
    amounts are never negative: the kind gives the direction. Only a deposit
    has a wage month. ``pension`` goes to the pension scheme and is not part
    of the balance.
    """

    kind: str
    wage_month: date | None
    credited_on: date
    description: str
    employee: Decimal
    employer: Decimal
    pension: Decimal


@dataclass(frozen=True, repr=False, kw_only=True)
class UsTransaction:
    """One movement in the US investment account.

    ``kind`` is ``buy``, ``sell``, ``dividend`` or ``deposit``. The amount is
    always positive. ``price`` is for one unit, and for a dividend it is what
    each unit paid. A recurring order prints no symbol.
    """

    kind: str
    transaction_date: date
    executed_at: datetime | None
    symbol: str | None
    name: str | None
    units: Decimal | None
    price: Decimal | None
    amount: Decimal
    currency: str
    raw_cells: tuple[str, ...]
