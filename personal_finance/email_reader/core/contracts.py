"""Define the ports implemented by providers, repositories, and processors."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any, Protocol

from email_reader.core.models import (
    Connection,
    Destination,
    DestinationSnapshot,
    DiscoveryBatch,
    DocumentRoute,
    EmailAttachment,
    EmailIdentity,
    EmailMessage,
    ExtractionRegistration,
    ExtractionResult,
    MailExport,
    ProcessingClaim,
    SecretReference,
    StatementSettings,
    StorageResult,
)

# Persistence ports expose the operations required by each use case.


class ConnectionRepository(Protocol):
    """Look up connection settings by their application identity."""

    def get_connection(self, connection_id: str) -> Connection:
        """Return the settings for a single connection."""
        ...


class CheckpointRepository(Protocol):
    """Independent synchronization cursors scoped to connection and label."""

    def get_checkpoint(self, connection_id: str, label: str) -> str | None:
        """Return None for a label that has not completed its initial scan."""
        ...

    def save_checkpoint(
        self, connection_id: str, label: str, history_id: str
    ) -> None:
        """Commit only this label's cursor after all registrations succeed."""
        ...


class EmailRepository(Protocol):
    """Persist registrations and track their processing lifecycle."""

    def register_email(self, email_metadata: dict[str, Any]) -> None:
        """Register discovered email metadata for later processing."""
        ...

    def get_email(
        self, connection_id: str, message_id: str
    ) -> dict[str, Any] | None:
        """Return the matching registration if it exists."""
        ...

    def mark_processing(
        self, connection_id: str, message_id: str
    ) -> ProcessingClaim:
        """Claim the registration and report whether processing can start."""
        ...

    def mark_completed(
        self, connection_id: str, message_id: str, result: dict[str, Any]
    ) -> None:
        """Record a successful processing outcome."""
        ...

    def mark_failed(
        self, connection_id: str, message_id: str, error: dict[str, Any]
    ) -> None:
        """Record a failed processing outcome."""
        ...


class StreamRecordDecoder(Protocol):
    """Translate persistence events into application identities."""

    def decode_stream_record(
        self, record: dict[str, Any]
    ) -> EmailIdentity | None:
        """Return the identity when the record should trigger processing."""
        ...


class ExtractionRepository(Protocol):
    """Read a registered email and save an extraction outcome conditionally."""

    def load(self, identity: EmailIdentity) -> ExtractionRegistration | None:
        """Read the routing label and prior status for a registered email."""
        ...

    def reserve_mail_export(
        self,
        identity: EmailIdentity,
        export: MailExport,
        *,
        expected_status: str | None,
    ) -> None:
        """Save the JSON destination and timestamp before the first upload."""
        ...

    def save(
        self,
        identity: EmailIdentity,
        result: ExtractionResult,
        *,
        expected_status: str | None,
    ) -> None:
        """Store the outcome if the registration still has the prior status."""
        ...


class EmailPersistence(
    ConnectionRepository,
    CheckpointRepository,
    EmailRepository,
    StreamRecordDecoder,
    Protocol,
):
    """Combine persistence ports for callers that provide a shared adapter."""


# Provider and configuration ports keep service-specific APIs at the edges.


class EmailReader(Protocol):
    """Expose normalized email facts and stable references across retries."""

    def discover(
        self,
        connection_id: str,
        checkpoint: str | None,
        label: str,
        check_time: Callable[[], None],
    ) -> DiscoveryBatch:
        """Yield each matching message once with the selected label.

        Scope the opaque checkpoint to a connection and label. A new label
        starts with no checkpoint. Commit the returned checkpoint after
        consuming the batch and registering its messages. Provider metadata
        supplements the canonical application fields.
        """
        ...

    def read_message(
        self,
        connection_id: str,
        message_id: str,
        *,
        notification: bool = False,
    ) -> EmailMessage:
        """Read normalized attachments and any available message content."""
        ...

    def read_attachment(
        self, connection_id: str, message_id: str, attachment: EmailAttachment
    ) -> bytes:
        """Read the original attachment bytes for the PDF processor."""
        ...


class ReaderResolver(Protocol):
    """Select an email reader by provider."""

    def resolve(self, provider: str) -> EmailReader:
        """Return the adapter registered for the provider."""
        ...


class SecretResolver(Protocol):
    """Resolve secret values from a configured reference."""

    def resolve(self, reference: SecretReference | str) -> Mapping[str, Any]:
        """Read the resolved settings for the supplied reference."""
        ...


class PasswordProvider(Protocol):
    """Expose the password-only settings interface."""

    def get_password(self, connection: Connection, alias: str) -> str:
        """Resolve a password by connection and alias."""
        ...


class StatementSettingsProvider(Protocol):
    """Supply the extraction settings for one selected label."""

    def get_settings(
        self, connection: Connection, label: str
    ) -> StatementSettings:
        """Resolve the password and destination prefix for the label."""
        ...


# Document ports allow validation, storage, and routing to be reused.


class PdfValidator(Protocol):
    """Validate a PDF independently of the provider that supplied it."""

    def validate_pdf(self, pdf_bytes: bytes) -> None:
        """Raise a validation error for an unreadable PDF."""
        ...


class PdfProcessor(PdfValidator, Protocol):
    """Inspect and unlock PDF content."""

    def is_encrypted(self, pdf_bytes: bytes) -> bool:
        """Report whether the PDF requires decryption."""
        ...

    def unlock_pdf(
        self, pdf_bytes: bytes, password: str | None = None
    ) -> bytes:
        """Return a readable PDF using the supplied password if needed."""
        ...


class DocumentStorage(Protocol):
    """Store documents at caller-supplied destinations."""

    def put_metadata(
        self, metadata: Mapping[str, Any], destination: Destination
    ) -> StorageResult:
        """Store metadata and report the resulting object."""
        ...

    def put_pdf(
        self,
        pdf_bytes: bytes,
        destination: Destination,
        *,
        source_id: str | None = None,
    ) -> StorageResult:
        """Store a readable PDF, optionally requiring a matching source on reuse."""
        ...

    def object_exists(self, bucket: str, key: str) -> bool:
        """Report whether the object exists at the supplied location."""
        ...


class AttachmentExporter(Protocol):
    """Store one readable PDF and return its stable destination."""

    def export(
        self,
        reader: EmailReader,
        identity: EmailIdentity,
        attachment: EmailAttachment,
        *,
        settings: StatementSettings,
        check_time: Callable[[], None],
    ) -> Destination:
        """Read, process, and store the attachment using its label settings."""
        ...


class RoutingPolicy(Protocol):
    """Classify configured labels and compute document destinations."""

    def labels_for(self, provider: str) -> Sequence[str]:
        """Return the configured labels for a provider."""
        ...

    def select_route(
        self, provider: str, labels: Sequence[str]
    ) -> DocumentRoute:
        """Select a matching route according to the routing policy."""
        ...

    def destination_snapshot(
        self,
        user_id: str,
        connection_id: str,
        message_id: str,
        route: DocumentRoute,
    ) -> DestinationSnapshot:
        """Capture the destination for a message's future PDF uploads."""
        ...

    def metadata_destination(self, metadata: Mapping[str, Any]) -> Destination:
        """Derive a stable destination for the given metadata revision."""
        ...

    def pdf_destination(
        self, snapshot: DestinationSnapshot, attachment: EmailAttachment
    ) -> Destination:
        """Derive an attachment destination from a saved snapshot."""
        ...
