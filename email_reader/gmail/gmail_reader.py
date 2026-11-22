"""Gmail reads and synchronization through an authenticated client provider.

Message discovery, listing and history reads target one explicitly selected label.
This module has no connection repository, secret resolver, persistence or storage
dependency. Supply GmailAuthenticator, or use from_credentials/from_environment
for standalone reads. OAuth and credential handling live in authentication.py.
"""

from __future__ import annotations

import base64
import binascii
from collections.abc import Callable, Iterator, Mapping, Sequence
from datetime import datetime, timezone
from typing import Any

from email_reader.contracts import EmailReader
from email_reader.gmail.authentication import (
    GmailAuthenticator,
    GmailClientProvider,
    GmailCredentials,
)
from email_reader.gmail.response import flat_message_response
from email_reader.models import (
    DiscoveredEmail,
    DiscoveryBatch,
    EmailAttachment,
    EmailMessage,
    EmailReaderError,
)

_SUMMARY_DEPTHS = (4, 8, 16, 32)


class GmailReaderError(EmailReaderError):
    """A Gmail failure containing only a fixed, non-sensitive classification."""


class GmailReader(EmailReader):
    """Provider adapter whose only runtime dependency supplies Gmail clients."""

    def __init__(self, authenticator: GmailClientProvider) -> None:
        self._authenticator = authenticator

    @classmethod
    def from_credentials(
        cls,
        credentials: GmailCredentials | Mapping[str, Any],
        *,
        connection_id: str = "default",
    ) -> GmailReader:
        """Read one account using credentials already resolved by the caller."""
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
        GMAIL_REFRESH_TOKEN. SSM names/paths must be resolved by the caller first.
        GMAIL_CONNECTION_ID selects the account binding (default: default).
        """
        return cls(
            GmailAuthenticator.from_environment(
                environment, connection_id=connection_id
            )
        )

    def get_client(self, connection_id: str) -> Any:
        """Delegate authentication without knowing how credentials are obtained."""
        return self._authenticator.get_client(connection_id)

    def get_labels(self, connection_id: str) -> list[dict[str, Any]]:
        """Return mailbox label objects; Gmail label listing is unpaginated."""

        response = self._execute(
            lambda: self.get_client(connection_id)
            .users()
            .labels()
            .list(userId="me")
        )
        labels = response.get("labels", [])
        if not isinstance(labels, list):
            raise GmailReaderError("invalid_gmail_response")
        return labels

    def resolve_label_id(self, connection_id: str, label_name: str) -> str:
        """Resolve one exact label name; listing the label catalog reads no mail."""
        label_name = self._single_label(label_name)
        for label in self.get_labels(connection_id):
            if isinstance(label, dict) and label.get("name") == label_name:
                return self._required_string(label.get("id"))
        raise GmailReaderError("configured_label_not_found")

    def resolve_label_ids(
        self, connection_id: str, label_names: Sequence[str]
    ) -> dict[str, str]:
        """Compatibility wrapper accepting exactly one name, never multiple labels."""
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
        attachments_only requires has:attachment; exclude_attachments requires
        -has:attachment. Both attachment flags cannot be True together.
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
        search = query.strip() if query else ""
        filters = []
        if unread_only:
            filters.append("is:unread")
        if attachments_only:
            filters.append("has:attachment")
        elif exclude_attachments:
            filters.append("-has:attachment")
        if filters:
            search = " ".join(([f"({search})"] if search else []) + filters)
        if search:
            parameters["q"] = search
        return self._execute(
            lambda: self.get_client(connection_id)
            .users()
            .messages()
            .list(**parameters)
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

        Omit filters/query to enumerate all messages under this label, regardless
        of read status. Metadata requires get_message_metadata for each ID.
        An optional deadline callback runs before every page request. This method
        neither persists progress nor changes Gmail read/unread flags.
        Attachment inclusion/exclusion flags are mutually exclusive and remain
        unchanged across pages. Both False leaves attachment status unrestricted.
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
        while True:
            if check_time is not None:
                check_time()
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
            page_token = self._next_page_token(page, seen_tokens)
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
        """Return history for one label; expired checkpoints raise history_expired."""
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
            lambda: self.get_client(connection_id)
            .users()
            .history()
            .list(**parameters),
            missing_code="history_expired",
        )

    def get_history_id(self, connection_id: str) -> str:
        """Capture mailbox history before a full scan, even for empty mailboxes."""

        response = self._execute(
            lambda: self.get_client(connection_id)
            .users()
            .getProfile(userId="me", fields="historyId")
        )
        return self._required_string(response.get("historyId"))

    def get_message_metadata(
        self, connection_id: str, message_id: str
    ) -> dict[str, Any]:
        """Read identifiers, labels, timestamps and headers without email bodies."""

        return self._execute(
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
                fields="id,threadId,labelIds,historyId,internalDate,sizeEstimate,payload/headers",
            ),
            missing_code="message_not_found",
        )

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
        """Return a plain list of flat records across every matching label page.

        max_results is the page size, not a total limit. Deleted messages and
        messages moved out of the label during listing are omitted. Other
        failures propagate; a failed scan never returns a successful partial list.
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
                if error.code in {"message_not_found", "message_label_mismatch"}:
                    continue
                raise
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
    ) -> dict[str, Any]:
        """Read bounded MIME structure, omitting all body.data at every depth."""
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
                lambda: self.get_client(connection_id)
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
                metadata.get("payload"), depth
            )
            if has_attachments is not None:
                metadata["payload"].setdefault("headers", [])
                metadata["has_attachments"] = has_attachments
                return metadata
        # An incomplete projection must never be reported as attachment-free.
        raise GmailReaderError("message_structure_too_deep")

    @staticmethod
    def _summary_part_fields(depth: int) -> str:
        fields = "mimeType,filename,headers(name,value)"
        for _ in range(depth):
            fields = f"mimeType,filename,headers(name,value),parts({fields})"
        return fields

    @classmethod
    def _mime_attachment_presence(cls, part: Any, depth: int) -> bool | None:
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
        # Filename/disposition distinguish text attachments from message bodies.
        # File MIME types also cover unnamed binary attachments such as PDFs.
        media_type = mime_type.split(";", 1)[0].strip().lower()
        multipart = media_type.startswith("multipart/")
        if filename or disposition == "attachment" or not (
            multipart or media_type.startswith("text/")
        ):
            return True
        children = part.get("parts", [])
        if not isinstance(children, list):
            raise GmailReaderError("invalid_gmail_response")
        if depth <= 0 and (multipart or children):
            return None
        incomplete = False
        for child in children:
            presence = cls._mime_attachment_presence(child, depth - 1)
            if presence:
                return True
            incomplete |= presence is None
        return None if incomplete else False

    def _get_message_payload(
        self, connection_id: str, message_id: str
    ) -> dict[str, Any]:
        """Read the full MIME payload only during extraction."""

        return self._execute(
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

        The caller must fully consume ``messages`` and register each value before
        saving ``checkpoint``. Metadata is fetched lazily; failures during that
        iteration must prevent the checkpoint write. The caller must keep the
        checkpoint scoped to this connection and label; None starts a full scan
        of this label only. No other configured label is enumerated.
        """
        label = self._single_label(label)
        check_time()
        label_id = self.resolve_label_id(connection_id, label)
        initial = checkpoint is None
        candidates: set[str] = set()
        next_checkpoint = ""
        if checkpoint is not None:
            try:
                candidates, next_checkpoint = self._history_candidates(
                    connection_id, checkpoint, label_id, check_time
                )
            except GmailReaderError as error:
                if error.code != "history_expired":
                    raise
                initial = True
        if initial:
            check_time()
            # Changes during enumeration are replayed on the next invocation.
            next_checkpoint = self.get_history_id(connection_id)
            candidates = self._label_message_ids(
                connection_id,
                label_id,
                check_time,
                attachments_only=False,
            )
        return DiscoveryBatch(
            messages=self._discovered_messages(
                connection_id, candidates, label, label_id, check_time
            ),
            checkpoint=next_checkpoint,
        )

    def _label_message_ids(
        self,
        connection_id: str,
        label_id: str,
        check_time: Callable[[], None],
        *,
        attachments_only: bool,
    ) -> set[str]:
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
        ids: set[str] = set()
        page_token = None
        seen_tokens: set[str] = set()
        while True:
            check_time()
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
            page_token = self._next_page_token(page, seen_tokens)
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
        for message_id in sorted(candidates):
            check_time()
            try:
                message = self._response_metadata(
                    connection_id, message_id, label_id, check_time=check_time
                )
            except GmailReaderError as error:
                if error.code in {"message_not_found", "message_label_mismatch"}:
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
        self, connection_id: str, message_id: str
    ) -> EmailMessage:
        """Normalize Gmail's MIME tree into opaque attachment descriptors."""

        message = self._get_message_payload(connection_id, message_id)
        try:
            attachments = tuple(self._mime_attachments(message["payload"]))
        except GmailReaderError:
            raise
        except Exception:
            raise GmailReaderError("invalid_gmail_response") from None
        return EmailMessage(message_id=message_id, attachments=attachments)

    def _mime_attachments(
        self, payload: Mapping[str, Any], path: str = "0"
    ) -> Iterator[EmailAttachment]:
        filename = payload.get("filename") or ""
        mime_type = payload.get("mimeType") or "application/octet-stream"
        if not isinstance(filename, str) or not isinstance(mime_type, str):
            raise GmailReaderError("invalid_gmail_response")
        body = payload.get("body", {})
        attachment_id = body.get("attachmentId")
        is_pdf = (
            mime_type.split(";", 1)[0].strip().lower() == "application/pdf"
        )
        if attachment_id or filename or is_pdf:
            stable_identity = str(payload.get("partId") or path)
            yield EmailAttachment(
                attachment_id=stable_identity,
                filename=filename
                or ("document.pdf" if is_pdf else "attachment"),
                mime_type=mime_type,
                reference={
                    "attachment_id": attachment_id,
                    "data": body.get("data"),
                },
            )
        for index, part in enumerate(payload.get("parts", [])):
            yield from self._mime_attachments(part, f"{path}.{index}")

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
        GmailReader._validate_attachment_filters(attachments_only, exclude_attachments)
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
        if not isinstance(attachments_only, bool) or not isinstance(
            exclude_attachments, bool
        ):
            raise GmailReaderError("invalid_message_query")
        if attachments_only and exclude_attachments:
            raise GmailReaderError("conflicting_attachment_filters")

    @staticmethod
    def _single_label(value: Any) -> str:
        if not isinstance(value, str) or not value.strip():
            raise GmailReaderError("single_label_required")
        return value

    @staticmethod
    def _required_string(value: Any) -> str:
        if not isinstance(value, str) or not value:
            raise GmailReaderError("invalid_gmail_response")
        return value

    @classmethod
    def _next_page_token(
        cls, page: Mapping[str, Any], seen: set[str]
    ) -> str | None:
        token = page.get("nextPageToken")
        if token is None:
            return None
        token = cls._required_string(token)
        if token in seen:
            raise GmailReaderError("invalid_gmail_pagination")
        seen.add(token)
        return token

    @staticmethod
    def _execute(
        request_factory: Callable[[], Any],
        *,
        missing_code: str = "gmail_resource_not_found",
    ) -> dict[str, Any]:
        """Use bounded SDK backoff while suppressing provider diagnostics."""

        try:
            response = request_factory().execute(num_retries=3)
        except EmailReaderError:
            raise
        except Exception as error:
            if type(error).__name__ == "RefreshError":
                code = "oauth_refresh_failed"
            else:
                status = getattr(getattr(error, "resp", None), "status", None)
                if status == 404:
                    code = missing_code
                elif status == 401:
                    code = "gmail_unauthorized"
                elif status == 403:
                    code = "gmail_access_denied_or_rate_limited"
                elif status == 429 or (
                    isinstance(status, int) and status >= 500
                ):
                    code = "gmail_temporarily_unavailable"
                else:
                    code = "gmail_request_failed"
            raise GmailReaderError(code) from None
        if not isinstance(response, dict):
            raise GmailReaderError("invalid_gmail_response")
        return response
