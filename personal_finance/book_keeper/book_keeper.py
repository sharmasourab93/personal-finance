"""Coordinate SQS receipts, statement and alert extraction, and source writes."""

import json
import logging

from botocore.exceptions import ClientError

from book_keeper.database_writer.aurora_writer import (
    AuroraWriter,
    PassbookNotLinkedError,
    StatementBusyError,
    StatementPersistenceError,
    StatementRevisionConflict,
)
from book_keeper.database_writer.notification_writer import (
    NotificationConflict,
    NotificationOutcomeUnknown,
    NotificationWriter,
)
from book_keeper.ingestion_models import MessageReceipt, StatementRevision
from book_keeper.investments.coin import CoinReader
from book_keeper.notification_readers import (
    InvalidNotificationPayload,
    NotificationReader,
    UnsupportedNotificationPath,
    UnsupportedNotificationSchema,
)
from book_keeper.notifications import (
    InvalidStatementMessage,
    is_archived,
    notification_records,
    statement_revision,
)
from book_keeper.statement_readers.exceptions import (
    AccountOpeningFormError,
    AmbiguousStatementReaderError,
    ClosingBalanceError,
    DocumentNotFoundError,
    DocumentReadError,
    EmiScheduleError,
    EmploymentDocumentError,
    EncryptedDocumentError,
    ExtractionError,
    InputLocationError,
    InterestCertificateError,
    RunningBalanceError,
    SbiCardRowError,
    SbiCardTaxError,
    StatementValidationError,
    UnsupportedStatementError,
)
from book_keeper.statement_readers.models.statement_result import (
    StatementResult,
)
from book_keeper.statement_readers.statement_extraction_service import (
    StatementExtractionService,
)

logger = logging.getLogger(__name__)


class MessageProcessingError(RuntimeError):
    """Safe aggregate error returned only after every document was attempted."""

    def __init__(self, code: str, status: str) -> None:
        super().__init__(code)
        self.code = code
        self.status = status


PERMANENT_FAILURES = (
    PassbookNotLinkedError,
    StatementRevisionConflict,
    InvalidStatementMessage,
    ExtractionError,
    InputLocationError,
    StatementValidationError,
    UnsupportedStatementError,
    AmbiguousStatementReaderError,
    UnsupportedNotificationPath,
    UnsupportedNotificationSchema,
    InvalidNotificationPayload,
    NotificationConflict,
)


class BookKeeper:
    """Run the ingestion workflow through an injected Aurora writer."""

    def __init__(
        self,
        database_writer: AuroraWriter,
        statement_reader: StatementExtractionService,
        notification_reader: NotificationReader | None = None,
        notification_writer: NotificationWriter | None = None,
        coin_reader: CoinReader | None = None,
    ) -> None:
        self.database_writer = database_writer
        self.statement_reader = statement_reader
        self.notification_reader = notification_reader
        self.notification_writer = notification_writer
        self.coin_reader = coin_reader

    def process_message(self, receipt: MessageReceipt, body: object) -> int:
        """Track the delivery, process its documents and count saved statements."""
        token = self.database_writer.receive_message(receipt, body)
        if token is None:
            logger.info('{"event":"message_already_completed"}')
            return 0

        try:
            records = notification_records(body)
            revisions = []
            for record in records:
                try:
                    revisions.append(statement_revision(record))
                except InvalidStatementMessage:
                    logger.warning('{"event":"invalid_s3_record"}')

            invalid = len(records) != len(revisions)
            # Archived files are kept in S3 and have no statement to track.
            archived = sum(map(is_archived, revisions))
            if archived:
                logger.info(
                    json.dumps(
                        {"event": "archived_files_skipped", "files": archived}
                    )
                )
                revisions = [r for r in revisions if not is_archived(r)]
            self.database_writer.update_message(
                receipt,
                token,
                "IN_PROGRESS",
                validation_status="INVALID" if invalid else "VALID",
                revisions=revisions,
            )
            processed = self._process_documents(revisions)
            if invalid:
                raise InvalidStatementMessage("Invalid S3 record")
            self.database_writer.update_message(receipt, token, "COMPLETED")
        except Exception as error:
            try:
                self.database_writer.update_message(
                    receipt,
                    token,
                    _failure_status(error),
                    validation_status=(
                        "INVALID"
                        if isinstance(error, InvalidStatementMessage)
                        else None
                    ),
                    error_code=failure_code(error),
                )
            except Exception:
                logger.warning('{"event":"message_failure_write_failed"}')
            raise
        return processed

    def _process_documents(self, revisions: list[StatementRevision]) -> int:
        """Commit independently and retain a retryable reason if any failed."""
        processed = 0
        alerts = 0
        failure = None
        for index, revision in enumerate(revisions, start=1):
            is_statement = revision.key.lower().endswith(".pdf")
            try:
                if is_statement:
                    if self.process_statement(revision) is not None:
                        processed += 1
                elif self.coin_reader and self.coin_reader.accepts(revision):
                    if self.process_coin(revision):
                        processed += 1
                elif self.process_notification(revision):
                    alerts += 1
            except Exception as error:
                code = failure_code(error)
                status = _failure_status(error)
                logger.warning(
                    json.dumps(
                        {
                            "event": (
                                "statement_failed"
                                if is_statement
                                else "notification_failed"
                            ),
                            "document": index,
                            "status": status,
                            "reason": code,
                        }
                        | (
                            {"file": _file_name(revision)}
                            if is_statement
                            else {}
                        )
                    )
                )
                if failure is None or (
                    failure.status == "FAILED" and status == "RETRYABLE_FAILED"
                ):
                    failure = MessageProcessingError(code, status)
        logger.info(
            json.dumps(
                {
                    "event": "documents_processed",
                    "valid_records": len(revisions),
                    "committed": processed,
                    "committed_notifications": alerts,
                }
            )
        )
        if failure is not None:
            raise failure
        return processed

    def process_statement(
        self, revision: StatementRevision
    ) -> StatementResult | None:
        """Extract and commit a claimed revision, then return its typed PDF rows."""
        _log_statement("statement_received", revision)
        claim = self.database_writer.claim_statement(revision)
        if claim is None:
            _log_statement("statement_already_processed", revision)
            return None

        try:
            result = self.statement_reader.extract_statement(
                revision.location, version_id=revision.version_id
            )
            _log_statement("statement_extracted", revision, logging.DEBUG)
            if self.database_writer.save_statement(claim, result) is False:
                _log_statement("statement_duplicate", revision)
                return None
        except Exception as error:
            try:
                self.database_writer.fail_statement(
                    claim, _failure_status(error), failure_code(error)
                )
            except Exception:
                logger.warning('{"event":"statement_failure_write_failed"}')
            raise
        _log_statement("statement_saved", revision)
        return result

    def process_coin(self, revision: StatementRevision) -> bool:
        """Validate routing before claiming and load only the named object version."""
        if self.coin_reader is None:
            raise UnsupportedNotificationPath("Investment emails disabled")
        self.coin_reader.check_path(revision)
        claim = self.database_writer.claim_statement(
            revision, "INVESTMENT_EMAIL"
        )
        if claim is None:
            return False
        try:
            result = self.coin_reader.read(revision)
            return self.database_writer.save_statement(claim, result)
        except Exception as error:
            try:
                self.database_writer.fail_statement(
                    claim, _failure_status(error), failure_code(error)
                )
            except Exception:
                logger.warning('{"event":"investment_failure_write_failed"}')
            raise

    def process_notification(self, revision: StatementRevision) -> bool:
        """Save one email alert. Return False if it was already saved."""
        if (
            self.notification_reader is None
            or self.notification_writer is None
        ):
            raise UnsupportedNotificationPath("Alerts are not configured")
        self.notification_reader.check_path(revision)
        claim = self.database_writer.claim_statement(revision, "NOTIFICATION")
        if claim is None:
            return False

        try:
            notification = self.notification_reader.read(revision)
            return self.notification_writer.save_notification(
                claim, notification
            )
        except NotificationOutcomeUnknown:
            # The commit may have succeeded. The next delivery checks the
            # saved state, or claims the revision again once the lease ends.
            raise
        except Exception as error:
            try:
                self.database_writer.fail_statement(
                    claim, _failure_status(error), failure_code(error)
                )
            except Exception:
                logger.warning('{"event":"notification_failure_write_failed"}')
            raise


