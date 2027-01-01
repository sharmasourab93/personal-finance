"""HDFC credit card statement reader.

Algorithm:
1. Detect HDFC statements from first-page text markers.
2. Extract selectable PDF text from each page.
3. Parse transaction rows using HDFC's date/time/amount pattern.
4. Convert each row into the canonical financial transaction schema.
5. Extract statement-level rewards metadata when present.
6. Reconcile transactions against the printed financial summary.
"""

from __future__ import annotations

import re
from decimal import ROUND_HALF_UP, Decimal

from book_keeper.statement_readers.exceptions import (
    ExtractionError,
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
from book_keeper.statement_readers.utils.text import (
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
    _legacy_row = re.compile(
        r"^(?P<date>\d{2}/\d{2}/\d{4})\s+(?P<description>.+?)\s+"
        r"(?P<amount>[\d,]+\.\d{2})(?:\s+(?P<credit>Cr))?$",
        re.I,
    )
    _legacy_summary = re.compile(
        r"Account Summary\s+Opening Payment/ Purchase/ Finance\s+"
        r"Total Dues\s+Balance Credits [^\n]+ Charges\s+"
        r"((?:[\d,]+\.\d{2} ){4}[\d,]+\.\d{2})$",
        re.M,
    )

    # The older layout is not known to print its limit in this way.
    _limit_pattern = re.compile(
        r"^TOTAL CREDIT LIMIT\n\(Including Cash\) AVAILABLE CREDIT LIMIT "
        r"AVAILABLE CASH LIMIT[^\n]*\n(?:[^\n]*\n)?"
        r"C([\d,]+(?:\.\d{2})?) -?C[^\n ]+ -?C[^\n ]+$",
        re.M,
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
            and "Credit Card Statement" in first_page_text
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
        legacy = bool(self._legacy_summary.search(self._page_text(context, 0)))

        for page_number, page in enumerate(
            context.pdf_document.pdf.pages, start=1
        ):
            text = page.extract_text(x_tolerance=1, y_tolerance=3) or ""

            # HDFC transaction rows are already line-oriented in selectable text.
            for line in text.splitlines():
                transaction = self._parse_transaction_line(
                    context=context,
                    line=line,
                    account_identifier=account_identifier,
                    page_number=page_number,
                    legacy=legacy,
                )
                if transaction is not None:
                    transactions.append(transaction)
                elif re.match(r"^\d{2}/\d{2}/\d{4}\|", line) or (
                    legacy and re.match(r"^\d{2}/\d{2}/\d{4}\b", line.strip())
                ):
                    raise ExtractionError(
                        f"Unrecognized HDFC credit card row on page {page_number}"
                    )

        summary = self._validate_summary(context, transactions)
        # It is not part of the totals, so a statement without it is valid.
        limit = self._limit_pattern.search(all_text)

        return StatementResult(
            reader_key=self.reader_key,
            institution=self._institution,
            source_type=self._source_type,
            source_uri=context.statement_input.source_uri,
            account_identifier=account_identifier,
            transactions=transactions,
            metadata={
                "rewards_summary": self._parse_rewards(all_text),
                "summary": summary,
                "reported_debit_total": str(
                    Decimal(summary["purchases"])
                    + Decimal(summary["finance_charges"])
                ),
                "reported_credit_total": summary["credits"],
                **(
                    {"credit_limit": str(parse_money(limit[1]))}
                    if limit
                    else {}
                ),
            },
        )

    @classmethod
    def _summary_cells(cls, context: StatementContext) -> list[Decimal]:
        """Both layouts print opening, credits, purchases, finance and due."""
        page = context.pdf_document.pdf.pages[0]
        legacy = cls._legacy_summary.search(cls._page_text(context, 0))
        if legacy:
            return [parse_money(value) for value in legacy[1].split()]
        words = page.extract_words(x_tolerance=1, y_tolerance=1)
        headers = [word for word in words if word["text"] == "PREVIOUS"]
        if not headers:
            raise ExtractionError(
                "Missing HDFC credit card reconciliation summary"
            )
        header = headers[0]
        cells = sorted(
            (
                word
                for word in words
                if header["bottom"] < word["top"] < header["bottom"] + 40
                and re.fullmatch(r"C[\d,]+\.\d{2}", word["text"])
            ),
            key=lambda word: word["x0"],
        )
        if len(cells) != 5:
            raise ExtractionError("Invalid HDFC credit card summary columns")
        return [parse_money(word["text"][1:]) for word in cells]

    @classmethod
    def _validate_summary(
        cls,
        context: StatementContext,
        transactions: list[FinancialTransaction],
    ) -> dict[str, str]:
        """Reconcile the same five summary cells for both layouts."""
        opening, credits, purchases, finance, closing = cls._summary_cells(
            context
        )
        actual_debits = sum(
            (t.amount for t in transactions if t.direction == "debit"),
            Decimal(0),
        )
        actual_credits = sum(
            (t.amount for t in transactions if t.direction == "credit"),
            Decimal(0),
        )
        if actual_debits != purchases + finance or actual_credits != credits:
            raise StatementValidationError(
                "HDFC credit card transaction totals mismatch"
            )
        calculated_balance = opening + actual_debits - actual_credits
        # HDFC prints the amount due rounded to a whole rupee in this layout.
        # Row-level debit and credit totals above must still match exactly.
        rounded_due = calculated_balance.quantize(
            Decimal("1"), rounding=ROUND_HALF_UP
        )
        if closing not in {calculated_balance, rounded_due}:
            raise StatementValidationError(
                "HDFC credit card closing balance mismatch"
            )
        return {
            "opening_balance": str(opening),
            "purchases": str(purchases),
            "credits": str(credits),
            "finance_charges": str(finance),
            "closing_balance": str(closing),
            "due_rounding_adjustment": str(closing - calculated_balance),
        }

    def _parse_transaction_line(
        self,
        context: StatementContext,
        line: str,
        account_identifier: str | None,
        page_number: int,
        legacy: bool = False,
    ) -> FinancialTransaction | None:
        """Parse one HDFC text line into a canonical transaction."""

        pattern = self._legacy_row if legacy else self._transaction_pattern
        match = pattern.match(clean_spaces(line))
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
                "transaction_time": match.groupdict().get("time"),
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
