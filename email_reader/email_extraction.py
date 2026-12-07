"""Extract PDFs for one registered email and record the outcome.

The use case resolves a provider and coordinates extraction. The exporter
handles one document, and the repository owns the transaction row format.
"""

from __future__ import annotations

from functools import partial
from typing import TYPE_CHECKING

from email_reader.core.errors import EmailReaderError
from email_reader.core.models import EmailIdentity, ExtractionResult
from email_reader.core.routing import email_pdf_destination, statement_s3_prefix

if TYPE_CHECKING:
    from collections.abc import Callable

    from email_reader.core.contracts import (
        AttachmentExporter,
        DocumentStorage,
        EmailReader,
        ExtractionRepository,
        PdfProcessor,
        ReaderResolver,
        StatementSettingsProvider,
    )
    from email_reader.core.models import (
        Connection,
        Destination,
        EmailAttachment,
        ExtractionRegistration,
        StatementSettings,
    )


# Document and configuration failures normally require a corrected input or a
# password change. Persist these outcomes so the stream can advance. Transport,
# timeout, and persistence failures propagate to the caller for redelivery.
_TERMINAL_DOCUMENT_ERRORS = frozenset(
    {
        "attachment_not_found",
        "empty_pdf",
        "invalid_attachment_filename",
        "invalid_email_provider",
        "invalid_pdf",
        "invalid_statement_configuration",
        "invalid_statement_s3_prefix",
        "message_not_found",
        "pdf_password_invalid",
        "pdf_password_unavailable",
        "statement_route_not_configured",
        "unreadable_pdf",
        "unsupported_email_provider",
    }
)
_MIN_REMAINING_TIME_MS = 10_000


class EmailExtraction:
    """Coordinate extraction through the reader, exporter, and repository ports."""

    def __init__(
        self,
        *,
        repository: ExtractionRepository,
        readers: ReaderResolver,
        statement_settings: StatementSettingsProvider,
        exporter: AttachmentExporter,
        connection: Connection,
    ) -> None:
        self._repository = repository
        self._readers = readers
        self._statement_settings = statement_settings
        self._exporter = exporter
        self._connection = connection

    def run(self, connection_id: str, message_id: str, context: object = None) -> None:
        """Load a registered email, export its PDFs, and commit the outcome.

        A completed extraction or a previous no-PDF result is final. A failed
        extraction remains eligible for an explicit replay after correction.
        """
        if connection_id != self._connection["connection_id"]:
            raise EmailReaderError("invalid_extraction_connection")
        identity: EmailIdentity = {
            "connection_id": connection_id,
            "message_id": message_id,
        }
        check_time = partial(self._check_time, context)

        check_time()
        registration = self._repository.load(identity)
        if registration is None or registration.status in {"COMPLETED", "NO_PDF"}:
            return

        result = self._extract_attachments(identity, registration, check_time)
        check_time()
        self._repository.save(identity, result, expected_status=registration.status)

    def _extract_attachments(
        self,
        identity: EmailIdentity,
        registration: ExtractionRegistration,
        check_time: Callable[[], None],
    ) -> ExtractionResult:
        """Record successful uploads even when a later PDF fails terminally."""
        documents: list[Destination] = []

        try:
            if registration.provider is None:
                raise EmailReaderError("invalid_email_provider")
            reader = self._readers.resolve(registration.provider)
            message = reader.read_message(
                identity["connection_id"], identity["message_id"]
            )
            if message.message_id != identity["message_id"]:
                raise EmailReaderError("message_identity_mismatch")

            pdfs = [
                attachment for attachment in message.attachments if attachment.is_pdf
            ]
            if not pdfs:
                return ExtractionResult(())

            # Fetch the label's settings once. Every PDF shares the same route,
            # and a message without PDFs requires no statement secret lookup.
            label = registration.password_alias
            if label is None:
                raise EmailReaderError("statement_route_not_configured")
            check_time()
            settings = self._statement_settings.get_settings(self._connection, label)
            for attachment in pdfs:
                destination = self._exporter.export(
                    reader,
                    identity,
                    attachment,
                    settings=settings,
                    check_time=check_time,
                )
                documents.append(destination)
        except EmailReaderError as error:
            if error.code not in _TERMINAL_DOCUMENT_ERRORS:
                raise
            return ExtractionResult(tuple(documents), error_code=error.code)

        return ExtractionResult(tuple(documents))

    @staticmethod
    def _check_time(context: object) -> None:
        """Reserve time to attempt I/O and the final status write."""
        remaining = getattr(context, "get_remaining_time_in_millis", None)
        if callable(remaining) and remaining() < _MIN_REMAINING_TIME_MS:
            raise EmailReaderError("insufficient_execution_time")


class PdfAttachmentExporter:
    """Download, unlock, and store one PDF through independent adapters."""

    def __init__(
        self,
        *,
        pdf: PdfProcessor,
        storage: DocumentStorage,
        bucket: str,
    ) -> None:
        if not bucket:
            raise EmailReaderError("invalid_extraction_configuration")
        self._pdf = pdf
        self._storage = storage
        self._bucket = bucket

    def export(
        self,
        reader: EmailReader,
        identity: EmailIdentity,
        attachment: EmailAttachment,
        *,
        settings: StatementSettings,
        check_time: Callable[[], None],
    ) -> Destination:
        """Keep the original filename and reuse the same destination on retries."""
        check_time()
        connection_id = identity["connection_id"]
        message_id = identity["message_id"]
        prefix = statement_s3_prefix(settings.s3_prefix)
        destination = email_pdf_destination(
            self._bucket, prefix, connection_id, message_id, attachment
        )
        content = reader.read_attachment(connection_id, message_id, attachment)
        unlocked = self._pdf.unlock_pdf(content, settings.password)

        # The storage adapter validates the PDF and conditionally creates the
        # object. A retry after a failed status write can reuse matching content.
        check_time()
        self._storage.put_pdf(unlocked, destination)
        return destination
