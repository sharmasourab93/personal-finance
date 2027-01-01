"""Synthetic regressions for mixed statement layouts and related documents."""

from decimal import Decimal
from unittest import TestCase
from unittest.mock import Mock

from pdfplumber.page import Page

from book_keeper.book_keeper import _failure_status, failure_code
from book_keeper.statement_readers.exceptions import (
    ExtractionError,
    StatementValidationError,
    UnsupportedStatementError,
)
from book_keeper.statement_readers.readers.bank_accounts import (
    SbiBankStatementReader,
)
from book_keeper.statement_readers.readers.credit_cards.hdfc_credit_card_reader import (
    HdfcCreditCardReader,
)
from book_keeper.statement_readers.readers.credit_cards.icici_credit_card_reader import (
    IciciCreditCardReader,
)
from book_keeper.statement_readers.registry.reader_registry import (
    ReaderRegistry,
)
from tests.book_keeper.samples import context_for


class LegacyHdfcTests(TestCase):
    statement = """HDFC Bank Credit Card Statement
Account Summary
Opening Payment/ Purchase/ Finance
Total Dues
Balance Credits Adjustments Charges
100.00 20.00 1,000.00 5.00 1,085.00
Domestic Transactions
Date Transaction Description Amount (in Rs.)
01/02/2026 Store 12 1,000.00
02/02/2026 Finance charge 5.00
03/02/2026 Payment Ref#ABC123 20.00 Cr"""

    def test_legacy_credits_finance_and_time(self):
        result = HdfcCreditCardReader().read(context_for(self.statement))
        self.assertEqual(
            [t.signed_amount for t in result.transactions],
            [Decimal("1000"), Decimal("5"), Decimal("-20")],
        )
        self.assertEqual(result.transactions[-1].reference_number, "ABC123")
        self.assertIsNone(
            result.transactions[0].metadata.get("transaction_time")
        )
        self.assertEqual(result.metadata["reported_debit_total"], "1005.00")

    def test_printed_credit_limit_is_stored(self):
        for row, expected in (
            ("C1,00,000 C90,000 C40,000", "100000"),
            ("C1,00,000 -C500 C0", "100000"),
            # Only what is left of the limit must not be taken for the limit.
            ("C90,000 C40,000", None),
        ):
            with self.subTest(row=row):
                result = HdfcCreditCardReader().read(
                    context_for(
                        "TOTAL CREDIT LIMIT\n(Including Cash) AVAILABLE CREDIT "
                        "LIMIT AVAILABLE CASH LIMIT MINIMUM DUE DUE DATE\n"
                        f"C100.00 01 Jan, 2026\n{row}\n{self.statement}"
                    )
                )
                self.assertEqual(result.metadata.get("credit_limit"), expected)
        result = HdfcCreditCardReader().read(context_for(self.statement))
        self.assertNotIn("credit_limit", result.metadata)

    def test_malformed_row_and_changed_summary_fail(self):
        with self.assertRaises(ExtractionError):
            HdfcCreditCardReader().read(
                context_for(self.statement + "\n04/02/2026 broken")
            )
        with self.assertRaises(StatementValidationError):
            HdfcCreditCardReader().read(
                context_for(self.statement.replace("5.00\n03/", "6.00\n03/"))
            )


class SbiLayoutTests(TestCase):
    footer = "Visithttps://sbi.co.in Contact support 5 of 6"

    def read(self, footer, extra="", before=False):
        text = """SBIN0000001 TRANSACTION DETAILS
Transaction Reference
Your Opening Balance on 01-09-26: 100.00
Your Closing Balance on 30-09-26: 90.00"""
        table = [
            ["Date", "Transaction Reference", "Credit", "Debit", "Balance"],
            ["02-09-26", "Store", "", "10.00", "90.00"],
        ]
        table.insert(1 if before else 2, [footer, None, None, extra, None])
        return SbiBankStatementReader().read(
            context_for(text, [table], [{"text": "02-09-26", "x0": 20}])
        )

    def test_dated_rows_survive_contact_footer(self):
        result = self.read(self.footer)
        self.assertEqual(len(result.transactions), 1)
        self.assertEqual(result.transactions[0].amount, Decimal("10.00"))

    def test_unknown_rows_and_footers_with_money_are_rejected(self):
        for args in [
            ("Unknown",),
            (self.footer, "1.00"),
            (self.footer, "", True),
            (self.footer.replace("Contact", "10.00"),),
        ]:
            with self.subTest(args=args), self.assertRaises(ExtractionError):
                self.read(*args)

    def test_only_known_supporting_documents_receive_specific_codes(self):
        for text, code in [
            (
                "We certify interest on deposits, tax deducted for financial year",
                "unsupported_interest_certificate",
            ),
            (
                "SBI Card EMI amortization schedule principal tenure",
                "unsupported_emi_schedule",
            ),
            ("SBI Card EMI payments interest", "unsupported_statement"),
        ]:
            with (
                self.subTest(code=code),
                self.assertRaises(UnsupportedStatementError) as caught,
            ):
                ReaderRegistry([]).resolve(context_for(text))
            self.assertEqual(failure_code(caught.exception), code)
            self.assertEqual(_failure_status(caught.exception), "FAILED")


