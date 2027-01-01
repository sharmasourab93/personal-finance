"""Templates for the bank account and card alerts of ICICI."""

from __future__ import annotations

import re
from typing import Any

from email_reader.core.errors import EmailReaderError
from email_reader.file_processor.notifications.bank import BankNotification
from email_reader.file_processor.notifications.patterns import (
    ACCOUNT,
    DESCRIPTION,
    END,
    MONEY,
    pattern,
)
from email_reader.file_processor.notifications.processor import (
    NotificationProcessor,
)


class IciciNotification(BankNotification):
    """Separate interest credits from online and mobile debits."""

    uses_24_hours = True

    institution_code = "icici_bank_account"
    statement_type = "bank_account"
    direction = "credit"
    sender_domains = ("icicibank.com", "icici.bank.in")
    cue = pattern(
        r"\b(?:credited with|you have made (?:an online|a payment))\b"
    )
    date_formats = BankNotification.date_formats + ("%B %d %Y", "%b %d %Y")
    _when = r"(?P<date>[A-Z]{3,9} \d{1,2},? \d{4}) at "
    _clock = r"(?P<time>\d{1,2}:\d{2}(?::\d{2})?) hours\b"
    _id = r"(?P<reference>(?=[A-Z]*\d)[A-Z0-9]{6,35})\b"
    online_transfer = pattern(
        r"\bYou have made an online (?P<channel>IMPS|RTGS|NEFT|UPI) "
        r"payment of "
        + MONEY
        + " towards "
        + DESCRIPTION
        + r" (?:on|for) "
        + _when
        + r"(?P<time>\d{1,2}:\d{2}(?::\d{2})? [AP]\.?M\.?) from your "
        r"ICICI Bank (?:savings )?account "
        + ACCOUNT
        + r"\. The transaction ID is "
        + _id
    )
    alternatives = (
        online_transfer,
        pattern(
            r"\bYou have made a payment of "
            + MONEY
            + r" using (?P<channel>iMobile Pay) towards "
            + DESCRIPTION
            + " from your account "
            + ACCOUNT
            + r"\. The payment was initiated through transaction ID\s*:\s*"
            + _id
            + " on "
            + _when
            + _clock
        ),
        pattern(
            r"\bYou have made an (?P<channel>online) payment of "
            + MONEY
            + " towards "
            + DESCRIPTION
            + " from your account "
            + ACCOUNT
            + " on "
            + _when
            + _clock
            + r"\. The transaction ID is "
            + _id
        ),
    )
    patterns = (
        pattern(
            r"\bICICI Bank (?:\w+ ){0,2}?(?:Account|A/c)"
            r"(?: (?:No|Number)\.?)? "
            + ACCOUNT
            + r" (?:is|was|has been) credited with "
            + MONEY
            + r" on (?P<date>\d{1,2}-[A-Z]{3}-\d{2})(?!\d)[\s.,;]+Info\s*:?\s*"
            + DESCRIPTION
            + END
        ),
    )
    _interest = pattern(r"\bInt(?:erest)?\b")
    _period = pattern(
        r"[\s:(,-]*(?:for )?(?:the )?(?:\bperiod\b)?[\s.:]*(?:from )?"
        r"(?P<start>\d{1,2}[-/.](?:\d{1,2}|[A-Z]{3})[-/.]\d{2,4})"
        r"\s*(?:to|-)\s*"
        r"(?P<end>\d{1,2}[-/.](?:\d{1,2}|[A-Z]{3})[-/.]\d{2,4})\)?"
    )

    def normalize(self, values: dict[str, str | None]) -> None:
        """Use a debit only for an explicit outgoing payment."""
        if channel := values.get("channel"):
            clock = (values["time"] or "").replace(".", "")
            super().normalize(values | {"time": clock})
            self.fields.update(
                direction="debit",
                source_comments=(
                    channel.upper()
                    if channel.upper() in {"IMPS", "NEFT", "UPI", "RTGS"}
                    else channel
                ),
            )
            return
        if "movement" in values:
            return super().normalize(values)
        narration = values["description"] or ""
        if not self._interest.search(narration):
            raise EmailReaderError("unrecognized_notification_layout")
        # Some alerts repeat the masked account before the narration.
        narration = re.sub(r"^[X*]+\d{2,6}\s*:\s*", "", narration)
        period = self._period.search(narration)
        if period:
            narration = " ".join(
                (narration[: period.start()], narration[period.end() :])
            )
            narration = " ".join(narration.split()).rstrip(" .:")
        super().normalize(values | {"description": narration})
        if period:
            self.fields["source_comments"] = (
                f"Interest period {period['start']} to {period['end']}"
            )


