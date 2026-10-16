"""PDF document adapters used by statement readers."""

from book_keeper.statement_readers.pdf.pdf_document import PdfDocument
from book_keeper.statement_readers.pdf.pdf_document_reader import (
    PdfDocumentReader,
)

__all__ = ["PdfDocument", "PdfDocumentReader"]
