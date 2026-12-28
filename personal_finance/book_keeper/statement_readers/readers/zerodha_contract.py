"""Zerodha contract notes. Only the rows of Annexure A are executions."""

import re
from decimal import localcontext

from book_keeper.investments.records import Charge
from book_keeper.statement_readers.models.statement_result import (
    StatementResult,
)
from book_keeper.statement_readers.readers.investment_pdf import (
    clean,
    number,
    printed_date,
    require,
    single,
)
from book_keeper.statement_readers.readers.zerodha_contract_2024 import (
    is_2024_layout,
    read_2024_note,
)
from book_keeper.statement_readers.readers.zerodha_contract_rows import (
    COMPONENTS,
    EXECUTION,
    check_headers,
    check_summary,
    is_rounding,
    read_fill,
)
from book_keeper.statement_readers.utils.document_identity import document_key


def _identity(table):
    require(
        len(table) == 5 and all(len(r) == 5 for r in table), "note_identity"
    )
    require(
        clean(table[0][0]).lower() == "contract note no:"
        and clean(table[1][0]).lower().startswith("invoice reference number")
        and clean(table[2][0]).lower() == "trade date:"
        and clean(table[2][2]).lower() == "settlement no:"
        and clean(table[3][2]).lower() == "settlement date:",
        "note_identity_labels",
    )
    note = clean(table[0][1])
    require(
        note
        and note == table[1][1]
        and clean(table[2][3]).isdigit()
        and not table[2][4]
        and not table[3][4],
        "note_identity_values",
    )
    day, settle = (
        printed_date(clean(v), "%d/%m/%Y") for v in (table[2][1], table[3][3])
    )
    require(settle >= day, "note_dates")
    return note, day, settle


def _trades(table, day, settle):
    require(len(table) > 1, "note_no_fills")
    check_headers(table[0], EXECUTION)
    result = []
    for raw in table[1:]:
        require(
            len(raw) == 13 and all(isinstance(c, str) for c in raw),
            "note_execution",
        )
        fill = read_fill(raw, list(map(clean, raw)), day, settle)
        # Only equity with a printed brokerage of zero is known here.
        require(
            fill.isin is not None and fill.brokerage == 0,
            "note_execution_fields",
        )
        result.append(fill)
    return tuple(result)


def _charges(table, segments, trades):
    require(
        len(table) == 12 and all(len(r) == 4 for r in table), "note_charges"
    )
    require(
        table[0][1:3] == segments
        and segments[0].lower().endswith("-cash")
        and segments[1].lower().endswith("-f&o")
        and clean(table[0][3]).lower() == "net total",
        "note_segments",
    )
    check_headers(
        [r[0] for r in table[1:]],
        ("pay in/pay", *COMPONENTS, "net amount receivable"),
    )
    require("brokerage" in table[2][0].lower(), "note_brokerage")
    charges = []
    for i, row in enumerate(table[1:], 1):
        cash, other, total = (number(x) if clean(x) else None for x in row[1:])
        require(
            cash == total and (other == 0 if i in (1, 11) else other is None),
            "note_segment_totals",
        )
        if 1 < i < 11 and cash is not None:
            require(cash <= 0, "note_charge_direction")
            charges.append(
                Charge(clean(row[0]), "segment", segments[0], cash, tuple(row))
            )
    obligation = number(table[1][1])
    require(
        charges and obligation == sum(t.net_value for t in trades),
        "note_obligation",
    )
    difference = (
        number(table[-1][1]) - obligation - sum(c.amount for c in charges)
    )
    # Keep the difference. Never add a balancing component.
    require(is_rounding(difference), "note_net")
    return tuple(charges), difference


def _read_note(pages, tables, account):
    require(len(pages) == 5, "note_layout")
    require(
        re.search(
            r"\bAnnexure A\s+Equity\b",
            clean(pages[-1].extract_text()),
            re.I,
        ),
        "note_annexure",
    )
    require(list(map(len, tables)) == [2, 1, 1, 1, 1], "note_tables")
    require(
        [len(r) for r in tables[0][0]] == [1, 1]
        and [len(r) for r in tables[3][0]] == [2] * 5,
        "note_auxiliary",
    )
    identity, summary, fees, _, annexure = [ts[-1] for ts in tables]
    note, day, settle = _identity(identity)
    trades = _trades(annexure, day, settle)
    check_summary(summary, trades)
    charges, difference = _charges(fees, identity[0][3:], trades)
    details = {
        "settlement_number": identity[2][3],
        "summary": summary[2:],
        "charge_table": fees,
    }
    return note, day, trades, charges, difference, details


class ZerodhaContractReader:
    reader_key = "zerodha_contract_note"

    def can_read(self, context):
        pages = context.pdf_document.pdf.pages
        text = clean(pages[0].extract_text()).lower() if pages else ""
        return (
            "zerodha broking" in text
            and "contract note" in text
            and "tax invoice" in text
        )

    def read(self, context):
        pages = context.pdf_document.pdf.pages
        require(self.can_read(context), "note_layout")
        account = single(
            r"\bUCC: *([A-Z0-9]+)(?=\s|$)", pages[0].extract_text()
        )
        tables = [page.extract_tables() for page in pages]
        with localcontext() as ctx:
            ctx.prec = 64
            read = read_2024_note if is_2024_layout(tables) else _read_note
            note, day, trades, charges, difference, details = read(
                pages, tables, account
            )
        metadata = {
            "statement_period": [day.isoformat()] * 2,
            "note_number": note,
            **details,
            "net_difference": str(difference),
            "reported_check": (
                "ROUNDING_DIFFERENCE" if difference else "MATCHED"
            ),
        }
        return StatementResult(
            self.reader_key,
            "Zerodha",
            "contract_note",
            context.statement_input.source_uri,
            account,
            [],
            metadata,
            document_key=document_key(self.reader_key, account, note),
            trades=trades,
            charges=charges,
        )
