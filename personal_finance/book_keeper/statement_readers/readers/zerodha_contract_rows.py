"""Row checks shared by the current and the 2024 contract note layouts."""

import re
from decimal import Decimal

from book_keeper.investments.records import Trade
from book_keeper.statement_readers.readers.investment_pdf import (
    clean,
    isin,
    number,
    require,
)

# Agreement is required to four decimal places. The one exception, decided by
# the maintainer, is a difference of exactly one paisa: Zerodha rounds each
# printed amount separately, so many notes are off by that much.
MAX_DIFFERENCE = Decimal("0.0001")
PAISA = Decimal("0.01")
COMPONENTS = (
    "taxable value of",
    "exchange transaction charges",
    "clearing charges",
    "cgst",
    "sgst",
    "igst",
    "securities transaction tax",
    "sebi turnover fees",
    "stamp duty",
)
EXECUTION = (
    "order no.",
    "order time",
    "trade no.",
    "trade time",
    "security / contract description",
    "buy(b) / sell(s)",
    "exchange",
    "quantity",
    "brokerage",
    "net rate per unit",
    "closing rate per unit",
    "net total (before levies)",
    "remarks",
)
SUMMARY = (
    "quantity",
    "wap (weighted average price)",
    "brokerage per share",
    "wap (across",
    "total buy value after brokerage",
)


def optional(cell):
    """Read a number, or return None if nothing is printed."""
    return number(cell) if clean(cell) else None


def _number_or_zero(cell):
    return number(cell) if clean(cell) else Decimal(0)


def is_rounding(difference):
    """Tell whether a net amount agrees with its parts closely enough."""
    return abs(difference) <= MAX_DIFFERENCE or abs(difference) == PAISA


def check_headers(row, labels):
    require(
        len(row) == len(labels)
        and all(
            clean(c).lower().startswith(label) for c, label in zip(row, labels)
        ),
        "note_columns",
    )


def read_fill(raw, row, day, settle):
    """Check one execution, given as the thirteen current columns.

    ``raw`` holds the cells as printed. The 2024 layout leaves the brokerage of
    a fill empty and charges it as one amount, so it stays None.
    """
    require(
        row[0].isdigit()
        and row[2].isdigit()
        and row[5] in ("B", "S")
        and row[6] in ("NSE", "BSE")
        and not row[10],
        "note_execution_fields",
    )
    for value in (row[1], row[3]):
        require(
            re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d", value),
            "note_time",
        )
    name, sep, code = row[4].rpartition("/")
    if sep:
        require(name and settle, "note_security")
        security, contract = isin(code), None
    else:
        # A future or an option has no ISIN and no settlement date.
        require(
            re.fullmatch(r"[A-Z0-9&-]+(?:CE|PE|FUT)", row[4]), "note_security"
        )
        security, contract, settle = None, row[4], None
    qty, rate, value = (number(row[i]) for i in (7, 9, 11))
    brokerage = optional(row[8])
    sign = 1 if row[5] == "S" else -1
    require(
        qty > 0
        and qty == qty.to_integral_value()
        and rate > 0
        and not brokerage
        and qty * rate * sign == value,
        "note_execution_value",
    )
    return Trade(
        trade_date=day,
        settlement_date=settle,
        isin=security,
        contract=contract,
        side=row[5],
        exchange=row[6],
        order_number=row[0],
        order_time=row[1],
        trade_number=row[2],
        trade_time=row[3],
        quantity=qty,
        rate=rate,
        brokerage=brokerage,
        net_value=value,
        raw_cells=tuple(raw),
    )


def check_summary(table, trades, places=4):
    """Compare the fills with the printed totals of each security.

    The 2024 layout prints averages with two decimals and leaves the brokerage
    of a security empty.
    """
    read = number if places == 4 else _number_or_zero
    half = Decimal(5).scaleb(-places - 1)
    sell = list(SUMMARY[:-1])
    if places == 2:
        sell[1] = "wap (across"

    require(
        len(table) > 2 and all(len(r) == 14 for r in table), "note_summary"
    )
    check_headers(table[0][:1], ("security description",))
    check_headers(
        [table[0][i] for i in (2, 7, 12)],
        ("buy", "sell", "net obligation for isin"),
    )
    check_headers(
        table[1],
        (
            "isin",
            "security name",
            *SUMMARY,
            *sell,
            "total sell value after brokerage",
            "net quantity",
            "net obligation for isin",
        ),
    )
    seen = set()
    for r in table[2:]:
        code = isin(clean(r[0]))
        require(code not in seen and clean(r[1]), "note_security_summary")
        seen.add(code)
        for side, start in (("B", 2), ("S", 7)):
            fills = [x for x in trades if x.isin == code and x.side == side]
            qty, wap, fee, net_rate, total = map(read, r[start : start + 5])
            require(
                qty == sum(x.quantity for x in fills)
                and total == sum(abs(x.net_value) for x in fills),
                "note_summary_values",
            )
            # Compare the average at its printed precision. Never multiply the
            # rounded average back into the cash total.
            average = total / qty if qty else Decimal(0)
            require(
                abs(wap - average) <= half and fee == 0 and net_rate == wap,
                "note_wap",
            )
        require(
            read(r[12]) == read(r[2]) - read(r[7])
            and read(r[13]) == read(r[11]) - read(r[6]),
            "note_summary_net",
        )
    require(seen == {x.isin for x in trades}, "note_fill_coverage")
