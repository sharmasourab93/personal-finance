"""Synthetic regressions for previously rejected statement layouts."""

import json
from datetime import date
from decimal import Decimal
from unittest import TestCase
from unittest.mock import Mock

from book_keeper.book_keeper import (
    BookKeeper,
    MessageProcessingError,
    failure_code,
)
from book_keeper.database_writer.aurora_writer import AuroraWriter
from book_keeper.database_writer.serialization import encode_source_row
from book_keeper.ingestion_models import MessageReceipt, StatementClaim
from book_keeper.statement_readers.api import build_default_service
from book_keeper.statement_readers.exceptions import (
    ClosingBalanceError,
    DocumentReadError,
    ExtractionError,
    RunningBalanceError,
    SbiCardRowError,
    SbiCardTaxError,
    StatementValidationError,
    UnsupportedStatementError,
)
from book_keeper.statement_readers.readers.bank_accounts import (
    IciciBankStatementReader,
)
from book_keeper.statement_readers.readers.credit_cards import (
    SbiCreditCardReader,
)
from book_keeper.statement_readers.statement_extraction_service import (
    StatementExtractionService,
)
from book_keeper.statement_readers.utils.statement_pdf import ruled_bank_rows
from tests.book_keeper.samples import (
    SBI_CARD_SUMMARY,
    SBI_CARD_TRANSACTIONS,
    context_for,
    context_of,
    ruled_page,
    sbi_card_context,
)


def icici_context():
    """Model words spanning two columns but separate text in each crop."""
    return context_of(
        ruled_page(
            "ICICI BANK\nStatement of Transactions in Savings Account\n"
            "WITHDRAWALS\nTotal: 2.00 5.00 97.00",
            [
                "DATE",
                "REF",
                "PARTICULARS",
                "DEPOSITS",
                "WITHDRAWALS",
                "BALANCE",
            ],
            [
                ["01-09-2026", "", "B/F", "", "", "100.00"],
                ["03-09-2026", "00123", "Debit", "", "5.00", "95.00"],
                ["03-09-2026", "ABC", "Credit", "2.00", "", "97.00"],
            ],
            words=[
                dict(x0=1, x1=48, top=13, bottom=20, text="01-09-2026"),
                dict(x0=1, x1=75, top=33, bottom=40, text="03-09-202600123"),
                dict(x0=1, x1=76, top=53, bottom=60, text="03-09-2026ABC"),
                dict(x0=110, x1=160, top=53, bottom=60, text="03-09-2026"),
            ],
        )
    )


class IciciJoinedDateTests(TestCase):
    def test_numeric_and_alphabetic_references_preserve_distinct_rows(self):
        result = IciciBankStatementReader().read(icici_context())
        self.assertEqual(
            [
                (t.transaction_date, t.reference_number, t.signed_amount)
                for t in result.transactions
            ],
            [
                (date(2026, 9, 3), "00123", Decimal("5.00")),
                (date(2026, 9, 3), "ABC", Decimal("-2.00")),
            ],
        )

    def test_suffix_inside_date_column_is_not_a_joined_reference(self):
        context = icici_context()
        page = context.pdf_document.pdf.pages[0]
        page.extract_words.return_value[1]["x1"] = 49
        with self.assertRaises(RunningBalanceError) as caught:
            IciciBankStatementReader().read(context)
        self.assertEqual(
            failure_code(caught.exception), "running_balance_mismatch"
        )

    def test_missing_last_row_still_fails_closing_balance(self):
        context = icici_context()
        context.pdf_document.pdf.pages[0].extract_words.return_value.pop(2)
        with self.assertRaises(ClosingBalanceError) as caught:
            IciciBankStatementReader().read(context)
        self.assertEqual(
            failure_code(caught.exception), "closing_balance_mismatch"
        )

    def test_joined_date_must_agree_with_the_isolated_date_cell(self):
        context = icici_context()
        page = context.pdf_document.pdf.pages[0]
        page.extract_words.return_value[1]["text"] = "04-09-202600123"
        with self.assertRaisesRegex(ExtractionError, "Ambiguous ICICI date"):
            IciciBankStatementReader().read(context)

    def test_bob_does_not_adopt_icici_reference_layout(self):
        page = icici_context().pdf_document.pdf.pages[0]
        page.find_tables.return_value[0].extract.return_value[0][
            2
        ] = "NARRATION"
        self.assertEqual(len(ruled_bank_rows(page, "NARRATION")), 1)


