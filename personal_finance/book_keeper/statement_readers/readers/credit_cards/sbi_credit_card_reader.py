"""SBI credit card statements with C/D amounts and account reconciliation.

Algorithm:
1. Detect SBI card and transaction-table markers from document content.
2. Read dated rows and verify any undated IGST debit against its fee.
3. Normalize C/D markers into canonical credits/debits without deduplication.
4. Reconcile transaction totals, outstanding balance, and available rewards.
"""

from __future__ import annotations

import re
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from book_keeper.statement_readers.exceptions import (
    ExtractionError,
    SbiCardRowError,
    SbiCardTaxError,
    StatementValidationError,
)
from book_keeper.statement_readers.models.financial_transaction import (
    FinancialTransaction,
)
from book_keeper.statement_readers.models.statement_context import (
    StatementContext,
)
from book_keeper.statement_readers.models.statement_result import (
    StatementResult,
)
from book_keeper.statement_readers.utils.dates import parse_date
from book_keeper.statement_readers.utils.money import (
    parse_money,
    signed_amount,
)
from book_keeper.statement_readers.utils.statement_pdf import (
    MONEY_PATTERN,
    document_text,
    require_match,
)
from book_keeper.statement_readers.utils.text import (
    clean_description,
    first_match,
)


class SbiCreditCardReader:
    """Extract SBI's dated credit-card rows and validate printed summaries."""

    _date_pattern = r"\d{2}\s+[A-Za-z]{3}\s+\d{2}"
    _transaction_pattern = re.compile(
        rf"^(?P<date>{_date_pattern})\s+(?P<description>.+?)\s+"
        rf"(?P<amount>{MONEY_PATTERN})\s+(?P<marker>[CD])$",
        re.I,
    )
    _tax_pattern = re.compile(
        r"^(?P<description>IGST\s+DB\s+@\s*(?P<rate>\d{1,2}(?:\.\d{1,2})?)%)"
        rf"\s+(?P<amount>{MONEY_PATTERN})\s+(?P<marker>D)$",
        re.I,
    )

    @property
    def reader_key(self) -> str:
        """Return the stable output grouping key."""

        return "sbi_credit_card"

    def can_read(self, context: StatementContext) -> bool:
        """Require SBI card identity and credit-card-specific table markers."""

        if not context.pdf_document.pdf.pages:
            return False
        text = context.pdf_document.pdf.pages[0].extract_text() or ""
        return (
            "SBI Card" in text
            and "Credit Card Number" in text
            and "ACCOUNT SUMMARY" in text
            and "Transaction Details" in text
            and "Statement Period:" in text
        )

    def read(self, context: StatementContext) -> StatementResult:
        """Read transaction tables and reconcile all available statement totals."""

        text = document_text(context)
        period = require_match(
            rf"for Statement Period:\s*({self._date_pattern})\s+to\s+({self._date_pattern})",
            text,
            "SBI card statement period",
            re.I,
        )
        start, end = (self._parse_date(value) for value in period.groups())
        if start > end:
            raise StatementValidationError(
                "SBI card statement period is reversed"
            )
        first_page = context.pdf_document.pdf.pages[0]
        first_page_text = (
            first_page.extract_text(x_tolerance=1, y_tolerance=3) or ""
        )
        account = first_match(r"\b((?:X{4}\s+){3}[X\d]{4})\b", first_page_text)
        account = re.sub(r"\s+", "", account) if account else None
        transactions: list[FinancialTransaction] = []
        table_count = 0
        for page_number, page in enumerate(context.pdf_document.pdf.pages, 1):
            page_text = page.extract_text(x_tolerance=1, y_tolerance=3) or ""
            if (
                "Transaction Details" not in page_text
                or "Amount" not in page_text
            ):
                continue
            for table in page.find_tables():
                rows = table.extract()
                if (
                    not rows
                    or len(rows[0]) != 3
                    or rows[0][0] != "Date"
                    or "Transaction Details" not in (rows[0][1] or "")
                    or "Amount" not in (rows[0][2] or "")
                ):
                    continue
                table_count += 1
                table_text = (
                    page.crop(table.bbox).extract_text(
                        x_tolerance=1,
                        y_tolerance=3,
                    )
                    or ""
                )
                previous = None
                first_after_header = False
                for raw_line in table_text.splitlines():
                    line = raw_line.strip()
                    first_purchase = first_after_header
                    first_after_header = line.startswith("TRANSACTIONS FOR ")
                    match = self._transaction_pattern.fullmatch(line)
                    if match:
                        previous = self._transaction(
                            context,
                            match,
                            account,
                            start,
                            end,
                            page_number,
                            first_purchase=first_purchase,
                        )
                        transactions.append(previous)
                        continue

                    # Only an immediately preceding dated row in this table
                    # can supply a date. Headers and tax lines break the link.
                    fee, previous = previous, None
                    if tax := self._tax_pattern.fullmatch(line):
                        transactions.append(
                            self._transaction(
                                context,
                                tax,
                                account,
                                start,
                                end,
                                page_number,
                                inherited_date=self._tax_date(tax, fee),
                            )
                        )
                    elif re.match(r"^\d{1,2}\s+", line) or re.search(
                        rf"{MONEY_PATTERN}\s+[CD]\s*$", line, re.I
                    ):
                        raise SbiCardRowError(
                            f"Malformed SBI card transaction on page {page_number}"
                        )
                    elif not (
                        not line.strip()
                        or line.startswith("Date ")
                        or line.startswith("for Statement Period:")
                        or first_after_header
                    ):
                        # Unrecognized continuation lines must not disappear.
                        raise SbiCardRowError(
                            f"Unsupported SBI card table line on page {page_number}"
                        )
        if not table_count or not transactions:
            raise ExtractionError(
                "Missing SBI card transaction table or dated rows"
            )
        summary = self._validate_summary(first_page_text, transactions)
        rewards = self._validate_rewards(first_page_text)
        return StatementResult(
            reader_key=self.reader_key,
            institution="SBI",
            source_type="credit_card",
            source_uri=context.statement_input.source_uri,
            account_identifier=account,
            transactions=transactions,
            metadata={
                "statement_period": [start.isoformat(), end.isoformat()],
                "summary": summary,
                "rewards_summary": rewards,
                "reported_debit_total": str(
                    Decimal(summary["purchases"])
                    + Decimal(summary["fees_taxes_interest"])
                ),
                "reported_credit_total": summary["credits"],
            },
        )

    @staticmethod
    def _tax_date(
        tax: re.Match[str], fee: FinancialTransaction | None
    ) -> date:
        """Require a fee debit and verify the printed tax to the paise."""

        if (
            fee is None
            or fee.direction != "debit"
            or not re.search(r"\b(?:fees?|charges?)\b", fee.description, re.I)
        ):
            raise SbiCardTaxError("SBI tax has no preceding fee debit")
        expected = (fee.amount * Decimal(tax["rate"]) / 100).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        if expected <= 0 or parse_money(tax["amount"]) != expected:
            raise SbiCardTaxError("SBI tax does not reconcile with its fee")
        return fee.transaction_date

    def _transaction(
        self,
        context: StatementContext,
        match: re.Match[str],
        account: str | None,
        start: date,
        end: date,
        page_number: int,
        *,
        inherited_date: date | None = None,
        first_purchase: bool = False,
    ) -> FinancialTransaction:
        """Normalize one fully parsed row, preserving source provenance."""

        transaction_date = inherited_date or self._parse_date(match["date"])
        metadata: dict[str, int | str] = {"page_number": page_number}
        if inherited_date is not None:
            metadata["date_source"] = "preceding_fee"
        # The first purchase under a cardholder heading can be dated one
        # day before the cycle. Preserve the printed date and require the
        # same exact debit/credit reconciliation as for every other row.
        if (
            first_purchase
            and match["marker"].upper() == "D"
            and (start - transaction_date).days == 1
        ):
            metadata["days_before_statement_period"] = 1
        elif not start <= transaction_date <= end:
            raise StatementValidationError(
                "SBI card transaction outside statement period"
            )
        amount = parse_money(match["amount"])
        direction = "credit" if match["marker"].upper() == "C" else "debit"
        description = clean_description(match["description"])
        reference = first_match(
            r"^PAYMENT RECEIVED\s+([A-Z0-9]+)$", description
        )
        return FinancialTransaction(
            source_uri=context.statement_input.source_uri,
            source_type="credit_card",
            institution="SBI",
            institution_key=self.reader_key,
            account_identifier=account,
            transaction_date=transaction_date,
            description=description,
            amount=amount,
            currency="INR",
            direction=direction,
            signed_amount=signed_amount(amount, direction),
            reference_number=reference,
            metadata=metadata,
        )

    @staticmethod
    def _parse_date(value: str) -> date:
        """Parse a printed SBI date with a sanitized diagnostic on failure."""

        try:
            return parse_date(re.sub(r"\s+", " ", value), "%d %b %y")
        except ValueError as exc:
            raise ExtractionError("Invalid SBI card statement date") from exc

    @staticmethod
    def _validate_summary(
        text: str,
        transactions: list[FinancialTransaction],
    ) -> dict[str, str]:
        """Check both transaction sides and the exact outstanding balance."""

        section = require_match(
            r"ACCOUNT SUMMARY\s+(.*?)(?:\n[^\n]*SUMMARY|\nDate Transaction)",
            text,
            "SBI account summary",
            re.S,
        )[1]
        if not all(
            label in section
            for label in ("Previous Balance", "Purchases", "Total Outstanding")
        ):
            raise ExtractionError("Unsupported SBI card summary columns")
        amounts = require_match(
            rf"^({MONEY_PATTERN})\s+({MONEY_PATTERN})\s+({MONEY_PATTERN})\s+"
            rf"({MONEY_PATTERN})\s+({MONEY_PATTERN})\s*$",
            section,
            "SBI card summary amounts",
            re.M,
        )
        opening, credits, purchases, fees, closing = map(
            parse_money, amounts.groups()
        )
        actual_debits = sum(
            (t.amount for t in transactions if t.direction == "debit"),
            Decimal(0),
        )
        actual_credits = sum(
            (t.amount for t in transactions if t.direction == "credit"),
            Decimal(0),
        )
        if actual_debits != purchases + fees or actual_credits != credits:
            raise StatementValidationError(
                "SBI card transaction totals mismatch"
            )
        calculated_balance = opening + actual_debits - actual_credits
        # This SBI layout displays whole-rupee outstanding balances. Exact
        # transaction totals must reconcile before accepting display rounding.
        rounded_balance = calculated_balance.quantize(
            Decimal("1"),
            rounding=ROUND_HALF_UP,
        )
        if closing not in {calculated_balance, rounded_balance}:
            raise StatementValidationError("SBI card closing balance mismatch")
        return {
            "opening_balance": str(opening),
            "credits": str(credits),
            "purchases": str(purchases),
            "fees_taxes_interest": str(fees),
            "closing_balance": str(closing),
            "due_rounding_adjustment": str(closing - calculated_balance),
        }

    @staticmethod
    def _validate_rewards(text: str) -> dict[str, int]:
        """Reconcile rewards without assigning statement-level points to rows."""

        if "REWARD SUMMARY" not in text:
            return {}
        section = require_match(
            r"REWARD SUMMARY\s+(.*?)\nDate Transaction",
            text,
            "SBI reward summary",
            re.S,
        )[1]
        points = require_match(
            r"^([\d,]+)\s+([\d,]+)\s+([\d,]+)\s+([\d,]+)(?:\s+.*)?$",
            section,
            "SBI reward summary points",
            re.M,
        )
        opening, earned, redeemed, closing = (
            int(value.replace(",", "")) for value in points.groups()
        )
        if opening + earned - redeemed != closing:
            raise StatementValidationError("SBI card reward balance mismatch")
        return {
            "opening_balance": opening,
            "earned": earned,
            "redeemed_expired_reversed": redeemed,
            "closing_balance": closing,
        }
