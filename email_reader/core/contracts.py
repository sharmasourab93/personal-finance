"""Small structural interfaces for dependency inversion and standalone reuse."""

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
    ProcessingClaim,
    SecretReference,
    StatementSettings,
    StorageResult,
)


class ConnectionRepository(Protocol):
    def get_connection(self, connection_id: str) -> Connection: ...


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
    def register_email(self, email_metadata: dict[str, Any]) -> None: ...

    def get_email(
        self, connection_id: str, message_id: str
    ) -> dict[str, Any] | None: ...

    def mark_processing(
        self, connection_id: str, message_id: str
    ) -> ProcessingClaim: ...

    def mark_completed(
        self, connection_id: str, message_id: str, result: dict[str, Any]
    ) -> None: ...

    def mark_failed(
        self, connection_id: str, message_id: str, error: dict[str, Any]
    ) -> None: ...


class StreamRecordDecoder(Protocol):
    def decode_stream_record(self, record: dict[str, Any]) -> EmailIdentity | None: ...


class ExtractionRepository(Protocol):
    """Read a registered email and save an extraction outcome conditionally."""

    def load(self, identity: EmailIdentity) -> ExtractionRegistration | None: ...

    def save(
        self,
        identity: EmailIdentity,
        result: ExtractionResult,
        *,
        expected_status: str | None,
    ) -> None: ...


class EmailPersistence(
    ConnectionRepository,
    CheckpointRepository,
    EmailRepository,
    StreamRecordDecoder,
    Protocol,
):
    """Combined adapter contract used only by the composition root."""


class EmailReader(Protocol):
    """Provider strategy; raw API envelopes never enter application services.

    Discovery accepts one label string and yields each matching message once,
    with only that selected label and a nonempty opaque checkpoint. The caller
    scopes the cursor to connection and label, starting with None for a new label.
    The checkpoint is safe to commit only after full consumption and
    successful registration. Provider metadata may add fields but cannot replace
    canonical identity/status/routing fields. Message/attachment identities must
    remain stable across retries. Attachment bytes may be encrypted; unlocking
    belongs exclusively to the separately injected PDF processor.
    """

    def discover(
        self,
        connection_id: str,
        checkpoint: str | None,
        label: str,
        check_time: Callable[[], None],
    ) -> DiscoveryBatch: ...

    def read_message(self, connection_id: str, message_id: str) -> EmailMessage: ...

    def read_attachment(
        self, connection_id: str, message_id: str, attachment: EmailAttachment
    ) -> bytes: ...


class ReaderResolver(Protocol):
    def resolve(self, provider: str) -> EmailReader: ...


class SecretResolver(Protocol):
    def resolve(self, reference: SecretReference | str) -> Mapping[str, Any]: ...


class PasswordProvider(Protocol):
    def get_password(self, connection: Connection, alias: str) -> str: ...


class StatementSettingsProvider(Protocol):
    def get_settings(self, connection: Connection, label: str) -> StatementSettings: ...


class PdfValidator(Protocol):
    def validate_pdf(self, pdf_bytes: bytes) -> None: ...


class PdfProcessor(PdfValidator, Protocol):
    def is_encrypted(self, pdf_bytes: bytes) -> bool: ...

    def unlock_pdf(self, pdf_bytes: bytes, password: str | None = None) -> bytes: ...


class DocumentStorage(Protocol):
    def put_metadata(
        self, metadata: Mapping[str, Any], destination: Destination
    ) -> StorageResult: ...

    def put_pdf(self, pdf_bytes: bytes, destination: Destination) -> StorageResult: ...

    def object_exists(self, bucket: str, key: str) -> bool: ...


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
    ) -> Destination: ...


class RoutingPolicy(Protocol):
    def labels_for(self, provider: str) -> Sequence[str]: ...

    def select_route(self, provider: str, labels: Sequence[str]) -> DocumentRoute: ...

    def destination_snapshot(
        self, user_id: str, connection_id: str, message_id: str, route: DocumentRoute
    ) -> DestinationSnapshot: ...

    def metadata_destination(self, metadata: Mapping[str, Any]) -> Destination: ...

    def pdf_destination(
        self, snapshot: DestinationSnapshot, attachment: EmailAttachment
    ) -> Destination: ...
