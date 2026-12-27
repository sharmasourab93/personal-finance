"""Standalone processors for extracted email documents."""

from email_reader.core.errors import PdfProcessingError
from email_reader.file_processor.mail_text_processor import MailTextProcessor
from email_reader.file_processor.notification_processor import (
    extract_notification,
)
from email_reader.file_processor.pdf_processor import PdfProcessor

__all__ = [
    "MailTextProcessor",
    "PdfProcessingError",
    "PdfProcessor",
    "extract_notification",
]
