"""Scapia Federal credit card statements with signed payment markers."""

from __future__ import annotations

import re
from decimal import Decimal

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
from book_keeper.statement_readers.utils.statement_pdf import (
    MONEY_PATTERN,
    document_text,
    require_match,
)
from book_keeper.statement_readers.utils.text import (
    clean_description,
    first_match,
)


class FederalCreditCardReader:
    """Extract Scapia rows and reconcile both sides to the account summary."""

    _transaction_pattern = re.compile(
        rf"^(?P<date>\d{{2}}-\d{{2}}-\d{{4}})\s*[·•]?\s*(?P<time>\d{{2}}:\d{{2}})\s+"
        rf"(?P<description>.+?)\s+(?P<credit>\+)?₹\s*(?P<amount>{MONEY_PATTERN})$"
    )

    @property
    def reader_key(self) -> str:
        """Return the stable output grouping key."""

        return "federal_credit_card"

    def can_read(self, context: StatementContext) -> bool:
        """Identify the Scapia product and transaction section."""

        text = document_text(context)
        return (
            "Scapia Federal Credit Card" in text
            and "Your Transactions" in text
        )

    def read(self, context: StatementContext) -> StatementResult:
        """Extract dated rows and validate dates and the account summary."""

        text = document_text(context)
        account = first_match(r"[Xx*]{8,}(\d{4})", text)
        account = f"XXXXXXXXXXXX{account}" if account else None
        period = require_match(
            r"(\d{2}\s+[A-Za-z]{3}\s+\d{4})\s*-\s*(\d{2}\s+[A-Za-z]{3}\s+\d{4})",
            text,
            "Scapia statement period",
        )
        start, end = (
            parse_date(value, "%d %b %Y") for value in period.groups()
        )
        transactions: list[FinancialTransaction] = []
        for page_number, page in enumerate(context.pdf_document.pdf.pages, 1):
            page_text = page.extract_text(x_tolerance=1, y_tolerance=3) or ""
            if "Your Transactions" not in page_text:
                continue
            for line in page_text.splitlines():
                if not re.match(r"^\d{2}-\d{2}-\d{4}", line):
                    continue
                match = self._transaction_pattern.fullmatch(line)
                if not match:
                    raise ExtractionError(
                        f"Unrecognized Scapia transaction on page {page_number}"
                    )
                amount = parse_money(match["amount"])
                direction = "credit" if match["credit"] else "debit"
                transaction_date = parse_date(match["date"], "%d-%m-%Y")
                if not start <= transaction_date <= end:
                    raise StatementValidationError(
                        "Scapia transaction outside statement period"
                    )
                transactions.append(
                    FinancialTransaction(
                        source_uri=context.statement_input.source_uri,
                        source_type="credit_card",
                        institution="Federal",
                        institution_key=self.reader_key,
                        account_identifier=account,
                        transaction_date=transaction_date,
                        description=clean_description(match["description"]),
                        amount=amount,
                        currency="INR",
                        direction=direction,
                        signed_amount=signed_amount(amount, direction),
                        metadata={
                            "page_number": page_number,
                            "transaction_time": match["time"],
                        },
                    )
                )
        summary = {}
        for key, label in {
            "opening_balance": "Previous balance",
            "credits": "Payments and refunds",
            "transactions": "Transactions",
            "cash": "Cash withdrawal",
            "fees": "Fees and interest",
            "closing_balance": "New balance",
        }.items():
            match = require_match(
                rf"^{label}\s+[+-]?₹\s*({MONEY_PATTERN})\s*$",
                text,
                f"Scapia {key}",
                re.M | re.I,
            )
            summary[key] = parse_money(match[1])
        debit_total = sum(
            (t.amount for t in transactions if t.direction == "debit"),
            Decimal(0),
        )
        credit_total = sum(
            (t.amount for t in transactions if t.direction == "credit"),
            Decimal(0),
        )
        expected_debits = (
            summary["transactions"] + summary["cash"] + summary["fees"]
        )
        if (
            debit_total != expected_debits
            or credit_total != summary["credits"]
        ):
            raise StatementValidationError(
                "Scapia transaction totals mismatch"
            )
        if (
            summary["opening_balance"] + debit_total - credit_total
            != summary["closing_balance"]
        ):
            raise StatementValidationError("Scapia closing balance mismatch")
        return StatementResult(
            reader_key=self.reader_key,
            institution="Federal",
            source_type="credit_card",
            source_uri=context.statement_input.source_uri,
            account_identifier=account,
            transactions=transactions,
            metadata={
                "summary": {key: str(value) for key, value in summary.items()},
                "reported_debit_total": str(expected_debits),
                "reported_credit_total": str(summary["credits"]),
                "statement_period": [start.isoformat(), end.isoformat()],
            },
        )
