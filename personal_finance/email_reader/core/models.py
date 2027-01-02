"""Shared provider-neutral application values."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal, NotRequired, TypedDict

from email_reader.core.errors import EmailReaderError as EmailReaderError


class SecretReference(TypedDict, total=False):
    """Identify an SSM source by name or by environment variable.

    A parameter contains a JSON object. A path contains individual
    parameters whose relative names become mapping keys.
    """

    parameter: str
    parameter_env: str
    path: str
    path_env: str


class Connection(TypedDict):
    """Connection identity and settings for resolving credentials."""

    user_id: str
    connection_id: str
    provider: str
    credentials: NotRequired[dict[str, Any]]
    credentials_reference: NotRequired[SecretReference | str]
    password_reference: NotRequired[SecretReference]


class EmailIdentity(TypedDict):
    """Identify a message within its connection."""

    connection_id: str
    message_id: str


class Destination(TypedDict):
    """Identify a stored object by bucket and key."""

    bucket: str
    key: str


ProcessingType = Literal["PDF", "NOTIFICATION"]


class MailExport(TypedDict):
    """Keep the first processing time and JSON destination across retries."""

    processed_at: str
    destination: Destination


@dataclass(frozen=True)
class ExtractionRegistration:
    """The registered metadata and prior status needed to extract one email."""

    provider: str | None
    password_alias: str | None = field(repr=False)
    status: str | None
    mail_export: MailExport | None = field(default=None, repr=False)
    # Rows registered before Phase 2C have no processing type.
    processing_type: ProcessingType | None = None
    thread_id: str | None = field(default=None, repr=False)
    received_at_utc: str | None = field(default=None, repr=False)
    received_at_local: str | None = field(default=None, repr=False)
    sender: str | None = field(default=None, repr=False)
    subject: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class StatementSettings:
    """Password and optional output prefix for a single statement label."""

    password: str | None = field(default=None, repr=False)
    s3_prefix: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class ExtractionResult:
    """Store document outcomes and attachment presence observed by extraction."""

    documents: tuple[Destination, ...] = field(repr=False)
    error_code: str | None = None
    # None indicates that extraction could not inspect the message.
    has_attachment: bool | None = None
    # A fixed reason for a recognized message with no transaction to export.
    exclusion_reason: str | None = None
    attachment_outcomes: tuple[dict[str, str], ...] = field(
        default=(), repr=False
    )

    @property
    def status(
        self,
    ) -> Literal["COMPLETED", "NO_PDF", "FAILED", "EXCLUDED"]:
        """Classify the outcome, including partial storage before failure."""
        if self.exclusion_reason is not None:
            return "EXCLUDED"
        if self.error_code is not None:
            return "FAILED"
        return "COMPLETED" if self.documents else "NO_PDF"


class DestinationSnapshot(TypedDict):
    """Remember a bucket and prefix so later processing can reuse them."""

    bucket: str
    key_prefix: str


class StorageResult(Destination):
    """Report the destination and whether this operation created it."""

    created: bool


@dataclass(frozen=True)
class DocumentRoute:
    """Describe a configured label's classification and destination."""

    label: str = field(repr=False)
    source: str = field(repr=False)
    document_type: str = field(repr=False)
    folder: str = field(repr=False)
    password_alias: str = field(repr=False)
    priority: float = 0


ProcessingClaim = Literal["ACQUIRED", "ALREADY_COMPLETED", "BUSY"]


@dataclass(frozen=True)
class DiscoveredEmail:
    """Normalized discovery metadata, excluding bodies and attachment bytes."""

    # Keep provider identifiers and message metadata out of diagnostics.
    message_id: str = field(repr=False)
    sync_token: str = field(repr=False)
    sender: str = field(repr=False)
    subject: str = field(repr=False)
    received_at: str = field(repr=False)
    labels: tuple[str, ...] = field(repr=False)
    has_attachment: bool
    provider_metadata: Mapping[str, Any] = field(
        default_factory=dict, repr=False
    )


@dataclass(frozen=True)
class DiscoveryBatch:
    """Discovered messages and a checkpoint to commit after registration."""

    messages: Iterable[DiscoveredEmail] = field(repr=False)
    checkpoint: str = field(repr=False)


def is_pdf_attachment(filename: str, mime_type: str) -> bool:
    """Recognize a PDF from its declared media type or filename."""
    media_type = mime_type.split(";", 1)[0].strip().lower()
    return media_type == "application/pdf" or filename.lower().endswith(".pdf")


@dataclass(frozen=True)
class EmailAttachment:
    """Opaque provider reference plus normalized attachment descriptors."""

    attachment_id: str = field(repr=False)
    filename: str = field(repr=False)
    mime_type: str = field(repr=False)
    reference: Any = field(default=None, repr=False)
    is_inline: bool = False

    @property
    def is_pdf(self) -> bool:
        """Recognize a PDF by its declared media type or file extension."""
        return is_pdf_attachment(self.filename, self.mime_type)


@dataclass(frozen=True)
class EmailBodyPart:
    """A decoded plain-text or HTML part of the message body."""

    mime_type: Literal["text/plain", "text/html"]
    content: str = field(repr=False)


@dataclass(frozen=True)
class EmailContent:
    """Headers and body parts used to export an attachment-free message."""

    sender: str = field(repr=False)
    recipient: str = field(repr=False)
    subject: str = field(repr=False)
    received_at: str = field(repr=False)
    parts: tuple[EmailBodyPart, ...] = field(repr=False)
    # The domains that the mail provider checked. Anyone can type a sender.
    verified_domains: tuple[str, ...] = field(default=(), repr=False)


@dataclass(frozen=True)
class EmailMessage:
    """Describe available attachments and optional message content."""

    message_id: str = field(repr=False)
    attachments: tuple[EmailAttachment, ...] = field(repr=False)
    content: EmailContent | None = field(default=None, repr=False)

    @property
    def has_attachment(self) -> bool:
        """Count downloadable files while ignoring embedded body assets."""
        return any(
            not attachment.is_inline or attachment.is_pdf
            for attachment in self.attachments
        )
