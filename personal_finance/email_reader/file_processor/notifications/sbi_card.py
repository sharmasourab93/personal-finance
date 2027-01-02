"""Templates for the alerts of SBI Card."""

from __future__ import annotations

from email_reader.file_processor.notifications.patterns import (
    ACCOUNT,
    DESCRIPTION,
    MONEY,
    pattern,
)
from email_reader.file_processor.notifications.processor import (
    NotificationProcessor,
)


class SbiCCExpenses(NotificationProcessor):
    """Read SBI Card spending, automatic bill payments and mandates."""

    institution_code = "sbi_credit_card"
    statement_type = "credit_card"
    sender_domains = ("sbicard.com",)
    date_formats = ("%d/%m/%y", "%d-%m-%y", "%d/%m/%Y", "%d-%m-%Y")
    cue = pattern(
        r"\b(?:spent on your SBI|auto bill payment of|debited to your SBI "
        r"credit card)\b"
    )
    _day = r" on (?P<date>\d{1,2}[/-]\d{1,2}[/-](?:\d{4}|\d{2}))(?![\d/-])"
    alternatives = (
        pattern(
            r"\bYour (?P<channel>auto bill payment) of "
            + MONEY
            + " at "
            + DESCRIPTION
            + r" against Auto Bill Pay ID [A-Z0-9-]+ has been processed "
            r"through "
            r"your credit card ending with " + ACCOUNT + _day
        ),
        pattern(
            r"\bTransaction of "
            + MONEY
            + " at "
            + DESCRIPTION
            + r" against (?P<channel>e-mandate) \(\w+ ID - [A-Z0-9-]+\) "
            r"registered by you at merchant has been debited to your SBI "
            r"credit card ending " + ACCOUNT + _day
        ),
    )
    patterns = (
        pattern(
            MONEY + r" (?:(?:is|was|has been) )?spent on your SBI "
            r"(?:\w+ ){0,3}?Card (?:ending|ending (?:in|with)) "
            + ACCOUNT
            + " at "
            + DESCRIPTION
            + r"(?: via (?P<mode>UPI))?"
            + _day
            + r"(?: via (?P<late_mode>UPI)\b)?"
            r"(?:\s*\(Ref(?: No)?[.:\s]*(?P<reference>\d{6,})\s*\))?"
        ),
    )

    def normalize(self, values: dict[str, str | None]) -> None:
        """Record UPI as the mode only if the alert states it."""
        super().normalize(values)
        if values.get("channel"):
            self.fields["source_comments"] = values["channel"]
        elif values["mode"] or values["late_mode"]:
            self.fields["source_comments"] = "UPI"
