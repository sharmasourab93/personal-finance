"""Shared provider-neutral application values."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal, NotRequired, TypedDict

from email_reader.core.errors import EmailReaderError as EmailReaderError


class SecretReference(TypedDict, total=False):
    """Exactly one SSM source, directly named or read from an environment variable.

    parameter references contain a JSON object; path references contain individual
    secret parameters whose relative hierarchy names become mapping keys.
    """

    parameter: str
    parameter_env: str
    path: str
    path_env: str


class Connection(TypedDict):
    user_id: str
    connection_id: str
    provider: str
    credentials: NotRequired[dict[str, Any]]
    credentials_reference: NotRequired[SecretReference | str]
    password_reference: NotRequired[SecretReference]


class EmailIdentity(TypedDict):
    connection_id: str
    message_id: str


class Destination(TypedDict):
    bucket: str
    key: str


@dataclass(frozen=True)
class ExtractionRegistration:
    """The registered metadata and prior status needed to extract one email."""

    provider: str | None
    password_alias: str | None
    status: str | None


@dataclass(frozen=True)
class StatementSettings:
    """Password and optional output prefix for a single statement label."""

    password: str | None = field(default=None, repr=False)
    s3_prefix: str | None = None


@dataclass(frozen=True)
class ExtractionResult:
    """The stored PDFs and, for a terminal failure, its sanitized reason code."""

    documents: tuple[Destination, ...]
    error_code: str | None = None

    @property
    def status(self) -> Literal["COMPLETED", "NO_PDF", "FAILED"]:
        if self.error_code is not None:
            return "FAILED"
        return "COMPLETED" if self.documents else "NO_PDF"


class DestinationSnapshot(TypedDict):
    bucket: str
    key_prefix: str


class StorageResult(Destination):
    created: bool


@dataclass(frozen=True)
class DocumentRoute:
    label: str
    source: str
    document_type: str
    folder: str
    password_alias: str
    priority: float = 0


ProcessingClaim = Literal["ACQUIRED", "ALREADY_COMPLETED", "BUSY"]


@dataclass(frozen=True)
class DiscoveredEmail:
    """Normalized discovery metadata, excluding bodies and attachment bytes."""

    message_id: str
    sync_token: str
    sender: str = field(repr=False)
    subject: str = field(repr=False)
    received_at: str
    labels: tuple[str, ...]
    has_attachment: bool
    provider_metadata: Mapping[str, Any] = field(default_factory=dict, repr=False)


@dataclass(frozen=True)
class DiscoveryBatch:
    """Commit checkpoint only after successfully consuming and registering messages."""

    messages: Iterable[DiscoveredEmail]
    checkpoint: str


@dataclass(frozen=True)
class EmailAttachment:
    """Opaque provider reference plus normalized attachment descriptors."""

    attachment_id: str
    filename: str = field(repr=False)
    mime_type: str
    reference: Any = field(default=None, repr=False)

    @property
    def is_pdf(self) -> bool:
        return self.mime_type.split(";", 1)[
            0
        ].strip().lower() == "application/pdf" or self.filename.lower().endswith(".pdf")


@dataclass(frozen=True)
class EmailMessage:
    message_id: str
    attachments: tuple[EmailAttachment, ...]
