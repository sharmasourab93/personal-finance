"""Validate and unlock PDFs in memory."""

from __future__ import annotations

import logging
from io import BytesIO
from typing import TYPE_CHECKING

from email_reader.core.errors import PdfProcessingError

if TYPE_CHECKING:
    from pypdf import PdfReader, PdfWriter

_LOGGER = logging.getLogger(__name__)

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
            _LOGGER.warning("PDF input rejected [reason=invalid_pdf]")
            raise PdfProcessingError("invalid_pdf")
        try:
            from pypdf import PdfReader
        except ImportError:
            _LOGGER.error(
                "PDF parser unavailable [reason=pdf_library_unavailable]"
            )
            raise PdfProcessingError("pdf_library_unavailable") from None
        try:
            return PdfReader(BytesIO(pdf_bytes), strict=True)
        except Exception:
            _LOGGER.warning(
                "PDF parser could not open document [reason=invalid_pdf]"
            )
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
        except PdfProcessingError as error:
            _LOGGER.warning(
                "PDF page validation failed [reason=%s]", error.code
            )
            raise
        except Exception:
            _LOGGER.warning(
                "PDF page validation failed [reason=unreadable_pdf]"
            )
            raise PdfProcessingError("unreadable_pdf") from None

    def is_encrypted(self, pdf_bytes: bytes) -> bool:
        """Read the PDF's encryption flag."""

        reader = self._reader(pdf_bytes)
        try:
            return bool(reader.is_encrypted)
        except Exception:
            _LOGGER.warning("PDF encryption check failed [reason=invalid_pdf]")
            raise PdfProcessingError("invalid_pdf") from None

    def validate_pdf(self, pdf_bytes: bytes) -> None:
        """Require an unencrypted PDF with readable pages."""
        reader = self._reader(pdf_bytes)
        if reader.is_encrypted:
            _LOGGER.warning(
                "PDF validation failed [reason=encrypted_pdf_rejected]"
            )
            raise PdfProcessingError("encrypted_pdf_rejected")
        self._validate_pages(reader)

    @staticmethod
    def _copy_title(reader: PdfReader, writer: PdfWriter) -> None:
        """Preserve titles from either metadata source when readable."""
        from pypdf.errors import PyPdfError
        from pypdf.xmp import XmpInformation

        metadata_errors = (
            PyPdfError,
            AttributeError,
            LookupError,
            NotImplementedError,
            TypeError,
            ValueError,
        )
        try:
            metadata = reader.metadata
            title = metadata.title_raw if metadata is not None else None
            if isinstance(title, str):
                writer.add_metadata({"/Title": title})
        except metadata_errors as error:
            _LOGGER.debug(
                "Skipped unreadable optional PDF document info [error_type=%s]",
                type(error).__name__,
            )

        # XMP uses a separate stream and can fail independently of the pages.
        try:
            source_xmp = reader.xmp_metadata
            localized_titles = (
                source_xmp.dc_title if source_xmp is not None else None
            )
            if localized_titles:
                output_xmp = XmpInformation.create()
                output_xmp.dc_title = localized_titles
                writer.xmp_metadata = output_xmp
        except metadata_errors as error:
            _LOGGER.debug(
                "Skipped unreadable optional PDF metadata [error_type=%s]",
                type(error).__name__,
            )

    def unlock_pdf(
        self, pdf_bytes: bytes, password: str | None = None
    ) -> bytes:
        """Return readable, unencrypted bytes using the supplied password."""
        reader = self._reader(pdf_bytes)
        if not reader.is_encrypted:
            self._validate_pages(reader)
            return pdf_bytes
        if not isinstance(password, str) or not password:
            _LOGGER.warning(
                "PDF unlock failed [reason=pdf_password_unavailable]"
            )
            raise PdfProcessingError("pdf_password_unavailable")
        try:
            unlocked = reader.decrypt(password)
        except Exception:
            _LOGGER.warning("PDF unlock failed [reason=pdf_decryption_failed]")
            raise PdfProcessingError("pdf_decryption_failed") from None
        if not unlocked:
            _LOGGER.warning("PDF unlock failed [reason=pdf_password_invalid]")
            raise PdfProcessingError("pdf_password_invalid")

        self._validate_pages(reader)
        readable_pdf = self._rewrite_unencrypted(reader)
        # Reopen the rewritten bytes to confirm the output is usable.
        self.validate_pdf(readable_pdf)
        _LOGGER.debug("Rewrote and validated decrypted PDF")
        return readable_pdf

    @staticmethod
    def _read_annotation(ref):
        """Read an annotation, accepting a button that repeats a setting.

        Some card statements define a setting of a button twice, which the
        strict parser refuses. A button holds no statement data. Any other
        annotation that cannot be read strictly still fails.
        """
        from pypdf.errors import PdfReadError

        try:
            return ref.get_object()
        except PdfReadError:
            reader = ref.pdf
            # pypdf still marks the failed object as being read, and would
            # report the second read as a loop.
            getattr(reader, "_known_objects", set()).discard(
                (ref.idnum, ref.generation)
            )
            reader.strict = False
            try:
                # The result is cached, so the page copy uses it too.
                annotation = ref.get_object()
            finally:
                reader.strict = True
            if (
                not isinstance(annotation, dict)
                or annotation.get("/Subtype") != "/Widget"
                or annotation.get("/FT") != "/Btn"
            ):
                raise
            return annotation

    @staticmethod
    def _repair_annotations(page) -> None:
        """Prepare buttons and signatures that the strict copy would refuse.

        A rewritten PDF cannot retain the original signature's validity.
        Only omit an unreadable signature value in the in-memory copy.
        Page streams, links and other form fields still require strict parsing.
        """
        from pypdf.errors import PdfStreamError

        if "/Annots" not in page:
            return
        for ref in page["/Annots"]:
            widget = PdfProcessor._read_annotation(ref)
            if (
                widget.get("/Subtype") == "/Widget"
                and widget.get("/FT") == "/Sig"
                and "/V" in widget
            ):
                try:
                    widget["/V"]
                except PdfStreamError:
                    del widget["/V"]

    def _rewrite_unencrypted(self, reader: PdfReader) -> bytes:
        """Copy decrypted pages and the title into a fresh PDF."""
        stage = "create_writer"
        try:
            from pypdf import PdfWriter

            output = BytesIO()
            writer = PdfWriter()
            # Copying the pages decrypts their referenced reader objects.
            stage = "copy_pages"
            for page in reader.pages:
                self._repair_annotations(page)
                writer.add_page(page)
            stage = "copy_metadata"
            self._copy_title(reader, writer)
            stage = "write_output"
            writer.write(output)
            readable_pdf = output.getvalue()
            stage = "close_writer"
            writer.close()
        except Exception as error:
            _LOGGER.warning(
                "PDF rewrite failed [reason=pdf_rewrite_failed stage=%s error_type=%s]",
                stage,
                type(error).__name__,
            )
            raise PdfProcessingError("pdf_rewrite_failed") from None
        return readable_pdf
