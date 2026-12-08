"""Standalone, in-memory PDF validation and password removal."""

from __future__ import annotations

import logging
from io import BytesIO
from typing import TYPE_CHECKING

from email_reader.core.errors import PdfProcessingError

if TYPE_CHECKING:
    from pypdf import PdfReader, PdfWriter

# Malformed parser objects may contain document snippets. Application callers
# report our fixed failure codes instead of third-party diagnostics.
_library_logger = logging.getLogger("pypdf")
_library_logger.addHandler(logging.NullHandler())
_library_logger.propagate = False


class PdfProcessor:
    """Validate and unlock PDFs independently of providers and persistence."""

    @staticmethod
    def _reader(pdf_bytes: bytes) -> PdfReader:
        """Open nonempty bytes in the strict parser and guard its errors."""
        if not isinstance(pdf_bytes, bytes) or not pdf_bytes:
            raise PdfProcessingError("invalid_pdf")
        try:
            from pypdf import PdfReader
        except ImportError:
            raise PdfProcessingError("pdf_library_unavailable") from None
        try:
            return PdfReader(BytesIO(pdf_bytes), strict=True)
        except Exception:
            raise PdfProcessingError("invalid_pdf") from None

    @staticmethod
    def _validate_pages(reader: PdfReader) -> None:
        """Check that every page and its content stream are readable."""

        try:
            if not reader.pages:
                raise PdfProcessingError("empty_pdf")
            for page in reader.pages:
                # Access lazy page fields to catch decoding errors here.
                _ = page.mediabox
                contents = page.get_contents()
                if contents is not None:
                    contents.get_data()
                    _ = contents.operations
        except PdfProcessingError:
            raise
        except Exception:
            raise PdfProcessingError("unreadable_pdf") from None

    def is_encrypted(self, pdf_bytes: bytes) -> bool:
        """Read the PDF's encryption flag."""

        reader = self._reader(pdf_bytes)
        try:
            return bool(reader.is_encrypted)
        except Exception:
            raise PdfProcessingError("invalid_pdf") from None

    def validate_pdf(self, pdf_bytes: bytes) -> None:
        """Require an unencrypted PDF with readable pages."""
        reader = self._reader(pdf_bytes)
        if reader.is_encrypted:
            raise PdfProcessingError("encrypted_pdf_rejected")
        self._validate_pages(reader)

    @staticmethod
    def _copy_title(reader: PdfReader, writer: PdfWriter) -> None:
        """Preserve the document title in both supported metadata locations."""
        from pypdf.errors import LimitReachedError, PdfReadError
        from pypdf.xmp import XmpInformation

        metadata = reader.metadata
        title = metadata.title_raw if metadata is not None else None
        if isinstance(title, str):
            writer.add_metadata({"/Title": title})

        # An unreadable optional XMP packet need not prevent page recovery.
        try:
            source_xmp = reader.xmp_metadata
            localized_titles = (
                source_xmp.dc_title if source_xmp is not None else None
            )
        except LimitReachedError, PdfReadError:
            return
        if localized_titles:
            output_xmp = XmpInformation.create()
            output_xmp.dc_title = localized_titles
            writer.xmp_metadata = output_xmp

    def unlock_pdf(
        self, pdf_bytes: bytes, password: str | None = None
    ) -> bytes:
        """Return readable, unencrypted bytes using the supplied password."""
        reader = self._reader(pdf_bytes)
        if not reader.is_encrypted:
            self._validate_pages(reader)
            return pdf_bytes
        if not isinstance(password, str) or not password:
            raise PdfProcessingError("pdf_password_unavailable")
        try:
            unlocked = reader.decrypt(password)
        except Exception:
            raise PdfProcessingError("pdf_decryption_failed") from None
        if not unlocked:
            raise PdfProcessingError("pdf_password_invalid")

        self._validate_pages(reader)
        readable_pdf = self._rewrite_unencrypted(reader)
        # Reopen the rewritten bytes to confirm the output is usable.
        self.validate_pdf(readable_pdf)
        return readable_pdf

    def _rewrite_unencrypted(self, reader: PdfReader) -> bytes:
        """Copy decrypted pages and the title into a fresh PDF."""
        try:
            from pypdf import PdfWriter

            output = BytesIO()
            writer = PdfWriter()
            # Copying the pages decrypts their referenced reader objects.
            for page in reader.pages:
                writer.add_page(page)
            self._copy_title(reader, writer)
            writer.write(output)
            readable_pdf = output.getvalue()
            writer.close()
        except Exception:
            raise PdfProcessingError("pdf_rewrite_failed") from None
        return readable_pdf