class IciciCCNotification(NotificationProcessor):
    """Read card spending and separately confirmed credits."""

    institution_code = "icici_credit_card"
    statement_type = "credit_card"
    sender_domains = ("icicibank.com", "icici.bank.in")
    date_formats = ("%b %d %Y", "%B %d %Y", "%d-%b-%Y", "%d-%B-%Y")
    cue = pattern(
        r"\b(?:used for a transaction of|received payment of|the reversal of|"
        r"has been received through UPI)\b"
    )
    notices = (
        (
            "card_settings",
            pattern(
                r"\bWe have (?:\w+ ){1,4}settings on your ICICI Bank "
                r"Credit Card[X*\d]*\b"
            ),
        ),
        (
            "card_blocked",
            pattern(r"\bwe have blocked your ICICI Bank credit card\b"),
        ),
    )
    _dated = r" on (?P<date>[A-Z]{3,9} \d{1,2},? \d{4})(?!\d)"
    alternatives = (
        pattern(
            r"\bWe have (?P<credit>received) (?P<description>payment) of "
            + MONEY
            + r" on your ICICI Bank Credit Card Account (?:\d{4} [X*]{4} "
            r"[X*]{4} )?"
            + ACCOUNT
            + r" on (?P<date>\d{1,2}-[A-Z]{3,9}-\d{4})(?!\d)"
        ),
        pattern(
            r"\b(?P<description>Payment) of "
            + MONEY
            + " towards ICICI Bank Credit Card "
            + ACCOUNT
            + r" has been (?P<credit>received) through (?P<channel>UPI)"
            + _dated
        ),
        pattern(
            r"\bthe (?P<description>reversal) of "
            + MONEY
            + " has been (?P<credit>done) on your ICICI Bank Credit Card "
            + ACCOUNT
            + _dated
        ),
    )
    patterns = (
        pattern(
            r"\bICICI Bank (?:\w+ ){0,3}?Credit Card "
            r"(?:(?:ending|ending (?:in|with)) )?"
            + ACCOUNT
            + r" (?:is|was|has been) used for a transaction of "
            + MONEY
            + r" on (?P<date>[A-Z]{3,9} \d{1,2},? \d{4})"
            r"(?: at (?P<time>\d{1,2}:\d{2}(?::\d{2})?(?:\s*[AP]M)?))?"
            r"[\s.,;]+Info\s*:?\s*"
            r"(?:(?P<mode>UPI)[-/\s]+(?:(?P<reference>\d{6,})[-/\s]+)?)?"
            + DESCRIPTION
            + END
        ),
    )

    def extract(self, body: str) -> dict[str, Any]:
        # The child label can win selection for a savings-account payment.
        # Require the explicit bank template and reject competing card cues.
        if IciciNotification.online_transfer.search(body):
            if self.cue.search(body):
                raise EmailReaderError("ambiguous_notification_event")
            return IciciNotification().extract(body)
        return super().extract(body)

    def normalize(self, values: dict[str, str | None]) -> None:
        """Only confirmed receipts and completed reversals are credits."""
        super().normalize(values)
        if values.get("credit"):
            self.fields.update(
                direction="credit", source_comments=values.get("channel")
            )
        elif values["mode"]:
            self.fields["source_comments"] = "UPI"
