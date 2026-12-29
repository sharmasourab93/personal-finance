"""Extract one validated transaction from a normalized bank or card alert.

Templates follow the Phase 2C guide. Regression tests use synthetic alerts.
An unknown layout raises instead of guessing.
"""

from __future__ import annotations

import re
from datetime import datetime
from decimal import Decimal
from email.utils import getaddresses
from typing import Any, ClassVar

from email_reader.core.errors import (
    EmailReaderError,
    NotificationExcludedError,
)
from email_reader.file_processor.coin import COIN_LABELS
from email_reader.file_processor.vested import VESTED_LABELS

_FIELDS = (
    "transaction_date",
    "posted_date",
    "description",
    "direction",
    "amount",
    "currency",
    "reward_points",
    "source_comments",
    "institution_code",
    "statement_type",
    "account_reference",
    "reference_number",
    "running_balance",
    "value_date",
    "transaction_time",
    "source_page_number",
)
_REQUIRED = (
    "transaction_date",
    "description",
    "direction",
    "amount",
    "currency",
    "institution_code",
    "statement_type",
)


def _pattern(text: str) -> re.Pattern[str]:
    """Compile a template in which each space matches any whitespace run."""
    return re.compile(text.replace(" ", r"\s+"), re.IGNORECASE | re.MULTILINE)


# Capture malformed numbers whole so validation can reject them.
_AMOUNT = r"(?P<amount>\d(?:[\d,.]*\d)?)(?!\d)"
_MONEY = r"(?P<currency>Rs\.?|INR|\u20b9|(?-i:\b[A-Z]{3}))\s*" + _AMOUNT
# Accept masked numbers or a card's last four digits, never a full account.
_ACCOUNT = r"(?P<account>[X*\u2022]+\d{2,6}|\d{4})(?!\w)"
_DESCRIPTION = r"(?P<description>[^\s][^\t]{0,159}?)"
# End free text only at a sentence, cell, or message boundary.
_END = (
    r"(?:\s*[.\n]\s*(?=(?-i:The|In\scase|If|For|Please|To|This|Not|Kindly|Call"
    r"|Dear|Warm|Regards|Sincerely|Team|Available)\b)|\s*\.\s*\n|\t|\s*\.?\s*\Z)"
)
# Keep an empty table value from borrowing the next row's label.
_ROW_VALUE = (
    r"(?!(?:Date|Time|Amount|Card|Status|UTR|Reference|Merchant|Sender"
    r"|Remitter|Account|A/c|Bank|IFSC)\b[^\n\t]{0,20}(?:[:\t\n]|\Z))"
    r"(?P<description>[^\s:][^\t\n]{0,159}?)\s*$"
)

_GROUPED_AMOUNT = re.compile(
    r"(?:\d+|\d{1,3}(?:,\d{3})+|\d{1,2}(?:,\d{2})*,\d{3})(?:\.\d{1,2})?"
)
_COMPLETED = _pattern(
    _MONEY + r" (?:is|was|has been|have been) (?:successfully )?"
    r"(?:debited|credited|spent|refunded|reversed|withdrawn|paid|charged)\b"
)
_MOVEMENT = _pattern(
    r"\b(?:debited|credited|spent|withdrawn|refunded|reversed|received"
    r"|used for a transaction|thank you for using your HDFC Bank (?:credit "
    r")?card"
    r"|has credit for|debit by|successfully paid using|you have made a(?:n "
    r"online)? payment)\b"
)
_UNSUCCESSFUL = _pattern(
    r"\b(?:transaction|txn|payment|purchase|transfer|attempt)\b.{0,120}?"
    r"\b(?:declined|unsuccessful|rejected|failed|not successful"
    r"|could not be (?:processed|completed))\b"
)
_REVERSED = _pattern(
    r"\b(?:is|was|has been|have been) (?:refunded|reversed)\b"
)
_CONDITIONAL = re.compile(r"\b(?:if|in case|when|should|unless)\b", re.I)
_SENTENCE_END = re.compile(r"(?<!\bRs)[.!?]\s+", re.I)

# Each body pattern must identify the notice itself, not a security footer.
_BODY_EXCLUSIONS = (
    (
        "one_time_password",
        _pattern(
            r"\b\d{4,8} is (?:your|the) (?:\w+ ){0,3}(?:OTP|one[- ]time password)"
            r"|\b(?:OTP|one[- ]time password)\b[^.\n]{0,80}? is:? \d{4,8}\b"
        ),
    ),
    (
        "kyc_notice",
        _pattern(
            r"\b(?:update|complete|submit|verify|renew) (?:your )?(?:re-?)?KYC\b"
            r"|\bKYC\b[^.\n]{0,60}\b(?:due|pending|expir\w+|updat\w+)\b"
        ),
    ),
    (
        "payment_reminder",
        _pattern(
            r"\b(?:minimum|total) amount due\b|\bpayment due date\b"
            r"|\bpayment (?:is|was) (?:over)?due\b"
        ),
    ),
    (
        "marketing",
        _pattern(
            r"\bpre-?approved\b|\bexclusive offers?\b|\boffer (?:is )?valid\b"
            r"|\blimited[- ]period offer\b"
        ),
    ),
)
_SUBJECT_EXCLUSIONS = (
    (
        "one_time_password",
        _pattern(r"\bOTP\b|\bone[- ]time password\b"),
    ),
    ("kyc_notice", _pattern(r"\b(?:re-?)?KYC\b")),
    (
        "unsuccessful_attempt",
        _pattern(r"\b(?:declined|unsuccessful|failed)\b"),
    ),
    (
        "payment_reminder",
        _pattern(r"\bpayment (?:over)?due\b|\bpayment reminder\b"),
    ),
    ("account_login", _pattern(r"\blogin alert\b")),
    ("account_statement", _pattern(r"\bcredit card statement for\b")),
    ("marketing", _BODY_EXCLUSIONS[3][1]),
)


def _reports(text: str, pattern: re.Pattern[str]) -> bool:
    """Find a stated outcome and ignore conditional advice in footers."""
    return any(
        pattern.search(sentence) and not _CONDITIONAL.search(sentence)
        for sentence in _SENTENCE_END.split(" ".join(text.split()))
    )


def _exclusion_reason(text: str) -> str | None:
    """Name a positively identified non-transaction message."""
    if _COMPLETED.search(text):
        return None
    if _reports(text, _UNSUCCESSFUL):
        return "unsuccessful_attempt"
    # A possible movement in an unknown layout must stay visible for review.
    if _MOVEMENT.search(text):
        return None
    return next(
        (code for code, rule in _BODY_EXCLUSIONS if rule.search(text)), None
    )


