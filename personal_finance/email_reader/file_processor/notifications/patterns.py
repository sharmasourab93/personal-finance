"""Regex parts that the alert templates of every bank share."""

from __future__ import annotations

import re


def pattern(text: str) -> re.Pattern[str]:
    """Compile a template in which each space matches any whitespace run."""
    return re.compile(text.replace(" ", r"\s+"), re.IGNORECASE | re.MULTILINE)


# Capture malformed numbers whole so validation can reject them.
AMOUNT = r"(?P<amount>\d(?:[\d,.]*\d)?)(?!\d)"
MONEY = r"(?P<currency>Rs\.?|INR|\u20b9|(?-i:\b[A-Z]{3}))\s*" + AMOUNT
# Accept masked numbers or a card's last four digits, never a full account.
ACCOUNT = r"(?P<account>[X*\u2022]+\d{2,6}|\d{4})(?!\w)"
DESCRIPTION = r"(?P<description>[^\s][^\t]{0,159}?)"
# End free text only at a sentence, cell, or message boundary.
END = (
    r"(?:\s*[.\n]\s*(?=(?-i:The|In\scase|If|For|Please|To|This|Not|Kindly|Call"
    r"|Dear|Warm|Regards|Sincerely|Team|Available)\b)|\s*\.\s*\n|\t|\s*\.?\s*\Z)"
)
# Keep an empty table value from borrowing the next row's label.
ROW_VALUE = (
    r"(?!(?:Date|Time|Amount|Card|Status|UTR|Reference|Merchant|Sender"
    r"|Remitter|Account|A/c|Bank|IFSC)\b[^\n\t]{0,20}(?:[:\t\n]|\Z))"
    r"(?P<description>[^\s:][^\t\n]{0,159}?)\s*$"
)
