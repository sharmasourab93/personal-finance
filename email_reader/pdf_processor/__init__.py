"""Standalone PDF validation and password-removal adapter."""

from email_reader.core.errors import PdfProcessingError
from email_reader.pdf_processor.pdf_processor import PdfProcessor

__all__ = ["PdfProcessingError", "PdfProcessor"]
