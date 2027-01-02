"""Turn the matched text of an alert into exact, plain values."""

from __future__ import annotations

import re
from datetime import datetime
from decimal import Decimal

from email_reader.core.errors import EmailReaderError

_GROUPED_AMOUNT = re.compile(
    r"(?:\d+|\d{1,3}(?:,\d{3})+|\d{1,2}(?:,\d{2})*,\d{3})(?:\.\d{1,2})?"
)


def parse_amount(value: str) -> str:
    """Validate digit grouping and return an exact plain decimal string."""
    if not _GROUPED_AMOUNT.fullmatch(value):
        raise EmailReaderError("invalid_notification_amount")
    return f"{Decimal(value.replace(',', '')):f}"


def parse_date(value: str, formats: tuple[str, ...]) -> str:
    """Parse a date with the matched template's formats only."""
    text = " ".join(value.replace(",", " ").split())
    for date_format in formats:
        try:
            return datetime.strptime(text, date_format).date().isoformat()
        except ValueError:
            continue
    raise EmailReaderError("invalid_notification_date")


def parse_time(value: str | None, *, uses_24_hours: bool) -> str | None:
    """Return 24-hour time, or None for an unmarked 12-hour possibility."""
    if value is None:
        return None
    text = " ".join(value.upper().split())
    marked = text.endswith(("AM", "PM"))
    if marked:
        text = f"{text[:-2].strip()} {text[-2:]}"
    seconds = ":%S" if text.count(":") == 2 else ""
    clock = f"%I:%M{seconds} %p" if marked else f"%H:%M{seconds}"
    try:
        parsed = datetime.strptime(text, clock).time()
    except ValueError:
        raise EmailReaderError("invalid_notification_time") from None
    if not marked and not uses_24_hours and 1 <= parsed.hour <= 12:
        return None
    return parsed.isoformat("seconds" if seconds else "minutes")
