"""Shared failure types for email ingestion and its adapters."""

from __future__ import annotations

from typing import Any


class EmailReaderError(RuntimeError):
    """Only fixed, non-sensitive classifications may cross adapter boundaries."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(f"Email Reader operation failed [reason={code}]")


class AuthenticationError(EmailReaderError):
    """A fixed failure code without credential values or provider diagnostics."""


class AuthorizationError(AuthenticationError):
    """A fixed, sanitized failure classification safe to display locally."""

    def __init__(self, code: str) -> None:
        super().__init__(code)


class GmailReaderError(EmailReaderError):
    """A Gmail failure containing only a fixed, non-sensitive classification."""


class DynamoDBError(EmailReaderError):
    """A fixed classification without SDK responses, table names or item values."""


class DynamoDBConditionFailedError(DynamoDBError):
    def __init__(self) -> None:
        super().__init__("dynamodb_condition_failed")


class PersistenceNotConfiguredError(EmailReaderError):
    """The physical email persistence contract has not been configured."""

    def __init__(self) -> None:
        super().__init__("persistence_not_configured")


class PdfProcessingError(EmailReaderError):
    """A sanitized PDF failure whose fixed code is safe to persist or log."""


class StorageError(EmailReaderError):
    """A sanitized storage failure without AWS response or content details."""


class DiscoveryError(EmailReaderError):
    def __init__(self, failures: list[dict[str, str]]) -> None:
        self.failures = failures
        super().__init__("discovery_failed")


class ExtractionError(EmailReaderError):
    def __init__(self, code: str, result: dict[str, Any] | None = None) -> None:
        self.result = result
        super().__init__(code)


class StreamBatchError(EmailReaderError):
    def __init__(self, failures: list[dict[str, Any]]) -> None:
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
    "PdfProcessingError",
    "PersistenceNotConfiguredError",
    "StorageError",
    "StreamBatchError",
]
