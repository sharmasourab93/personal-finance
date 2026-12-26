"""Extract one validated transaction from a normalized bank or card alert.

Templates follow the layouts described in the Phase 2C guide and are checked
with synthetic messages only. An unknown layout raises instead of guessing.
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
    r"|used for a transaction)\b"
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
    # The guide lists no senders. Confirm these against real alerts.
    sender_domains: ClassVar[tuple[str, ...]]
    subject: ClassVar[re.Pattern[str]] = _pattern(
        r"\b(?:transactions?|txn|trxn|alert|debit(?:ed)?|credit(?:ed)?"
        r"|payment|paid|spent|purchase|transfer(?:red)?|NEFT|UPI|interest"
        r"|update)\b"
    )
    # One cue per event, counted even if the rest of the event is malformed.
    cue: ClassVar[re.Pattern[str]]
    evidence: ClassVar[tuple[re.Pattern[str], ...]] = ()
    patterns: ClassVar[tuple[re.Pattern[str], ...]]
    optional_patterns: ClassVar[tuple[re.Pattern[str], ...]] = ()

    def __init__(self) -> None:
        """Start with every contract field present and empty."""
        self.fields: dict[str, Any] = dict.fromkeys(_FIELDS)

    def extract(self, body: str) -> dict[str, Any]:
        """Require exactly one recognized, completed financial event."""
        return self._extract_event(
            self.prepare(body),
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
    """Read the HDFC card debit sentence, which prints 24-hour time."""

    institution_code = "hdfc_credit_card"
    statement_type = "credit_card"
    sender_domains = (
        "hdfcbank.net",
        "hdfcbank.com",
        "hdfcbank.bank.in",
        "hdfc.bank.in",
    )
    date_formats = ("%d %b %Y", "%d %B %Y")
    uses_24_hours = True
    cue = _pattern(r"\bdebited from your HDFC Bank\b")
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


class HdfcUpdate(HdfcCCExpense):
    """Reuse the HDFC card template under its second label."""


class SbiTransactions(NotificationProcessor):
    """Distinguish incoming credits, outgoing transfers and status notices."""

    institution_code = "sbi_bank_account"
    statement_type = "bank_account"
    direction = "credit"
    source_comments = "NEFT"
    sender_domains = ("sbi.co.in", "sbi.bank.in")
    subject = re.compile(
        NotificationProcessor.subject.pattern
        + r"|\b(?:remittance|intimation|standing\s+instruction)\b",
        re.I,
    )
    date_formats = ("%d/%m/%Y", "%d/%m/%y")
    cue = _pattern(r"^(?:Transaction |Credit(?:ed)? )?Amount\b")
    _neft = _pattern(r"\bNEFT\b")
    _credit = _pattern(r"\bcredit(?:ed)?\b")
    evidence = (_neft, _credit)
    _date_row = _pattern(
        r"^(?:Transaction |Credit |Debit )?Date[\s:]*"
        r"(?P<date>\d{1,2}/\d{1,2}/(?:\d{4}|\d{2}))(?!\d)"
    )
    _reference = _pattern(
        r"^(?:NEFT )?UTR(?: (?:No|Number))?[.\s:]*"
        r"(?P<reference>(?=[A-Z]*\d)[A-Z0-9]{6,30})\s*$"
    )
    _amount_row = (
        r"[\s:(]*(?P<currency>INR|Rs\.?|\u20b9)[\s:)]*" + _AMOUNT + r"\s*$"
    )
    patterns = (
        _pattern(r"^(?:Transaction |Credit(?:ed)? )?Amount" + _amount_row),
        _date_row,
        _pattern(
            r"^(?:(?:Sender(?! Bank\b)|Remitter|Remitted by|Received from)"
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
        r"(?:Remitted )?By[\s:]+" + _DESCRIPTION + r" Sender Bank\b"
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
    _debit = _pattern(r"\b(?:debited|debit by transfer)\b")
    _source = r"\b(?:A/c|Account|AC)(?: No\.?)?\s*" + _ACCOUNT
    _date = r" on (?P<date>\d{1,2}/\d{1,2}/(?:\d{4}|\d{2}))(?!\d)"
    _transfer = _pattern(
        _source
        + r" (?:is |has been )?(?P<transfer>debited) (?:by |with )?"
        + _MONEY
        + _date
        + r"(?: at (?P<time>\d{1,2}:\d{2}(?::\d{2})?))?"
        r"[,.;]?\s*(?:and )?transferred to "
        r"(?!(?:(?:Avl|Avbl|Available) )?Bal(?:ance)?\b)"
        + _DESCRIPTION
        + r"(?=[.,;]?\s+(?:(?:Avl|Avbl|Available) )?Bal(?:ance)?\b|"
        + _END
        + ")"
    )
    _legacy_transfer = _pattern(
        _source
        + r" has (?:a )?(?P<description>(?P<transfer>debit by transfer)) "
        r"(?:of )?" + _MONEY + _date
    )
    _heading = _pattern(r"\b(?:Amount|UTR|Date|Sender|Remitter|Account|A/c)\b")

    def extract(self, body: str) -> dict[str, Any]:
        """Select the layout from positive evidence before reading values."""
        text = self.prepare(body)
        is_neft = self._neft.search(text)
        debits = len(self._debit.findall(text))
        if is_neft and self._confirmation.search(text):
            # This is delivery of an earlier payment, not a second movement.
            if (
                debits
                or len(self.cue.findall(text)) > 1
                or len(self._confirmation.findall(text)) > 1
                or re.search(
                    r"\b(?:your account has been credited|NEFT credit received)\b",
                    text,
                    re.I,
                )
                or _reports(text, _REVERSED)
                or _reports(text, _UNSUCCESSFUL)
            ):
                raise EmailReaderError("ambiguous_notification_event")
            raise NotificationExcludedError("beneficiary_credit_confirmation")

        if not debits:
            if "\n" not in text and "\t" not in text:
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

        if is_neft:
            return self._extract_event(
                text,
                self.cue,
                self._outgoing_rows,
                (self._debited_account, self._reference),
                (self._outgoing,),
            )
        if re.search(
            r"\b(?:SI|standing\s+instruction)\s+(?:fund\s+)?transfer\b",
            text,
            re.I,
        ):
            return SbiNotification().extract(text)
        rule = (
            self._legacy_transfer
            if re.search(r"\bdebit by transfer\b", text, re.I)
            else self._transfer
        )
        return self._extract_event(text, self._debit, (rule,))

    def normalize(self, values: dict[str, str | None]) -> None:
        """Derive direction and payment mode from the matched layout."""
        super().normalize(values)
        if "remitted" in values or "transfer" in values:
            self.fields["direction"] = "debit"
        if "transfer" in values:
            self.fields["source_comments"] = None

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
    """Read the SBI Card spending sentence, including its UPI variants."""

    institution_code = "sbi_credit_card"
    statement_type = "credit_card"
    sender_domains = ("sbicard.com",)
    date_formats = ("%d/%m/%y", "%d-%m-%y")
    cue = _pattern(r"\bspent on your SBI\b")
    patterns = (
        _pattern(
            _MONEY + r" (?:(?:is|was|has been) )?spent on your SBI "
            r"(?:\w+ ){0,3}?Card (?:ending|ending (?:in|with)) "
            + _ACCOUNT
            + " at "
            + _DESCRIPTION
            + r"(?: via (?P<mode>UPI))? "
            r"on (?P<date>\d{1,2}[/-]\d{1,2}[/-]\d{2})(?![\d/-])"
            r"(?: via (?P<late_mode>UPI)\b)?"
            r"(?:\s*\(Ref(?: No)?[.:\s]*(?P<reference>\d{6,})\s*\))?"
        ),
    )

    def normalize(self, values: dict[str, str | None]) -> None:
        """Record UPI as the mode only if the alert states it."""
        super().normalize(values)
        if values["mode"] or values["late_mode"]:
            self.fields["source_comments"] = "UPI"


class SbiNotification(NotificationProcessor):
    """Read the SBI standing instruction transfer sentence."""

    institution_code = "sbi_bank_account"
    statement_type = "bank_account"
    source_comments = "Standing instruction"
    sender_domains = ("sbi.co.in", "sbi.bank.in")
    date_formats = ("%d.%m.%y", "%d.%m.%Y")
    _instruction_first = _pattern(
        r"\b(?:AC|A/c|Account)\s*"
        + _ACCOUNT
        + r" (?:is |has been )?debited for (?:SI|Standing Instruction) "
        r"(?:fund )?transfer (?:of )?"
        + _MONEY
        + r" to "
        + _DESCRIPTION
        + r" on (?P<date>\d{1,2}\.\d{1,2}\.(?:\d{4}|\d{2}))"
        r"[.,;]?\s+Ref(?:erence)?(?: No)?[.:\s]*(?P<reference>[A-Z0-9]*\d[A-Z0-9]*)\b"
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

    def extract(self, body: str) -> dict[str, Any]:
        if re.search(
            r"\bdebited\s+for\s+(?:SI|standing\s+instruction)\b", body, re.I
        ):
            return self._extract_event(
                body, self.cue, (self._instruction_first,)
            )
        return super().extract(body)


class IciciNotification(NotificationProcessor):
    """Read an ICICI interest credit and separate its interest period."""

    institution_code = "icici_bank_account"
    statement_type = "bank_account"
    direction = "credit"
    sender_domains = ("icicibank.com", "icici.bank.in")
    date_formats = ("%d-%b-%y",)
    cue = _pattern(r"\bcredited with\b")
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
        """Accept interest only and move its period to the comments."""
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
    """Read an ICICI card purchase, whose printed time can be ambiguous."""

    institution_code = "icici_credit_card"
    statement_type = "credit_card"
    sender_domains = ("icicibank.com", "icici.bank.in")
    date_formats = ("%b %d %Y", "%B %d %Y")
    cue = _pattern(r"\bused for a transaction of\b")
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

    def normalize(self, values: dict[str, str | None]) -> None:
        """Record UPI as the mode only if the alert states it."""
        super().normalize(values)
        if values["mode"]:
            self.fields["source_comments"] = "UPI"


class ScapiaNotification(NotificationProcessor):
    """Read a successful Scapia payment with separate labelled fields."""

    institution_code = "federal_credit_card"
    statement_type = "credit_card"
    sender_domains = (
        "scapia.cards",
        "federalbank.co.in",
        "federal.bank.in",
    )
    date_formats = ("%d-%m-%Y",)
    cue = _pattern(r"^(?:Transaction |Payment |Paid |Total )?Amount\b")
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


def notification_template(label: object) -> object | None:
    """Identify a label's template so discovery can compare overlaps."""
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
