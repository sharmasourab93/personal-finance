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
from book_keeper.database_writer import AuroraWriter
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
from book_keeper.statement_readers.utils.statement_pdf import ruled_bank_rows
from tests.statement_readers.test_sbi_credit_card_reader import (
    SUMMARY,
    TRANSACTIONS,
    sbi_context,
)
from tests.statement_readers.test_statement_readers import context_for


def icici_context():
    """Model words spanning two columns but separate text in each crop."""
    context = context_for(
        "ICICI BANK\nStatement of Transactions in Savings Account\n"
        "WITHDRAWALS\nTotal: 2.00 5.00 97.00"
    )
    page = context.pdf_document.pdf.pages[0]
    cells = [(x, 0, x + 50, 10) for x in range(0, 300, 50)]
    table = Mock(rows=[Mock(cells=cells)])
    table.extract.return_value = [
        ["DATE", "REF", "PARTICULARS", "DEPOSITS", "WITHDRAWALS", "BALANCE"]
    ]
    page.find_tables.return_value = [table]
    page.horizontal_edges = [{"x0": 0, "top": y} for y in (10, 30, 50, 70)]
    page.extract_words.return_value = [
        dict(x0=1, x1=48, top=13, bottom=20, text="01-09-2026"),
        dict(x0=1, x1=75, top=33, bottom=40, text="03-09-202600123"),
        dict(x0=1, x1=76, top=53, bottom=60, text="03-09-2026ABC"),
        dict(x0=110, x1=160, top=53, bottom=60, text="03-09-2026"),
    ]
    values = [
        ["01-09-2026", "", "B/F", "", "", "100.00"],
        ["03-09-2026", "00123", "Debit", "", "5.00", "95.00"],
        ["03-09-2026", "ABC", "Credit", "2.00", "", "97.00"],
    ]

    def crop(bounds):
        left, top, _, _ = bounds
        cell = Mock()
        cell.extract_text.return_value = values[(top - 10) // 20][
            int(left // 50)
        ]
        return cell

    page.crop.side_effect = crop
    return context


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
WITH_TAX = SUMMARY.replace("20.00 0.00 20.00", "20.00 118.00 138.00")


class SbiTaxTests(TestCase):
    def test_first_purchase_preserves_printed_pre_cycle_date(self):
        lines = TRANSACTIONS.replace("10 Sep 26", "31 Aug 26")
        result = SbiCreditCardReader().read(sbi_context(lines))
        purchase = result.transactions[1]
        self.assertEqual(purchase.transaction_date, date(2026, 8, 31))
        self.assertEqual(purchase.metadata["days_before_statement_period"], 1)
        self.assertEqual(result.metadata["statement_period"][0], "2026-09-01")
        with self.assertRaisesRegex(
            StatementValidationError, "transaction totals"
        ):
            SbiCreditCardReader().read(
                sbi_context(lines.replace("10.00 D", "11.00 D"))
            )

    def test_pre_cycle_exception_is_limited_to_first_debit_after_header(self):
        for lines in (
            TRANSACTIONS.replace("10 Sep 26", "30 Aug 26"),
            TRANSACTIONS.replace("11 Sep 26", "31 Aug 26"),
            TRANSACTIONS.replace("03 Sep 26", "31 Aug 26"),
            TRANSACTIONS.replace(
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
                SbiCreditCardReader().read(sbi_context(lines))

    def test_separate_tax_debit_records_date_provenance(self):
        result = SbiCreditCardReader().read(
            sbi_context(TRANSACTIONS + FEE + TAX, WITH_TAX)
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
                    sbi_context(TRANSACTIONS + lines, WITH_TAX)
                )

    def test_undated_non_tax_row_and_credit_are_rejected(self):
        for line in ("Something else 18.00 D\n", TAX.replace(" D\n", " C\n")):
            with self.subTest(line=line), self.assertRaises(SbiCardRowError):
                SbiCreditCardReader().read(
                    sbi_context(TRANSACTIONS + FEE + line)
                )

    def test_tax_row_must_still_reconcile_with_summary(self):
        with self.assertRaisesRegex(
            StatementValidationError, "transaction totals"
        ):
            SbiCreditCardReader().read(sbi_context(TRANSACTIONS + FEE + TAX))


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
        context = sbi_context(
            summary="Terms of employment Salary Compensation\n" + SUMMARY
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
                                "key": "private.pdf",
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
                reader = Mock()
                reader.extract_statement.side_effect = error("private.pdf")
                with self.assertLogs(
                    "book_keeper.book_keeper", "WARNING"
                ) as logs:
                    with self.assertRaises(MessageProcessingError) as failure:
                        BookKeeper(writer, reader).process_message(
                            receipt, body
                        )
                self.assertEqual(str(failure.exception), code)
                self.assertIn(code, str(logs.output))
                self.assertNotIn("private.pdf", str(logs.output))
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
