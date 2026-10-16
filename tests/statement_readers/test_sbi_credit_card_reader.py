"""Synthetic SBI card regressions; no private statement content is stored."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from unittest import TestCase
from unittest.mock import Mock

from book_keeper.statement_readers.api import build_default_service
from book_keeper.statement_readers.exceptions import (
    ExtractionError,
    StatementValidationError,
)
from book_keeper.statement_readers.models.statement_context import (
    StatementContext,
)
from book_keeper.statement_readers.models.statement_input import StatementInput
from book_keeper.statement_readers.readers.credit_cards import (
    SbiCreditCardReader,
)

TRANSACTIONS = """Date Transaction Details Amount ( ` )
for Statement Period: 01 Sep 26 to 30 Sep 26
03 Sep 26 PAYMENT RECEIVED TEST123 100.00 C
TRANSACTIONS FOR TEST HOLDER
10 Sep 26 Synthetic merchant 10.00 D
11 Sep 26 Synthetic merchant 10.00 D
"""

SUMMARY = """SBI Card
Credit Card Number
XXXX XXXX XXXX XX12
ACCOUNT SUMMARY
Additions
Payments,
Previous Balance Reversals & other Purchases & Other Fee, Taxes & Total Outstanding
( ` ) Credits ( ` ) Debits ( ` ) Interest Charges ( ` ) ( ` )
100.05 100.00 20.00 0.00 20.00
REWARD SUMMARY
Previous Balance Earned Redeemed/Expired Closing Balance Points Expiry Details
/Reversed
1,000 20 10 1,010 NA
"""


def sbi_context(
    table_text: str = TRANSACTIONS,
    summary: str = SUMMARY,
    source_uri: str = "renamed.pdf",
) -> StatementContext:
    """Supply an SBI table and its surrounding document as separate doubles."""

    page = Mock()
    page.extract_text.return_value = summary + table_text
    table = Mock(bbox=(0, 0, 500, 500))
    table.extract.return_value = [
        [
            "Date",
            "Transaction Details\nfor Statement Period: 01 Sep 26 to 30 Sep 26",
            "Amount ( ` )",
        ]
    ]
    page.find_tables.return_value = [table]
    page.crop.return_value.extract_text.return_value = table_text
    page.filter.return_value = page
    page.dedupe_chars.return_value = page
    return StatementContext(
        StatementInput(source_uri, b""),
        Mock(pdf=Mock(pages=[page])),
    )


class SbiCreditCardReaderTests(TestCase):
    """Verify precise signs, summaries, strict row coverage, and safe routing."""

    def test_complete_statement_preserves_repeats_and_serialization(
        self,
    ) -> None:
        reader = SbiCreditCardReader()
        context = sbi_context()
        self.assertTrue(reader.can_read(context))
        result = reader.read(context)
        self.assertEqual(result.reader_key, "sbi_credit_card")
        self.assertEqual(result.account_identifier, "XXXXXXXXXXXXXX12")
        self.assertEqual(len(result.transactions), 3)
        self.assertEqual(
            [t.signed_amount for t in result.transactions],
            [Decimal("-100.00"), Decimal("10.00"), Decimal("10.00")],
        )
        self.assertEqual(result.transactions[0].reference_number, "TEST123")
        self.assertEqual(
            result.transactions[1].transaction_date, date(2026, 9, 10)
        )
        self.assertEqual(result.transactions[1].to_dict()["amount"], 10.00)
        self.assertIsNone(result.transactions[1].reward_points)
        self.assertEqual(
            result.metadata["rewards_summary"]["closing_balance"], 1010
        )
        self.assertEqual(
            result.metadata["summary"]["due_rounding_adjustment"], "-0.05"
        )

    def test_registry_selects_card_from_content_without_filename(self) -> None:
        service = build_default_service()
        self.assertIsInstance(
            service._reader_registry.resolve(sbi_context()),
            SbiCreditCardReader,
        )
        context = sbi_context(summary="Unrelated bank account\n")
        self.assertFalse(SbiCreditCardReader().can_read(context))

    def test_missing_and_changed_transactions_fail_exact_totals(self) -> None:
        for text in (
            TRANSACTIONS.replace("11 Sep 26 Synthetic merchant 10.00 D\n", ""),
            TRANSACTIONS.replace("10.00 D", "10.01 D", 1),
            TRANSACTIONS.replace("100.00 C", "100.00 D"),
        ):
            with self.subTest(case=text[-20:]):
                with self.assertRaisesRegex(
                    StatementValidationError, "transaction totals"
                ):
                    SbiCreditCardReader().read(sbi_context(text))

    def test_bad_marker_missing_amount_and_continuation_fail(self) -> None:
        for text in (
            TRANSACTIONS.replace("10.00 D", "10.00 X", 1),
            TRANSACTIONS.replace("10.00 D", "unreadable D", 1),
            TRANSACTIONS.replace("11 Sep 26", "missing date", 1),
            TRANSACTIONS + "unrecognized narration continuation\n",
            TRANSACTIONS + "UNKNOWN FOR SOME MERCHANT\n",
        ):
            with self.subTest(case=text[-30:]):
                with self.assertRaises(ExtractionError):
                    SbiCreditCardReader().read(sbi_context(text))

    def test_out_of_period_and_invalid_calendar_date_fail(self) -> None:
        with self.assertRaisesRegex(
            StatementValidationError, "outside statement period"
        ):
            SbiCreditCardReader().read(
                sbi_context(TRANSACTIONS.replace("10 Sep 26", "10 Oct 26"))
            )
        with self.assertRaisesRegex(ExtractionError, "Invalid SBI"):
            SbiCreditCardReader().read(
                sbi_context(TRANSACTIONS.replace("10 Sep 26", "31 Sep 26"))
            )
        with self.assertRaisesRegex(StatementValidationError, "reversed"):
            SbiCreditCardReader().read(
                sbi_context(
                    TRANSACTIONS.replace(
                        "01 Sep 26 to 30 Sep 26", "30 Sep 26 to 01 Sep 26"
                    )
                )
            )

    def test_closing_balance_and_reward_mismatches_fail(self) -> None:
        with self.assertRaisesRegex(
            StatementValidationError, "closing balance"
        ):
            SbiCreditCardReader().read(
                sbi_context(
                    summary=SUMMARY.replace(
                        "20.00 0.00 20.00", "20.00 0.00 21.00"
                    )
                )
            )
        with self.assertRaisesRegex(
            StatementValidationError, "reward balance"
        ):
            SbiCreditCardReader().read(
                sbi_context(summary=SUMMARY.replace("1,010", "1,011"))
            )

    def test_missing_summary_fields_and_table_fail(self) -> None:
        for summary in (
            SUMMARY.replace("ACCOUNT SUMMARY", "UNKNOWN"),
            SUMMARY.replace("100.05 100.00 20.00 0.00 20.00", "unreadable"),
            SUMMARY.replace("1,000 20 10 1,010 NA", "unreadable"),
        ):
            with self.assertRaises(ExtractionError):
                SbiCreditCardReader().read(sbi_context(summary=summary))
        context = sbi_context()
        context.pdf_document.pdf.pages[0].find_tables.return_value = []
        with self.assertRaisesRegex(
            ExtractionError, "Missing SBI card transaction table"
        ):
            SbiCreditCardReader().read(context)

    def test_fees_and_taxes_are_included_in_debit_reconciliation(self) -> None:
        text = TRANSACTIONS + "12 Sep 26 Synthetic fee and tax 5.00 D\n"
        summary = SUMMARY.replace("20.00 0.00 20.00", "20.00 5.00 25.00")
        self.assertEqual(
            len(
                SbiCreditCardReader()
                .read(sbi_context(text, summary))
                .transactions
            ),
            4,
        )

    def test_cross_year_period_and_absent_rewards(self) -> None:
        text = TRANSACTIONS.replace(
            "01 Sep 26 to 30 Sep 26", "15 Dec 25 to 14 Jan 26"
        )
        text = (
            text.replace("03 Sep 26", "20 Dec 25")
            .replace("10 Sep 26", "01 Jan 26")
            .replace("11 Sep 26", "02 Jan 26")
        )
        summary = SUMMARY.split("REWARD SUMMARY", 1)[0]
        result = SbiCreditCardReader().read(sbi_context(text, summary))
        self.assertEqual(
            result.metadata["statement_period"], ["2025-12-15", "2026-01-14"]
        )
        self.assertEqual(result.metadata["rewards_summary"], {})
