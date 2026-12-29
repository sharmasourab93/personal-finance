"""Read the clear and pending tables of a weekly funds ledger.

The current layout prints 12 columns on one page. The layout used until June
2026 prints 17 columns, on one or more pages.
"""

import re
from dataclasses import replace
from datetime import date
from decimal import Decimal

from book_keeper.investments.funds import ROUNDING, FundsLedgerBuilder
from book_keeper.statement_readers.exceptions import StatementValidationError
from book_keeper.statement_readers.models.statement_context import (
    StatementContext,
)
from book_keeper.statement_readers.models.statement_result import (
    StatementResult,
)
from book_keeper.statement_readers.readers.zerodha_funds_grid import (
    read_tables,
)

_TITLE = "statement of accounts of funds for the period from"
_CLEAR = "statement of account reflecting clear balance as on the last date of statement:"
_PENDING = "pending obligations/uncleared cheques as on"
# A week without movements names no broker, so its form identifies it: a Zerodha
# client code, both headings, and one row of blanks in each table.
_EMPTY_WEEK = re.compile(
    r"\bucc: ?[a-z]{2,3}[0-9]{3,6}\b.*"
    + re.escape(_CLEAR)
    + r".* (?:na ){11}-?[0-9]+\.[0-9]{2} "
    + re.escape(_PENDING)
    + r".* (?:na ){11}na\b"
)
_DATE = r"[0-9]{4}-[0-9]{2}-[0-9]{2}"
_COLUMNS = (
    "transaction date",
    "settlement date",
    "clearing corporation/clearing member",
    "segment type",
    "settlement no",
    "bill/chq no.",
    "transaction type",
    "particulars/narration",
    "voucher no.",
    "debit (rs)",
    "credit (rs.)",
    "balance (rs.)",
)
_FIELDS = (
    "transaction_date",
    "settlement_date",
    "clearing_member",
    "segment_type",
    "settlement_no",
    "bill_chq_no",
    "transaction_type",
    "narration",
    "voucher_no",
    "debit",
    "credit",
    "balance",
)


def _text(context: StatementContext) -> str:
    pages = context.pdf_document.pdf.pages
    if not pages:
        return ""
    return _lines(pages[0])


def _lines(page) -> str:
    raw = page.extract_text(x_tolerance=1, y_tolerance=3) or ""
    return "\n".join(" ".join(line.split()) for line in raw.splitlines())


def _one(pattern: str, text: str) -> str:
    matches = re.findall(pattern, text, re.I | re.ASCII)
    if len(matches) != 1:
        raise StatementValidationError("funds_header")
    return matches[0]


def _date(value: str) -> date:
    if re.fullmatch(_DATE, value):
        try:
            return date.fromisoformat(value)
        except ValueError:
            pass
    raise StatementValidationError("funds_date")


def _amount(value: str) -> Decimal:
    if not re.fullmatch(r"-?[0-9]{1,18}\.[0-9]{2}", value):
        raise StatementValidationError("funds_amount")
    return Decimal(value)


def _exact_amount(value: str) -> Decimal:
    """Read an amount of the older layout, which prints up to six decimals."""
    if not re.fullmatch(r"-?[0-9]{1,18}(?:\.[0-9]{1,6})?", value):
        raise StatementValidationError("funds_amount")
    return Decimal(value)


def _rows(table):
    if not table or len(table) < 2:
        raise StatementValidationError("funds_missing_rows")
    for row in table:
        if (
            not row
            or len(row) != 12
            or any(not isinstance(c, str) for c in row)
        ):
            raise StatementValidationError("funds_row_shape")
    if tuple(" ".join(c.lower().split()) for c in table[0]) != _COLUMNS:
        raise StatementValidationError("funds_columns")
    return [[c.strip() for c in row] for row in table[1:]]


def _movement(row, period, amount=_amount):
    day = _date(row[0])
    if not period[0] <= day <= period[1]:
        raise StatementValidationError("funds_period")
    if row[1]:
        _date(row[1])
    if not all(row[i] for i in (2, 3, 5, 6, 7, 8)):
        raise StatementValidationError("funds_missing_field")
    debit, credit = map(amount, row[9:11])
    if min(debit, credit) != 0 or max(debit, credit) <= 0:
        raise StatementValidationError("funds_direction")
    return day, debit, credit


