"""Coordinate extraction for a registered email and export its PDFs."""

from __future__ import annotations

import hashlib
import json
import logging
from functools import partial
from typing import TYPE_CHECKING

from email_reader.core.errors import EmailReaderError, StorageError
from email_reader.core.models import EmailIdentity, ExtractionResult
from email_reader.core.routing import email_pdf_destination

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
        connection: Connection,
    ) -> None:
        """Bind the extraction use case to one configured connection."""
        self._repository = repository
        self._readers = readers
        self._statement_settings = statement_settings
        self._exporter = exporter
        self._connection = connection

    def run(
        self, connection_id: str, message_id: str, context: object = None
    ) -> None:
        """Load a registered email, export its PDFs, and commit the outcome.

        A completed extraction or a previous no-PDF result is final. A failed
        extraction remains eligible for an explicit replay after correction.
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
        result = self._extract_attachments(identity, registration, check_time)

        # Compare with the status observed before reading the attachments.
        try:
            check_time()
            self._repository.save(
                identity, result, expected_status=registration.status
            )
        except Exception as error:
            _log_extraction_failure("save_extraction_outcome", error)
            raise

        logger.log(
            logging.WARNING if result.error_code else logging.INFO,
            "Email extraction outcome saved [outcome=%s, stored_pdfs=%s, reason=%s]",
            result.status,
            len(result.documents),
            result.error_code,
            extra={
                "event": "extraction_outcome_saved",
                "outcome": result.status,
                "stored_pdfs": len(result.documents),
                "reason": result.error_code,
            },
        )

    def _extract_attachments(
        self,
        identity: EmailIdentity,
        registration: ExtractionRegistration,
        check_time: Callable[[], None],
    ) -> ExtractionResult:
        """Record successful uploads even when a later PDF fails terminally."""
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

            has_attachment = bool(message.attachments)
            pdfs = [
                attachment
                for attachment in message.attachments
                if attachment.is_pdf
            ]
            if not pdfs:
                return ExtractionResult((), has_attachment=has_attachment)

            # Fetch the label's settings once. Every PDF shares the same route,
            # and a message without PDFs requires no statement secret lookup.
            stage = "load_statement_settings"
            label = registration.password_alias
            if label is None:
                raise EmailReaderError("statement_route_not_configured")
            check_time()
            settings = self._statement_settings.get_settings(
                self._connection, label
            )

            # Collect successful uploads for the final or partial outcome.
            stage = "export_attachment"
            for attachment in pdfs:
                destination = self._exporter.export(
                    reader,
                    identity,
                    attachment,
                    settings=settings,
                    check_time=check_time,
                )
                documents.append(destination)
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