FEE = "12 Sep 26 ANNUAL FEE 100.00 D\n"
TAX = "IGST DB @ 18.00% 18.00 D\n"
WITH_TAX = SBI_CARD_SUMMARY.replace("20.00 0.00 20.00", "20.00 118.00 138.00")
EMI = "12 Sep 26 FP EMI 01/06(EXCL TAX 9.00) 500.00 M\n"
INTEREST = "12 Sep 26 INTEREST ON EMI 50.00 D\n"
INTEREST_TAX = "IGST DB @ 18.00% 9.00 D\n"
CONVERSION = "14 Sep 26 TESTSHOP TO MERCHANT EMI 3,000.00\n"
WITH_EMI = SBI_CARD_SUMMARY.replace("20.00 0.00 20.00", "20.00 59.00 79.00")
REFUND = "31 Aug 26 ANNUAL FEE REVERSAL(EXCL TAX 18.00) 100.00 C\n"
REFUND_TAX = "IGST CR @ 18.00% 18.00 C\n"


class SbiTaxTests(TestCase):
    def test_first_purchase_preserves_printed_pre_cycle_date(self):
        lines = SBI_CARD_TRANSACTIONS.replace("10 Sep 26", "31 Aug 26")
        result = SbiCreditCardReader().read(sbi_card_context(lines))
        purchase = result.transactions[1]
        self.assertEqual(purchase.transaction_date, date(2026, 8, 31))
        self.assertEqual(purchase.metadata["days_before_statement_period"], 1)
        self.assertEqual(result.metadata["statement_period"][0], "2026-09-01")
        with self.assertRaisesRegex(
            StatementValidationError, "transaction totals"
        ):
            SbiCreditCardReader().read(
                sbi_card_context(lines.replace("10.00 D", "11.00 D"))
            )

    def test_pre_cycle_exception_is_limited_to_first_debit_after_header(self):
        for lines in (
            SBI_CARD_TRANSACTIONS.replace("10 Sep 26", "30 Aug 26"),
            SBI_CARD_TRANSACTIONS.replace("11 Sep 26", "31 Aug 26"),
            SBI_CARD_TRANSACTIONS.replace("03 Sep 26", "31 Aug 26"),
            SBI_CARD_TRANSACTIONS.replace(
                "10 Sep 26 Synthetic merchant 10.00 D",
                "31 Aug 26 Synthetic credit 10.00 C",
            ),
        ):
            with (
                self.subTest(lines=lines),
                self.assertRaisesRegex(
                    StatementValidationError, "outside statement period"
                ),
            ):
                SbiCreditCardReader().read(sbi_card_context(lines))

    def test_separate_tax_debit_records_date_provenance(self):
        result = SbiCreditCardReader().read(
            sbi_card_context(SBI_CARD_TRANSACTIONS + FEE + TAX, WITH_TAX)
        )
        self.assertEqual(len(result.transactions), 5)
        fee, tax = result.transactions[-2:]
        self.assertEqual(tax.transaction_date, fee.transaction_date)
        self.assertEqual(tax.signed_amount, Decimal("18.00"))
        self.assertEqual(tax.description, "IGST DB @ 18.00%")
        self.assertNotIn("date_source", fee.metadata)
        self.assertEqual(
            json.loads(encode_source_row(5, tax))["raw_fields"]["metadata"],
            {"page_number": 1, "date_source": "preceding_fee"},
        )

    def test_unsafe_tax_associations_are_rejected(self):
        for lines in (
            TAX,
            FEE.replace("ANNUAL FEE", "COFFEE") + TAX,
            FEE.replace(" D", " C") + TAX,
            FEE + "TRANSACTIONS FOR SOMEONE\n" + TAX,
            FEE + TAX + TAX,
            FEE + TAX.replace("18.00 D", "18.01 D"),
            FEE + TAX.replace("18.00%", "17.00%"),
        ):
            with self.subTest(lines=lines), self.assertRaises(SbiCardTaxError):
                SbiCreditCardReader().read(
                    sbi_card_context(SBI_CARD_TRANSACTIONS + lines, WITH_TAX)
                )

    def test_emi_lines_are_notes_outside_the_totals(self):
        lines = SBI_CARD_TRANSACTIONS + EMI + INTEREST + INTEREST_TAX
        result = SbiCreditCardReader().read(
            sbi_card_context(lines + CONVERSION, WITH_EMI)
        )
        self.assertEqual(len(result.transactions), 5)
        self.assertEqual(
            result.metadata["emi_notes"],
            [
                {
                    "kind": "installment",
                    "date": "2026-09-12",
                    "description": "FP EMI 01/06(EXCL TAX 9.00)",
                    "amount": "500.00",
                    "page_number": 1,
                },
                {
                    "kind": "conversion",
                    "date": "2026-09-14",
                    "description": "TESTSHOP TO MERCHANT EMI",
                    "amount": "3000.00",
                    "page_number": 1,
                },
            ],
        )
        self.assertNotIn(
            "emi_notes",
            SbiCreditCardReader().read(sbi_card_context()).metadata,
        )

    def test_unknown_emi_lines_are_rejected(self):
        for line in (
            EMI.replace("FP EMI", "OTHER EMI"),
            EMI.replace(" M\n", " X\n"),
            EMI.replace(" M\n", "\n"),
            CONVERSION.replace("MERCHANT EMI", "SOMETHING"),
            CONVERSION.replace("3,000.00", "3,000.00 M"),
        ):
            with self.subTest(line=line), self.assertRaises(SbiCardRowError):
                SbiCreditCardReader().read(
                    sbi_card_context(SBI_CARD_TRANSACTIONS + line)
                )
        with self.assertRaisesRegex(StatementValidationError, "EMI line"):
            SbiCreditCardReader().read(
                sbi_card_context(
                    SBI_CARD_TRANSACTIONS + EMI.replace("Sep", "Oct")
                )
            )

    def test_one_tax_line_can_cover_a_fee_and_emi_interest(self):
        summary = WITH_EMI.replace("59.00 79.00", "177.00 197.00")
        both = INTEREST_TAX.replace("9.00 D", "27.00 D")
        lines = SBI_CARD_TRANSACTIONS + FEE + EMI + INTEREST
        result = SbiCreditCardReader().read(
            sbi_card_context(lines + both, summary)
        )
        self.assertEqual(result.transactions[-1].amount, Decimal("27.00"))
        with self.assertRaises(SbiCardTaxError):
            SbiCreditCardReader().read(
                sbi_card_context(lines + both.replace("27.00", "27.01"))
            )
        # A purchase between them breaks the link.
        broken = lines.replace(EMI, "12 Sep 26 Synthetic merchant 10.00 D\n")
        with self.assertRaises(SbiCardTaxError):
            SbiCreditCardReader().read(sbi_card_context(broken + both))

    def test_refunded_fee_and_its_tax(self):
        lines = SBI_CARD_TRANSACTIONS.replace(
            "03 Sep 26 PAYMENT", REFUND + "03 Sep 26 PAYMENT"
        ).replace("TRANSACTIONS FOR", REFUND_TAX + "TRANSACTIONS FOR")
        summary = SBI_CARD_SUMMARY.replace(
            "100.05 100.00 20.00 0.00 20.00",
            "218.05 218.00 20.00 0.00 20.00",
        )
        result = SbiCreditCardReader().read(sbi_card_context(lines, summary))
        fee, _, tax = result.transactions[:3]
        self.assertEqual(fee.metadata["days_before_statement_period"], 1)
        self.assertEqual(tax.transaction_date, date(2026, 8, 31))
        self.assertEqual(tax.signed_amount, Decimal("-18.00"))
        for changed, error in (
            (lines.replace(REFUND, REFUND * 2), SbiCardTaxError),
            (lines.replace(REFUND, ""), SbiCardTaxError),
            (lines.replace("18.00 C", "18.01 C"), SbiCardTaxError),
            (lines.replace("31 Aug", "30 Aug"), StatementValidationError),
        ):
            with self.subTest(lines=changed), self.assertRaises(error):
                SbiCreditCardReader().read(sbi_card_context(changed, summary))

    def test_refunds_can_make_earned_points_negative(self):
        points = "1,000 20 10 1,010"
        summary = SBI_CARD_SUMMARY.replace(points, "1,000 -20 10 970")
        result = SbiCreditCardReader().read(sbi_card_context(summary=summary))
        self.assertEqual(result.metadata["rewards_summary"]["earned"], -20)
        with self.assertRaisesRegex(StatementValidationError, "reward"):
            SbiCreditCardReader().read(
                sbi_card_context(summary=summary.replace("970", "1,010"))
            )

    def test_split_table_heading_is_accepted(self):
        # A later page can repeat the heading over two lines.
        lines = SBI_CARD_TRANSACTIONS.replace(
            "11 Sep 26", "Transaction Details\nDate Amount ( ` )\n11 Sep 26"
        )
        result = SbiCreditCardReader().read(sbi_card_context(lines))
        self.assertEqual(len(result.transactions), 3)

    def test_undated_non_tax_row_and_credit_are_rejected(self):
        for line in ("Something else 18.00 D\n", TAX.replace(" D\n", " C\n")):
            with self.subTest(line=line), self.assertRaises(SbiCardRowError):
                SbiCreditCardReader().read(
                    sbi_card_context(SBI_CARD_TRANSACTIONS + FEE + line)
                )

    def test_tax_row_must_still_reconcile_with_summary(self):
        with self.assertRaisesRegex(
            StatementValidationError, "transaction totals"
        ):
            SbiCreditCardReader().read(
                sbi_card_context(SBI_CARD_TRANSACTIONS + FEE + TAX)
            )