def _reported(row):
    return {
        key: value or None for key, value in zip(_FIELDS, row, strict=True)
    }


class ZerodhaFundsReader:
    """Only the clear table contributes posted cash movements."""

    reader_key = "zerodha_broker_ledger"

    def can_read(self, context: StatementContext) -> bool:
        text = " ".join(_text(context).lower().split())
        return _TITLE in text and (
            "zerodha broking" in text or _EMPTY_WEEK.search(text) is not None
        )

    def read(self, context: StatementContext) -> StatementResult:
        pages = context.pdf_document.pdf.pages
        if not self.can_read(context):
            raise StatementValidationError("funds_layout")
        text = _text(context)
        older = re.search(r"\bLedger Code:", text, re.I) is not None
        if older:
            text = "\n".join(map(_lines, pages))
        elif len(pages) != 1:
            raise StatementValidationError("funds_layout")
        label = "Ledger Code" if older else "UCC"
        if any(
            len(re.findall(pattern, text, re.I)) != 1
            for pattern in (rf"\b{label}:", r"\bFrom Date:", r"\bTo Date:")
        ):
            raise StatementValidationError("funds_header")
        account = _one(rf"\b{label}: *([a-z0-9]+)(?=\s|$)", text)
        start = _one(rf"\bFrom Date:\s*({_DATE})(?=\s|$)", text)
        end = _one(rf"\bTo Date:\s*({_DATE})(?=\s|$)", text)
        period = (_date(start), _date(end))
        # The older layout adds the days of the week in brackets.
        stop = " (" if older else ":"
        headings = (
            f"{_TITLE} {start} to {end}{stop}",
            _CLEAR,
            f"{_PENDING} {end}{stop}",
        )
        lower = " ".join(text.lower().split())
        if any(
            lower.count(h) != 1 for h in (_TITLE, _CLEAR, _PENDING)
        ) or not (
            0
            <= lower.find(headings[0])
            < lower.find(headings[1])
            < lower.find(headings[2])
        ):
            raise StatementValidationError("funds_sections")
        if older:
            amount = _exact_amount
            cash, pending = read_tables(pages, account)
        else:
            amount = _amount
            tables = pages[0].extract_tables()
            if not tables or len(tables) != 2:
                raise StatementValidationError("funds_tables")
            cash, pending = map(_rows, tables)
        builder = FundsLedgerBuilder(
            context, self.reader_key, "Zerodha", account, period
        )
        if len(cash) == 1 and cash[0][:11] == ["NA"] * 11:
            balance = amount(cash[0][-1])
            builder.opening(balance)
        else:
            for index, row in enumerate(cash):
                day, debit, credit = _movement(row, period, amount)
                balance = amount(row[-1])
                if index == 0:
                    # Anchor the shared accumulator only. This is never reported
                    # as an opening balance or an independent validation.
                    builder.opening(balance + debit - credit)
                elif older:
                    builder.accept_rounded(debit, credit, balance)
                builder.add(
                    day,
                    row[7],
                    debit,
                    credit,
                    balance,
                    1,
                    row[8],
                    raw_fields=_reported(row),
                )

        evidence = []
        if pending != [["NA"] * 12]:
            owed = Decimal(0)
            for row in pending:
                _, debit, credit = _movement(row, period, amount)
                if older:
                    # This layout adds up the pending rows, starting at zero.
                    printed = amount(row[-1])
                    if abs(owed - debit + credit - printed) > ROUNDING:
                        raise StatementValidationError("funds_pending_balance")
                    owed = printed
                elif row[-1] != "NA":
                    raise StatementValidationError("funds_pending_balance")
                evidence.append(_reported(row))

        result = builder.finish(balance)
        metadata = dict(result.metadata)
        del metadata["opening_balance"]
        metadata.update(
            pending_rows=evidence,
            running_balances_validated=max(len(result.transactions) - 1, 0),
            opening_check="NOT_CHECKED",
            closing_check="NOT_CHECKED",
            totals_check="NOT_CHECKED",
        )
        return replace(result, metadata=metadata)
