"""HDFC credit card statement reader.

Algorithm:
1. Detect HDFC statements from first-page text markers.
2. Extract selectable PDF text from each page.
3. Parse transaction rows using HDFC's date/time/amount pattern.
4. Convert each row into the canonical financial transaction schema.
5. Extract statement-level rewards metadata when present.
"""

from __future__ import annotations

import re
from decimal import Decimal
from typing import Any

from statement_readers.models.financial_transaction import FinancialTransaction
from statement_readers.models.statement_context import StatementContext
from statement_readers.models.statement_result import StatementResult
from statement_readers.utils.dates import parse_date
from statement_readers.utils.money import parse_money, signed_amount
from statement_readers.utils.text import (
    clean_description,
    clean_spaces,
    first_match,
)


class HdfcCreditCardReader:
    """Extracts transactions from HDFC credit card statements."""

    _reader_key = "hdfc_credit_card"
    _institution = "HDFC"
    _source_type = "credit_card"
    _currency = "INR"

    _transaction_pattern = re.compile(
        r"^(?P<date>\d{2}/\d{2}/\d{4})\|\s*"
        r"(?P<time>\d{2}:\d{2})\s+"
        r"(?P<description>.+?)\s+"
        r"(?P<credit>\+)?\s*C\s*"
        r"(?P<amount>[\d,]+\.\d{2})(?:\s+\S+)?$"
    )

    @property
    def reader_key(self) -> str:
        """Return the stable output grouping key."""

        return self._reader_key

    def can_read(self, context: StatementContext) -> bool:
        """Return whether the PDF has HDFC credit card markers."""

        first_page_text = self._page_text(context, 0)
        return (
            "HDFC Bank" in first_page_text
            or "Millennia Credit Card" in first_page_text
        )

    def read(self, context: StatementContext) -> StatementResult:
        """Extract canonical transactions from the HDFC statement."""

        all_text = "\n".join(
            page.extract_text(x_tolerance=1, y_tolerance=3) or ""
            for page in context.pdf_document.pdf.pages
        )
        account_identifier = first_match(
            r"Credit Card No\.\s*([A-Z0-9X]+)",
            all_text,
        )

        transactions: list[FinancialTransaction] = []

        for page_number, page in enumerate(context.pdf_document.pdf.pages, start=1):
            text = page.extract_text(x_tolerance=1, y_tolerance=3) or ""

            # HDFC transaction rows are already line-oriented in selectable text.
            for line in text.splitlines():
                transaction = self._parse_transaction_line(
                    context=context,
                    line=line,
                    account_identifier=account_identifier,
                    page_number=page_number,
                )
                if transaction is not None:
                    transactions.append(transaction)

        return StatementResult(
            reader_key=self.reader_key,
            institution=self._institution,
            source_type=self._source_type,
            source_uri=context.statement_input.source_uri,
            account_identifier=account_identifier,
            transactions=transactions,
            metadata={"rewards_summary": self._parse_rewards(all_text)},
        )

    def _parse_transaction_line(
        self,
        context: StatementContext,
        line: str,
        account_identifier: str | None,
        page_number: int,
    ) -> FinancialTransaction | None:
        """Parse one HDFC text line into a canonical transaction."""

        match = self._transaction_pattern.match(clean_spaces(line))
        if not match:
            return None

        amount = parse_money(match.group("amount"))
        direction = "credit" if match.group("credit") else "debit"
        description = clean_description(match.group("description"))

        # HDFC embeds payment reference numbers inside the description.
        reference_number = first_match(r"Ref#\s*([A-Z0-9]+)", description)

        return FinancialTransaction(
            source_uri=context.statement_input.source_uri,
            source_type=self._source_type,
            institution=self._institution,
            institution_key=self.reader_key,
            account_identifier=account_identifier,
            transaction_date=parse_date(match.group("date")),
            description=description,
            amount=amount,
            currency=self._currency,
            direction=direction,
            signed_amount=signed_amount(amount, direction),
            reward_points=None,
            reference_number=reference_number,
            metadata={
                "page_number": page_number,
                "transaction_time": match.group("time"),
            },
        )

    def _parse_rewards(self, text: str) -> dict[str, int]:
        """Parse HDFC statement-level rewards summary."""

        rewards: dict[str, int] = {}
        match = re.search(
            r"Reward Points Opening Balance Earned Disbursed "
            r"Adjusted/Lapsed\s+"
            r"([\d,]+)\s+([\d,]+)\s+([\d,]+)\s+([\d,]+)\s+([\d,]+)",
            text,
        )

        if match:
            rewards.update(
                {
                    "current_balance": self._parse_int(match.group(1)),
                    "opening_balance": self._parse_int(match.group(2)),
                    "earned": self._parse_int(match.group(3)),
                    "disbursed": self._parse_int(match.group(4)),
                    "adjusted_lapsed": self._parse_int(match.group(5)),
                }
            )

        expiry_match = re.search(
            r"POINTS EXPIRING IN 30 DAYS\s+([\d,]+)\s+IN 60 DAYS\s+([\d,]+)",
            text,
        )
        if expiry_match:
            rewards["expiring_in_30_days"] = self._parse_int(
                expiry_match.group(1)
            )
            rewards["expiring_in_60_days"] = self._parse_int(
                expiry_match.group(2)
            )

        return rewards

    @staticmethod
    def _parse_int(value: str) -> int:
        """Parse an integer that may contain thousands separators."""

        return int(value.replace(",", "").strip())

    @staticmethod
    def _page_text(context: StatementContext, page_index: int) -> str:
        """Return text for one page, or an empty string if missing."""

        pages = context.pdf_document.pdf.pages
        if page_index >= len(pages):
            return ""

        return pages[page_index].extract_text() or ""
