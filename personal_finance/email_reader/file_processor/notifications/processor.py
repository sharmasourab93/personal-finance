"""The steps and checks that every alert template shares."""

from __future__ import annotations

import re
from decimal import Decimal
from typing import Any, ClassVar

from email_reader.core.errors import (
    EmailReaderError,
    NotificationExcludedError,
)
from email_reader.file_processor.notifications.exclusions import (
    COMPLETED,
    MOVEMENT,
    REVERSED,
    UNSUCCESSFUL,
    exclusion_reason,
    reports,
)
from email_reader.file_processor.notifications.patterns import pattern
from email_reader.file_processor.notifications.values import (
    parse_amount,
    parse_date,
    parse_time,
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


class NotificationProcessor:
    """Apply one label's template and validate the resulting fields."""

    institution_code: ClassVar[str]
    statement_type: ClassVar[str]
    direction: ClassVar[str] = "debit"
    source_comments: ClassVar[str | None] = None
    date_formats: ClassVar[tuple[str, ...]]
    uses_24_hours: ClassVar[bool] = False
    sender_domains: ClassVar[tuple[str, ...]]
    subject: ClassVar[re.Pattern[str]] = pattern(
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
            reason = exclusion_reason(text)
            if (
                self.notices
                and not events
                and not MOVEMENT.search(text)
                and not re.search(
                    r"\b(?:paid|deducted|deposited|withdrawal|purchase of|reversal)\b",
                    text,
                    re.I,
                )
            ):
                for code, notice in self.notices:
                    if notice.search(text) and not COMPLETED.search(text):
                        raise NotificationExcludedError(code)
            if reason is not None:
                raise NotificationExcludedError(reason)
            raise EmailReaderError("unrecognized_notification_layout")
        if (
            events > 1
            or reports(text, UNSUCCESSFUL)
            or reports(text, REVERSED)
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
            transaction_date=parse_date(
                values["date"] or "", self.date_formats
            ),
            description=values["description"],
            direction=self.direction,
            amount=parse_amount(values["amount"] or ""),
            currency="INR" if currency in {"RS", "\u20b9"} else currency,
            source_comments=self.source_comments,
            institution_code=self.institution_code,
            statement_type=self.statement_type,
            account_reference=values.get("account"),
            reference_number=values.get("reference"),
            transaction_time=parse_time(
                values.get("time"), uses_24_hours=self.uses_24_hours
            ),
        )

    def _reject_other_events(self, text: str) -> None:
        """Reject a second completed movement with a different amount."""
        expected = Decimal(self.fields["amount"])
        for match in COMPLETED.finditer(text):
            if Decimal(parse_amount(match["amount"])) != expected:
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
