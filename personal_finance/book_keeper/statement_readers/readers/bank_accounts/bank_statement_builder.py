"""Normalize bank rows and reconcile every movement against printed balances."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any, NoReturn

from book_keeper.statement_readers.exceptions import (
    ClosingBalanceError,
    RunningBalanceError,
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
from book_keeper.statement_readers.utils.money import signed_amount
from book_keeper.statement_readers.utils.text import clean_description


class BankStatementBuilder:
    """Accumulate transactions while enforcing bank balance identities."""

    def __init__(
        self,
        context: StatementContext,
        reader_key: str,
        institution: str,
        account_identifier: str | None,
        period: tuple[date, date] | None = None,
        *,
        source_type: str = "bank_account",
    ) -> None:
        """Create an accumulator for one account and optional statement period."""

        self._context = context
        self._reader_key = reader_key
        self._source_type = source_type
        self._institution = institution
        self._account_identifier = account_identifier
        self._period = period
        self._opening: Decimal | None = None
        self._balance: Decimal | None = None
        self._transactions: list[FinancialTransaction] = []

    def opening(self, balance: Decimal) -> None:
        """Record an opening or carried-forward balance."""

        if self._balance is not None and self._balance != balance:
            self._fail("carried-forward balance mismatch")
        if self._opening is None:
            self._opening = balance
        self._balance = balance

    def add(
        self,
        transaction_date: date,
        description: str,
        debit: Decimal,
        credit: Decimal,
        balance: Decimal,
        page_number: int,
        reference_number: str | None = None,
        value_date: date | None = None,
        *,
        raw_fields: dict[str, str | None] | None = None,
    ) -> None:
        """Validate and normalize one bank row without deduplicating repeats."""

        if self._balance is None:
            self._fail("missing opening balance")
        if (
            debit < 0
            or credit < 0
            or (debit and credit)
            or not (debit or credit)
        ):
            self._fail("expected exactly one positive debit or credit")
        if self._balance - debit + credit != balance:
            raise RunningBalanceError(
                f"Bank running balance mismatch on page {page_number}"
            )
        effective_date = value_date or transaction_date
        if (
            self._period
            and not self._period[0] <= effective_date <= self._period[1]
        ):
            self._fail(
                f"transaction outside statement period on page {page_number}"
            )
        description = clean_description(description)
        if not description:
            self._fail(f"missing transaction narration on page {page_number}")

        direction = "debit" if debit else "credit"
        amount = debit or credit
        self._transactions.append(
            FinancialTransaction(
                source_uri=self._context.statement_input.source_uri,
                source_type=self._source_type,
                institution=self._institution,
                institution_key=self._reader_key,
                account_identifier=self._account_identifier,
                transaction_date=transaction_date,
                description=description,
                amount=amount,
                currency="INR",
                direction=direction,
                signed_amount=signed_amount(amount, direction),
                reference_number=reference_number,
                metadata={
                    **(
                        {"reported_fields": dict(raw_fields)}
                        if raw_fields
                        else {}
                    ),
                    "page_number": page_number,
                    "balance": str(balance),
                    **(
                        {"value_date": value_date.isoformat()}
                        if value_date
                        else {}
                    ),
                },
            )
        )
        self._balance = balance

    def finish(
        self,
        closing_balance: Decimal,
        debit_total: Decimal | None = None,
        credit_total: Decimal | None = None,
        debit_count: int | None = None,
        credit_count: int | None = None,
    ) -> StatementResult:
        """Reconcile closing balance and any independently printed summaries."""

        if self._opening is None:
            self._fail("missing opening balance")
        if self._balance != closing_balance:
            raise ClosingBalanceError("Bank closing balance mismatch")
        actual_debit = sum(
            (t.amount for t in self._transactions if t.direction == "debit"),
            Decimal(0),
        )
        actual_credit = sum(
            (t.amount for t in self._transactions if t.direction == "credit"),
            Decimal(0),
        )
        if self._opening - actual_debit + actual_credit != closing_balance:
            self._fail("statement balance reconciliation failed")
        checks = (
            (debit_total, actual_debit, "debit total"),
            (credit_total, actual_credit, "credit total"),
            (
                debit_count,
                sum(t.direction == "debit" for t in self._transactions),
                "debit count",
            ),
            (
                credit_count,
                sum(t.direction == "credit" for t in self._transactions),
                "credit count",
            ),
        )
        for expected, actual, label in checks:
            if expected is not None and expected != actual:
                self._fail(f"{label} mismatch")
        metadata: dict[str, Any] = {
            "opening_balance": str(self._opening),
            "closing_balance": str(closing_balance),
            "debit_total": str(actual_debit),
            "credit_total": str(actual_credit),
            "running_balances_validated": len(self._transactions),
            "validated_empty": not self._transactions,
        }
        # Only printed figures can independently verify the stored rows.
        if debit_total is not None:
            metadata["reported_debit_total"] = str(debit_total)
        if credit_total is not None:
            metadata["reported_credit_total"] = str(credit_total)
        if debit_count is not None and credit_count is not None:
            metadata["reported_transaction_count"] = debit_count + credit_count
        if self._period:
            metadata["statement_period"] = [
                d.isoformat() for d in self._period
            ]
        return StatementResult(
            reader_key=self._reader_key,
            institution=self._institution,
            source_type=self._source_type,
            source_uri=self._context.statement_input.source_uri,
            account_identifier=self._account_identifier,
            transactions=self._transactions,
            metadata=metadata,
        )

    def _fail(self, message: str) -> NoReturn:
        """Raise a diagnostic without account identifiers or financial values."""

        raise StatementValidationError(
            f"{self._institution} bank statement: {message}"
        )
