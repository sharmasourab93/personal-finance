"""Reconcile one printed running balance series. No layout detection here."""

from dataclasses import replace
from datetime import date
from decimal import Decimal

from book_keeper.statement_readers.exceptions import (
    RunningBalanceError,
    StatementValidationError,
)
from book_keeper.statement_readers.models.statement_context import (
    StatementContext,
)
from book_keeper.statement_readers.models.statement_result import (
    StatementResult,
)
from book_keeper.statement_readers.readers.bank_accounts.bank_statement_builder import (
    BankStatementBuilder,
)
from book_keeper.statement_readers.utils.document_identity import document_key

# Half of the last printed place of a balance.
ROUNDING = Decimal("0.005")


class FundsLedgerBuilder(BankStatementBuilder):
    """Require a complete identity even for a validated week without activity."""

    def __init__(
        self,
        context: StatementContext,
        reader_key: str,
        institution: str,
        account_identifier: str,
        period: tuple[date, date],
    ):
        if (
            not period
            or len(period) != 2
            or any(type(d) is not date for d in period)
            or period[0] > period[1]
        ):
            raise StatementValidationError("Invalid ledger period")
        self._key = document_key(
            reader_key, account_identifier, *(d.isoformat() for d in period)
        )
        self._group = document_key(
            reader_key, account_identifier, "continuity"
        )
        super().__init__(
            context,
            reader_key,
            institution,
            account_identifier,
            period,
            source_type="broker_ledger",
        )

    def accept_rounded(
        self, debit: Decimal, credit: Decimal, balance: Decimal
    ) -> None:
        """Allow a balance rounded to two decimals after an exact amount.

        Call this before ``add``. The amount itself is stored as printed. The
        opening value moves by the same fraction, so the closing check holds.
        """
        if self._balance is None or self._opening is None:
            raise StatementValidationError("Missing opening balance")
        if abs(self._balance - debit + credit - balance) > ROUNDING:
            raise RunningBalanceError("Ledger running balance mismatch")
        adjusted = balance + debit - credit
        self._opening += adjusted - self._balance
        self._balance = adjusted

    def finish(self, *args, **kwargs) -> StatementResult:
        result = super().finish(*args, **kwargs)
        return replace(
            result,
            document_key=self._key,
            metadata={**result.metadata, "account_group": self._group},
        )