def _amount(value: str) -> str:
    """Validate digit grouping and return an exact plain decimal string."""
    if not _GROUPED_AMOUNT.fullmatch(value):
        raise EmailReaderError("invalid_notification_amount")
    return f"{Decimal(value.replace(',', '')):f}"


def _date(value: str, formats: tuple[str, ...]) -> str:
    """Parse a date with the matched template's formats only."""
    text = " ".join(value.replace(",", " ").split())
    for date_format in formats:
        try:
            return datetime.strptime(text, date_format).date().isoformat()
        except ValueError:
            continue
    raise EmailReaderError("invalid_notification_date")


def _time(value: str | None, *, uses_24_hours: bool) -> str | None:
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


class NotificationProcessor:
    """Apply one label's template and validate the resulting fields."""

    institution_code: ClassVar[str]
    statement_type: ClassVar[str]
    direction: ClassVar[str] = "debit"
    source_comments: ClassVar[str | None] = None
    date_formats: ClassVar[tuple[str, ...]]
    uses_24_hours: ClassVar[bool] = False
    sender_domains: ClassVar[tuple[str, ...]]
    subject: ClassVar[re.Pattern[str]] = _pattern(
        r"\b(?:transactions?|txn|trxn|alert|debit(?:ed)?|credit(?:ed)?"
        r"|payment|paid|spent|purchase|transfer(?:red)?|NEFT|UPI|interest"
        r"|update|charge|refund|reversal|repayment|deposit)\b"
    )
    # One cue per event, counted even if the rest of the event is malformed.
    cue: ClassVar[re.Pattern[str]]
    evidence: ClassVar[tuple[re.Pattern[str], ...]] = ()
    patterns: ClassVar[tuple[re.Pattern[str], ...]]
    # Each alternative is a complete single-event layout, never a fallback
    # for incomplete fields from another match.
    alternatives: ClassVar[tuple[re.Pattern[str], ...]] = ()
    optional_patterns: ClassVar[tuple[re.Pattern[str], ...]] = ()

    notices: ClassVar[tuple[tuple[str, re.Pattern[str]], ...]] = ()

    def __init__(self) -> None:
        """Start with every contract field present and empty."""
        self.fields: dict[str, Any] = dict.fromkeys(_FIELDS)

    def extract(self, body: str) -> dict[str, Any]:
        """Require exactly one recognized, completed financial event."""
        text = self.prepare(body)
        for rule in self.alternatives:
            if rule.search(text):
                return self._extract_event(text, self.cue, (rule,))
        return self._extract_event(
            text,
            self.cue,
            self.patterns,
            self.optional_patterns,
            self.evidence,
        )

    def _extract_event(
        self,
        text: str,
        cue: re.Pattern[str],
        patterns: tuple[re.Pattern[str], ...],
        optional_patterns: tuple[re.Pattern[str], ...] = (),
        evidence: tuple[re.Pattern[str], ...] = (),
    ) -> dict[str, Any]:
        """Apply the same ambiguity and validation checks to each layout."""
        events = len(cue.findall(text))
        if not events or not all(rule.search(text) for rule in evidence):
            reason = _exclusion_reason(text)
            if (
                self.notices
                and not events
                and not _MOVEMENT.search(text)
                and not re.search(
                    r"\b(?:paid|deducted|deposited|withdrawal|purchase of|reversal)\b",
                    text,
                    re.I,
                )
            ):
                for code, notice in self.notices:
                    if notice.search(text) and not _COMPLETED.search(text):
                        raise NotificationExcludedError(code)
            if reason is not None:
                raise NotificationExcludedError(reason)
            raise EmailReaderError("unrecognized_notification_layout")
        if (
            events > 1
            or _reports(text, _UNSUCCESSFUL)
            or _reports(text, _REVERSED)
        ):
            raise EmailReaderError("ambiguous_notification_event")

        values: dict[str, str | None] = {}
        for rule in patterns:
            values |= self._single_match(rule, text, required=True)
        for rule in optional_patterns:
            values |= self._single_match(rule, text, required=False)
        self.normalize(values)
        self._reject_other_events(text)
        self.validate()
        return self.fields

    def prepare(self, body: str) -> str:
        """Adapt the body before matching. Most templates need no change."""
        return body

    @staticmethod
    def _single_match(
        rule: re.Pattern[str], text: str, *, required: bool
    ) -> dict[str, str | None]:
        """Reject different values instead of choosing the first match."""
        distinct: list[dict[str, str | None]] = []
        for match in rule.finditer(text):
            groups = {
                name: " ".join(value.split()) if value else None
                for name, value in match.groupdict().items()
            }
            if groups not in distinct:
                distinct.append(groups)
        if len(distinct) > 1:
            raise EmailReaderError("ambiguous_notification_event")
        if not distinct:
            if required:
                raise EmailReaderError("unrecognized_notification_layout")
            return {}
        return distinct[0]

    def normalize(self, values: dict[str, str | None]) -> None:
        """Convert named groups into the contract's field formats."""
        currency = (values["currency"] or "").rstrip(".").upper()
        self.fields.update(
            transaction_date=_date(values["date"] or "", self.date_formats),
            description=values["description"],
            direction=self.direction,
            amount=_amount(values["amount"] or ""),
            currency="INR" if currency in {"RS", "\u20b9"} else currency,
            source_comments=self.source_comments,
            institution_code=self.institution_code,
            statement_type=self.statement_type,
            account_reference=values.get("account"),
            reference_number=values.get("reference"),
            transaction_time=_time(
                values.get("time"), uses_24_hours=self.uses_24_hours
            ),
        )

    def _reject_other_events(self, text: str) -> None:
        """Reject a second completed movement with a different amount."""
        expected = Decimal(self.fields["amount"])
        for match in _COMPLETED.finditer(text):
            if Decimal(_amount(match["amount"])) != expected:
                raise EmailReaderError("ambiguous_notification_event")

    def validate(self) -> None:
        """Check required fields and exact formats before export."""
        fields = self.fields
        if (
            tuple(fields) != _FIELDS
            or any(
                not isinstance(fields[name], str) or not fields[name].strip()
                for name in _REQUIRED
            )
            or any(value == "" for value in fields.values())
            or fields["direction"] not in {"debit", "credit"}
            or fields["statement_type"] not in {"bank_account", "credit_card"}
            or not re.fullmatch(r"[A-Z]{3}", fields["currency"])
            or not re.fullmatch(r"\d+(?:\.\d{1,2})?", fields["amount"])
        ):
            raise EmailReaderError("invalid_notification_field")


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
    date_formats = ("%d %b %Y", "%d %B %Y", "%d-%m-%Y", "%d/%m/%Y")
    uses_24_hours = True
    cue = _pattern(
        r"\b(?:debited from your HDFC Bank|thank you for using your HDFC "
        r"Bank (?:credit )?card"
        r"|successfully paid using your HDFC Bank Credit Card)\b"
    )
    alternatives = (
        _pattern(
            r"\bThank you for using your HDFC Bank (?:Credit )?Card "
            r"(?:ending (?:in |with )?)?"
            + _ACCOUNT
            + r" for "
            + _MONEY
            + r" at "
            + _DESCRIPTION
            + r" on (?P<date>\d{1,2}-\d{1,2}-\d{4}) (?:at )?"
            r"(?P<time>\d{1,2}:\d{2}:\d{2})(?![\w:]| [AP]M\b)"
        ),
        _pattern(
            r"\bYour (?P<description>[^,\n\t]{1,90} bill), set up through "
            r"(?P<channel>e-mandate) \(auto payment\), has been "
            r"successfully paid using "
            r"your HDFC Bank Credit Card ending "
            + _ACCOUNT
            + r"\. Transaction details: Amount: "
            + _MONEY
            + r" Date: (?P<date>\d{1,2}/\d{1,2}/\d{4})(?!\d)"
        ),
    )
    patterns = (
        _pattern(
            _MONEY + r" (?:is|was|has been) debited from your HDFC Bank "
            r"(?:\w+ ){0,3}?Credit Card (?:ending|ending (?:in|with)) "
            + _ACCOUNT
            + " towards "
            + _DESCRIPTION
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
                and len(_MOVEMENT.findall(body)) == 1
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
        + _DESCRIPTION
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
    cue = _pattern(
        r"\b(?:debited from|is debited for|credited to your account"
        r"|credited/received is"
        r"|credited to your HDFC Bank account|credited to the beneficiary account number"
        r"|added to your account|Amount received:|thank you for using your "
        r"HDFC Bank (?:credit )?card"
        r"|successfully paid using your HDFC Bank Credit Card)"
    )
    _confirmation = _pattern(
        r"\bRTGS transaction with reference number [A-Z0-9]{6,35} "
        r"for "
        + _MONEY
        + r" has been credited to the beneficiary account number\b"
    )
    notices = (
        (
            "account_notice",
            _pattern(
                r"\baccepted (?:the )?terms (?:& |and )?"
                r"conditions of using\b"
            ),
        ),
        (
            "account_notice",
            _pattern(
                r"\brelationship manager\b[\s\S]{0,320}?"
                r"\bservice manager (?:\w+ ){0,3}will be\b"
            ),
        ),
    )
    alternatives = HdfcCCExpense.alternatives + (
        _pattern(
            _MONEY + r" has been successfully (?P<credit>credited) to "
            r"your HDFC Bank account ending in "
            + _ACCOUNT
            + r"\. Transaction details: a\. Date: "
            + _day
            + r" b\. Sender: "
            + _DESCRIPTION
            + r" \(VPA: [^\s()]+@[^\s()]+\) c\. (?P<channel>UPI) "
            r"reference No\.:\s*(?P<reference>\d+)\b"
        ),
        _pattern(
            _MONEY
            + r" (?:has been|is) debited from (?:your )?account (?:ending )?"
            + _ACCOUNT
            + r" (?:to|towards)"
            + _vpa
        ),
        _pattern(
            _MONEY + r" is successfully (?P<credit>credited) to your account "
            r"(?:ending )?" + _ACCOUNT + r" by" + _vpa
        ),
        _pattern(
            r"\bThe amount credited/received is "
            + _MONEY
            + r" in your account "
            + _ACCOUNT
            + " on "
            + _deposit_day
            + " on account of "
            + _credit_detail
        ),
        _pattern(
            r"\bAmount received: "
            + _MONEY
            + " Account: "
            + _ACCOUNT
            + " Date: "
            + _deposit_day
            + " Reference details: "
            + _credit_detail
        ),
        _pattern(
            _MONEY
            + r" has been successfully (?:added|credited) to your account "
            r"ending "
            + _ACCOUNT
            + r" (?:from|by) "
            + _credit_detail
            + " on "
            + _deposit_day
        ),
        _pattern(
            r"\bYour A/c "
            + _ACCOUNT
            + " is debited for "
            + _MONEY
            + " on "
            + _day
            + " and "
            + _destination
            + r" is credited\. \("
            + _imps_reference
            + r"\)"
        ),
        _pattern(
            _MONEY
            + r" has been debited from your account ending "
            + _ACCOUNT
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
                or len(_MOVEMENT.findall(body)) != 1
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
                    values.get("channel") or values["credit"]
                ).upper(),
            )


class BankNotification(NotificationProcessor):
    """Recognize explicit movements shared by bank account labels."""

    statement_type = "bank_account"
    date_formats = (
        "%d/%m/%y",
        "%d/%m/%Y",
        "%d-%b-%y",
        "%d-%b-%Y",
        "%d-%m-%Y",
        "%d-%m-%y",
        "%d.%m.%y",
        "%d.%m.%Y",
    )
    subject = re.compile(
        NotificationProcessor.subject.pattern
        + r"|\b(?:IMPS|RTGS|ATM|remittance|intimation"
        r"|standing\s+instruction)\b",
        re.I,
    )
    _movement = _pattern(
        r"\b(?:credited|debited|withdrawn|debit by|has credit for|"
        r"transaction status|you have made (?:an online|a payment))\b"
    )
    _account_entry = (
        r"\b(?:A/c|Account|AC)(?: No\.?)?\s*"
        + _ACCOUNT
        + r" (?:(?:is|has been|was) )?(?P<movement>credited|debited)"
        r" (?:by |with )?"
        + _MONEY
        + r" on (?P<date>\d{1,2}[./-](?:\d{1,2}|[A-Z]{3})[./-](?:\d{4}"
        r"|\d{2}))(?!\d)"
    )
    _named_transfer = _pattern(
        _account_entry + r" (?:via|through|by) (?P<mode>UPI|IMPS|RTGS|NEFT) "
        r"(?P<relation>from|to) (?P<description>[\w@][^\t\n]{0,159}?)"
        r"(?:[.,;]?\s+(?:UTR|Ref(?:erence)?)(?: No| ID)?[.:\s]*"
        r"(?P<reference>(?=[A-Z]*\d)[A-Z0-9]{6,30})\b|" + _END + ")"
    )
    _atm = _pattern(
        _account_entry
        + r" for (?P<description>(?P<mode>ATM) (?:cash )?withdrawal)\b"
    )

    def extract(self, body: str) -> dict[str, Any]:
        for rule in (self._named_transfer, self._atm):
            if rule.search(body):
                return self._extract_event(body, self._movement, (rule,))
        return self._extract_bank_layout(body)

    def _extract_bank_layout(self, body: str) -> dict[str, Any]:
        return super().extract(body)

    def normalize(self, values: dict[str, str | None]) -> None:
        super().normalize(values)
        if movement := values.get("movement"):
            incoming = movement.lower() == "credited"
            relation = (values.get("relation") or "to").lower()
            if incoming != (relation == "from"):
                raise EmailReaderError("invalid_notification_field")
            self.fields["direction"] = "credit" if incoming else "debit"
            self.fields["source_comments"] = values["mode"].upper()


class SbiTransactions(BankNotification):
    """Distinguish incoming credits, outgoing transfers and status notices."""

    institution_code = "sbi_bank_account"
    direction = "credit"
    _mode: str | None = None
    sender_domains = ("sbi.co.in", "sbi.bank.in")
    cue = _pattern(r"^(?:Transaction |Credit(?:ed)? )?Amount\b")
    _rail = _pattern(r"\b(?:NEFT|RTGS|IMPS|UPI)\b")
    _credit = _pattern(r"\bcredit(?:ed)?\b")
    evidence = (_rail, _credit)
    _date_row = _pattern(
        r"^(?:Transaction |Credit |Debit )?Date[\s:]*"
        r"(?P<date>\d{1,2}/\d{1,2}/(?:\d{4}|\d{2}))(?!\d)"
    )
    _reference = _pattern(
        r"^(?:(?:NEFT|RTGS|IMPS|UPI) )?(?:UTR|RRN|Ref(?:erence)?)(?: (?:No"
        r"|Number))?[.\s:]*"
        r"(?P<reference>(?=[A-Z]*\d)[A-Z0-9]{6,30})\s*$"
    )
    _amount_row = (
        r"[\s:(]*(?P<currency>INR|Rs\.?|\u20b9)[\s:)]*" + _AMOUNT + r"\s*$"
    )
    patterns = (
        _pattern(r"^(?:Transaction |Credit(?:ed)? )?Amount" + _amount_row),
        _date_row,
        _pattern(
            r"^(?:(?:Sender(?! Bank\b)|Remitter|Sent by|Remitted by"
            r"|Received from)"
            r"(?: Name)?\b|By(?=[\t:\n]|\s+:))[\s:]*" + _ROW_VALUE
        ),
    )
    _credited_account = _pattern(
        r"(?:^(?:Beneficiary |Credited (?:to )?|Your )?|\byour )"
        r"(?:A/c|Account)(?: (?:No|Number))?[.\s:]*" + _ACCOUNT
    )
    optional_patterns = (_credited_account, _reference)
    # Plain-only copies lose all table boundaries. Require the complete
    # ordered sequence, including the field after the remitter's name.
    _flat_amount = _pattern(r"\bAmount\b")
    _flat_credit = _pattern(
        r"\bAmount[\s:(]*(?P<currency>INR|Rs\.?|\u20b9)[\s:)]*"
        + _AMOUNT
        + r" UTR(?: (?:No|Number))?[.\s:]*"
        r"(?P<reference>(?=[A-Z]*\d)[A-Z0-9]{6,30}) Date[\s:]*"
        r"(?P<date>\d{1,2}/\d{1,2}/(?:\d{4}|\d{2})) "
        r"(?:(?:Sent|Remitted) )?By[\s:]+(?![:\s]|Sender Bank\b)"
        + _DESCRIPTION
        + r" Sender Bank\b"
    )
    _flat_outgoing = _pattern(
        r"\b(?:A/c|Account)(?: No\.?)? Debited[\s:]*"
        + _ACCOUNT
        + r" Date[\s:]*(?P<date>\d{1,2}/\d{1,2}/(?:\d{4}|\d{2})) "
        r"(?:UTR|RRN|Ref(?:erence)?)(?: No| Number)?[.\s:]*"
        r"(?P<reference>(?=[A-Z]*\d)[A-Z0-9]{6,30}) Beneficiary Name[\s:]+"
        r"(?![:\s]|Beneficiary (?:A/c|Account)|Amount Remitted|Bank IFSC)"
        r"(?P<description>\S(?:(?! Beneficiary (?:A/c|Account)| Bank IFSC)"
        r"[^\t\n]){0,159}?)"
        + r"(?: Beneficiary (?:A/c|Account)(?: No\.?)?[\s:]*[X*\d]+"
        r"(?: Bank(?: IFSC)?[\s:]+[^\n\t]{1,100}?)?)? Amount "
        r"(?P<remitted>Remitted)"
        + r"[\s:(]*(?P<currency>INR|Rs\.?|\u20b9)[\s:)]*"
        + _AMOUNT
        + r"(?=\s|[.](?:\s|$)|$)"
    )
    _outgoing = _pattern(r"^(?:A/c|Account)(?: No\.?)? Debited\b")
    _outgoing_rows = (
        _pattern(r"^Amount (?P<remitted>Remitted)" + _amount_row),
        _date_row,
        _pattern(r"^Beneficiary Name[\s:]*" + _ROW_VALUE),
    )
    _debited_account = _pattern(_outgoing.pattern + r"[\s:]*" + _ACCOUNT)
    _confirmation = _pattern(
        r"\bhas been (?:successfully )?credited to (?:the )?beneficiary\b"
    )
    _debit = _pattern(r"\b(?:debited|debit by (?:transfer|NACH|ACH|ECS))\b")
    _source = r"\b(?:A/c|Account|AC)(?: No\.?)?\s*" + _ACCOUNT
    _date = r" on (?P<date>\d{1,2}/\d{1,2}/(?:\d{4}|\d{2}))(?!\d)"
    _transfer = _pattern(
        _source
        + r" (?:is |has been )?(?P<transfer>debited) (?:by |with )?"
        + _MONEY
        + _date
        + r"(?: at (?P<time>\d{1,2}:\d{2}(?::\d{2})?))?"
        r"[,.;]?\s*-?\s*(?:and )?transferred to "
        r"(?!(?:(?:Avl|Avbl|Available) )?Bal(?:ance)?\b)"
        + _DESCRIPTION
        + r"(?=[.,;]?\s+(?:(?:Avl|Avbl|Available) )?Bal(?:ance)?\b|"
        + _END
        + ")"
    )
    _legacy_transfer = _pattern(
        _source
        + r" has (?:a )?(?P<description>(?P<transfer>debit by (?:transfer"
        r"|(?P<channel>NACH|ACH|ECS)))) "
        r"(?:of )?" + _MONEY + _date
    )
    _compact_cue = _pattern(
        r"\b(?:credited|debited|has credit for|debit by|Transaction Status|"
        r"transaction has been done using your SBI debit card|"
        r"multi option dep \(FD\) of|Thx for INB txn|"
        r"Ref\. No\. is \d+ for transaction of)\b"
    )
    date_formats = BankNotification.date_formats + (
        "%B %d %Y",
        "%b %d %Y",
        "%d%b%y",
    )
    # A deposit receipt is not a debit to the savings account. Only an
    # explicit sweep out or other payment confirms that movement.
    _notice_date = r"\d{1,2}/\d{1,2}/(?:\d{4}|\d{2})\b"
    notices = (
        (
            "term_deposit_maturity",
            _pattern(
                r"\bTDR/STDR No\.? "
                + _ACCOUNT
                + " dated "
                + _notice_date
                + " maturing on "
                + _notice_date
                + r" will be\b"
            ),
        ),
        (
            "term_deposit_created",
            _pattern(
                r"\bTDR/STDR No\.? "
                + _ACCOUNT
                + " for "
                + _MONEY
                + " has been created on "
                + _notice_date
            ),
        ),
        (
            "account_notice",
            _pattern(
                r"\bcheque book has been issued in A/c No\.? "
                + _ACCOUNT
                + r"|\bon your request, changes/modification in e-mail "
                r"address of [^\n\t]{1,64} have been done\b"
            ),
        ),
        (
            "account_hold",
            _pattern(
                r"\bHold for "
                + _MONEY
                + r" (?:has been removed from account No|created in deposit AC)\b"
            ),
        ),
        (
            "scheduled_transfer",
            _pattern(
                r"\b(?:SI of [^\n]{1,140} is cancelled as requested by you|"
                r"fund transfer of [^\n]{1,140} successfully scheduled for)\b"
            ),
        ),
        (
            "feedback_request",
            _pattern(
                r"\bthank you for the transaction done\b[^\n]{0,160}"
                r"\bshare your (?:feedback|experience)\b"
            ),
        ),
    )
    # Neither the cheque issue date nor the email delivery date establishes
    # when these movements occurred.
    _undated_tax = _pattern(
        r"\bTDS of "
        + _MONEY
        + r" deducted for interest paid on A/c No\.? "
        + _ACCOUNT
        + r"\."
    )
    _undated_clearing = _pattern(
        r"\bClearing credit "
        + _MONEY
        + r" to your A/c No\.? "
        + _ACCOUNT
        + r" by (?:[A-Z]{1,18} )?\d+ dated "
        + _notice_date
        + r" drawn on\b"
    )
    _cash_deposit = _pattern(
        _source
        + r" credited "
        + _MONEY
        + _date
        + r"\s*-\s*(?P<description>deposit of cash at [A-Z0-9]+ "
        r"(?P<channel>CDM))\. Avl Bal INR\b"
    )
    _yono = _pattern(
        r"\b(?P<channel>YONO)\. Ref\. No\. is (?P<reference>\d+) "
        r"for (?P<transfer>transaction) of "
        + _MONEY
        + " from A/c ending "
        + _ACCOUNT
        + " to "
        + _DESCRIPTION
        + r" AC on (?P<date>\d{1,2}-[A-Z]{3}-\d{2}) at "
        r"(?P<time>\d{1,2}:\d{2})\."
    )
    _sweep = _pattern(
        r"\b(?P<description>Multi Option Dep \(FD\)) of "
        + _MONEY
        + r" created"
        + _date
        + r" by (?P<channel>auto sweep) (?P<transfer>out) of your SB A/c "
        + _ACCOUNT
    )
    _internet_transfer = _pattern(
        r"\bThx for (?P<transfer>(?P<channel>INB) txn) of "
        + _MONEY
        + r" frm A/c "
        + _ACCOUNT
        + r"(?: to (?P<description>[^\n\t]{1,90}?))?[.\s]+"
        r"Ref[#\s]*(?P<reference>[A-Z0-9]{6,30}) on "
        r"(?P<date>\d{1,2}[a-z]{3}\d{2})\b"
    )
    _narrated_debit = _pattern(
        _source
        + r" (?P<transfer>debited) "
        + _MONEY
        + _date
        + r"\s*-\s*(?!transferred to|towards cash payment|pending|"
        r"declined|failed|reversed|balance|avl\b)"
        r"(?P<description>[A-Z][A-Z\x20]{1,60})\. Avl Bal INR\b"
    )
    _card_purchase = _pattern(
        r"\btransaction has been done using your SBI debit card\."
        r"[^.]{0,80}?Terminal Owner Name "
        + _DESCRIPTION
        + r" Terminal ID \w+ Date (?:& )?Time "
        r"(?P<date>[A-Z]{3,9} \d{1,2},? \d{4}), "
        r"(?P<time>\d{1,2}:\d{2}) Transaction Number (?P<reference>\d+) "
        r"Amount \((?P<currency>INR)\) "
        + _AMOUNT
        + r" Last \d Digits? of card "
        + _ACCOUNT
        + r" Transaction Type (?P<transfer>Purchase) Channel "
        r"(?P<channel>POS)\b"
    )
    _compact_credit = _pattern(
        _source + r" (?P<has_credit>has credit for) "
        r"(?P<description>[\w][^\t\n]{0,159}?) of " + _MONEY + _date
    )
    _deposit = _pattern(
        _source
        + r" credited "
        + _MONEY
        + _date
        + r"\s*-?\s*deposit by transfer from "
        + r"(?!(?:Avl|Avbl|Available) Bal(?:ance)?\b)"
        + _DESCRIPTION
        + r"(?=[.,;]? (?:Avl|Avbl|Available) Bal(?:ance)?\b|"
        + _END
        + ")"
    )
    _cheque = _pattern(
        _source
        + r" (?P<transfer>debited) "
        + _MONEY
        + _date
        + r"\s*-?\s*towards (?P<description>cash payment by cheque) "
        r"No[.:\s]*(?P<reference>\d+)\b"
    )
    _fund_transfer = _pattern(
        r"\bTransaction Status (?P<transfer>Successful) Amount "
        + _MONEY
        + r" Transaction Number (?P<reference>\d+) Date of Transaction "
        r"(?P<date>\d{1,2}\.\d{1,2}\.(?:\d{4}|\d{2})) Debit Account "
        + _ACCOUNT
        + r" Beneficiary Name "
        + _DESCRIPTION
        + r" Beneficiary Account Number\b"
    )
    _heading = _pattern(r"\b(?:Amount|UTR|Date|Sender|Remitter|Account|A/c)\b")

    def _extract_bank_layout(self, body: str) -> dict[str, Any]:
        """Select the layout from positive evidence before reading values."""
        self._mode = None
        text = self.prepare(body)
        if self._undated_tax.search(text) or self._undated_clearing.search(
            text
        ):
            if self._compact_cue.search(text) or self.cue.search(text):
                raise EmailReaderError("ambiguous_notification_event")
            raise EmailReaderError("missing_notification_date")
        # A narration can contain a payment mode without being a table.
        for rule in (
            self._compact_credit,
            self._deposit,
            self._cheque,
            self._fund_transfer,
            self._card_purchase,
            self._internet_transfer,
            self._sweep,
            self._cash_deposit,
            self._yono,
            self._narrated_debit,
        ):
            if rule.search(text):
                return self._extract_event(text, self._compact_cue, (rule,))
        rails = {name.upper() for name in self._rail.findall(text)}
        if len(rails) > 1:
            raise EmailReaderError("ambiguous_notification_event")
        self._mode = next(iter(rails), None)
        debits = len(self._debit.findall(text))
        if self._mode and self._confirmation.search(text):
            # This is delivery of an earlier payment, not a second movement.
            if (
                debits
                or len(self.cue.findall(text)) > 1
                or len(self._confirmation.findall(text)) > 1
                or re.search(
                    r"\b(?:your account has been credited|NEFT credit "
                    r"received)\b",
                    text,
                    re.I,
                )
                or _reports(text, _REVERSED)
                or _reports(text, _UNSUCCESSFUL)
            ):
                raise EmailReaderError("ambiguous_notification_event")
            raise NotificationExcludedError("beneficiary_credit_confirmation")

        if not debits:
            if not _MOVEMENT.search(text) and re.search(
                r"\b(?:SI|scheduled fund transfer) of\b[^\n]{1,140} is due "
                r"on\b",
                text,
                re.I,
            ):
                raise NotificationExcludedError("payment_reminder")
            if not self.cue.search(text) or not self._date_row.search(text):
                return self._extract_event(
                    text,
                    self._flat_amount,
                    (self._flat_credit,),
                    (self._credited_account,),
                    self.evidence,
                )
            return self._extract_event(
                text,
                self.cue,
                self.patterns,
                self.optional_patterns,
                self.evidence,
            )
        if debits > 1 or self._credit.search(text):
            raise EmailReaderError("ambiguous_notification_event")

        if self._mode:
            if (
                not self._outgoing.search(text)
                or not self.cue.search(text)
                or not self._date_row.search(text)
            ):
                return self._extract_event(
                    text, self._flat_amount, (self._flat_outgoing,)
                )
            return self._extract_event(
                text,
                self.cue,
                self._outgoing_rows,
                (self._debited_account, self._reference),
                (self._outgoing,),
            )
        if SbiNotification.instruction.search(text):
            return SbiNotification().extract_instruction(text)
        rule = (
            self._legacy_transfer
            if re.search(r"\bdebit by (?:transfer|NACH|ACH|ECS)\b", text, re.I)
            else self._transfer
        )
        return self._extract_event(text, self._debit, (rule,))

    def normalize(self, values: dict[str, str | None]) -> None:
        """Derive direction and payment mode from the matched layout."""
        if (values.get("channel") or "").upper() == "INB":
            # Some internet banking receipts omit or truncate the payee.
            payee = (values.get("description") or "").rstrip(" .")
            values["description"] = payee or values["transfer"]
        super().normalize(values)
        if "movement" in values:
            return
        narration = self.fields["description"]
        if "has_credit" in values:
            if mode := re.match(r"(UPI|NEFT|RTGS|IMPS)\b", narration, re.I):
                self.fields["source_comments"] = mode[1].upper()
            if ref := re.fullmatch(
                r"UPI/[^/]+/(\d{12})/[^/]+", narration, re.I
            ):
                self.fields["reference_number"] = ref[1]
            return
        channel = values.get("channel")
        self.fields["source_comments"] = (
            channel.upper() if channel else self._mode
        )
        if "remitted" in values or "transfer" in values:
            self.fields["direction"] = "debit"

    def prepare(self, body: str) -> str:
        """Turn a heading row and its value row into labelled lines."""
        rows = [line.split("\t") for line in body.split("\n")]
        lines: list[str] = []
        index = 0
        while index < len(rows):
            row = rows[index]
            known = sum(bool(self._heading.search(cell)) for cell in row)
            if known < 3 or any(re.search(r"\d", cell) for cell in row):
                lines.append("\t".join(row))
                index += 1
                continue
            values = rows[index + 1 : index + 3]
            if not values or len(values[0]) != len(row):
                raise EmailReaderError("unrecognized_notification_layout")
            if len(values) == 2 and len(values[1]) == len(row):
                raise EmailReaderError("ambiguous_notification_event")
            lines.extend(
                f"{label}\t{value}"
                for label, value in zip(row, values[0], strict=True)
            )
            index += 2
        return "\n".join(lines)


class SbiCCExpenses(NotificationProcessor):
    """Read SBI Card spending, automatic bill payments and mandates."""

    institution_code = "sbi_credit_card"
    statement_type = "credit_card"
    sender_domains = ("sbicard.com",)
    date_formats = ("%d/%m/%y", "%d-%m-%y", "%d/%m/%Y", "%d-%m-%Y")
    cue = _pattern(
        r"\b(?:spent on your SBI|auto bill payment of|debited to your SBI "
        r"credit card)\b"
    )
    _day = r" on (?P<date>\d{1,2}[/-]\d{1,2}[/-](?:\d{4}|\d{2}))(?![\d/-])"
    alternatives = (
        _pattern(
            r"\bYour (?P<channel>auto bill payment) of "
            + _MONEY
            + " at "
            + _DESCRIPTION
            + r" against Auto Bill Pay ID [A-Z0-9-]+ has been processed "
            r"through "
            r"your credit card ending with " + _ACCOUNT + _day
        ),
        _pattern(
            r"\bTransaction of "
            + _MONEY
            + " at "
            + _DESCRIPTION
            + r" against (?P<channel>e-mandate) \(\w+ ID - [A-Z0-9-]+\) "
            r"registered by you at merchant has been debited to your SBI "
            r"credit card ending " + _ACCOUNT + _day
        ),
    )
    patterns = (
        _pattern(
            _MONEY + r" (?:(?:is|was|has been) )?spent on your SBI "
            r"(?:\w+ ){0,3}?Card (?:ending|ending (?:in|with)) "
            + _ACCOUNT
            + " at "
            + _DESCRIPTION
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


class SbiNotification(NotificationProcessor):
    """Use the same SBI bank layouts under the parent label."""

    subject = BankNotification.subject
    date_formats = BankNotification.date_formats
    instruction = _pattern(
        r"\b(?:SI|scheduled|standing instruction) (?:fund )?transfer\b"
    )

    institution_code = "sbi_bank_account"
    statement_type = "bank_account"
    source_comments = "Standing instruction"
    sender_domains = ("sbi.co.in", "sbi.bank.in")
    _instruction_first = _pattern(
        r"\b(?:AC|A/c|Account)\s*"
        + _ACCOUNT
        + r" (?:is |has been )?debited for (?:SI|(?P<scheduled>scheduled)"
        r"|Standing Instruction) "
        r"(?:fund )?transfer (?:of )?"
        + _MONEY
        + r" to "
        + _DESCRIPTION
        + r" on (?P<date>\d{1,2}\.\d{1,2}\.(?:\d{4}|\d{2}))"
        r"[.,;]?\s+Ref(?:erence)?(?: No)?[.:\s]*"
        r"(?P<reference>[A-Z0-9]*\d[A-Z0-9]*)\b"
    )
    cue = _pattern(r"\bdebited (?:by|for|with)\b")
    patterns = (
        _pattern(
            r"\b(?:A/c|Account)(?: (?:No|Number))?\.?\s*"
            + _ACCOUNT
            + r" (?:(?:is|was|has been) )?debited (?:by|for|with) "
            + _MONEY
            + r" on (?P<date>\d{1,2}\.\d{1,2}\.(?:\d{4}|\d{2}))(?!\d)"
            r"(?: (?:towards|through|via|by|for))? "
            r"(?:SI|Standing Instruction) (?:fund )?transfer to "
            + _DESCRIPTION
            + r"(?:[\s.,;(]+Ref(?:erence)?\b\.?(?:\s*(?:No|Number|ID)\b)?"
            r"[\s.:#-]*(?P<reference>(?=[A-Z]*\d)[A-Z0-9]+)|" + _END + ")"
        ),
    )

    def normalize(self, values: dict[str, str | None]) -> None:
        super().normalize(values)
        if values.get("scheduled"):
            self.fields["source_comments"] = "Scheduled transfer"

    def extract(self, body: str) -> dict[str, Any]:
        # Apply the same bank-level checks before selecting the SI template.
        return SbiTransactions().extract(body)

    def extract_instruction(self, body: str) -> dict[str, Any]:
        """Use only the SI patterns once a debit has been established."""
        if re.search(
            r"\bdebited\s+for\s+(?:SI|scheduled|standing\s+instruction)\b",
            body,
            re.I,
        ):
            return self._extract_event(
                body, self.cue, (self._instruction_first,)
            )
        return super().extract(body)


class IciciNotification(BankNotification):
    """Separate interest credits from online and mobile debits."""

    uses_24_hours = True

    institution_code = "icici_bank_account"
    statement_type = "bank_account"
    direction = "credit"
    sender_domains = ("icicibank.com", "icici.bank.in")
    cue = _pattern(
        r"\b(?:credited with|you have made (?:an online|a payment))\b"
    )
    date_formats = BankNotification.date_formats + ("%B %d %Y", "%b %d %Y")
    _when = r"(?P<date>[A-Z]{3,9} \d{1,2},? \d{4}) at "
    _clock = r"(?P<time>\d{1,2}:\d{2}(?::\d{2})?) hours\b"
    _id = r"(?P<reference>(?=[A-Z]*\d)[A-Z0-9]{6,35})\b"
    online_transfer = _pattern(
        r"\bYou have made an online (?P<channel>IMPS|RTGS|NEFT|UPI) "
        r"payment of "
        + _MONEY
        + " towards "
        + _DESCRIPTION
        + r" (?:on|for) "
        + _when
        + r"(?P<time>\d{1,2}:\d{2}(?::\d{2})? [AP]\.?M\.?) from your "
        r"ICICI Bank (?:savings )?account "
        + _ACCOUNT
        + r"\. The transaction ID is "
        + _id
    )
    alternatives = (
        online_transfer,
        _pattern(
            r"\bYou have made a payment of "
            + _MONEY
            + r" using (?P<channel>iMobile Pay) towards "
            + _DESCRIPTION
            + " from your account "
            + _ACCOUNT
            + r"\. The payment was initiated through transaction ID\s*:\s*"
            + _id
            + " on "
            + _when
            + _clock
        ),
        _pattern(
            r"\bYou have made an (?P<channel>online) payment of "
            + _MONEY
            + " towards "
            + _DESCRIPTION
            + " from your account "
            + _ACCOUNT
            + " on "
            + _when
            + _clock
            + r"\. The transaction ID is "
            + _id
        ),
    )
    patterns = (
        _pattern(
            r"\bICICI Bank (?:\w+ ){0,2}?(?:Account|A/c)"
            r"(?: (?:No|Number)\.?)? "
            + _ACCOUNT
            + r" (?:is|was|has been) credited with "
            + _MONEY
            + r" on (?P<date>\d{1,2}-[A-Z]{3}-\d{2})(?!\d)[\s.,;]+Info\s*:?\s*"
            + _DESCRIPTION
            + _END
        ),
    )
    _interest = _pattern(r"\bInt(?:erest)?\b")
    _period = _pattern(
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
    cue = _pattern(
        r"\b(?:used for a transaction of|received payment of|the reversal of|"
        r"has been received through UPI)\b"
    )
    notices = (
        (
            "card_settings",
            _pattern(
                r"\bWe have (?:\w+ ){1,4}settings on your ICICI Bank "
                r"Credit Card[X*\d]*\b"
            ),
        ),
        (
            "card_blocked",
            _pattern(r"\bwe have blocked your ICICI Bank credit card\b"),
        ),
    )
    _dated = r" on (?P<date>[A-Z]{3,9} \d{1,2},? \d{4})(?!\d)"
    alternatives = (
        _pattern(
            r"\bWe have (?P<credit>received) (?P<description>payment) of "
            + _MONEY
            + r" on your ICICI Bank Credit Card Account (?:\d{4} [X*]{4} "
            r"[X*]{4} )?"
            + _ACCOUNT
            + r" on (?P<date>\d{1,2}-[A-Z]{3,9}-\d{4})(?!\d)"
        ),
        _pattern(
            r"\b(?P<description>Payment) of "
            + _MONEY
            + " towards ICICI Bank Credit Card "
            + _ACCOUNT
            + r" has been (?P<credit>received) through (?P<channel>UPI)"
            + _dated
        ),
        _pattern(
            r"\bthe (?P<description>reversal) of "
            + _MONEY
            + " has been (?P<credit>done) on your ICICI Bank Credit Card "
            + _ACCOUNT
            + _dated
        ),
    )
    patterns = (
        _pattern(
            r"\bICICI Bank (?:\w+ ){0,3}?Credit Card "
            r"(?:(?:ending|ending (?:in|with)) )?"
            + _ACCOUNT
            + r" (?:is|was|has been) used for a transaction of "
            + _MONEY
            + r" on (?P<date>[A-Z]{3,9} \d{1,2},? \d{4})"
            r"(?: at (?P<time>\d{1,2}:\d{2}(?::\d{2})?(?:\s*[AP]M)?))?"
            r"[\s.,;]+Info\s*:?\s*"
            r"(?:(?P<mode>UPI)[-/\s]+(?:(?P<reference>\d{6,})[-/\s]+)?)?"
            + _DESCRIPTION
            + _END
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
    cue = _pattern(r"^(?:Transaction |Payment |Paid |Total )?Amount\b")
    _flat_purchase = _pattern(
        r"\bYour payment on (?P<date>\d{1,2}-\d{1,2}-\d{4}) at "
        r"(?P<time>\d{1,2}:\d{2}(?::\d{2})? [AP]M) using your Scapia "
        r"Federal (?:\w+ )?credit card ending in "
        + _ACCOUNT
        + r" has been successfully processed\. Amount:?\s*"
        + _MONEY
        + r" Merchant:?\s+(?![:\s]|Not you\b)"
        r"(?P<description>[^\s][^.!?\t\n]{0,159})\.?\s*\Z"
    )
    alternatives = (
        _pattern(
            r"\bWe received your credit card (?P<description>bill payment)\b"
            r"[^:]{0,120}: Card: Federal Bank [X*]+-"
            + _ACCOUNT
            + r" Amount Paid: "
            + _MONEY
            + r" Paid via: (?P<channel>UPI) Payment time: "
            r"(?P<date>\d{1,2} [A-Z]{3,9} \d{4}) "
            r"(?P<time>\d{1,2}:\d{2}:\d{2})(?![\d:]| [AP]M\b)"
        ),
    )

    evidence = (
        _pattern(
            r"\b(?:payment|transaction|purchase)\b[^\t]{0,160}?\bsuccess"
        ),
    )
    patterns = (
        _pattern(
            r"^(?:Transaction |Payment |Paid |Total )?Amount(?: Paid)?[\s:]*"
            + _MONEY
            + r"\s*$"
        ),
        _pattern(r"^(?:Merchant(?: Name)?|Paid (?:to|at))[\s:]*" + _ROW_VALUE),
        _pattern(
            r"(?<!\d)(?P<date>\d{1,2}-\d{1,2}-\d{4})(?!\d)"
            r"(?:[\s,]+(?:at )?"
            r"(?P<time>\d{1,2}:\d{2}(?::\d{2})?(?:\s*[AP]M\b)?))?"
        ),
    )
    optional_patterns = (
        _pattern(
            r"\bCard (?:number )?(?:ending|ending (?:in|with)) " + _ACCOUNT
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
                body, _pattern(r"\bAmount\b"), (self._flat_purchase,)
            )
        return super().extract(body)

    def normalize(self, values: dict[str, str | None]) -> None:
        super().normalize(values)
        if values.get("channel"):
            self.fields.update(direction="credit", source_comments="UPI")


_PROCESSORS: dict[str, type[NotificationProcessor]] = {
    "Bank/HDFC/CCExpense": HdfcCCExpense,
    "Bank/HDFC/Update": HdfcUpdate,
    "Bank/SBI/Transactions": SbiTransactions,
    "Bank/SBI/SBICC/Expenses": SbiCCExpenses,
    "Bank/SBI": SbiNotification,
    "Bank/ICICI": IciciNotification,
    "Bank/ICICI/ICICI-CC": IciciCCNotification,
    "Bank/Scapia": ScapiaNotification,
}


def _processor(label: str) -> type[NotificationProcessor]:
    """Choose a class by the exact label."""
    try:
        return _PROCESSORS[label]
    except KeyError:
        raise EmailReaderError("unsupported_notification_label") from None


_COIN_TEMPLATE = object()
_VESTED_TEMPLATE = object()


def notification_template(label: object) -> object | None:
    """Identify a label's template so discovery can compare overlaps."""
    if isinstance(label, str) and label in COIN_LABELS:
        return _COIN_TEMPLATE
    if isinstance(label, str) and label in VESTED_LABELS:
        return _VESTED_TEMPLATE
    processor = _PROCESSORS.get(label) if isinstance(label, str) else None
    return processor.patterns if processor is not None else None


def check_notification_source(
    label: str, *, sender: str, subject: str, body: str
) -> None:
    """Check the issuer and subject before the body is parsed."""
    processor = _processor(label)
    addresses = [address for _, address in getaddresses([sender]) if address]
    domain = (
        addresses[0].rpartition("@")[2].lower() if len(addresses) == 1 else ""
    )
    if not any(
        domain == allowed or domain.endswith("." + allowed)
        for allowed in processor.sender_domains
    ):
        raise EmailReaderError("unsupported_notification_issuer")
    # A completed movement in the body overrides a subject-only exclusion.
    if not _MOVEMENT.search(body):
        for reason, rule in _SUBJECT_EXCLUSIONS:
            if rule.search(subject):
                raise NotificationExcludedError(reason)
    if not processor.subject.search(subject):
        raise EmailReaderError("unsupported_notification_subject")


def extract_notification(label: str, body: str) -> dict[str, Any]:
    """Return the validated transaction fields for one normalized alert."""
    return _processor(label)().extract(body)
