"""Gmail reads and synchronization through an authenticated client provider.

Discovery, listing, and history reads target one explicitly selected label.
Supply GmailAuthenticator or use from_credentials or from_environment for
standalone reads. OAuth and credential handling live in authentication.py.
"""

from __future__ import annotations

import base64
import binascii
import logging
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
    is_pdf_attachment,
)
from email_reader.gmail.authentication import (
    GmailAuthenticator,
    GmailClientProvider,
    GmailCredentials,
    silence_oauth_logs,
)
from email_reader.gmail.message_content import (
    BODY_TYPES,
    disposition,
    image_references,
    message_content,
    part_headers,
)
from email_reader.gmail.response import flat_message_response

logger = logging.getLogger(__name__)

_MAX_API_RETRIES = 3
_SUMMARY_DEPTHS = (4, 8, 16, 32)
_UNAVAILABLE_MESSAGE_CODES = frozenset(
    {"message_not_found", "message_label_mismatch"}
)
_TEMPORARY_REQUEST_ERROR = "gmail_temporarily_unavailable"
_REQUEST_ERROR_BY_STATUS = {
    401: "gmail_unauthorized",
    403: "gmail_access_denied_or_rate_limited",
    429: _TEMPORARY_REQUEST_ERROR,
}


class _RetryLoggingTransport:
    """Forward SDK attempts to the original authenticated HTTP transport."""

    def __init__(self, transport: Any, operation: str) -> None:
        self._transport = transport
        self._operation = operation
        self._attempts = 0

    def request(self, *args: Any, **kwargs: Any) -> Any:
        """Log an actual retry without inspecting the request or response."""
        self._attempts += 1
        if self._attempts > 1:
            logger.warning(
                "Retrying Gmail API request [operation=%s retry=%d max_retries=%d]",
                self._operation,
                self._attempts - 1,
                _MAX_API_RETRIES,
            )
        return self._transport.request(*args, **kwargs)


