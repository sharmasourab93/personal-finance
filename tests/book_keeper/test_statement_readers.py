"""Synthetic examples for complete readers and source-independent routing."""

from copy import deepcopy
from decimal import Decimal
from unittest import TestCase
from unittest.mock import Mock

from book_keeper.statement_readers.api import build_default_service
from book_keeper.statement_readers.exceptions import (
    ExtractionError,
    StatementValidationError,
    UnsupportedStatementError,
)
from book_keeper.statement_readers.models.statement_context import (
    StatementContext,
)
from book_keeper.statement_readers.models.statement_input import StatementInput
from book_keeper.statement_readers.readers.bank_accounts import (
    HdfcBankStatementReader,
    SbiBankStatementReader,
)
from book_keeper.statement_readers.readers.credit_cards.federal_credit_card_reader import (
    FederalCreditCardReader,
)
from book_keeper.statement_readers.readers.credit_cards.hdfc_credit_card_reader import (
    HdfcCreditCardReader,
)
from tests.book_keeper.samples import SCAPIA, context_for


class StatementReaderTests(TestCase):
    """Exercise direction markers, row coverage, and meaningful negative cases."""

    def test_hdfc_card_summary_allows_only_whole_rupee_due_rounding(
        self,
    ) -> None:
        words = [{"text": "PREVIOUS", "top": 10, "bottom": 20, "x0": 0}]
        for index, value in enumerate(
            ("100.05", "100.00", "50.33", "0.00", "50.00")
        ):
            words.append({"text": f"C{value}", "top": 30, "x0": index * 100})
        context = context_for("", words=words)
        transactions = [
            Mock(amount=Decimal("100.00"), direction="credit"),
            Mock(amount=Decimal("50.33"), direction="debit"),
        ]
        summary = HdfcCreditCardReader._validate_summary(context, transactions)
        self.assertEqual(summary["due_rounding_adjustment"], "-0.38")
        words[-1]["text"] = "C49.00"
        with self.assertRaisesRegex(
            StatementValidationError, "closing balance"
        ):
            HdfcCreditCardReader._validate_summary(context, transactions)
        words[-1]["text"] = "C50.00"
        transactions[-1].amount = Decimal("50.34")
        with self.assertRaisesRegex(
            StatementValidationError, "transaction totals"
        ):
            HdfcCreditCardReader._validate_summary(context, transactions)

    def test_scapia_signs_and_summary(self) -> None:
        reader = FederalCreditCardReader()
        context = context_for(SCAPIA)
        self.assertTrue(reader.can_read(context))
        result = reader.read(context)
        self.assertEqual(
            [t.signed_amount for t in result.transactions],
            [Decimal("120.00"), Decimal("-100.00")],
        )
        self.assertEqual(result.account_identifier, "XXXXXXXXXXXX1234")

    def test_scapia_missing_row_and_amount_mismatch_fail(self) -> None:
        for text in [
            SCAPIA.replace("₹120.00\n11-", "₹121.00\n11-"),
            SCAPIA.replace(
                "10-09-2026 · 10:30 Synthetic merchant ₹120.00\n", ""
            ),
        ]:
            with self.assertRaises(StatementValidationError):
                FederalCreditCardReader().read(context_for(text))

    def test_scapia_malformed_and_out_of_period_rows_fail(self) -> None:
        with self.assertRaises(ExtractionError):
            FederalCreditCardReader().read(
                context_for(
                    SCAPIA.replace(
                        "Synthetic merchant ₹120.00",
                        "Synthetic merchant unreadable",
                    )
                )
            )
        with self.assertRaises(StatementValidationError):
            FederalCreditCardReader().read(
                context_for(SCAPIA.replace("10-09-2026", "10-10-2026"))
            )

    def test_hdfc_bank_tables_reconcile_and_preserve_multiline_narration(
        self,
    ) -> None:
        text = """HDFC Bank Savings Account Details
Account Number : XXXX1234
Statement From : 01/09/2026 To 30/09/2026
Txn Date Narration Withdrawals Deposits Closing Balance
Opening Balance Debit Amount Credit Amount Closing Balance
100.00 10.00 20.00 110.00
Debit Count Credit Count
1 1
"""
        tables = [
            [
                [
                    "Txn Date",
                    "Narration",
                    "Withdrawals",
                    "Deposits",
                    "Closing Balance",
                ],
                [
                    "10/09/2026",
                    "Synthetic\nwithdrawal",
                    "10.00",
                    "0.00",
                    "90.00",
                ],
                ["11/09/2026", "Synthetic deposit", "0.00", "20.00", "110.00"],
            ]
        ]
        words = [
            {"x0": 50, "text": value} for value in ("10/09/2026", "11/09/2026")
        ]
        context = context_for(text, tables, words)
        reader = HdfcBankStatementReader()
        self.assertTrue(reader.can_read(context))
        self.assertEqual(
            reader.read(context).transactions[0].description,
            "Synthetic withdrawal",
        )
        broken = deepcopy(tables)
        broken[0].pop()
        with self.assertRaisesRegex(ExtractionError, "coverage"):
            reader.read(context_for(text, broken, words))

    def test_hdfc_bank_reads_an_overdrawn_balance(self) -> None:
        text = """HDFC Bank Savings Account Details
Account Number : XXXX1234
Statement From : 01/09/2026 To 30/09/2026
Txn Date Narration Withdrawals Deposits Closing Balance
Opening Balance Debit Amount Credit Amount Closing Balance
100.00 1,300.00 1,400.00 200.00
"""

        def context(withdrawal="1,300.00", balance="-1,200.00"):
            rows = [
                ["10/09/2026", "Payment", withdrawal, "0.00", balance],
                ["11/09/2026", "Deposit", "0.00", "1,400.00", "200.00"],
            ]
            heading = "Txn Date|Narration|Withdrawals|Deposits|Closing Balance"
            words = [{"x0": 50, "text": row[0]} for row in rows]
            return context_for(text, [[heading.split("|"), *rows]], words)

        reader = HdfcBankStatementReader()
        payment, _ = reader.read(context()).transactions
        self.assertEqual(payment.metadata["balance"], "-1200.00")
        # The sign must agree with the movement.
        with self.assertRaises(StatementValidationError):
            reader.read(context(balance="1,200.00"))
        # Only a balance can be negative.
        for changed in (
            context(withdrawal="-1,300.00"),
            context(balance="--1,200.00"),
        ):
            with self.assertRaises(ExtractionError):
                reader.read(changed)

    def test_hdfc_bank_accepts_a_month_without_transactions(self) -> None:
        text = """HDFC Bank Savings Account Details
Account Number : XXXX1234
Statement From : 01/09/2026 To 30/09/2026
Opening Balance Debit Amount Credit Amount Closing Balance
100.00 0.00 0.00 100.00
Debit Count Credit Count
0 0
"""
        reader = HdfcBankStatementReader()
        self.assertTrue(reader.can_read(context_for(text, [], [])))
        result = reader.read(context_for(text, [], []))
        self.assertEqual(result.transactions, [])
        self.assertIs(result.metadata["validated_empty"], True)
        self.assertEqual(
            result.metadata["statement_period"], ["2026-09-01", "2026-09-30"]
        )
        for old, new, error in (
            # Money moved, so a missing table is not a quiet month.
            ("0.00 0.00 100.00", "0.00 5.00 105.00", StatementValidationError),
            ("0.00 0.00 100.00", "5.00 5.00 100.00", StatementValidationError),
            # The table heading is there, but its rows were not found.
            (
                "Opening Balance Debit",
                "Txn Date Withdrawals\nOpening Balance Debit",
                ExtractionError,
            ),
        ):
            changed = context_for(text.replace(old, new), [], [])
            with self.subTest(new), self.assertRaises(error):
                reader.read(changed)
        counted = context_for(text.replace("0 0\n", "1 0\n"), [], [])
        self.assertFalse(reader.can_read(counted))

    def test_sbi_savings_table_ignores_fixed_deposit_summary(self) -> None:
        text = """SBIN0000001 TRANSACTION DETAILS
SAVINGS ACCOUNT
XXXX1234
Transaction Reference
Your Opening Balance on 01-09-26: 100.00
Your Closing Balance on 30-09-26: 90.00
"""
        tables = [
            [
                ["Account Type", "Account Number", "Deposit Amount"],
                ["Fixed Deposit", "XXXX2222", "500.00"],
            ],
            [
                [
                    "Date",
                    "Transaction Reference",
                    "",
                    "",
                    "",
                    "Credit",
                    "Debit",
                    "Balance",
                ],
                [
                    "Your Opening",
                    "Balance on 01-09-26:",
                    "",
                    "100.00",
                    "null",
                    "null",
                    "null",
                    "null",
                ],
                [
                    "10-09-26",
                    "Synthetic\nwithdrawal",
                    "",
                    "",
                    "null",
                    "0",
                    "10.00",
                    "90.00",
                ],
                [
                    "Your Closing Balance on 30-09-26:",
                    "",
                    "90.00",
                    "",
                    "",
                    "",
                    "",
                    "",
                ],
            ],
        ]
        context = context_for(text, tables, [{"x0": 20, "text": "10-09-26"}])
        reader = SbiBankStatementReader()
        self.assertTrue(reader.can_read(context))
        result = reader.read(context)
        self.assertEqual(len(result.transactions), 1)
        self.assertEqual(result.transactions[0].amount, Decimal("10.00"))

    def test_no_filename_only_card_detection(self) -> None:
        context = context_for("Unrelated document")
        context = StatementContext(
            StatementInput("6529_Retail_Rubyx.pdf", b""), context.pdf_document
        )
        with self.assertRaises(UnsupportedStatementError):
            build_default_service()._reader_registry.resolve(context)

    def test_service_empty_result_requires_reader_validation(self) -> None:
        service = build_default_service()
        with self.assertRaises(StatementValidationError):
            service._validate_result("synthetic", [])
        service._validate_result("synthetic", [], validated_empty=True)
