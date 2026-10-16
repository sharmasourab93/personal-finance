"""Synthetic regression coverage for bank normalization and reconciliation."""

from datetime import date
from decimal import Decimal
from unittest import TestCase
from unittest.mock import Mock

from book_keeper.statement_readers.exceptions import StatementValidationError
from book_keeper.statement_readers.models.statement_context import (
    StatementContext,
)
from book_keeper.statement_readers.models.statement_input import StatementInput
from book_keeper.statement_readers.readers.bank_accounts.bank_statement_builder import (
    BankStatementBuilder,
)
from book_keeper.statement_readers.utils.statement_pdf import (
    balance_cell,
    money_cell,
    period_from_text,
)


class BankStatementBuilderTests(TestCase):
    """Keep direction, precision, repeated movements, and failure semantics stable."""

    def setUp(self) -> None:
        context = StatementContext(
            StatementInput("synthetic.pdf", b""), Mock()
        )
        self.builder = BankStatementBuilder(
            context,
            "test_bank_account",
            "Test",
            "XXXX1234",
            (date(2026, 9, 1), date(2026, 9, 30)),
        )

    def add(self, debit: str, credit: str, balance: str, **kwargs) -> None:
        self.builder.add(
            kwargs.pop("transaction_date", date(2026, 9, 10)),
            "Synthetic movement",
            Decimal(debit),
            Decimal(credit),
            Decimal(balance),
            1,
            **kwargs,
        )

    def test_precise_signs_and_legitimate_repeated_transactions(self) -> None:
        self.builder.opening(Decimal("10.30"))
        self.add("0.10", "0", "10.20")
        self.add("0.10", "0", "10.10")
        self.add("0", "0.20", "10.30")
        result = self.builder.finish(
            Decimal("10.30"), Decimal("0.20"), Decimal("0.20"), 2, 1
        )
        self.assertEqual(len(result.transactions), 3)
        self.assertEqual(
            [t.signed_amount for t in result.transactions],
            [Decimal("0.10"), Decimal("0.10"), Decimal("-0.20")],
        )
        self.assertEqual(result.transactions[0].to_dict()["amount"], 0.10)

    def test_each_running_balance_must_reconcile(self) -> None:
        self.builder.opening(Decimal("100.00"))
        with self.assertRaisesRegex(
            StatementValidationError, "running balance mismatch"
        ):
            self.add("10.00", "0", "95.00")

    def test_missing_opening_is_rejected(self) -> None:
        with self.assertRaisesRegex(
            StatementValidationError, "missing opening"
        ):
            self.add("1", "0", "9")

    def test_invalid_debit_credit_cells_are_rejected(self) -> None:
        for debit, credit in [("0", "0"), ("1", "1"), ("-1", "0")]:
            with self.subTest(debit=debit, credit=credit):
                self.builder.opening(Decimal("10"))
                with self.assertRaises(StatementValidationError):
                    self.add(debit, credit, "10")

    def test_summary_mismatch_is_rejected(self) -> None:
        self.builder.opening(Decimal("10"))
        self.add("1", "0", "9")
        for kwargs in [
            {"debit_total": Decimal("2")},
            {"debit_count": 2},
            {"credit_total": Decimal("1")},
            {"credit_count": 1},
        ]:
            with self.subTest(check=list(kwargs)):
                with self.assertRaisesRegex(
                    StatementValidationError, "mismatch"
                ):
                    self.builder.finish(Decimal("9"), **kwargs)

    def test_closing_mismatch_is_rejected(self) -> None:
        self.builder.opening(Decimal("10"))
        self.add("1", "0", "9")
        with self.assertRaises(StatementValidationError):
            self.builder.finish(Decimal("10"))

    def test_period_mismatch_is_rejected(self) -> None:
        self.builder.opening(Decimal("10"))
        with self.assertRaisesRegex(
            StatementValidationError, "outside statement period"
        ):
            self.add("0", "1", "11", transaction_date=date(2026, 10, 1))

    def test_value_date_preserves_next_day_posting(self) -> None:
        self.builder.opening(Decimal("10"))
        self.add(
            "0",
            "1",
            "11",
            transaction_date=date(2026, 10, 1),
            value_date=date(2026, 9, 30),
        )
        transaction = self.builder.finish(Decimal("11")).transactions[0]
        self.assertEqual(transaction.transaction_date, date(2026, 10, 1))
        self.assertEqual(transaction.metadata["value_date"], "2026-09-30")
        self.assertIsNone(transaction.posted_date)

    def test_empty_statement_requires_verified_balances(self) -> None:
        self.builder.opening(Decimal("10"))
        result = self.builder.finish(
            Decimal("10"), debit_count=0, credit_count=0
        )
        self.assertTrue(result.metadata["validated_empty"])
        self.assertEqual(result.transactions, [])

    def test_overdraft_and_carried_forward_balances(self) -> None:
        self.builder.opening(Decimal("-5"))
        self.add("0", "10", "5")
        self.builder.opening(Decimal("5"))
        self.assertEqual(
            self.builder.finish(Decimal("5")).metadata["opening_balance"], "-5"
        )
        with self.assertRaisesRegex(
            StatementValidationError, "carried-forward"
        ):
            self.builder.opening(Decimal("6"))

    def test_money_cells_and_periods(self) -> None:
        self.assertEqual(balance_cell("1,234.50 Dr"), Decimal("-1234.50"))
        self.assertEqual(balance_cell("1,234.50 Cr"), Decimal("1234.50"))
        self.assertEqual(money_cell("0"), Decimal(0))
        self.assertEqual(money_cell(None), Decimal(0))
        for month in ("Sep", "September"):
            self.assertEqual(
                period_from_text(
                    f"for the period {month} 01, 2026 - {month} 30, 2026"
                ),
                (date(2026, 9, 1), date(2026, 9, 30)),
            )
