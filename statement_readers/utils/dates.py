"""Date parsing helpers for statement formats."""

from __future__ import annotations

from datetime import date, datetime


def parse_date(value: str, date_format: str = "%d/%m/%Y") -> date:
    """Parse a statement date string using the given format."""

    return datetime.strptime(value, date_format).date()
