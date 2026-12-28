"""Read the two contract note layouts that Zerodha used in 2024.

Until July the executions are printed first, with a subtotal for each security
or contract. From August they are in Annexure A, and a summary checks them.
Both layouts can hold equity and derivatives, and brokerage is charged as one
amount for each segment.
"""

from decimal import Decimal

from book_keeper.investments.records import Charge
from book_keeper.statement_readers.readers.investment_pdf import (
    clean,
    number,
    printed_date,
    require,
    single,
)
from book_keeper.statement_readers.readers.zerodha_contract_rows import (
    COMPONENTS,
    EXECUTION,
    PAISA,
    check_headers,
    check_summary,
    is_rounding,
    optional,
    read_fill,
)

_SEGMENTS = ["", "equity", "futures and options"]
_FILLS = (*EXECUTION[:8], "gross rate", *EXECUTION[8:])
_CONTRACTS = (
    "contract description",
    "buy(b)/sell(s)",
    "quantity",
    "wap (weighted average price) per unit",
    "brokerage per unit",
    "wap per unit after brokerage",
    "closing rate per unit",
    "net total (before levies)",
    "remarks",
)


def _plain(cell):
    """Lower the case and drop the footnote number before a heading."""
    text = clean(cell).lower().replace("&", "and")
    return text.lstrip("0123456789\u00b9\u00b2\u00b3")


def _is_fills(table):
    return len(table[0]) == 14 and _plain(table[0][0]) == "order no."


def is_2024_layout(tables):
    """These layouts print a gross rate, which the current one does not."""
    return any(_is_fills(table) for page in tables for table in page)


def _kind(table):
    first, width = _plain(table[0][0]), len(table[0])
    if _is_fills(table):
        return "fills"
    if width == 14 and first.startswith("security description"):
        return "securities"
    if width == 14 and (first == "" or clean(table[0][0]).isdigit()):
        return "more fills"
    if width == 9 and first == "contract description":
        return "contracts"
    if width == 5 and first == "contract note no:":
        return "identity"
    if width == 4 and len(table) == 12:
        return "charges"
    if width == 3 and len(table) == 3:
        return "settlement"
    if width == 3 and len(table) == 2:
        return "codes"
    if [len(r) for r in table] in ([1, 1], [2] * 5):
        return "other"
    require(False, "note_tables")


def _sort(tables):
    found, previous = {}, None
    for page in tables:
        for index, table in enumerate(page):
            kind = _kind(table)
            if kind == "more fills":
                # A table cut by a page break goes on without a heading.
                require(index == 0 and previous == "fills", "note_tables")
                found["fills"][-1] += table
                continue
            found.setdefault(kind, []).append(list(table))
            previous = kind
    for kind, items in found.items():
        require(len(items) == 1 or kind in ("fills", "other"), "note_tables")
    require({"codes", "charges", "fills"} <= found.keys(), "note_tables")
    return found


def _settlement(numbers, dates, form, day):
    """Return the one settlement printed for the two exchanges, if any."""
    printed = {
        (clean(n), clean(d))
        for n, d in zip(numbers, dates, strict=True)
        if clean(n) or clean(d)
    }
    if not printed:
        return None, None
    require(len(printed) == 1, "note_identity_values")
    ((number_, text),) = printed
    settle = printed_date(text, form)
    require(number_.isdigit() and settle >= day, "note_dates")
    return number_, settle


def _early_identity(table, text):
    require(
        all(len(r) == 3 for r in table)
        and [_plain(r[0]) for r in table]
        == ["", "settlement no:", "settlement date:"]
        and [clean(c).upper()[:4] for c in table[0][1:]] == ["NSE-", "BSE-"],
        "note_identity_labels",
    )
    note = single(r"\bContract Note No: *(\S+)", text)
    day = printed_date(
        single(r"\bTrade Date: *([0-9]{2}/[0-9]{2}/[0-9]{4})(?=\s|$)", text),
        "%d/%m/%Y",
    )
    return note, day, *_settlement(table[1][1:], table[2][1:], "%Y-%m-%d", day)


def _late_identity(table):
    require(
        len(table) == 5
        and all(len(r) == 5 for r in table)
        and _plain(table[1][0]).startswith("invoice reference number")
        and _plain(table[2][0]) == "trade date:"
        and _plain(table[2][2]) == "settlement no:"
        and _plain(table[3][2]) == "settlement date:"
        and [clean(c).upper()[:4] for c in table[0][3:]] == ["NSE-", "BSE-"],
        "note_identity_labels",
    )
    note = clean(table[0][1])
    require(note and note == clean(table[1][1]), "note_identity_values")
    day = printed_date(clean(table[2][1]), "%d/%m/%Y")
    return note, day, *_settlement(table[2][3:], table[3][3:], "%d/%m/%Y", day)


