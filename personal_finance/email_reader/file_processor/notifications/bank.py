"""The movements that alerts of several bank accounts share."""

from __future__ import annotations

import re
from typing import Any, ClassVar

from email_reader.core.errors import EmailReaderError
from email_reader.file_processor.notifications.patterns import (
    ACCOUNT,
    END,
    MONEY,
    pattern,
)
from email_reader.file_processor.notifications.processor import (
    NotificationProcessor,
)


class BankNotification(NotificationProcessor):
    """Recognize explicit movements shared by bank account labels."""

    statement_type = "bank_account"
    date_formats: ClassVar[tuple[str, ...]] = (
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
    _movement = pattern(
        r"\b(?:credited|debited|withdrawn|debit by|has credit for|"
        r"transaction status|you have made (?:an online|a payment))\b"
    )
    _account_entry = (
        r"\b(?:A/c|Account|AC)(?: No\.?)?\s*"
        + ACCOUNT
        + r" (?:(?:is|has been|was) )?(?P<movement>credited|debited)"
        r" (?:by |with )?"
        + MONEY
        + r" on (?P<date>\d{1,2}[./-](?:\d{1,2}|[A-Z]{3})[./-](?:\d{4}"
        r"|\d{2}))(?!\d)"
    )
    _named_transfer = pattern(
        _account_entry + r" (?:via|through|by) (?P<mode>UPI|IMPS|RTGS|NEFT) "
        r"(?P<relation>from|to) (?P<description>[\w@][^\t\n]{0,159}?)"
        r"(?:[.,;]?\s+(?:UTR|Ref(?:erence)?)(?: No| ID)?[.:\s]*"
        r"(?P<reference>(?=[A-Z]*\d)[A-Z0-9]{6,30})\b|" + END + ")"
    )
    _atm = pattern(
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
            self.fields["source_comments"] = (values["mode"] or "").upper()
