"""Shared failure types for email ingestion and its adapters."""

from __future__ import annotations

from typing import Any


class EmailReaderError(RuntimeError):
    """An operation failure identified by a fixed, non-sensitive code."""

    def __init__(self, code: str) -> None:
        """Expose the adapter's fixed reason code in a safe diagnostic."""
        self.code = code
        super().__init__(f"Email Reader operation failed [reason={code}]")


class AuthenticationError(EmailReaderError):
    """An authentication failure identified by a fixed reason code."""


class AuthorizationError(AuthenticationError):
    """A fixed, sanitized failure classification safe to display locally."""

    def __init__(self, code: str) -> None:
        """Report the fixed reason code from the authorization operation."""
        super().__init__(code)


class GmailReaderError(EmailReaderError):
    """A Gmail failure identified by a non-sensitive reason code."""


class DynamoDBError(EmailReaderError):
    """A database failure that omits SDK responses and data values."""


class DynamoDBConditionFailedError(DynamoDBError):
    """A conditional write found that the expected state had changed."""

    def __init__(self) -> None:
        """Classify the failed write without including item values."""
        super().__init__("dynamodb_condition_failed")


class PersistenceNotConfiguredError(EmailReaderError):
    """The physical email persistence contract has not been configured."""

    def __init__(self) -> None:
        """Report the missing configuration by its fixed reason code."""
        super().__init__("persistence_not_configured")


class PdfProcessingError(EmailReaderError):
    """A sanitized PDF failure whose fixed code is safe to persist or log."""


class NotificationExcludedError(EmailReaderError):
    """A recognized message that does not report a completed transaction."""


class StorageError(EmailReaderError):
    """A sanitized storage failure without AWS response or content details."""


class DiscoveryError(EmailReaderError):
    """Report one or more discovery failures to the calling service."""

    def __init__(self, failures: list[dict[str, str]]) -> None:
        """Retain failure details for explicit access by the caller."""
        self.failures = failures
        super().__init__("discovery_failed")


class ExtractionError(EmailReaderError):
    """Report an extraction failure and its available partial outcome."""

    def __init__(
        self, code: str, result: dict[str, Any] | None = None
    ) -> None:
        """Keep the optional outcome separate from the diagnostic message."""
        self.result = result
        super().__init__(code)


class StreamBatchError(EmailReaderError):
    """Report one or more failures while processing a stream batch."""

    def __init__(self, failures: list[dict[str, Any]]) -> None:
        """Keep the failure list available for the stream response."""
        self.failures = failures
        super().__init__("stream_batch_failed")


__all__ = [
    "AuthenticationError",
    "AuthorizationError",
    "DiscoveryError",
    "DynamoDBConditionFailedError",
    "DynamoDBError",
    "EmailReaderError",
    "ExtractionError",
    "GmailReaderError",
    "NotificationExcludedError",
    "PdfProcessingError",
    "PersistenceNotConfiguredError",
    "StorageError",
    "StreamBatchError",
]
