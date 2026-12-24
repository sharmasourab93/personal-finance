"""Coordinate PDF and transaction email exports for registered messages."""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime, timezone
from functools import partial
from typing import TYPE_CHECKING

from email_reader.core.errors import EmailReaderError, StorageError
from email_reader.core.models import EmailIdentity, ExtractionResult
from email_reader.core.routing import (
    email_json_destination,
    email_pdf_destination,
)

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
        EmailMessage,
        ExtractionRegistration,
        MailExport,
        StatementSettings,
    )
    from email_reader.file_processor import MailTextProcessor


logger = logging.getLogger(__name__)

# Document and configuration failures normally require a corrected input or a
# password change. Persist these outcomes so the stream can advance. Transport,
# timeout, and persistence failures propagate to the caller for redelivery.
_TERMINAL_DOCUMENT_ERRORS = frozenset(
    {
        "attachment_not_found",
        "empty_pdf",
        "invalid_attachment_filename",
        "invalid_email_provider",
        "invalid_message_body",
        "invalid_message_timestamp",
        "invalid_pdf",
        "invalid_statement_configuration",
        "invalid_statement_s3_prefix",
        "message_not_found",
        "message_body_unavailable",
        "pdf_password_invalid",
        "pdf_password_unavailable",
        "statement_route_not_configured",
        "unreadable_pdf",
        "unsupported_email_provider",
    }
)
_MIN_REMAINING_TIME_MS = 10_000


def _log_extraction_failure(stage: str, error: Exception) -> None:
    """Use sanitized error codes or exception class names in diagnostics."""
    reason = (
        error.code
        if isinstance(error, EmailReaderError)
        else type(error).__name__
    )
    logger.log(
        (
            logging.WARNING
            if reason in _TERMINAL_DOCUMENT_ERRORS
            else logging.ERROR
        ),
        "Email extraction failed [stage=%s, reason=%s]",
        stage,
        reason,
        extra={"event": "stage_failed", "stage": stage, "reason": reason},
    )


class EmailExtraction:
    """Coordinate extraction through the reader and persistence ports."""

    def __init__(
        self,
        *,
        repository: ExtractionRepository,
        readers: ReaderResolver,
        statement_settings: StatementSettingsProvider,
        exporter: AttachmentExporter,
        mail_exporter: MailTextExporter,
        connection: Connection,
    ) -> None:
        """Bind the extraction use case to one configured connection."""
        self._repository = repository
        self._readers = readers
        self._statement_settings = statement_settings
        self._exporter = exporter
        self._mail_exporter = mail_exporter
        self._connection = connection

    def run(
        self, connection_id: str, message_id: str, context: object = None
    ) -> ExtractionResult | None:
        """Load a registered email, export its documents, and commit the outcome.

        A completed extraction or a previous no-PDF result is final. A failed
        extraction remains eligible on redelivery after correction. Return
        None for missing or finalized registrations.
        """
        if connection_id != self._connection["connection_id"]:
            error = EmailReaderError("invalid_extraction_connection")
            _log_extraction_failure("validate_connection", error)
            raise error
        identity: EmailIdentity = {
            "connection_id": connection_id,
            "message_id": message_id,
        }
        check_time = partial(self._check_time, context)

        # A prior success or no-PDF result requires no provider I/O.
        try:
            check_time()
            registration = self._repository.load(identity)
        except Exception as error:
            _log_extraction_failure("load_registration", error)
            raise

        if registration is None or registration.status in {
            "COMPLETED",
            "NO_PDF",
        }:
            reason = (
                "registration_missing"
                if registration is None
                else registration.status
            )
            logger.info(
                "Email extraction skipped [reason=%s]",
                reason,
                extra={"event": "extraction_skipped", "reason": reason},
            )
            return

        logger.info(
            "Email extraction started", extra={"event": "extraction_started"}
        )
        result = self._extract_documents(identity, registration, check_time)

        # Compare with the status observed before reading the attachments.
        try:
            check_time()
            self._repository.save(
                identity, result, expected_status=registration.status
            )
        except Exception as error:
            _log_extraction_failure("save_extraction_outcome", error)
            raise

        stored_pdfs = len(result.documents) if result.has_attachment else 0
        stored_json = (
            len(result.documents) if result.has_attachment is False else 0
        )
        logger.log(
            logging.WARNING if result.error_code else logging.INFO,
            "Email extraction outcome saved [outcome=%s, stored_pdfs=%s, reason=%s]",
            result.status,
            stored_pdfs,
            result.error_code,
            extra={
                "event": "extraction_outcome_saved",
                "outcome": result.status,
                "stored_pdfs": stored_pdfs,
                "stored_json": stored_json,
                "reason": result.error_code,
            },
        )
        return result

    def _extract_documents(
        self,
        identity: EmailIdentity,
        registration: ExtractionRegistration,
        check_time: Callable[[], None],
    ) -> ExtractionResult:
        """Export the message body or PDFs and retain partial PDF outcomes."""
        documents: list[Destination] = []
        has_attachment: bool | None = None

        stage = "resolve_reader"
        try:
            # Resolve the provider stored at discovery and verify the message.
            if registration.provider is None:
                raise EmailReaderError("invalid_email_provider")
            reader = self._readers.resolve(registration.provider)

            stage = "read_message"
            message = reader.read_message(
                identity["connection_id"], identity["message_id"]
            )
            if message.message_id != identity["message_id"]:
                raise EmailReaderError("message_identity_mismatch")

            has_attachment = message.has_attachment
            if not has_attachment:
                stage = "export_mail"
                documents.append(
                    self._export_mail(
                        identity, registration, message, check_time
                    )
                )
            else:
                pdfs = [part for part in message.attachments if part.is_pdf]
                if pdfs:
                    stage = "load_statement_settings"
                    check_time()
                    settings = self._settings_for(registration)
                    stage = "export_attachment"
                    for attachment in pdfs:
                        documents.append(
                            self._exporter.export(
                                reader,
                                identity,
                                attachment,
                                settings=settings,
                                check_time=check_time,
                            )
                        )
        except Exception as error:
            # The PDF exporter logs the exact I/O step and the outcome records
            # terminal failures after persistence. Log earlier stages here.
            if stage != "export_attachment":
                _log_extraction_failure(stage, error)
            if (
                not isinstance(error, EmailReaderError)
                or error.code not in _TERMINAL_DOCUMENT_ERRORS
            ):
                raise
            return ExtractionResult(
                tuple(documents),
                error_code=error.code,
                has_attachment=has_attachment,
            )

        return ExtractionResult(
            tuple(documents), has_attachment=has_attachment
        )

    def _settings_for(
        self, registration: ExtractionRegistration
    ) -> StatementSettings:
        label = registration.password_alias
        if label is None:
            raise EmailReaderError("statement_route_not_configured")
        return self._statement_settings.get_settings(self._connection, label)

    def _export_mail(
        self,
        identity: EmailIdentity,
        registration: ExtractionRegistration,
        message: EmailMessage,
        check_time: Callable[[], None],
    ) -> Destination:
        """Reserve the first JSON key before S3 can receive any bytes."""
        export = registration.mail_export
        if export is None:
            check_time()
            settings = self._settings_for(registration)
            export = self._mail_exporter.prepare(
                identity, settings.s3_prefix, datetime.now(timezone.utc)
            )
            check_time()
            self._repository.reserve_mail_export(
                identity, export, expected_status=registration.status
            )
        check_time()
        return self._mail_exporter.export(message, export)

    @staticmethod
    def _check_time(context: object) -> None:
        """Reserve time to attempt I/O and the final status write."""
        remaining = getattr(context, "get_remaining_time_in_millis", None)
        if callable(remaining) and remaining() < _MIN_REMAINING_TIME_MS:
            raise EmailReaderError("insufficient_execution_time")


