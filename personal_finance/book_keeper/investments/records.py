"""Exact investment evidence. Positions are assigned separately per collection."""

from dataclasses import dataclass
from datetime import date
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
