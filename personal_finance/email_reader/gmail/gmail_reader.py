"""Gmail reads and synchronization through an authenticated client provider.

Discovery, listing, and history reads target one explicitly selected label.
Supply GmailAuthenticator or use from_credentials or from_environment for
standalone reads. OAuth and credential handling live in authentication.py.

api_request.py sends the requests, listing.py searches a label and follows
its pages, and attachments.py and message_content.py read the MIME parts.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import replace
from datetime import datetime, timezone
from functools import partial
from typing import Any

from email_reader.core.contracts import EmailReader
from email_reader.core.errors import EmailReaderError, GmailReaderError
from email_reader.core.models import (
    DiscoveredEmail,
    DiscoveryBatch,
    EmailAttachment,
    EmailMessage,
)
from email_reader.gmail.api_request import execute, required_string
from email_reader.gmail.attachments import (
    decode_attachment,
    has_attachment,
    mime_attachments,
    structure_fields,
)
from email_reader.gmail.authentication import (
    GmailAuthenticator,
    GmailClientProvider,
    GmailCredentials,
    silence_oauth_logs,
)
from email_reader.gmail.listing import (
    MessageSearch,
    iter_pages,
    single_label,
)
from email_reader.gmail.message_content import (
    image_references,
    message_content,
)
from email_reader.gmail.response import flat_message_response

_STRUCTURE_DEPTHS = (4, 8, 16, 32)
_SUMMARY_HEADERS = ("From", "To", "Subject", "Date", "Message-ID")
_HISTORY_CHANGES = (
    "messagesAdded",
    "messagesDeleted",
    "labelsAdded",
    "labelsRemoved",
)
# The message was deleted or left the label after it was listed.
_UNAVAILABLE_MESSAGE_CODES = frozenset(
    {"message_not_found", "message_label_mismatch"}
)


class GmailReader(EmailReader):
    """Read Gmail through an injected provider of authenticated clients."""

    def __init__(self, authenticator: GmailClientProvider) -> None:
        """Use the supplied client provider for all Gmail reads."""
        self._authenticator = authenticator
        # Injected clients need the same protection from SDK diagnostics.
        silence_oauth_logs()

    @classmethod
    def from_credentials(
        cls,
        credentials: GmailCredentials | Mapping[str, Any],
        *,
        connection_id: str = "default",
    ) -> GmailReader:
        """Read one account using caller-supplied credentials."""
        return cls(
            GmailAuthenticator.from_credentials(
                credentials, connection_id=connection_id
            )
        )

    @classmethod
    def from_environment(
        cls,
        environment: Mapping[str, str] | None = None,
        *,
        connection_id: str | None = None,
    ) -> GmailReader:
        """Use resolved environment credentials with no AWS dependencies.

        Supply GMAIL_CREDENTIALS_JSON, or GMAIL_CLIENT_ID/GMAIL_CLIENT_SECRET/
        GMAIL_REFRESH_TOKEN. Resolve SSM references before calling this method.
        GMAIL_CONNECTION_ID selects the account and defaults to default.
        """
        return cls(
            GmailAuthenticator.from_environment(
                environment, connection_id=connection_id
            )
        )

    def get_client(self, connection_id: str) -> Any:
        """Get an authenticated client for the selected connection."""
        return self._authenticator.get_client(connection_id)

    # Labels

    def get_labels(self, connection_id: str) -> list[dict[str, Any]]:
        """Return the mailbox's unpaginated label catalog."""
        response = self._request(
            connection_id,
            "list_labels",
            lambda users: users.labels().list(userId="me"),
        )
        labels = response.get("labels", [])
        if not isinstance(labels, list):
            raise GmailReaderError("invalid_gmail_response")
        return labels

    def resolve_label_id(self, connection_id: str, label_name: str) -> str:
        """Resolve one exact name from the mailbox's label catalog."""
        label_name = single_label(label_name)
        for label in self.get_labels(connection_id):
            if isinstance(label, dict) and label.get("name") == label_name:
                return required_string(label.get("id"))
        raise GmailReaderError("configured_label_not_found")

    def resolve_label_ids(
        self, connection_id: str, label_names: Sequence[str]
    ) -> dict[str, str]:
        """Resolve exactly one label name through the sequence interface."""
        if (
            not isinstance(label_names, Sequence)
            or isinstance(label_names, (str, bytes))
            or len(label_names) != 1
        ):
            raise GmailReaderError("single_label_required")
        label_name = single_label(label_names[0])
        return {label_name: self.resolve_label_id(connection_id, label_name)}

    # Messages of one label

    def list_messages(
        self,
        connection_id: str,
        label_id: str,
        page_token: str | None = None,
        *,
        attachments_only: bool = False,
        exclude_attachments: bool = False,
        unread_only: bool = False,
        query: str | None = None,
        max_results: int = 500,
    ) -> dict[str, Any]:
        """Return one ID page with optional unread and attachment filters.

        All flags default to False, adding no restriction for that property.
        attachments_only requires has:attachment. exclude_attachments requires
        -has:attachment. The attachment flags are mutually exclusive.
        unread_only can combine with either valid attachment selection.
        Other query conditions still apply. Reading never marks messages read.
        Use iter_messages to consume every matching page.
        """
        label_id = single_label(label_id)
        search = MessageSearch(
            attachments_only=attachments_only,
            exclude_attachments=exclude_attachments,
            unread_only=unread_only,
            query=query,
            max_results=max_results,
        )
        return self._list_page(connection_id, label_id, search, page_token)

    def iter_messages(
        self,
        connection_id: str,
        label_id: str,
        page_token: str | None = None,
        *,
        attachments_only: bool = False,
        exclude_attachments: bool = False,
        unread_only: bool = False,
        query: str | None = None,
        max_results: int = 500,
        check_time: Callable[[], None] | None = None,
    ) -> Iterator[dict[str, Any]]:
        """Yield message-ID references across all matching pages, lazily.

        With no filters or query, all messages under this label are eligible.
        Use get_message_metadata to fetch metadata for each ID. The deadline
        callback runs before every page request. The same filters apply across
        all pages, and reading does not modify Gmail flags or save progress.
        """
        label_id = single_label(label_id)
        search = MessageSearch(
            attachments_only=attachments_only,
            exclude_attachments=exclude_attachments,
            unread_only=unread_only,
            query=query,
            max_results=max_results,
        )
        yield from self._iter_search(
            connection_id, label_id, search, page_token, check_time
        )

    @flat_message_response("get_list")
    def get_list(
        self,
        connection_id: str,
        label: str,
        *,
        user_id: str = "sourab",
        attachments_only: bool = False,
        exclude_attachments: bool = False,
        unread_only: bool = False,
        query: str | None = None,
        max_results: int = 100,
        check_time: Callable[[], None] | None = None,
    ) -> list[dict[str, Any]]:
        """Return flat metadata across every matching label page.

        max_results sets the page size. Messages deleted or moved out of the
        label during listing are omitted. Other failures abort the scan.
        """
        search = MessageSearch(
            attachments_only=attachments_only,
            exclude_attachments=exclude_attachments,
            unread_only=unread_only,
            query=query,
            max_results=max_results,
        )
        if check_time is not None:
            if not callable(check_time):
                raise GmailReaderError("invalid_message_query")
            check_time()
        label_id = self.resolve_label_id(connection_id, label)
        messages: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        for reference in self._iter_search(
            connection_id, label_id, search, check_time=check_time
        ):
            message_id = reference["id"]
            if message_id in seen_ids:
                continue
            seen_ids.add(message_id)
            metadata = self._available_structure(
                connection_id, message_id, label_id, check_time
            )
            if metadata is not None and search.accepts(metadata):
                messages.append(metadata)
        return messages

    def _iter_search(
        self,
        connection_id: str,
        label_id: str,
        search: MessageSearch,
        page_token: str | None = None,
        check_time: Callable[[], None] | None = None,
    ) -> Iterator[dict[str, Any]]:
        """Yield the checked message references of every page."""
        for page in iter_pages(
            "list_messages",
            partial(self._list_page, connection_id, label_id, search),
            page_token=page_token,
            check_time=check_time,
        ):
            messages = page.get("messages", [])
            if not isinstance(messages, list):
                raise GmailReaderError("invalid_gmail_response")
            for message in messages:
                if not isinstance(message, dict):
                    raise GmailReaderError("invalid_gmail_response")
                required_string(message.get("id"))
                yield message

    def _list_page(
        self,
        connection_id: str,
        label_id: str,
        search: MessageSearch,
        page_token: str | None,
    ) -> dict[str, Any]:
        parameters: dict[str, Any] = {
            "userId": "me",
            "labelIds": [label_id],
            "maxResults": search.max_results,
            "includeSpamTrash": True,
        }
        if page_token is not None:
            parameters["pageToken"] = page_token
        if search.text:
            parameters["q"] = search.text
        return self._request(
            connection_id,
            "list_messages",
            lambda users: users.messages().list(**parameters),
        )

    # Mailbox history

    def list_history(
        self,
        connection_id: str,
        start_history_id: str,
        page_token: str | None = None,
        *,
        label_id: str,
    ) -> dict[str, Any]:
        """Return history for one label or report an expired checkpoint."""
        parameters: dict[str, Any] = {
            "userId": "me",
            "startHistoryId": start_history_id,
            "labelId": single_label(label_id),
            "maxResults": 500,
        }
        if page_token is not None:
            parameters["pageToken"] = page_token
        return self._request(
            connection_id,
            "list_history",
            lambda users: users.history().list(**parameters),
            missing_code="history_expired",
        )

    def get_history_id(self, connection_id: str) -> str:
        """Read the mailbox checkpoint before a full scan."""
        response = self._request(
            connection_id,
            "get_profile",
            lambda users: users.getProfile(userId="me", fields="historyId"),
        )
        return required_string(response.get("historyId"))

    # Metadata of one message

    def get_message_metadata(
        self, connection_id: str, message_id: str
    ) -> dict[str, Any]:
        """Read identifiers, labels, timestamps, and selected headers."""
        return self._request(
            connection_id,
            "get_message_metadata",
            lambda users: users.messages().get(
                userId="me",
                id=message_id,
                format="metadata",
                metadataHeaders=list(_SUMMARY_HEADERS),
                fields=(
                    "id,threadId,labelIds,historyId,internalDate,"
                    "sizeEstimate,payload/headers"
                ),
            ),
            missing_code="message_not_found",
        )

    def get_pdf_message_metadata(
        self,
        connection_id: str,
        message_id: str,
        label_id: str,
        *,
        check_time: Callable[[], None] | None = None,
    ) -> dict[str, Any] | None:
        """Return body-free metadata when the message has a PDF attachment."""
        metadata = self._message_structure(
            connection_id,
            message_id,
            label_id,
            check_time=check_time,
            pdf_only=True,
        )
        return metadata if metadata["has_attachments"] else None

    @flat_message_response("get_message")
    def get_message(
        self,
        connection_id: str,
        message_id: str,
        *,
        label: str,
        user_id: str = "sourab",
    ) -> dict[str, Any]:
        """Return one flat metadata record within the selected label.

        Attachment presence and labels come from the same projected MIME
        metadata response. Body/attachment data is never requested, and deeply
        nested structures have a fixed request limit independent of label size.
        """
        if not isinstance(message_id, str) or not message_id.strip():
            raise GmailReaderError("invalid_message_id")
        label_id = self.resolve_label_id(connection_id, label)
        return self._message_structure(connection_id, message_id, label_id)

    def _available_structure(
        self,
        connection_id: str,
        message_id: str,
        label_id: str,
        check_time: Callable[[], None] | None,
    ) -> dict[str, Any] | None:
        """Return None for a message that is no longer under the label."""
        try:
            return self._message_structure(
                connection_id, message_id, label_id, check_time=check_time
            )
        except GmailReaderError as error:
            if error.code in _UNAVAILABLE_MESSAGE_CODES:
                return None
            raise

    def _message_structure(
        self,
        connection_id: str,
        message_id: str,
        label_id: str,
        *,
        check_time: Callable[[], None] | None = None,
        pdf_only: bool = False,
    ) -> dict[str, Any]:
        """Read bounded MIME structure and omit body data at every depth."""
        if not isinstance(message_id, str) or not message_id.strip():
            raise GmailReaderError("invalid_message_id")
        for depth in _STRUCTURE_DEPTHS:
            if check_time is not None:
                check_time()
            fields = (
                "id,threadId,labelIds,historyId,internalDate,sizeEstimate,"
                f"payload({structure_fields(depth)})"
            )
            metadata = self._request(
                connection_id,
                "get_message_structure",
                lambda users, fields=fields: users.messages().get(
                    userId="me", id=message_id, format="full", fields=fields
                ),
                missing_code="message_not_found",
            )
            if metadata.get("id") != message_id:
                raise GmailReaderError("message_identity_mismatch")
            label_ids = metadata.get("labelIds", [])
            if not isinstance(label_ids, list) or any(
                not isinstance(value, str) for value in label_ids
            ):
                raise GmailReaderError("invalid_gmail_response")
            if label_id not in label_ids:
                raise GmailReaderError("message_label_mismatch")
            found = has_attachment(
                metadata.get("payload"), depth, pdf_only=pdf_only
            )
            if found is not None:
                metadata["payload"].setdefault("headers", [])
                metadata["has_attachments"] = found
                return metadata
        # An incomplete projection must never be reported as attachment-free.
        raise GmailReaderError("message_structure_too_deep")

    # Discovery

    def discover(
        self,
        connection_id: str,
        checkpoint: str | None,
        label: str,
        check_time: Callable[[], None],
    ) -> DiscoveryBatch:
        """Discover one label and return a checkpoint to commit later.

        Consume and register all lazily fetched messages before saving the
        checkpoint. Scope the checkpoint to this connection and label.
        A None checkpoint starts a full scan of the selected label.
        """
        label = single_label(label)
        check_time()
        label_id = self.resolve_label_id(connection_id, label)
        candidates, next_checkpoint = self._discovery_candidates(
            connection_id, checkpoint, label_id, check_time
        )
        return DiscoveryBatch(
            messages=self._discovered_messages(
                connection_id, candidates, label, label_id, check_time
            ),
            checkpoint=next_checkpoint,
        )

    def _discovery_candidates(
        self,
        connection_id: str,
        checkpoint: str | None,
        label_id: str,
        check_time: Callable[[], None],
    ) -> tuple[set[str], str]:
        """Use history when available or capture a fresh scan checkpoint."""
        if checkpoint is not None:
            try:
                return self._history_candidates(
                    connection_id, checkpoint, label_id, check_time
                )
            except GmailReaderError as error:
                if error.code != "history_expired":
                    raise

        check_time()
        # Capture the checkpoint before enumeration so changes can replay.
        next_checkpoint = self.get_history_id(connection_id)
        candidates = {
            message["id"]
            for message in self.iter_messages(
                connection_id, label_id, check_time=check_time
            )
        }
        return candidates, next_checkpoint

    def _history_candidates(
        self,
        connection_id: str,
        checkpoint: str,
        label_id: str,
        check_time: Callable[[], None],
    ) -> tuple[set[str], str]:
        """Collect changed message IDs and the last page's checkpoint."""
        ids: set[str] = set()
        page: dict[str, Any] = {}
        for page in iter_pages(
            "list_history",
            lambda token: self.list_history(
                connection_id, checkpoint, token, label_id=label_id
            ),
            check_time=check_time,
        ):
            for change in page.get("history", []):
                for message in change.get("messages", []):
                    ids.add(required_string(message.get("id")))
                for kind in _HISTORY_CHANGES:
                    for item in change.get(kind, []):
                        ids.add(required_string(item["message"].get("id")))
        return ids, required_string(page.get("historyId"))

    def _discovered_messages(
        self,
        connection_id: str,
        candidates: set[str],
        label: str,
        label_id: str,
        check_time: Callable[[], None],
    ) -> Iterator[DiscoveredEmail]:
        """Fetch current label metadata for candidate IDs in sorted order."""
        for message_id in sorted(candidates):
            check_time()
            metadata = self._available_structure(
                connection_id, message_id, label_id, check_time
            )
            if metadata is not None:
                yield _discovered_email(metadata, label)

    # Content for extraction

    def read_message(
        self,
        connection_id: str,
        message_id: str,
        *,
        notification: bool = False,
    ) -> EmailMessage:
        """Read attachment descriptors and exportable content from one payload."""
        payload = self._get_message_payload(connection_id, message_id)
        try:
            return self._read_payload(
                connection_id, message_id, payload, notification
            )
        except GmailReaderError:
            raise
        except EmailReaderError as error:
            raise GmailReaderError(error.code) from None
        except Exception:
            raise GmailReaderError("invalid_gmail_response") from None

    def _get_message_payload(
        self, connection_id: str, message_id: str
    ) -> dict[str, Any]:
        """Read the full MIME payload only during extraction."""
        return self._request(
            connection_id,
            "get_message_payload",
            lambda users: users.messages().get(
                userId="me", id=message_id, format="full"
            ),
            missing_code="message_not_found",
        )

    def _read_payload(
        self,
        connection_id: str,
        message_id: str,
        payload: Mapping[str, Any],
        notification: bool,
    ) -> EmailMessage:
        """Read the body only if the message has nothing to download."""
        attachments = tuple(mime_attachments(payload["payload"]))
        message = EmailMessage(message_id=message_id, attachments=attachments)
        downloads = [a for a in attachments if not a.is_inline]
        # A notification can embed logos that are marked as binary files.
        # Never inspect the body if any real download or PDF is present.
        if downloads and not (
            notification and all(a.reference["inline_cid"] for a in downloads)
        ):
            return message
        content = message_content(
            payload,
            partial(self._read_body_part, connection_id, message_id),
            prefer_html=notification,
        )
        if not downloads:
            return replace(message, content=content)
        # The body must show each of these files, or it is a real download.
        if content is None:
            return message
        shown = image_references(content)
        if any(a.reference["inline_cid"] not in shown for a in downloads):
            return message
        return replace(
            message,
            attachments=tuple(replace(a, is_inline=True) for a in attachments),
            content=content,
        )

    def _read_body_part(
        self, connection_id: str, message_id: str, body: Mapping[str, Any]
    ) -> bytes:
        """Read inline text bytes or a body stored separately by Gmail."""
        attachment_id = body.get("attachmentId")
        if attachment_id:
            if not isinstance(attachment_id, str):
                raise GmailReaderError("invalid_message_body")
            return self.get_attachment(
                connection_id, message_id, attachment_id
            )
        try:
            return decode_attachment(body.get("data", ""))
        except GmailReaderError:
            raise GmailReaderError("invalid_message_body") from None

    def get_attachment(
        self, connection_id: str, message_id: str, attachment_id: str
    ) -> bytes:
        """Download and strictly decode one Gmail attachment into memory."""
        response = self._request(
            connection_id,
            "get_attachment",
            lambda users: users.messages()
            .attachments()
            .get(userId="me", messageId=message_id, id=attachment_id),
            missing_code="attachment_not_found",
        )
        return decode_attachment(response.get("data"))

    def read_attachment(
        self, connection_id: str, message_id: str, attachment: EmailAttachment
    ) -> bytes:
        """Resolve this provider's opaque attachment reference into bytes."""
        reference = attachment.reference
        if not isinstance(reference, Mapping):
            raise GmailReaderError("invalid_attachment_reference")
        attachment_id = reference.get("attachment_id")
        if attachment_id:
            if not isinstance(attachment_id, str):
                raise GmailReaderError("invalid_attachment_reference")
            return self.get_attachment(
                connection_id, message_id, attachment_id
            )
        return decode_attachment(reference.get("data"))

    def _request(
        self,
        connection_id: str,
        operation: str,
        build: Callable[[Any], Any],
        *,
        missing_code: str = "gmail_resource_not_found",
    ) -> dict[str, Any]:
        """Send the request that build makes from the client's users."""
        return execute(
            operation,
            lambda: build(self.get_client(connection_id).users()),
            missing_code=missing_code,
        )


def _discovered_email(
    metadata: Mapping[str, Any], label: str
) -> DiscoveredEmail:
    """Shape the metadata of one message for the discovery record."""
    try:
        headers = {
            item["name"].lower(): item.get("value", "")
            for item in metadata["payload"]["headers"]
        }
        history_id = required_string(metadata.get("historyId"))
        received_at = datetime.fromtimestamp(
            int(metadata["internalDate"]) / 1000, tz=timezone.utc
        )
        return DiscoveredEmail(
            message_id=metadata["id"],
            sync_token=history_id,
            sender=headers.get("from", ""),
            subject=headers.get("subject", ""),
            received_at=received_at.isoformat(),
            labels=(label,),
            has_attachment=metadata["has_attachments"],
            provider_metadata={"gmail_history_id": history_id},
        )
    except Exception:
        raise GmailReaderError("invalid_gmail_response") from None
