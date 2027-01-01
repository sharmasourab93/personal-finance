"""Synthetic SBI card regressions; no private statement content is stored."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from unittest import TestCase

from book_keeper.statement_readers.api import build_default_service
from book_keeper.statement_readers.exceptions import (
    ExtractionError,
    StatementValidationError,
)
from book_keeper.statement_readers.readers.credit_cards import (
    SbiCreditCardReader,
)
from tests.book_keeper.samples import (
    SBI_CARD_SUMMARY,
    SBI_CARD_TRANSACTIONS,
    sbi_card_context,
)


class SbiCreditCardReaderTests(TestCase):
    """Verify precise signs, summaries, strict row coverage, and safe routing."""

    def test_complete_statement_preserves_repeats_and_serialization(
        self,
    ) -> None:
        reader = SbiCreditCardReader()
        context = sbi_card_context()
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

    def test_printed_credit_limit_is_stored(self) -> None:
        limits = (
            "Credit Limit ( ` ) (including cash) "
            "Cash Limit ( ` )(as part of credit limit) Statement Date\n"
            "1,00,000.00 30,000.00 30 Sep 2026\n"
            "Available Credit Limit ( ` ) Available Cash Limit ( ` ) "
            "Payment Due Date\n"
            "90,000.00 20,000.00 20 Oct 2026\n"
        )
        reader = SbiCreditCardReader()
        for printed, expected in (
            (limits, "100000.00"),
            # Only what is left of the limit must not be taken for the limit.
            (limits.split("\n", 2)[2], None),
            ("", None),
        ):
            with self.subTest(expected=expected):
                result = reader.read(
                    sbi_card_context(
                        summary=SBI_CARD_SUMMARY.replace(
                            "ACCOUNT SUMMARY", printed + "ACCOUNT SUMMARY"
                        )
                    )
                )
                self.assertEqual(result.metadata.get("credit_limit"), expected)

    def test_registry_selects_card_from_content_without_filename(self) -> None:
        service = build_default_service()
        self.assertIsInstance(
            service._reader_registry.resolve(sbi_card_context()),
            SbiCreditCardReader,
        )
        context = sbi_card_context(summary="Unrelated bank account\n")
        self.assertFalse(SbiCreditCardReader().can_read(context))

    def test_missing_and_changed_transactions_fail_exact_totals(self) -> None:
        for text in (
            SBI_CARD_TRANSACTIONS.replace(
                "11 Sep 26 Synthetic merchant 10.00 D\n", ""
            ),
            SBI_CARD_TRANSACTIONS.replace("10.00 D", "10.01 D", 1),
            SBI_CARD_TRANSACTIONS.replace("100.00 C", "100.00 D"),
        ):
            with self.subTest(case=text[-20:]):
                with self.assertRaisesRegex(
                    StatementValidationError, "transaction totals"
                ):
                    SbiCreditCardReader().read(sbi_card_context(text))

    def test_bad_marker_missing_amount_and_continuation_fail(self) -> None:
        for text in (
            SBI_CARD_TRANSACTIONS.replace("10.00 D", "10.00 X", 1),
            SBI_CARD_TRANSACTIONS.replace("10.00 D", "unreadable D", 1),
            SBI_CARD_TRANSACTIONS.replace("11 Sep 26", "missing date", 1),
            SBI_CARD_TRANSACTIONS + "unrecognized narration continuation\n",
            SBI_CARD_TRANSACTIONS + "UNKNOWN FOR SOME MERCHANT\n",
        ):
            with self.subTest(case=text[-30:]):
                with self.assertRaises(ExtractionError):
                    SbiCreditCardReader().read(sbi_card_context(text))

    def test_out_of_period_and_invalid_calendar_date_fail(self) -> None:
        with self.assertRaisesRegex(
            StatementValidationError, "outside statement period"
        ):
            SbiCreditCardReader().read(
                sbi_card_context(
                    SBI_CARD_TRANSACTIONS.replace("10 Sep 26", "10 Oct 26")
                )
            )
        with self.assertRaisesRegex(ExtractionError, "Invalid SBI"):
            SbiCreditCardReader().read(
                sbi_card_context(
                    SBI_CARD_TRANSACTIONS.replace("10 Sep 26", "31 Sep 26")
                )
            )
        with self.assertRaisesRegex(StatementValidationError, "reversed"):
            SbiCreditCardReader().read(
                sbi_card_context(
                    SBI_CARD_TRANSACTIONS.replace(
                        "01 Sep 26 to 30 Sep 26", "30 Sep 26 to 01 Sep 26"
                    )
                )
            )

    def test_closing_balance_and_reward_mismatches_fail(self) -> None:
        with self.assertRaisesRegex(
            StatementValidationError, "closing balance"
        ):
            SbiCreditCardReader().read(
                sbi_card_context(
                    summary=SBI_CARD_SUMMARY.replace(
                        "20.00 0.00 20.00", "20.00 0.00 21.00"
                    )
                )
            )
        with self.assertRaisesRegex(
            StatementValidationError, "reward balance"
        ):
            SbiCreditCardReader().read(
                sbi_card_context(
                    summary=SBI_CARD_SUMMARY.replace("1,010", "1,011")
                )
            )

    def test_missing_summary_fields_and_table_fail(self) -> None:
        for summary in (
            SBI_CARD_SUMMARY.replace("ACCOUNT SUMMARY", "UNKNOWN"),
            SBI_CARD_SUMMARY.replace(
                "100.05 100.00 20.00 0.00 20.00", "unreadable"
            ),
            SBI_CARD_SUMMARY.replace("1,000 20 10 1,010 NA", "unreadable"),
        ):
            with self.assertRaises(ExtractionError):
                SbiCreditCardReader().read(sbi_card_context(summary=summary))
        context = sbi_card_context()
        context.pdf_document.pdf.pages[0].find_tables.return_value = []
        with self.assertRaisesRegex(
            ExtractionError, "Missing SBI card transaction table"
        ):
            SbiCreditCardReader().read(context)

    def test_fees_and_taxes_are_included_in_debit_reconciliation(self) -> None:
        text = (
            SBI_CARD_TRANSACTIONS + "12 Sep 26 Synthetic fee and tax 5.00 D\n"
        )
        summary = SBI_CARD_SUMMARY.replace(
            "20.00 0.00 20.00", "20.00 5.00 25.00"
        )
        self.assertEqual(
            len(
                SbiCreditCardReader()
                .read(sbi_card_context(text, summary))
                .transactions
            ),
            4,
        )

    def test_cross_year_period_and_absent_rewards(self) -> None:
        text = SBI_CARD_TRANSACTIONS.replace(
            "01 Sep 26 to 30 Sep 26", "15 Dec 25 to 14 Jan 26"
        )
        text = (
            text.replace("03 Sep 26", "20 Dec 25")
            .replace("10 Sep 26", "01 Jan 26")
            .replace("11 Sep 26", "02 Jan 26")
        )
        summary = SBI_CARD_SUMMARY.split("REWARD SUMMARY", 1)[0]
        result = SbiCreditCardReader().read(sbi_card_context(text, summary))
        self.assertEqual(
            result.metadata["statement_period"], ["2025-12-15", "2026-01-14"]
        )
        self.assertEqual(result.metadata["rewards_summary"], {})
