"""Read the exported cells of one Vested account email."""

import re
from datetime import datetime, timedelta
from decimal import Decimal

from book_keeper.investments.records import UsTransaction
from book_keeper.statement_readers.exceptions import StatementValidationError

_ORDER = ["Name", "Symbol", "Quantity", "Amount", "Price", "Date"]
_HEADERS = {
    "buy": _ORDER,
    "sell": _ORDER,
    "recurring": ["Name", "Quantity", "Amount", "Price", "Date"],
    "dividend": ["Name", "Symbol", "Amount", "Per Share", "Date"],
    "deposit": ["Amount"],
}
_CENT = Decimal("0.01")


def _require(condition):
    if not condition:
        raise StatementValidationError("Invalid Vested email")


def _money(text):
    _require(
        re.fullmatch(
            r"\$(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]+)?", text
        )
    )
    value = Decimal(text[1:].replace(",", ""))
    _require(value > 0)
    return value


def _units(text):
    _require(re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", text))
    value = Decimal(text)
    _require(value > 0)
    return value


def _transaction(family, received, cells):
    _require(
        isinstance(cells, list)
        and len(cells) == len(_HEADERS[family])
        and all(
            isinstance(v, str) and v.strip() and "\x00" not in v for v in cells
        )
    )
    row = dict(zip(_HEADERS[family], cells, strict=True))
    # Only a deposit email leaves out the date.
    day, executed = received.date(), None
    if family == "dividend":
        day = datetime.strptime(row["Date"], "%d/%m/%Y").date()
        _require(
            timedelta(days=-1) <= received.date() - day <= timedelta(days=10)
        )
    elif family != "deposit":
        _require(row["Date"].endswith(" IST"))
        printed = row["Date"].removesuffix(" IST").replace(",", "")
        executed = datetime.strptime(
            printed + " +0530", "%I:%M %p %d/%m/%Y %z"
        )
        day = executed.date()
        _require(
            timedelta(minutes=-5) <= received - executed <= timedelta(days=3)
        )
    symbol = row.get("Symbol")
    _require(symbol is None or re.fullmatch(r"[A-Z][A-Z0-9.]*", symbol))
    price = row.get("Price") or row.get("Per Share")
    result = UsTransaction(
        kind="buy" if family == "recurring" else family,
        transaction_date=day,
        executed_at=executed,
        symbol=symbol,
        name=row.get("Name"),
        units=_units(row["Quantity"]) if "Quantity" in row else None,
        price=_money(price) if price else None,
        amount=_money(row["Amount"]),
        currency="USD",
        raw_cells=tuple(cells),
    )
    if result.units is not None:
        # The price is rounded to cents, and the amount can include a small
        # fee. A rounded number of units does not pass.
        rounding = _CENT * 2 + result.units * _CENT / 2
        fee = result.amount * _CENT / 2
        difference = abs(result.amount - result.units * result.price)
        _require(difference <= rounding + fee)
    return result


def read_transactions(family, headers, rows, received):
    """Check every printed row of one email."""
    _require(family in _HEADERS and headers == _HEADERS[family])
    _require(
        isinstance(rows, list)
        and rows
        and (family == "recurring" or len(rows) == 1)
    )
    return tuple(_transaction(family, received, cells) for cells in rows)
