"""Verify that BookKeeper accepts only unencrypted statements."""

from unittest import TestCase
from unittest.mock import Mock, patch

import pdfplumber
from pdfminer.pdfdocument import PDFPasswordIncorrect
from pdfplumber.utils.exceptions import PdfminerException

from book_keeper.statement_readers.exceptions import (
    DocumentReadError,
    EncryptedDocumentError,
)
from book_keeper.statement_readers.models.statement_input import StatementInput
from book_keeper.statement_readers.pdf.pdf_document_reader import (
    PdfDocumentReader,
)


class PdfDocumentReaderTests(TestCase):
    def setUp(self):
        self.statement = StatementInput("synthetic.pdf", b"synthetic")
        self.reader = PdfDocumentReader()

    def test_unencrypted_pdf_opens_once_without_credentials(self):
        pdf = Mock(spec=pdfplumber.PDF)
        pdf.doc = Mock(encryption=None)
        with patch("pdfplumber.open", return_value=pdf) as opened:
            with self.reader.open(self.statement) as document:
                self.assertIs(document.pdf, pdf)
        opened.assert_called_once()
        self.assertEqual(len(opened.call_args.args), 1)
        self.assertNotIn("password", opened.call_args.kwargs)
        pdf.close.assert_called_once()

    def test_rejects_encrypted_document_even_if_it_opens(self):
        pdf = Mock(spec=pdfplumber.PDF)
        pdf.doc = Mock(encryption=("key", {}))
        with patch("pdfplumber.open", return_value=pdf):
            with self.assertRaises(EncryptedDocumentError):
                self.reader.open(self.statement)
        pdf.close.assert_called_once()

    def test_parser_failures_are_classified_without_retrying(self):
        for error, expected in (
            (PDFPasswordIncorrect(), EncryptedDocumentError),
            (ValueError("invalid"), DocumentReadError),
        ):
            for cause in (error, PdfminerException(error)):
                with self.subTest(cause=type(cause).__name__):
                    with patch("pdfplumber.open", side_effect=cause) as opened:
                        with self.assertRaises(expected) as caught:
                            self.reader.open(self.statement)
                    self.assertIs(type(caught.exception), expected)
                    opened.assert_called_once()