class DocumentClassificationTests(TestCase):
    def test_only_strong_non_statement_markers_are_classified(self):
        registry = build_default_service()._reader_registry
        for text, code in (
            (
                "Terms of employment\nSalary and Compensation",
                "unsupported_employment_document",
            ),
            (
                "ICICI Bank\nAccount Opening\nCustomer Relationship Form",
                "unsupported_account_opening_form",
            ),
            ("ICICI Bank Salary Account Income Tax", "unsupported_statement"),
            ("", "unsupported_statement"),
        ):
            with self.subTest(code=code):
                with self.assertRaises(UnsupportedStatementError) as caught:
                    registry.resolve(context_for(text))
                self.assertEqual(failure_code(caught.exception), code)
                self.assertNotIn("renamed.pdf", str(caught.exception))

    def test_supported_statement_takes_priority_over_incidental_markers(self):
        context = sbi_card_context(
            summary="Terms of employment Salary Compensation\n"
            + SBI_CARD_SUMMARY
        )
        self.assertIsInstance(
            build_default_service()._reader_registry.resolve(context),
            SbiCreditCardReader,
        )

    def test_tracking_and_logs_use_fixed_codes_and_keep_io_retryable(self):
        receipt = MessageReceipt("queue", "message", 1)
        claim = StatementClaim("statement", "token")
        body = json.dumps(
            {
                "Records": [
                    {
                        "eventSource": "aws:s3",
                        "eventName": "ObjectCreated:Put",
                        "s3": {
                            "bucket": {"name": "test-bucket"},
                            "object": {
                                "key": "private/sample.pdf",
                                "versionId": "one",
                            },
                        },
                    }
                ]
            }
        )
        for error, code, status in (
            (SbiCardRowError, "sbi_card_unrecognized_row", "FAILED"),
            (SbiCardTaxError, "sbi_card_unverified_tax", "FAILED"),
            (ExtractionError, "extraction_failed", "FAILED"),
            (DocumentReadError, "document_read_failed", "RETRYABLE_FAILED"),
        ):
            with self.subTest(code=code):
                writer = Mock(spec=AuroraWriter)
                writer.receive_message.return_value = "owner"
                writer.claim_statement.return_value = claim
                reader = Mock(spec=StatementExtractionService)
                reader.extract_statement.side_effect = error("private")
                with self.assertLogs(
                    "book_keeper.book_keeper", "WARNING"
                ) as logs:
                    with self.assertRaises(MessageProcessingError) as failure:
                        BookKeeper(writer, reader).process_message(
                            receipt, body
                        )
                self.assertEqual(str(failure.exception), code)
                self.assertIn(code, str(logs.output))
                self.assertIn("sample.pdf", str(logs.output))
                self.assertNotIn("private", str(logs.output))
                writer.fail_statement.assert_called_once_with(
                    claim, status, code
                )
                self.assertEqual(
                    writer.update_message.call_args.args[2], status
                )
                self.assertEqual(
                    writer.update_message.call_args.kwargs["error_code"], code
                )
                writer.save_statement.assert_not_called()