class SplitIciciTests(TestCase):
    header = "Date SerNo. Transaction Details Reward Points Amount\n"

    def context(self, total=3):
        ctx = context_for(
            "ICICI Bank Credit Card Reward Points\n"
            "Previous Balance Purchases / Charges Cash Advances Payments / Credits\n"
            "0.00 10.00 0.00 5.00\nSPENDS OVERVIEW "
            + self.header
            + f"Total Points earned* {total}\n"
        )
        cover = ctx.pdf_document.pdf.pages[0]
        cover.chars = []
        first = context_for(
            self.header + "01/01/2026 12345678 Shop 3 10.00"
        ).pdf_document.pdf.pages[0]
        second = context_for(
            self.header + "02/01/2026 12345678 Refund 0 5.00 CR"
        ).pdf_document.pdf.pages[0]
        for page, pts, x, value in [
            (first, "3", 456, "10.00"),
            (second, "0", 407, "5.00"),
        ]:
            page.chars = []
            page.extract_words.return_value = [
                {"text": pts, "x0": x - 5, "x1": x},
                {"text": value, "x0": 530, "x1": 555},
            ]
        cover.crop.return_value = first
        ctx.pdf_document.pdf.pages.append(second)
        return ctx

    def test_cover_and_next_page_reconcile_with_shared_reference(self):
        result = IciciCreditCardReader().read(self.context())
        self.assertEqual(
            [t.signed_amount for t in result.transactions], [10, -5]
        )
        self.assertEqual(
            [t.metadata["page_number"] for t in result.transactions], [1, 2]
        )
        self.assertEqual(result.metadata["reported_credit_total"], "5.00")

    def test_credit_limit_needs_the_same_visible_figure(self):
        printed = (
            "Credit Limit (Including cash) Available Credit (Including cash) "
            "Cash Limit Available Cash\nInterest will be charged if your\n"
            "total due `{} `90,000.00 `10,000.00 `10,000.00\n"
        )
        for visible, expected in (
            ("1,00,000.00", "100000.00"),
            ("2,00,000.00", None),
            ("AR,RRR.RR", None),
        ):
            with self.subTest(visible=visible):
                ctx = self.context()
                cover = ctx.pdf_document.pdf.pages[0]
                text = cover.extract_text.return_value
                hidden = Mock(spec=Page)
                hidden.extract_text.return_value = (
                    printed.format("1,00,000.00") + text
                )
                cover.dedupe_chars.return_value = hidden
                cover.extract_text.return_value = (
                    printed.format(visible) + text
                )
                result = IciciCreditCardReader().read(ctx)
                self.assertEqual(result.metadata.get("credit_limit"), expected)

    def test_custom_font_beats_hidden_amount_and_rejects_bad_glyph(self):
        ctx = self.context()
        first = ctx.pdf_document.pdf.pages[0].crop.return_value
        first.extract_text.return_value = (
            self.header + "01/01/2026 12345678 Shop 3 99.00"
        )
        first.chars = [
            {"fontname": "VartaSet3", "x0": 510 + i * 4, "top": 410, "text": c}
            for i, c in enumerate("RA.AA")
        ]
        result = IciciCreditCardReader().read(ctx)
        self.assertEqual(result.transactions[0].amount, Decimal("10.00"))
        first.chars[0]["text"] = "?"
        with self.assertRaises(ExtractionError):
            IciciCreditCardReader().read(ctx)

    def test_reject_misaligned_amount_or_wrong_debit_total(self):
        ctx = self.context()
        cover, second = ctx.pdf_document.pdf.pages
        second.extract_words.return_value[-1]["text"] = "9.00"
        with self.assertRaises(ExtractionError):
            IciciCreditCardReader().read(ctx)
        second.extract_words.return_value[-1]["text"] = "5.00"
        cover.extract_text.return_value = (
            cover.extract_text.return_value.replace("10.00", "11.00")
        )
        with self.assertRaises(StatementValidationError):
            IciciCreditCardReader().read(ctx)

    def test_extra_points_stay_on_statement_only_after_column_checks(self):
        ctx = self.context(total=8)
        result = IciciCreditCardReader().read(ctx)
        self.assertEqual(
            result.metadata["rewards_summary"]["unallocated_points"], 5
        )
        self.assertEqual(
            [t.reward_points for t in result.transactions], [3, 0]
        )
        ctx.pdf_document.pdf.pages[-1].extract_words.return_value[0][
            "text"
        ] = "1"
        with self.assertRaises(StatementValidationError):
            IciciCreditCardReader().read(ctx)
        with self.assertRaises(StatementValidationError):
            IciciCreditCardReader().read(self.context(total=2))