class MailTextExporter:
    """Route a mail document and upload it through the shared storage port."""

    def __init__(
        self,
        *,
        processor: MailTextProcessor,
        storage: DocumentStorage,
        bucket: str,
    ) -> None:
        """Inject the JSON processor and the shared storage adapter."""
        self._processor = processor
        self._storage = storage
        self._bucket = bucket

    def prepare(
        self,
        identity: EmailIdentity,
        prefix: str | None,
        processed_at: datetime,
    ) -> MailExport:
        """Build a single timestamp and destination for the reservation."""
        return {
            "processed_at": processed_at.isoformat(timespec="milliseconds"),
            "destination": email_json_destination(
                self._bucket, prefix, identity, processed_at
            ),
        }

    def export(self, message: EmailMessage, export: MailExport) -> Destination:
        """Store the JSON at the reserved destination before saving the outcome."""
        document = self._processor.process(
            message, processed_at=export["processed_at"]
        )
        destination = export["destination"]
        self._storage.put_metadata(document, destination)
        logger.debug("Transaction email JSON stored")
        return destination


class PdfAttachmentExporter:
    """Download, unlock, and store one PDF through independent adapters."""

    def __init__(
        self,
        *,
        pdf: PdfProcessor,
        storage: DocumentStorage,
        bucket: str,
    ) -> None:
        """Inject document processing and storage for the configured bucket."""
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
        """Unlock one attachment and write it to its retry-stable key."""
        stage = "resolve_pdf_destination"
        try:
            check_time()
            connection_id = identity["connection_id"]
            message_id = identity["message_id"]

            # Check the configured destination before reading attachment content.
            destination = email_pdf_destination(
                self._bucket, settings.s3_prefix, attachment
            )
            source = json.dumps(
                (connection_id, message_id, attachment.attachment_id),
                separators=(",", ":"),
            )
            source_id = hashlib.sha256(source.encode("utf-8")).hexdigest()
            stage = "read_attachment"
            content = reader.read_attachment(
                connection_id, message_id, attachment
            )
            stage = "unlock_pdf"
            unlocked = self._pdf.unlock_pdf(content, settings.password)

            # The conditional write reserves the original filename for the
            # first source. Other attachments use a stable suffix in the same folder.
            stage = "store_pdf"
            check_time()
            try:
                self._storage.put_pdf(
                    unlocked, destination, source_id=source_id
                )
            except StorageError as error:
                if error.code != "s3_object_name_conflict":
                    raise
                destination = email_pdf_destination(
                    self._bucket,
                    settings.s3_prefix,
                    attachment,
                    collision_suffix=source_id[:24],
                )
                check_time()
                self._storage.put_pdf(
                    unlocked, destination, source_id=source_id
                )
        except Exception as error:
            _log_extraction_failure(stage, error)
            raise
        return destination
