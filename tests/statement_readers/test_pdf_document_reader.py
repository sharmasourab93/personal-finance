"""Distinguish missing configuration, incorrect passwords, and PDF failures."""

from unittest import TestCase
from unittest.mock import Mock, patch

from pdfminer.pdfdocument import PDFPasswordIncorrect
from pdfplumber.utils.exceptions import PdfminerException

from book_keeper.statement_readers.exceptions import (
    DocumentReadError,
    IncorrectPasswordError,
    MissingPasswordError,
)
from book_keeper.statement_readers.models.statement_input import StatementInput
from book_keeper.statement_readers.passwords.password_candidate import (
    PasswordCandidate,
)
from book_keeper.statement_readers.pdf.pdf_document_reader import (
    PdfDocumentReader,
)


class PdfDocumentReaderTests(TestCase):
    """Keep configuration errors actionable without exposing secrets or IDs."""

    def setUp(self) -> None:
        self.statement = StatementInput(
            "synthetic-private-id.pdf", b"synthetic"
        )

    def test_unencrypted_pdf_opens_without_password_configuration(
        self,
    ) -> None:
        pdf = Mock()
        with patch(
            "book_keeper.statement_readers.pdf.pdf_document_reader.pdfplumber.open",
            return_value=pdf,
        ) as opened:
            with PdfDocumentReader().open(self.statement, []) as document:
                self.assertIs(document.pdf, pdf)
                self.assertIsNone(document.password_provider_key)
        self.assertIsNone(opened.call_args.kwargs["password"])
        pdf.close.assert_called_once()

    def test_missing_password_has_configuration_guidance(self) -> None:
        errors = (
            PDFPasswordIncorrect(),
            PdfminerException(PDFPasswordIncorrect()),
        )
        for error in errors:
            with self.subTest(wrapper=type(error).__name__):
                with patch(
                    "book_keeper.statement_readers.pdf.pdf_document_reader.pdfplumber.open",
                    side_effect=error,
                ):
                    with self.assertRaises(MissingPasswordError) as caught:
                        PdfDocumentReader().open(self.statement, [])
                message = str(caught.exception)
                self.assertIn("STATEMENT_PASSWORDS", message)
                self.assertIn("config_path=", message)
                self.assertIn("passwords=", message)
                self.assertNotIn("synthetic-private-id", message)

    def test_nonempty_candidates_that_fail_report_incorrect_password(
        self,
    ) -> None:
        candidate = PasswordCandidate("synthetic", "synthetic-secret-marker")
        with patch(
            "book_keeper.statement_readers.pdf.pdf_document_reader.pdfplumber.open",
            side_effect=PdfminerException(PDFPasswordIncorrect()),
        ):
            with self.assertRaises(IncorrectPasswordError) as caught:
                PdfDocumentReader().open(self.statement, [candidate])
        self.assertNotIn(candidate.secret, str(caught.exception))
        self.assertNotIn("synthetic-private-id", str(caught.exception))

    def test_correct_later_candidate_is_passed_as_value_and_document_closed(
        self,
    ) -> None:
        pdf = Mock()
        candidates = [
            PasswordCandidate("first", "first-secret"),
            PasswordCandidate("second", "second-secret"),
        ]
        with patch(
            "book_keeper.statement_readers.pdf.pdf_document_reader.pdfplumber.open",
            side_effect=[
                PDFPasswordIncorrect(),
                PdfminerException(PDFPasswordIncorrect()),
                pdf,
            ],
        ) as opened:
            with PdfDocumentReader().open(
                self.statement, candidates
            ) as document:
                self.assertEqual(document.password_provider_key, "second")
        self.assertEqual(
            [call.kwargs["password"] for call in opened.call_args_list],
            [None, "first-secret", "second-secret"],
        )
        pdf.close.assert_called_once()

    def test_empty_candidate_is_reported_as_missing_configuration(
        self,
    ) -> None:
        with patch(
            "book_keeper.statement_readers.pdf.pdf_document_reader.pdfplumber.open",
            side_effect=PDFPasswordIncorrect(),
        ):
            with self.assertRaises(MissingPasswordError):
                PdfDocumentReader().open(
                    self.statement, [PasswordCandidate("empty", "")]
                )

    def test_other_pdf_errors_are_not_misreported_as_password_failures(
        self,
    ) -> None:
        errors = (
            ValueError("Synthetic invalid PDF"),
            PdfminerException(ValueError("Synthetic invalid PDF")),
        )
        for error in errors:
            with self.subTest(wrapper=type(error).__name__):
                with patch(
                    "book_keeper.statement_readers.pdf.pdf_document_reader.pdfplumber.open",
                    side_effect=error,
                ):
                    with self.assertRaises(DocumentReadError):
                        PdfDocumentReader().open(self.statement, [])
