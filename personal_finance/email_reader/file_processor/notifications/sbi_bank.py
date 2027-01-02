"""Templates for the bank account alerts of SBI."""

from __future__ import annotations

import re
from typing import Any

from email_reader.core.errors import (
    EmailReaderError,
    NotificationExcludedError,
)
from email_reader.file_processor.notifications.bank import BankNotification
from email_reader.file_processor.notifications.exclusions import (
    MOVEMENT,
    REVERSED,
    UNSUCCESSFUL,
    reports,
)
from email_reader.file_processor.notifications.patterns import (
    ACCOUNT,
    AMOUNT,
    DESCRIPTION,
    END,
    MONEY,
    ROW_VALUE,
    pattern,
)
from email_reader.file_processor.notifications.processor import (
    NotificationProcessor,
)


class SbiTransactions(BankNotification):
    """Distinguish incoming credits, outgoing transfers and status notices."""

    institution_code = "sbi_bank_account"
    direction = "credit"
    _mode: str | None = None
    sender_domains = ("sbi.co.in", "sbi.bank.in")
    cue = pattern(r"^(?:Transaction |Credit(?:ed)? )?Amount\b")
    _rail = pattern(r"\b(?:NEFT|RTGS|IMPS|UPI)\b")
    _credit = pattern(r"\bcredit(?:ed)?\b")
    evidence = (_rail, _credit)
    _date_row = pattern(
        r"^(?:Transaction |Credit |Debit )?Date[\s:]*"
        r"(?P<date>\d{1,2}/\d{1,2}/(?:\d{4}|\d{2}))(?!\d)"
    )
    _reference = pattern(
        r"^(?:(?:NEFT|RTGS|IMPS|UPI) )?(?:UTR|RRN|Ref(?:erence)?)(?: (?:No"
        r"|Number))?[.\s:]*"
        r"(?P<reference>(?=[A-Z]*\d)[A-Z0-9]{6,30})\s*$"
    )
    _amount_row = (
        r"[\s:(]*(?P<currency>INR|Rs\.?|\u20b9)[\s:)]*" + AMOUNT + r"\s*$"
    )
    patterns = (
        pattern(r"^(?:Transaction |Credit(?:ed)? )?Amount" + _amount_row),
        _date_row,
        pattern(
            r"^(?:(?:Sender(?! Bank\b)|Remitter|Sent by|Remitted by"
            r"|Received from)"
            r"(?: Name)?\b|By(?=[\t:\n]|\s+:))[\s:]*" + ROW_VALUE
        ),
    )
    _credited_account = pattern(
        r"(?:^(?:Beneficiary |Credited (?:to )?|Your )?|\byour )"
        r"(?:A/c|Account)(?: (?:No|Number))?[.\s:]*" + ACCOUNT
    )
    optional_patterns = (_credited_account, _reference)
    # Plain-only copies lose all table boundaries. Require the complete
    # ordered sequence, including the field after the remitter's name.
    _flat_amount = pattern(r"\bAmount\b")
    _flat_credit = pattern(
        r"\bAmount[\s:(]*(?P<currency>INR|Rs\.?|\u20b9)[\s:)]*"
        + AMOUNT
        + r" UTR(?: (?:No|Number))?[.\s:]*"
        r"(?P<reference>(?=[A-Z]*\d)[A-Z0-9]{6,30}) Date[\s:]*"
        r"(?P<date>\d{1,2}/\d{1,2}/(?:\d{4}|\d{2})) "
        r"(?:(?:Sent|Remitted) )?By[\s:]+(?![:\s]|Sender Bank\b)"
        + DESCRIPTION
        + r" Sender Bank\b"
    )
    _flat_outgoing = pattern(
        r"\b(?:A/c|Account)(?: No\.?)? Debited[\s:]*"
        + ACCOUNT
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
        + AMOUNT
        + r"(?=\s|[.](?:\s|$)|$)"
    )
    _outgoing = pattern(r"^(?:A/c|Account)(?: No\.?)? Debited\b")
    _outgoing_rows = (
        pattern(r"^Amount (?P<remitted>Remitted)" + _amount_row),
        _date_row,
        pattern(r"^Beneficiary Name[\s:]*" + ROW_VALUE),
    )
    _debited_account = pattern(_outgoing.pattern + r"[\s:]*" + ACCOUNT)
    _confirmation = pattern(
        r"\bhas been (?:successfully )?credited to (?:the )?beneficiary\b"
    )
    _debit = pattern(r"\b(?:debited|debit by (?:transfer|NACH|ACH|ECS))\b")
    _source = r"\b(?:A/c|Account|AC)(?: No\.?)?\s*" + ACCOUNT
    _date = r" on (?P<date>\d{1,2}/\d{1,2}/(?:\d{4}|\d{2}))(?!\d)"
    _transfer = pattern(
        _source
        + r" (?:is |has been )?(?P<transfer>debited) (?:by |with )?"
        + MONEY
        + _date
        + r"(?: at (?P<time>\d{1,2}:\d{2}(?::\d{2})?))?"
        r"[,.;]?\s*-?\s*(?:and )?transferred to "
        r"(?!(?:(?:Avl|Avbl|Available) )?Bal(?:ance)?\b)"
        + DESCRIPTION
        + r"(?=[.,;]?\s+(?:(?:Avl|Avbl|Available) )?Bal(?:ance)?\b|"
        + END
        + ")"
    )
    _legacy_transfer = pattern(
        _source
        + r" has (?:a )?(?P<description>(?P<transfer>debit by (?:transfer"
        r"|(?P<channel>NACH|ACH|ECS)))) "
        r"(?:of )?" + MONEY + _date
    )
    _compact_cue = pattern(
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
            pattern(
                r"\bTDR/STDR No\.? "
                + ACCOUNT
                + " dated "
                + _notice_date
                + " maturing on "
                + _notice_date
                + r" will be\b"
            ),
        ),
        (
            "term_deposit_created",
            pattern(
                r"\bTDR/STDR No\.? "
                + ACCOUNT
                + " for "
                + MONEY
                + " has been created on "
                + _notice_date
            ),
        ),
        (
            "account_notice",
            pattern(
                r"\bcheque book has been issued in A/c No\.? "
                + ACCOUNT
                + r"|\bon your request, changes/modification in e-mail "
                r"address of [^\n\t]{1,64} have been done\b"
            ),
        ),
        (
            "account_hold",
            pattern(
                r"\bHold for "
                + MONEY
                + r" (?:has been removed from account No|created in deposit AC)\b"
            ),
        ),
        (
            "scheduled_transfer",
            pattern(
                r"\b(?:SI of [^\n]{1,140} is cancelled as requested by you|"
                r"fund transfer of [^\n]{1,140} successfully scheduled for)\b"
            ),
        ),
        (
            "feedback_request",
            pattern(
                r"\bthank you for the transaction done\b[^\n]{0,160}"
                r"\bshare your (?:feedback|experience)\b"
            ),
        ),
    )
    # Neither the cheque issue date nor the email delivery date establishes
    # when these movements occurred.
    _undated_tax = pattern(
        r"\bTDS of "
        + MONEY
        + r" deducted for interest paid on A/c No\.? "
        + ACCOUNT
        + r"\."
    )
    _undated_clearing = pattern(
        r"\bClearing credit "
        + MONEY
        + r" to your A/c No\.? "
        + ACCOUNT
        + r" by (?:[A-Z]{1,18} )?\d+ dated "
        + _notice_date
        + r" drawn on\b"
    )
    _cash_deposit = pattern(
        _source
        + r" credited "
        + MONEY
        + _date
        + r"\s*-\s*(?P<description>deposit of cash at [A-Z0-9]+ "
        r"(?P<channel>CDM))\. Avl Bal INR\b"
    )
    _yono = pattern(
        r"\b(?P<channel>YONO)\. Ref\. No\. is (?P<reference>\d+) "
        r"for (?P<transfer>transaction) of "
        + MONEY
        + " from A/c ending "
        + ACCOUNT
        + " to "
        + DESCRIPTION
        + r" AC on (?P<date>\d{1,2}-[A-Z]{3}-\d{2}) at "
        r"(?P<time>\d{1,2}:\d{2})\."
    )
    _sweep = pattern(
        r"\b(?P<description>Multi Option Dep \(FD\)) of "
        + MONEY
        + r" created"
        + _date
        + r" by (?P<channel>auto sweep) (?P<transfer>out) of your SB A/c "
        + ACCOUNT
    )
    _internet_transfer = pattern(
        r"\bThx for (?P<transfer>(?P<channel>INB) txn) of "
        + MONEY
        + r" frm A/c "
        + ACCOUNT
        + r"(?: to (?P<description>[^\n\t]{1,90}?))?[.\s]+"
        r"Ref[#\s]*(?P<reference>[A-Z0-9]{6,30}) on "
        r"(?P<date>\d{1,2}[a-z]{3}\d{2})\b"
    )
    _narrated_debit = pattern(
        _source
        + r" (?P<transfer>debited) "
        + MONEY
        + _date
        + r"\s*-\s*(?!transferred to|towards cash payment|pending|"
        r"declined|failed|reversed|balance|avl\b)"
        r"(?P<description>[A-Z][A-Z\x20]{1,60})\. Avl Bal INR\b"
    )
    _card_purchase = pattern(
        r"\btransaction has been done using your SBI debit card\."
        r"[^.]{0,80}?Terminal Owner Name "
        + DESCRIPTION
        + r" Terminal ID \w+ Date (?:& )?Time "
        r"(?P<date>[A-Z]{3,9} \d{1,2},? \d{4}), "
        r"(?P<time>\d{1,2}:\d{2}) Transaction Number (?P<reference>\d+) "
        r"Amount \((?P<currency>INR)\) "
        + AMOUNT
        + r" Last \d Digits? of card "
        + ACCOUNT
        + r" Transaction Type (?P<transfer>Purchase) Channel "
        r"(?P<channel>POS)\b"
    )
    _compact_credit = pattern(
        _source + r" (?P<has_credit>has credit for) "
        r"(?P<description>[\w][^\t\n]{0,159}?) of " + MONEY + _date
    )
    _deposit = pattern(
        _source
        + r" credited "
        + MONEY
        + _date
        + r"\s*-?\s*deposit by transfer from "
        + r"(?!(?:Avl|Avbl|Available) Bal(?:ance)?\b)"
        + DESCRIPTION
        + r"(?=[.,;]? (?:Avl|Avbl|Available) Bal(?:ance)?\b|"
        + END
        + ")"
    )
    _cheque = pattern(
        _source
        + r" (?P<transfer>debited) "
        + MONEY
        + _date
        + r"\s*-?\s*towards (?P<description>cash payment by cheque) "
        r"No[.:\s]*(?P<reference>\d+)\b"
    )
    _fund_transfer = pattern(
        r"\bTransaction Status (?P<transfer>Successful) Amount "
        + MONEY
        + r" Transaction Number (?P<reference>\d+) Date of Transaction "
        r"(?P<date>\d{1,2}\.\d{1,2}\.(?:\d{4}|\d{2})) Debit Account "
        + ACCOUNT
        + r" Beneficiary Name "
        + DESCRIPTION
        + r" Beneficiary Account Number\b"
    )
    _heading = pattern(r"\b(?:Amount|UTR|Date|Sender|Remitter|Account|A/c)\b")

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
                or reports(text, REVERSED)
                or reports(text, UNSUCCESSFUL)
            ):
                raise EmailReaderError("ambiguous_notification_event")
            raise NotificationExcludedError("beneficiary_credit_confirmation")

        if not debits:
            if not MOVEMENT.search(text) and re.search(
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


class SbiNotification(NotificationProcessor):
    """Use the same SBI bank layouts under the parent label."""

    subject = BankNotification.subject
    date_formats = BankNotification.date_formats
    instruction = pattern(
        r"\b(?:SI|scheduled|standing instruction) (?:fund )?transfer\b"
    )

    institution_code = "sbi_bank_account"
    statement_type = "bank_account"
    source_comments = "Standing instruction"
    sender_domains = ("sbi.co.in", "sbi.bank.in")
    _instruction_first = pattern(
        r"\b(?:AC|A/c|Account)\s*"
        + ACCOUNT
        + r" (?:is |has been )?debited for (?:SI|(?P<scheduled>scheduled)"
        r"|Standing Instruction) "
        r"(?:fund )?transfer (?:of )?"
        + MONEY
        + r" to "
        + DESCRIPTION
        + r" on (?P<date>\d{1,2}\.\d{1,2}\.(?:\d{4}|\d{2}))"
        r"[.,;]?\s+Ref(?:erence)?(?: No)?[.:\s]*"
        r"(?P<reference>[A-Z0-9]*\d[A-Z0-9]*)\b"
    )
    cue = pattern(r"\bdebited (?:by|for|with)\b")
    patterns = (
        pattern(
            r"\b(?:A/c|Account)(?: (?:No|Number))?\.?\s*"
            + ACCOUNT
            + r" (?:(?:is|was|has been) )?debited (?:by|for|with) "
            + MONEY
            + r" on (?P<date>\d{1,2}\.\d{1,2}\.(?:\d{4}|\d{2}))(?!\d)"
            r"(?: (?:towards|through|via|by|for))? "
            r"(?:SI|Standing Instruction) (?:fund )?transfer to "
            + DESCRIPTION
            + r"(?:[\s.,;(]+Ref(?:erence)?\b\.?(?:\s*(?:No|Number|ID)\b)?"
            r"[\s.:#-]*(?P<reference>(?=[A-Z]*\d)[A-Z0-9]+)|" + END + ")"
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
