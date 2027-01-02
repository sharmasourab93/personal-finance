"""Templates for the card and bank account alerts of HDFC."""

from __future__ import annotations

import re
from typing import Any, ClassVar

from email_reader.core.errors import (
    EmailReaderError,
    NotificationExcludedError,
)
from email_reader.file_processor.notifications.exclusions import MOVEMENT
from email_reader.file_processor.notifications.patterns import (
    ACCOUNT,
    DESCRIPTION,
    MONEY,
    pattern,
)
from email_reader.file_processor.notifications.processor import (
    NotificationProcessor,
)


class HdfcCCExpense(NotificationProcessor):
    """Read current and older HDFC card debits and paid mandates."""

    institution_code = "hdfc_credit_card"
    statement_type = "credit_card"
    sender_domains = (
        "hdfcbank.net",
        "hdfcbank.com",
        "hdfcbank.bank.in",
        "hdfc.bank.in",
    )
    date_formats: ClassVar[tuple[str, ...]] = (
        "%d %b %Y",
        "%d %B %Y",
        "%d-%m-%Y",
        "%d/%m/%Y",
    )
    uses_24_hours = True
    cue = pattern(
        r"\b(?:debited from your HDFC Bank|thank you for using your HDFC "
        r"Bank (?:credit )?card"
        r"|successfully paid using your HDFC Bank Credit Card)\b"
    )
    alternatives: ClassVar[tuple[re.Pattern[str], ...]] = (
        pattern(
            r"\bThank you for using your HDFC Bank (?:Credit )?Card "
            r"(?:ending (?:in |with )?)?"
            + ACCOUNT
            + r" for "
            + MONEY
            + r" at "
            + DESCRIPTION
            + r" on (?P<date>\d{1,2}-\d{1,2}-\d{4}) (?:at )?"
            r"(?P<time>\d{1,2}:\d{2}:\d{2})(?![\w:]| [AP]M\b)"
        ),
        pattern(
            r"\bYour (?P<description>[^,\n\t]{1,90} bill), set up through "
            r"(?P<channel>e-mandate) \(auto payment\), has been "
            r"successfully paid using "
            r"your HDFC Bank Credit Card ending "
            + ACCOUNT
            + r"\. Transaction details: Amount: "
            + MONEY
            + r" Date: (?P<date>\d{1,2}/\d{1,2}/\d{4})(?!\d)"
        ),
    )
    patterns = (
        pattern(
            MONEY + r" (?:is|was|has been) debited from your HDFC Bank "
            r"(?:\w+ ){0,3}?Credit Card (?:ending|ending (?:in|with)) "
            + ACCOUNT
            + " towards "
            + DESCRIPTION
            + r" on (?P<date>\d{1,2} [A-Z]{3,9},? \d{4}) at "
            r"(?P<time>\d{1,2}:\d{2}:\d{2})(?!\w)"
        ),
    )

    def extract(self, body: str) -> dict[str, Any]:
        if re.search(r"\bupcoming e-mandate\b", body, re.I) and re.search(
            r"\bamount will be debited from your HDFC Bank credit card\b",
            body,
            re.I,
        ):
            if (
                len(self.cue.findall(body)) == 1
                and len(MOVEMENT.findall(body)) == 1
            ):
                raise NotificationExcludedError("payment_reminder")
            raise EmailReaderError("ambiguous_notification_event")
        return super().extract(body)

    def normalize(self, values: dict[str, str | None]) -> None:
        super().normalize(values)
        if values.get("channel"):
            self.fields["source_comments"] = values["channel"]


