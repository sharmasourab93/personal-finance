"""Email persistence boundary awaiting the application's physical item contract.

The generic DynamoDBApi implements table operations without email assumptions.
This repository will map the normalized application contracts to those operations
once table keys, item layouts, stream images and ownership rules are provided.
Until then, every domain operation raises explicitly instead of fabricating data
or successful writes. Constructing this class performs no network operation.
"""

from __future__ import annotations

from typing import Any

from email_reader.dynamodb.dynamodb_api import DynamoDBApi
from email_reader.models import (
    Connection,
    EmailIdentity,
    EmailReaderError,
    ProcessingClaim,
)


class PersistenceNotConfiguredError(EmailReaderError):
    """The physical email persistence contract has not been configured."""

    def __init__(self) -> None:
        super().__init__("persistence_not_configured")


class DynamoDBEmailRepository:
    """Map email use cases onto an injected, schema-independent DynamoDB API.

    table_name retains external configuration without defining a table schema.
    The future implementation must define item mapping, conditional writes,
    processing ownership and stream eligibility. The adapter must preserve
    existing processing results and destinations on duplicate registration.
    """

    def __init__(self, api: DynamoDBApi, table_name: str | None = None) -> None:
        self._api = api
        self._table_name = table_name

    # Connections

    def get_connection(self, connection_id: str) -> Connection:
        """Return normalized identity/provider and references to secure settings."""
        raise PersistenceNotConfiguredError()

    # Label-scoped synchronization checkpoints

    def get_checkpoint(self, connection_id: str, label: str) -> str | None:
        """Return this label's opaque cursor, or None before its initial scan.

        A newly selected label must not reuse a cursor saved for another label
        or a mailbox-wide cursor. Physical checkpoint keys remain undecided.
        """
        raise PersistenceNotConfiguredError()

    def save_checkpoint(
        self, connection_id: str, label: str, history_id: str
    ) -> None:
        """Save only this label's cursor after successful metadata registration.

        Conditional updates must prevent concurrent progress from regressing and
        must never advance another connection/label pair's checkpoint.
        """
        raise PersistenceNotConfiguredError()

    # Email registration and processing lifecycle

    def register_email(self, email_metadata: dict[str, Any]) -> None:
        """Create if absent; retain existing state, results and destination."""
        raise PersistenceNotConfiguredError()

    def get_email(self, connection_id: str, message_id: str) -> dict[str, Any] | None:
        """Return a normalized application record, or None for confirmed absence."""
        raise PersistenceNotConfiguredError()

    def mark_processing(self, connection_id: str, message_id: str) -> ProcessingClaim:
        """Atomically acquire work, or report ALREADY_COMPLETED/BUSY.

        The future contract must recover abandoned claims and prevent stale
        workers from overwriting newer results. BUSY remains retryable.
        """
        raise PersistenceNotConfiguredError()

    def mark_completed(
        self, connection_id: str, message_id: str, result: dict[str, Any]
    ) -> None:
        """Persist completion and attachment results for the owning attempt."""
        raise PersistenceNotConfiguredError()

    def mark_failed(
        self, connection_id: str, message_id: str, error: dict[str, Any]
    ) -> None:
        """Persist fixed failure codes/partial successes and release ownership."""
        raise PersistenceNotConfiguredError()

    # DynamoDB Stream translation

    def decode_stream_record(self, record: dict[str, Any]) -> EmailIdentity | None:
        """Decode the future item layout; return None for irrelevant records.

        Select email INSERTs in PENDING and explicit MODIFY transitions back to
        PENDING. Ignore unrelated items and our PROCESSING, FAILED or COMPLETED
        updates. Raise on malformed recognized email records. Original PENDING
        events must remain eligible when retried after an extraction failure.
        """
        raise PersistenceNotConfiguredError()