def _execute_request(request: Any, operation: str) -> Any:
    """Observe SDK retries while leaving the SDK in charge of backoff."""
    try:
        from googleapiclient.http import HttpRequest
    except ImportError:
        # Injected clients can be used without the Google SDK installed.
        pass
    else:
        if type(request) is HttpRequest and request.http is not None:
            return request.execute(
                http=_RetryLoggingTransport(request.http, operation),
                num_retries=_MAX_API_RETRIES,
            )
    return request.execute(num_retries=_MAX_API_RETRIES)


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

    def get_labels(self, connection_id: str) -> list[dict[str, Any]]:
        """Return the mailbox's unpaginated label catalog."""

        response = self._execute(
            "list_labels",
            lambda: self.get_client(connection_id)
            .users()
            .labels()
            .list(userId="me"),
        )
        labels = response.get("labels", [])
        if not isinstance(labels, list):
            raise GmailReaderError("invalid_gmail_response")
        return labels

    def resolve_label_id(self, connection_id: str, label_name: str) -> str:
        """Resolve one exact name from the mailbox's label catalog."""
        label_name = self._single_label(label_name)
        for label in self.get_labels(connection_id):
            if isinstance(label, dict) and label.get("name") == label_name:
                return self._required_string(label.get("id"))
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
        label_name = self._single_label(label_names[0])
        return {label_name: self.resolve_label_id(connection_id, label_name)}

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
        label_id = self._single_label(label_id)
        self._validate_list_options(
            attachments_only=attachments_only,
            exclude_attachments=exclude_attachments,
            unread_only=unread_only,
            query=query,
            max_results=max_results,
        )
        parameters: dict[str, Any] = {
            "userId": "me",
            "labelIds": [label_id],
            "maxResults": max_results,
            "includeSpamTrash": True,
        }
        if page_token is not None:
            parameters["pageToken"] = page_token

        # Group a caller's query before adding the selected filters.
        search = query.strip() if query else ""
        filters = [
            term
            for enabled, term in (
                (unread_only, "is:unread"),
                (attachments_only, "has:attachment"),
                (exclude_attachments, "-has:attachment"),
            )
            if enabled
        ]
        if filters:
            search = " ".join(([f"({search})"] if search else []) + filters)
        if search:
            parameters["q"] = search
        return self._execute(
            "list_messages",
            lambda: self.get_client(connection_id)
            .users()
            .messages()
            .list(**parameters),
        )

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
        label_id = self._single_label(label_id)
        self._validate_list_options(
            attachments_only=attachments_only,
            exclude_attachments=exclude_attachments,
            unread_only=unread_only,
            query=query,
            max_results=max_results,
        )
        seen_tokens: set[str] = set()
        if page_token is not None:
            seen_tokens.add(self._required_string(page_token))
        page_number = 0
        while True:
            if check_time is not None:
                check_time()
            page_number += 1
            page = self.list_messages(
                connection_id,
                label_id,
                page_token,
                attachments_only=attachments_only,
                exclude_attachments=exclude_attachments,
                unread_only=unread_only,
                query=query,
                max_results=max_results,
            )
            messages = page.get("messages", [])
            if not isinstance(messages, list):
                raise GmailReaderError("invalid_gmail_response")
            for message in messages:
                if not isinstance(message, dict):
                    raise GmailReaderError("invalid_gmail_response")
                self._required_string(message.get("id"))
                yield message
            page_token = self._next_page_token(
                page,
                seen_tokens,
                operation="list_messages",
                page_number=page_number,
            )
            if page_token is None:
                return

    def list_history(
        self,
        connection_id: str,
        start_history_id: str,
        page_token: str | None = None,
        *,
        label_id: str,
    ) -> dict[str, Any]:
        """Return history for one label or report an expired checkpoint."""
        label_id = self._single_label(label_id)
        parameters: dict[str, Any] = {
            "userId": "me",
            "startHistoryId": start_history_id,
            "labelId": label_id,
            "maxResults": 500,
        }
        if page_token is not None:
            parameters["pageToken"] = page_token
        return self._execute(
            "list_history",
            lambda: self.get_client(connection_id)
            .users()
            .history()
            .list(**parameters),
            missing_code="history_expired",
        )

    def get_history_id(self, connection_id: str) -> str:
        """Read the mailbox checkpoint before a full scan."""

        response = self._execute(
            "get_profile",
            lambda: self.get_client(connection_id)
            .users()
            .getProfile(userId="me", fields="historyId"),
        )
        return self._required_string(response.get("historyId"))

    def get_message_metadata(
        self, connection_id: str, message_id: str
    ) -> dict[str, Any]:
        """Read identifiers, labels, timestamps, and selected headers."""

        return self._execute(
            "get_message_metadata",
            lambda: self.get_client(connection_id)
            .users()
            .messages()
            .get(
                userId="me",
                id=message_id,
                format="metadata",
                metadataHeaders=[
                    "From",
                    "To",
                    "Subject",
                    "Date",
                    "Message-ID",
                ],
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
        metadata = self._response_metadata(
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
        return self._response_metadata(connection_id, message_id, label_id)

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
        self._validate_list_options(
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
        for reference in self.iter_messages(
            connection_id,
            label_id,
            attachments_only=attachments_only,
            exclude_attachments=exclude_attachments,
            unread_only=unread_only,
            query=query,
            max_results=max_results,
            check_time=check_time,
        ):
            message_id = reference["id"]
            if message_id in seen_ids:
                continue
            seen_ids.add(message_id)
            try:
                metadata = self._response_metadata(
                    connection_id, message_id, label_id, check_time=check_time
                )
            except GmailReaderError as error:
                if error.code in _UNAVAILABLE_MESSAGE_CODES:
                    continue
                raise

            # Recheck flags in case a message changed after it was listed.
            if unread_only and "UNREAD" not in metadata["labelIds"]:
                continue
            if attachments_only and not metadata["has_attachments"]:
                continue
            if exclude_attachments and metadata["has_attachments"]:
                continue
            messages.append(metadata)
        return messages

    def _response_metadata(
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
        for depth in _SUMMARY_DEPTHS:
            if check_time is not None:
                check_time()
            fields = (
                "id,threadId,labelIds,historyId,internalDate,sizeEstimate,"
                f"payload({self._summary_part_fields(depth)})"
            )
            metadata = self._execute(
                "get_message_structure",
                lambda fields=fields: self.get_client(connection_id)
                .users()
                .messages()
                .get(userId="me", id=message_id, format="full", fields=fields),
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
            has_attachments = self._mime_attachment_presence(
                metadata.get("payload"), depth, pdf_only=pdf_only
            )
            if has_attachments is not None:
                metadata["payload"].setdefault("headers", [])
                metadata["has_attachments"] = has_attachments
                return metadata
        # An incomplete projection must never be reported as attachment-free.
        raise GmailReaderError("message_structure_too_deep")

    @staticmethod
    def _summary_part_fields(depth: int) -> str:
        """Build a field projection for the requested MIME tree depth."""
        fields = "mimeType,filename,headers(name,value)"
        for _ in range(depth):
            fields = f"mimeType,filename,headers(name,value),parts({fields})"
        return fields

    @classmethod
    def _mime_attachment_presence(
        cls, part: Any, depth: int, *, pdf_only: bool = False
    ) -> bool | None:
        """Return None only when the projection needs a deeper read."""
        if not isinstance(part, dict):
            raise GmailReaderError("invalid_gmail_response")
        mime_type, filename = part.get("mimeType"), part.get("filename", "")
        headers = part.get("headers", [])
        if (
            not isinstance(mime_type, str)
            or not mime_type.strip()
            or not isinstance(filename, str)
            or not isinstance(headers, list)
        ):
            raise GmailReaderError("invalid_gmail_response")
        disposition = ""
        for header in headers:
            if (
                not isinstance(header, dict)
                or not isinstance(header.get("name"), str)
                or not isinstance(header.get("value"), str)
            ):
                raise GmailReaderError("invalid_gmail_response")
            if header["name"].lower() == "content-disposition":
                disposition = header["value"].split(";", 1)[0].strip().lower()
        # Filename and disposition distinguish text attachments from bodies.
        # File MIME types also cover unnamed binary attachments such as PDFs.
        media_type = mime_type.split(";", 1)[0].strip().lower()
        multipart = media_type.startswith("multipart/")
        if pdf_only:
            if is_pdf_attachment(filename, mime_type):
                return True
        elif (
            filename
            or disposition == "attachment"
            or not (multipart or media_type.startswith("text/"))
        ):
            return True
        children = part.get("parts", [])
        if not isinstance(children, list):
            raise GmailReaderError("invalid_gmail_response")
        if depth <= 0 and (multipart or children):
            return None
        incomplete = False
        for child in children:
            presence = cls._mime_attachment_presence(
                child, depth - 1, pdf_only=pdf_only
            )
            if presence:
                return True
            incomplete |= presence is None
        return None if incomplete else False

    def _get_message_payload(
        self, connection_id: str, message_id: str
    ) -> dict[str, Any]:
        """Read the full MIME payload only during extraction."""

        return self._execute(
            "get_message_payload",
            lambda: self.get_client(connection_id)
            .users()
            .messages()
            .get(userId="me", id=message_id, format="full"),
            missing_code="message_not_found",
        )

    def get_attachment(
        self, connection_id: str, message_id: str, attachment_id: str
    ) -> bytes:
        """Download and strictly decode one Gmail attachment into memory."""

        response = self._execute(
            "get_attachment",
            lambda: self.get_client(connection_id)
            .users()
            .messages()
            .attachments()
            .get(userId="me", messageId=message_id, id=attachment_id),
            missing_code="attachment_not_found",
        )
        return self._decode_attachment(response.get("data"))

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
        label = self._single_label(label)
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
        candidates = self._label_message_ids(
            connection_id, label_id, check_time, attachments_only=False
        )
        return candidates, next_checkpoint

    def _label_message_ids(
        self,
        connection_id: str,
        label_id: str,
        check_time: Callable[[], None],
        *,
        attachments_only: bool,
    ) -> set[str]:
        """Collect each distinct message ID from the selected label."""
        return {
            message["id"]
            for message in self.iter_messages(
                connection_id,
                label_id,
                attachments_only=attachments_only,
                check_time=check_time,
            )
        }

    def _history_candidates(
        self,
        connection_id: str,
        checkpoint: str,
        label_id: str,
        check_time: Callable[[], None],
    ) -> tuple[set[str], str]:
        """Collect changed message IDs and the last page's checkpoint."""
        ids: set[str] = set()
        page_token = None
        seen_tokens: set[str] = set()
        page_number = 0
        while True:
            check_time()
            page_number += 1
            page = self.list_history(
                connection_id, checkpoint, page_token, label_id=label_id
            )
            for change in page.get("history", []):
                for message in change.get("messages", []):
                    ids.add(self._required_string(message.get("id")))
                for field in (
                    "messagesAdded",
                    "messagesDeleted",
                    "labelsAdded",
                    "labelsRemoved",
                ):
                    for item in change.get(field, []):
                        ids.add(
                            self._required_string(item["message"].get("id"))
                        )
            page_token = self._next_page_token(
                page,
                seen_tokens,
                operation="list_history",
                page_number=page_number,
            )
            if page_token is None:
                return ids, self._required_string(page.get("historyId"))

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
            try:
                message = self._response_metadata(
                    connection_id, message_id, label_id, check_time=check_time
                )
            except GmailReaderError as error:
                if error.code in _UNAVAILABLE_MESSAGE_CODES:
                    continue
                raise
            try:
                current_labels = set(message.get("labelIds", []))
                if label_id not in current_labels:
                    continue
                headers = {
                    item["name"].lower(): item.get("value", "")
                    for item in message.get("payload", {}).get("headers", [])
                }
                history_id = self._required_string(message.get("historyId"))
                received_at = datetime.fromtimestamp(
                    int(message["internalDate"]) / 1000, tz=timezone.utc
                ).isoformat()
                normalized = DiscoveredEmail(
                    message_id=message_id,
                    sync_token=history_id,
                    sender=headers.get("from", ""),
                    subject=headers.get("subject", ""),
                    received_at=received_at,
                    labels=(label,),
                    has_attachment=message["has_attachments"],
                    provider_metadata={"gmail_history_id": history_id},
                )
            except GmailReaderError:
                raise
            except Exception:
                raise GmailReaderError("invalid_gmail_response") from None
            yield normalized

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
            attachments = tuple(self._mime_attachments(payload["payload"]))
            message = EmailMessage(
                message_id=message_id, attachments=attachments
            )
            # Some issuers mark embedded logos as generic binary files.
            # Never inspect the body if any real download or PDF is present.
            candidates = [a for a in attachments if not a.is_inline]
            if candidates and (
                not notification
                or any(not a.reference.get("inline_cid") for a in candidates)
            ):
                return message
            content = message_content(
                payload,
                partial(self._read_body_part, connection_id, message_id),
                prefer_html=notification,
            )
            if candidates:
                if content is None:
                    return message
                referenced = image_references(content)
                if any(
                    a.reference["inline_cid"] not in referenced
                    for a in candidates
                ):
                    return message
                attachments = tuple(
                    replace(a, is_inline=True) for a in attachments
                )
            return replace(message, attachments=attachments, content=content)
        except GmailReaderError:
            raise
        except EmailReaderError as error:
            raise GmailReaderError(error.code) from None
        except Exception:
            raise GmailReaderError("invalid_gmail_response") from None

    def _mime_attachments(
        self, payload: Mapping[str, Any], path: str = "0"
    ) -> Iterator[EmailAttachment]:
        """Yield attachment descriptors in MIME pre-order."""
        filename = payload.get("filename") or ""
        mime_type = payload.get("mimeType") or "application/octet-stream"
        if not isinstance(filename, str) or not isinstance(mime_type, str):
            raise GmailReaderError("invalid_gmail_response")
        body = payload.get("body", {})
        attachment_id = body.get("attachmentId")
        media_type = mime_type.split(";", 1)[0].strip().lower()
        headers = part_headers(payload)
        part_disposition = disposition(headers)
        explicit_attachment = part_disposition == "attachment"
        is_pdf = media_type == "application/pdf"
        if (
            filename
            or is_pdf
            or explicit_attachment
            or (attachment_id and media_type not in BODY_TYPES)
        ):
            is_inline = (
                not explicit_attachment
                and media_type.startswith("image/")
                and not is_pdf_attachment(filename, mime_type)
                and (
                    part_disposition == "inline"
                    or bool(headers.get("content-id"))
                )
            )
            inline_cid = None
            if (
                media_type == "application/octet-stream"
                and part_disposition == "inline"
                and filename.lower().endswith(
                    (".png", ".jpg", ".jpeg", ".gif")
                )
            ):
                inline_cid = headers.get("content-id", "").strip().strip("<>")
            # Use the tree path when Gmail omits the part identifier.
            stable_identity = str(payload.get("partId") or path)
            yield EmailAttachment(
                attachment_id=stable_identity,
                filename=filename
                or ("document.pdf" if is_pdf else "attachment"),
                mime_type=mime_type,
                reference={
                    "attachment_id": attachment_id,
                    "data": body.get("data"),
                    "inline_cid": inline_cid,
                },
                is_inline=is_inline,
            )
        for index, part in enumerate(payload.get("parts", [])):
            yield from self._mime_attachments(part, f"{path}.{index}")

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
            return self._decode_attachment(body.get("data", ""))
        except GmailReaderError:
            raise GmailReaderError("invalid_message_body") from None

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
        return self._decode_attachment(reference.get("data"))

    @staticmethod
    def _decode_attachment(data: Any) -> bytes:
        """Decode URL-safe Base64 with or without the original padding."""
        if not isinstance(data, str):
            raise GmailReaderError("invalid_attachment_encoding")
        try:
            return base64.b64decode(
                (data + "=" * (-len(data) % 4)).encode("ascii"),
                altchars=b"-_",
                validate=True,
            )
        except ValueError, UnicodeEncodeError, binascii.Error:
            raise GmailReaderError("invalid_attachment_encoding") from None

    @staticmethod
    def _validate_list_options(
        *,
        attachments_only: bool,
        exclude_attachments: bool,
        unread_only: bool,
        query: str | None,
        max_results: int,
    ) -> None:
        """Check Gmail search flags, query type, and page size."""
        GmailReader._validate_attachment_filters(
            attachments_only, exclude_attachments
        )
        if (
            isinstance(max_results, bool)
            or not isinstance(max_results, int)
            or not 1 <= max_results <= 500
            or not isinstance(unread_only, bool)
            or (query is not None and not isinstance(query, str))
        ):
            raise GmailReaderError("invalid_message_query")

    @staticmethod
    def _validate_attachment_filters(
        attachments_only: bool, exclude_attachments: bool
    ) -> None:
        """Require boolean flags and a consistent attachment selection."""
        if not isinstance(attachments_only, bool) or not isinstance(
            exclude_attachments, bool
        ):
            raise GmailReaderError("invalid_message_query")
        if attachments_only and exclude_attachments:
            raise GmailReaderError("conflicting_attachment_filters")

    @staticmethod
    def _single_label(value: Any) -> str:
        """Require one label and preserve its exact spelling."""
        if not isinstance(value, str) or not value.strip():
            raise GmailReaderError("single_label_required")
        return value

    @staticmethod
    def _required_string(value: Any) -> str:
        """Require a nonempty string from the Gmail response."""
        if not isinstance(value, str) or not value:
            raise GmailReaderError("invalid_gmail_response")
        return value

    @classmethod
    def _next_page_token(
        cls,
        page: Mapping[str, Any],
        seen: set[str],
        *,
        operation: str,
        page_number: int,
    ) -> str | None:
        """Trace pagination progress and reject invalid or repeated tokens."""
        token = page.get("nextPageToken")
        if token is None:
            logger.debug(
                "Gmail pagination completed [operation=%s pages=%d]",
                operation,
                page_number,
            )
            return None
        try:
            token = cls._required_string(token)
            if token in seen:
                raise GmailReaderError("invalid_gmail_pagination")
        except GmailReaderError as error:
            logger.warning(
                "Gmail pagination failed [operation=%s page=%d reason=%s]",
                operation,
                page_number,
                error.code,
            )
            raise
        seen.add(token)
        logger.debug(
            "Gmail pagination continuing [operation=%s next_page=%d]",
            operation,
            page_number + 1,
        )
        return token

    @staticmethod
    def _execute(
        operation: str,
        request_factory: Callable[[], Any],
        *,
        missing_code: str = "gmail_resource_not_found",
    ) -> dict[str, Any]:
        """Use bounded SDK backoff while suppressing provider diagnostics."""

        logger.debug("Gmail API request started [operation=%s]", operation)
        try:
            response = _execute_request(request_factory(), operation)
        except EmailReaderError:
            logger.warning(
                "Gmail API request failed [operation=%s]", operation
            )
            raise
        except Exception as error:
            code = GmailReader._request_failure_code(error, missing_code)
            logger.warning(
                "Gmail API request failed [operation=%s reason=%s]",
                operation,
                code,
            )
            raise GmailReaderError(code) from None
        if not isinstance(response, dict):
            logger.warning(
                "Gmail API response rejected [operation=%s reason=invalid_gmail_response]",
                operation,
            )
            raise GmailReaderError("invalid_gmail_response")
        logger.debug("Gmail API request completed [operation=%s]", operation)
        return response

    @staticmethod
    def _request_failure_code(error: Exception, missing_code: str) -> str:
        """Classify SDK failures without retaining provider details."""
        if type(error).__name__ == "RefreshError":
            return "oauth_refresh_failed"
        status = getattr(getattr(error, "resp", None), "status", None)
        if status == 403:
            # Use only known SDK reasons. Never log the provider response.
            details = getattr(error, "error_details", None)
            if isinstance(details, list):
                reasons = [
                    item.get("reason")
                    for item in details
                    if isinstance(item, Mapping)
                ]
                if any(
                    reason
                    in ("forbidden", "insufficientPermissions", "domainPolicy")
                    for reason in reasons
                ):
                    return "gmail_access_denied"
                if any(
                    reason in ("userRateLimitExceeded", "rateLimitExceeded")
                    for reason in reasons
                ):
                    return "gmail_rate_limited"
        if status == 404:
            return missing_code
        if isinstance(status, int) and status >= 500:
            return _TEMPORARY_REQUEST_ERROR
        try:
            return _REQUEST_ERROR_BY_STATUS.get(status, "gmail_request_failed")
        except TypeError:
            return "gmail_request_failed"