def _file_name(revision: StatementRevision) -> str:
    """Name a statement in the logs, without its bucket or folder."""
    return revision.key.rsplit("/", 1)[-1]


def _log_statement(
    event: str, revision: StatementRevision, level: int = logging.INFO
) -> None:
    logger.log(
        level, json.dumps({"event": event, "file": _file_name(revision)})
    )


def _failure_status(error: Exception) -> str:
    if isinstance(error, MessageProcessingError):
        return error.status
    # Storage errors inherit InputLocationError but may be transient.
    if isinstance(error, DocumentReadError):
        return "RETRYABLE_FAILED"
    return (
        "FAILED"
        if isinstance(error, PERMANENT_FAILURES)
        else "RETRYABLE_FAILED"
    )


def failure_code(error: Exception) -> str:
    """Return fixed diagnostic codes without exposing data or AWS response text."""
    if isinstance(error, MessageProcessingError):
        return error.code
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
        (PassbookNotLinkedError, "passbook_not_linked"),
        (StatementRevisionConflict, "statement_revision_conflict"),
        (NotificationConflict, "notification_conflict"),
        (UnsupportedNotificationPath, "unsupported_notification_path"),
        (UnsupportedNotificationSchema, "unsupported_notification_schema"),
        (InvalidNotificationPayload, "invalid_notification_payload"),
        (InvalidStatementMessage, "invalid_message"),
        (StatementBusyError, "statement_in_progress"),
        (StatementPersistenceError, "persistence_not_confirmed"),
        (EncryptedDocumentError, "encrypted_pdf"),
        (DocumentNotFoundError, "document_not_found"),
        (DocumentReadError, "document_read_failed"),
        (EmploymentDocumentError, "unsupported_employment_document"),
        (AccountOpeningFormError, "unsupported_account_opening_form"),
        (InterestCertificateError, "unsupported_interest_certificate"),
        (EmiScheduleError, "unsupported_emi_schedule"),
        (UnsupportedStatementError, "unsupported_statement"),
        (AmbiguousStatementReaderError, "ambiguous_statement_reader"),
        (RunningBalanceError, "running_balance_mismatch"),
        (ClosingBalanceError, "closing_balance_mismatch"),
        (StatementValidationError, "statement_validation_failed"),
        (InputLocationError, "invalid_document_location"),
        (SbiCardRowError, "sbi_card_unrecognized_row"),
        (SbiCardTaxError, "sbi_card_unverified_tax"),
        (ExtractionError, "extraction_failed"),
    )
    for exception_type, reason in reasons:
        if isinstance(error, exception_type):
            return reason
    return "processing_failed"