class HdfcUpdate(HdfcCCExpense):
    """Identify the product from the alert under this mixed label."""

    subject = re.compile(
        HdfcCCExpense.subject.pattern
        + r"|\byour service relationship manager details\b",
        re.I,
    )
    date_formats = HdfcCCExpense.date_formats + (
        "%d-%m-%y",
        "%d-%b-%Y",
        "%d-%B-%Y",
    )
    _day = r"(?P<date>\d{1,2}-\d{1,2}-(?:\d{4}|\d{2}))(?!\d)"
    _deposit_day = r"(?P<date>\d{1,2}-[A-Z]{3,9}-\d{4})"
    _credit_detail = (
        r"(?P<credit>NEFT|RTGS) CR-[A-Z0-9]{11}-"
        r"(?P<description>[^\t\n]{1,150}?)-"
        r"(?P<reference>(?=[A-Z]*\d)[A-Z0-9]{6,35})(?=[.\s]|$)"
    )
    _vpa = (
        r" VPA "
        + DESCRIPTION
        + " on "
        + _day
        + r"\. (?:Your )?(?P<channel>UPI) transaction reference (?:number "
        r"is|number|no)[.:\s]+(?P<reference>\d+)\b"
    )
    _imps_reference = (
        r"(?P<channel>IMPS) Ref(?:erence)? No[.:\s]+(?P<reference>\d+)\b"
    )
    _destination = (
        r"(?P<description>(?:A/c|account ending) (?:[X*]+\d{2,6}|\d{4}))"
    )
    cue = pattern(
        r"\b(?:debited from|is debited for|credited to your account"
        r"|credited/received is"
        r"|credited to your HDFC Bank account|credited to the beneficiary account number"
        r"|added to your account|Amount received:|thank you for using your "
        r"HDFC Bank (?:credit )?card"
        r"|successfully paid using your HDFC Bank Credit Card)"
    )
    _confirmation = pattern(
        r"\bRTGS transaction with reference number [A-Z0-9]{6,35} "
        r"for "
        + MONEY
        + r" has been credited to the beneficiary account number\b"
    )
    notices = (
        (
            "account_notice",
            pattern(
                r"\baccepted (?:the )?terms (?:& |and )?"
                r"conditions of using\b"
            ),
        ),
        (
            "account_notice",
            pattern(
                r"\brelationship manager\b[\s\S]{0,320}?"
                r"\bservice manager (?:\w+ ){0,3}will be\b"
            ),
        ),
    )
    alternatives = HdfcCCExpense.alternatives + (
        pattern(
            MONEY + r" has been successfully (?P<credit>credited) to "
            r"your HDFC Bank account ending in "
            + ACCOUNT
            + r"\. Transaction details: a\. Date: "
            + _day
            + r" b\. Sender: "
            + DESCRIPTION
            + r" \(VPA: [^\s()]+@[^\s()]+\) c\. (?P<channel>UPI) "
            r"reference No\.:\s*(?P<reference>\d+)\b"
        ),
        pattern(
            MONEY
            + r" (?:has been|is) debited from (?:your )?account (?:ending )?"
            + ACCOUNT
            + r" (?:to|towards)"
            + _vpa
        ),
        pattern(
            MONEY + r" is successfully (?P<credit>credited) to your account "
            r"(?:ending )?" + ACCOUNT + r" by" + _vpa
        ),
        pattern(
            r"\bThe amount credited/received is "
            + MONEY
            + r" in your account "
            + ACCOUNT
            + " on "
            + _deposit_day
            + " on account of "
            + _credit_detail
        ),
        pattern(
            r"\bAmount received: "
            + MONEY
            + " Account: "
            + ACCOUNT
            + " Date: "
            + _deposit_day
            + " Reference details: "
            + _credit_detail
        ),
        pattern(
            MONEY
            + r" has been successfully (?:added|credited) to your account "
            r"ending "
            + ACCOUNT
            + r" (?:from|by) "
            + _credit_detail
            + " on "
            + _deposit_day
        ),
        pattern(
            r"\bYour A/c "
            + ACCOUNT
            + " is debited for "
            + MONEY
            + " on "
            + _day
            + " and "
            + _destination
            + r" is credited\. \("
            + _imps_reference
            + r"\)"
        ),
        pattern(
            MONEY
            + r" has been debited from your account ending "
            + ACCOUNT
            + " on "
            + _day
            + " and credited to the "
            + _destination
            + r" via IMPS\. "
            + _imps_reference
        ),
    )

    def extract(self, body: str) -> dict[str, Any]:
        if self._confirmation.search(body):
            if (
                len(self.cue.findall(body)) != 1
                or len(MOVEMENT.findall(body)) != 1
            ):
                raise EmailReaderError("ambiguous_notification_event")
            raise NotificationExcludedError("beneficiary_credit_confirmation")
        return super().extract(body)

    def normalize(self, values: dict[str, str | None]) -> None:
        super().normalize(values)
        if "credit" in values or (values.get("channel") or "").upper() in {
            "UPI",
            "IMPS",
        }:
            self.fields.update(
                statement_type="bank_account",
                institution_code="hdfc_bank_account",
                direction="credit" if "credit" in values else "debit",
                source_comments=(
                    values.get("channel") or values["credit"] or ""
                ).upper(),
            )