def _fills(table, day, settle):
    """Return the fills of one table, and whether it prints its own totals."""
    check_headers([_plain(c) for c in table[0]], [_plain(c) for c in _FILLS])
    fills, group, totals = [], [], 0
    for index, raw in enumerate(table[1:], 1):
        require(len(raw) == 14, "note_execution")
        row = list(map(clean, raw))
        if row[0]:
            require(number(row[8]) == number(row[10]), "note_gross_rate")
            group.append(
                read_fill(
                    [c or "" for c in raw], row[:8] + row[9:], day, settle
                )
            )
            continue
        label = [c for c in row if c]
        if label[0].lower() == "sub total":
            names = {(t.isin, t.contract) for t in group}
            bought = sum(
                t.quantity if t.side == "B" else -t.quantity for t in group
            )
            require(
                len(label) == 3
                and len(names) == 1
                and number(label[1]) == bought
                and number(label[2]) == sum(t.net_value for t in group),
                "note_subtotal",
            )
            fills += group
            group, totals = [], totals + 1
        else:
            require(
                label[0].lower() == "net total"
                and len(label) == 2
                and index == len(table) - 1
                and totals
                and not group
                and number(label[1]) == sum(t.net_value for t in fills),
                "note_net_total",
            )
            return fills, True
    require(group and not totals, "note_net_total")
    return group, False


def _check_contracts(table, trades):
    """Compare the summary, and count the sales printed as negative."""
    check_headers(
        [_plain(c) for c in table[0]], [_plain(c) for c in _CONTRACTS]
    )
    seen, reversals = set(), 0
    for raw in table[1:]:
        row = list(map(clean, raw))
        name, _, exchange = row[0].rpartition(" - ")
        key = (name, exchange, row[1])
        fills = [t for t in trades if (t.contract, t.exchange, t.side) == key]
        require(fills and key not in seen, "note_contract_summary")
        seen.add(key)
        quantity, average, after = (number(row[i]) for i in (2, 3, 5))
        total, printed = sum(t.net_value for t in fills), number(row[7])
        # Early August notes print a sale with a minus sign. The charges
        # still confirm the direction.
        reversed_sign = row[1] == "S" and printed == -total
        reversals += reversed_sign
        require(
            quantity == sum(t.quantity for t in fills)
            and (printed == total or reversed_sign)
            and not row[6]
            and not optional(row[4])
            and average == after,
            "note_contract_summary",
        )
        require(
            abs(average - abs(total) / quantity) <= Decimal("0.005"),
            "note_wap",
        )
    require(
        seen
        == {(t.contract, t.exchange, t.side) for t in trades if t.contract},
        "note_fill_coverage",
    )
    return reversals


def _charges(table, trades):
    require(
        all(len(r) == 4 for r in table)
        and [_plain(c) for c in table[0][:3]] == _SEGMENTS
        and _plain(table[0][3]) == "net total",
        "note_segments",
    )
    check_headers(
        [r[0] for r in table[1:]],
        ("pay in/pay", *COMPONENTS, "net amount receivable"),
    )
    require("brokerage" in _plain(table[2][0]), "note_brokerage")
    cells = [[optional(c) for c in row[1:]] for row in table[1:]]
    for equity, derivatives, total in cells:
        # Each column is rounded on its own.
        parts = (equity or 0) + (derivatives or 0)
        require(is_rounding((total or 0) - parts), "note_segment_totals")
    charges, differences = [], []
    for column, segment in enumerate(table[0][1:3]):
        obligation, *fees, net = [row[column] for row in cells]
        fills = [t for t in trades if (t.contract is not None) == bool(column)]
        require(
            (obligation or 0) == sum(t.net_value for t in fills),
            "note_obligation",
        )
        require(
            all(fee is None or fee <= 0 for fee in fees),
            "note_charge_direction",
        )
        require(fills or not any(fees), "note_obligation")
        difference = (net or 0) - (obligation or 0) - sum(f or 0 for f in fees)
        require(is_rounding(difference), "note_net")
        differences.append(difference)
        charges += [
            Charge(
                clean(row[0]),
                "segment",
                clean(segment),
                fee,
                tuple(c or "" for c in row),
            )
            for row, fee in zip(table[2:-1], fees, strict=True)
            if fills and fee is not None
        ]
    require(charges, "note_obligation")
    return tuple(charges), differences


def read_2024_note(pages, tables, account):
    found = _sort(tables)
    codes = found["codes"][0]
    require(
        [_plain(c) for c in codes[0]] == _SEGMENTS
        and _plain(codes[1][0]).startswith("*trading/back office code")
        and {clean(c) for c in codes[1][1:]} - {""} == {account},
        "note_account",
    )
    early = "settlement" in found
    summaries = found.keys() & {"securities", "contracts"}
    require(
        early != ("identity" in found) and early != bool(summaries),
        "note_tables",
    )
    if early:
        identity = _early_identity(
            found["settlement"][0], pages[0].extract_text()
        )
    else:
        identity = _late_identity(found["identity"][0])
    note, day, settlement, settle = identity
    trades = []
    for table in found["fills"]:
        fills, totals = _fills(table, day, settle)
        require(totals == early, "note_net_total")
        trades += fills
    equity = [t for t in trades if t.isin]
    reversals = 0
    if not early:
        require(
            bool(equity) == ("securities" in found)
            and (len(equity) < len(trades)) == ("contracts" in found),
            "note_fill_coverage",
        )
        if equity:
            check_summary(found["securities"][0], equity, places=2)
        if "contracts" in found:
            reversals = _check_contracts(found["contracts"][0], trades)
    charges, differences = _charges(found["charges"][0], trades)
    details = {
        "settlement_number": settlement,
        "summary": [
            row
            for kind, start in (("securities", 2), ("contracts", 1))
            for row in found.get(kind, [[]])[0][start:]
        ],
        "charge_table": found["charges"][0],
        "segment_differences": list(map(str, differences)),
        "reversed_summary_signs": reversals,
    }
    return (
        note,
        day,
        tuple(trades),
        charges,
        max(differences, key=abs),
        details,
    )
