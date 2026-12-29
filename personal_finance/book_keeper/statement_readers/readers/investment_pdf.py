"""Strict primitives for printed investment tables. Preserve decimal scale."""

import re
from datetime import datetime
from decimal import Decimal

from book_keeper.statement_readers.exceptions import StatementValidationError


def require(condition, code):
    if not condition:
        raise StatementValidationError(code)


def clean(value):
    return " ".join((value or "").split())


def single(pattern, text):
    matches = re.findall(pattern, text, re.I | re.ASCII)
    require(len(matches) == 1, "investment_header")
    return matches[0]


def printed_date(value, fmt):
    try:
        return datetime.strptime(value, fmt).date()
    except ValueError:
        raise StatementValidationError("investment_date") from None


def number(value):
    raw = clean(value).replace("\u2212", "-")
    if raw.startswith("(") and raw.endswith(")"):
        raw = "-" + raw[1:-1]
    require(
        re.fullmatch(
            r"-?(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+|[0-9]{1,2}(?:,[0-9]{2})+,[0-9]{3})(?:\.[0-9]+)?",
            raw,
        ),
        "investment_number",
    )
    result = Decimal(raw.replace(",", ""))
    require(len(result.as_tuple().digits) <= 24, "investment_precision")
    return result


def isin(value):
    code = "".join(value.split())
    require(re.fullmatch(r"IN[A-Z0-9]{9}[0-9]", code), "investment_isin")
    return code
