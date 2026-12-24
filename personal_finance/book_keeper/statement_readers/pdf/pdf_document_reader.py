"""Open unencrypted PDFs supplied by the email reader."""

from __future__ import annotations

import logging
from io import BytesIO

import pdfplumber
from pdfminer.pdfdocument import PDFEncryptionError
from pdfplumber.utils.exceptions import PdfminerException

from book_keeper.statement_readers.exceptions import (
    DocumentReadError,
    EncryptedDocumentError,
)
from book_keeper.statement_readers.models.statement_input import StatementInput
from book_keeper.statement_readers.pdf.pdf_document import PdfDocument

# Layout and text extraction can log raw PDF operands long after open().
# Keep parser logs out of the application log and Python's stderr fallback.
for _name in ("pdfminer", "pdfplumber"):
    _parser_logger = logging.getLogger(_name)
    _parser_logger.addHandler(logging.NullHandler())
    _parser_logger.propagate = False


class PdfDocumentReader:
    """Open each statement once and reject encrypted input before parsing."""

    def open(self, statement_input: StatementInput) -> PdfDocument:
        """Return a document that can be read without unlocking it."""
        try:
            pdf = pdfplumber.open(BytesIO(statement_input.content))
        except Exception as exc:
            # pdfplumber can wrap the underlying pdfminer error in its args.
            causes = exc.args if isinstance(exc, PdfminerException) else (exc,)
            if any(isinstance(cause, PDFEncryptionError) for cause in causes):
                raise EncryptedDocumentError(
                    "Expected an unencrypted PDF statement"
                ) from None
            raise DocumentReadError("Could not open PDF statement") from exc

        # Some encrypted PDFs permit opening without any credentials.
        if pdf.doc.encryption is not None:
            pdf.close()
            raise EncryptedDocumentError(
                "Expected an unencrypted PDF statement"
            )
        return PdfDocument(pdf=pdf)
