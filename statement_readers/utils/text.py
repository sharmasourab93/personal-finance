"""Text normalization helpers used by PDF statement readers."""

from __future__ import annotations

import re


def clean_spaces(value: str) -> str:
    """Collapse repeated whitespace into single spaces."""

    return re.sub(r"\s+", " ", value).strip()


def clean_description(value: str) -> str:
    """Normalize a transaction description while preserving business text."""

    return clean_spaces(value).strip("- ")


def first_match(pattern: str, text: str) -> str | None:
    """Return the first regex capture group or ``None``."""

    match = re.search(pattern, text)
    return match.group(1) if match else None
