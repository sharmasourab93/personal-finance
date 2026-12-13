"""Coordinate SQS receipt tracking, statement extraction, and source writes."""

import json
import logging
from urllib.parse import unquote_plus

from botocore.exceptions import ClientError

from book_keeper.database_writer import AuroraWriter
from book_keeper.database_writer.aurora_writer import (
    StatementBusyError,
    StatementPersistenceError,
)
from book_keeper.ingestion_models import MessageReceipt, StatementRevision
from book_keeper.statement_readers.api import build_default_service
from book_keeper.statement_readers.exceptions import (
    AmbiguousStatementReaderError,
    DocumentNotFoundError,
    DocumentReadError,
    ExtractionError,
    IncorrectPasswordError,
    InputLocationError,
    MissingPasswordError,
    StatementValidationError,
    UnsupportedStatementError,
)
from book_keeper.statement_readers.models.statement_result import StatementResult
from book_keeper.statement_readers.statement_extraction_service import (
    StatementExtractionService,
)

logger = logging.getLogger(__name__)


class InvalidStatementMessage(ValueError):
    """The SQS message body does not identify versioned statement objects."""


PERMANENT_FAILURES = (
    InvalidStatementMessage,
    InputLocationError,
    StatementValidationError,
    UnsupportedStatementError,
    AmbiguousStatementReaderError,
)


class BookKeeper:
    """Run the ingestion workflow through an injected Aurora writer."""

    def __init__(
        self,
        database_writer: AuroraWriter,
        statement_reader: StatementExtractionService | None = None,
    ) -> None:
        self.database_writer = database_writer
        if statement_reader is None:
            statement_reader = build_default_service()
        self.statement_reader = statement_reader

    def process_message(self, receipt: MessageReceipt, body: object) -> int:
        """Track the SQS delivery before decoding and processing its statements."""
        token = self.database_writer.receive_message(receipt)
        if token is None:
            return 0

        try:
            revisions = _statement_revisions(body)
            self.database_writer.update_message(
                receipt, token, "IN_PROGRESS", validation_status="VALID"
            )
            processed = sum(
                self.process_statement(revision) is not None for revision in revisions
            )
            self.database_writer.update_message(receipt, token, "COMPLETED")
        except Exception as error:
            invalid = isinstance(error, InvalidStatementMessage)
            try:
                self.database_writer.update_message(
                    receipt,
                    token,
                    _failure_status(error),
                    validation_status="INVALID" if invalid else None,
                    error_code=failure_code(error),
                )
            except Exception:
                logger.warning("Could not record BookKeeper message failure")
            raise
        return processed

    def process_statement(self, revision: StatementRevision) -> StatementResult | None:
        """Extract and commit a claimed revision, then return its typed PDF rows."""
        claim = self.database_writer.claim_statement(revision)
        if claim is None:
            return None

        try:
            result = self.statement_reader.extract_statement(
                revision.location, version_id=revision.version_id
            )
            self.database_writer.insert_transactions(claim, result.transactions)
        except Exception as error:
            try:
                self.database_writer.fail_statement(
                    claim, _failure_status(error), failure_code(error)
                )
            except Exception:
                logger.warning("Could not record BookKeeper statement failure")
            raise
        return result


def _statement_revisions(body: object) -> list[StatementRevision]:
    if not isinstance(body, str):
        raise InvalidStatementMessage("Expected an S3 notification body")
    try:
        notification = json.loads(body)
    except ValueError:
        raise InvalidStatementMessage("Invalid S3 notification JSON") from None
    if not isinstance(notification, dict):
        raise InvalidStatementMessage("Expected an S3 notification object")
    if (
        notification.get("Service") == "Amazon S3"
        and notification.get("Event") == "s3:TestEvent"
    ):
        return []

    records = notification.get("Records")
    if not isinstance(records, list) or not records:
        raise InvalidStatementMessage("Expected an S3 notification with records")

    revisions = []
    for record in records:
        if not isinstance(record, dict) or record.get("eventSource") != "aws:s3":
            raise InvalidStatementMessage("Expected an S3 notification record")
        event_name = record.get("eventName")
        if not isinstance(event_name, str) or not event_name.startswith(
            "ObjectCreated:"
        ):
            raise InvalidStatementMessage("Expected an S3 object-created notification")
        try:
            s3 = record["s3"]
            bucket = s3["bucket"]["name"]
            obj = s3["object"]
            encoded_key = obj["key"]
            version_id = obj["versionId"]
        except (KeyError, TypeError):
            raise InvalidStatementMessage("Missing S3 object identity") from None
        if not all(
            isinstance(value, str) and value.strip()
            for value in (bucket, encoded_key, version_id)
        ):
            raise InvalidStatementMessage("Expected a bucket, key, and object version")
        try:
            key = unquote_plus(encoded_key, errors="strict")
        except UnicodeError:
            raise InvalidStatementMessage("Invalid S3 object key encoding") from None
        if key.startswith("/") or "?" in key or "#" in key:
            raise InvalidStatementMessage("Invalid key for a statement URI")
        revisions.append(StatementRevision(bucket, key, version_id))
    return revisions


def _failure_status(error: Exception) -> str:
    return "FAILED" if isinstance(error, PERMANENT_FAILURES) else "RETRYABLE_FAILED"


def failure_code(error: Exception) -> str:
    """Return fixed diagnostic codes without exposing data or AWS response text."""
    aws_codes = {
        "AccessDenied": "aws_access_denied",
        "AccessDeniedException": "aws_access_denied",
        "403": "aws_access_denied",
        "NoSuchBucket": "s3_object_not_found",
        "NoSuchKey": "s3_object_not_found",
        "NoSuchVersion": "s3_object_not_found",
        "404": "s3_object_not_found",
        "ExpiredToken": "aws_credentials_expired",
        "DatabaseResumingException": "aurora_resuming",
        "DatabaseErrorException": "aurora_statement_failed",
    }
    cause: BaseException | None = error
    for _ in range(8):
        if cause is None:
            break
        if isinstance(cause, ClientError):
            code = aws_codes.get(cause.response["Error"]["Code"])
            if code is not None:
                return code
        cause = cause.__cause__

    reasons = (
        (InvalidStatementMessage, "invalid_message"),
        (StatementBusyError, "statement_in_progress"),
        (StatementPersistenceError, "persistence_not_confirmed"),
        (MissingPasswordError, "missing_pdf_password"),
        (IncorrectPasswordError, "incorrect_pdf_password"),
        (DocumentNotFoundError, "document_not_found"),
        (DocumentReadError, "document_read_failed"),
        (UnsupportedStatementError, "unsupported_statement"),
        (AmbiguousStatementReaderError, "ambiguous_statement_reader"),
        (StatementValidationError, "statement_validation_failed"),
        (InputLocationError, "invalid_document_location"),
        (ExtractionError, "extraction_failed"),
    )
    for exception_type, reason in reasons:
        if isinstance(error, exception_type):
            return reason
    return "processing_failed"
