"""Templates for the Scapia card alerts of Federal Bank."""

from __future__ import annotations

import re
from typing import Any

from email_reader.core.errors import NotificationExcludedError
from email_reader.file_processor.notifications.patterns import (
    ACCOUNT,
    MONEY,
    ROW_VALUE,
    pattern,
)
from email_reader.file_processor.notifications.processor import (
    NotificationProcessor,
)


class ScapiaNotification(NotificationProcessor):
    """Read purchases and dated bill receipts with separate fields."""

    institution_code = "federal_credit_card"
    statement_type = "credit_card"
    sender_domains = (
        "scapia.cards",
        "federalbank.co.in",
        "federal.bank.in",
    )
    date_formats = ("%d-%m-%Y", "%d %b %Y", "%d %B %Y")
    cue = pattern(r"^(?:Transaction |Payment |Paid |Total )?Amount\b")
    _flat_purchase = pattern(
        r"\bYour payment on (?P<date>\d{1,2}-\d{1,2}-\d{4}) at "
        r"(?P<time>\d{1,2}:\d{2}(?::\d{2})? [AP]M) using your Scapia "
        r"Federal (?:\w+ )?credit card ending in "
        + ACCOUNT
        + r" has been successfully processed\. Amount:?\s*"
        + MONEY
        + r" Merchant:?\s+(?![:\s]|Not you\b)"
        r"(?P<description>[^\s][^.!?\t\n]{0,159})\.?\s*\Z"
    )
    alternatives = (
        pattern(
            r"\bWe received your credit card (?P<description>bill payment)\b"
            r"[^:]{0,120}: Card: Federal Bank [X*]+-"
            + ACCOUNT
            + r" Amount Paid: "
            + MONEY
            + r" Paid via: (?P<channel>UPI) Payment time: "
            r"(?P<date>\d{1,2} [A-Z]{3,9} \d{4}) "
            r"(?P<time>\d{1,2}:\d{2}:\d{2})(?![\d:]| [AP]M\b)"
        ),
    )

    evidence = (
        pattern(r"\b(?:payment|transaction|purchase)\b[^\t]{0,160}?\bsuccess"),
    )
    patterns = (
        pattern(
            r"^(?:Transaction |Payment |Paid |Total )?Amount(?: Paid)?[\s:]*"
            + MONEY
            + r"\s*$"
        ),
        pattern(r"^(?:Merchant(?: Name)?|Paid (?:to|at))[\s:]*" + ROW_VALUE),
        pattern(
            r"(?<!\d)(?P<date>\d{1,2}-\d{1,2}-\d{4})(?!\d)"
            r"(?:[\s,]+(?:at )?"
            r"(?P<time>\d{1,2}:\d{2}(?::\d{2})?(?:\s*[AP]M\b)?))?"
        ),
    )
    optional_patterns = (
        pattern(
            r"\bCard (?:number )?(?:ending|ending (?:in|with)) " + ACCOUNT
        ),
    )

    def extract(self, body: str) -> dict[str, Any]:
        # Statement summaries can mention a payment received date.
        if (
            re.match(r"Your credit card statement for\b", body, re.I)
            and re.search(r"\btotal amount due\b", body, re.I)
            and not re.search(
                r"\b(?:debited|credited|spent|refunded|reversed|"
                r"transaction was successful|payment on|refund received|"
                r"received your (?:credit card bill )?payment)\b",
                body,
                re.I,
            )
        ):
            raise NotificationExcludedError("account_statement")
        if not self.cue.search(body) and self._flat_purchase.search(body):
            return self._extract_event(
                body, pattern(r"\bAmount\b"), (self._flat_purchase,)
            )
        return super().extract(body)

    def normalize(self, values: dict[str, str | None]) -> None:
        super().normalize(values)
        if values.get("channel"):
            self.fields.update(direction="credit", source_comments="UPI")
