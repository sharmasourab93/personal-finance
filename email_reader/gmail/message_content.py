"""Normalize Gmail MIME bodies for attachment-free extraction."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from email.message import Message
from typing import Any

from email_reader.core.errors import GmailReaderError
from email_reader.core.models import EmailBodyPart, EmailContent
from email_reader.gmail.response import _headers_by_name, _received_times

BODY_TYPES = {"text/plain", "text/html"}


def part_headers(part: Mapping[str, Any]) -> dict[str, str]:
    """Read case-insensitive MIME headers when Gmail includes them."""
    return _headers_by_name({"headers": part.get("headers", [])})


def disposition(headers: Mapping[str, str]) -> str:
    """Read the MIME disposition without its optional parameters."""
    return (
        headers.get("content-disposition", "").split(";", 1)[0].strip().lower()
    )


def message_content(
    message: Mapping[str, Any],
    read_part: Callable[[Mapping[str, Any]], bytes],
) -> EmailContent | None:
    """Read the chosen body and the headers used in the exported document."""
    payload = message["payload"]
    parts = _body_parts(payload, read_part)
    if not parts:
        return None

    headers = part_headers(payload)
    _, received_at, _ = _received_times(message.get("internalDate"))
    return EmailContent(
        sender=headers.get("from", ""),
        recipient=headers.get("to", ""),
        subject=headers.get("subject", ""),
        received_at=received_at,
        parts=parts,
    )


def _body_parts(
    part: Mapping[str, Any],
    read_part: Callable[[Mapping[str, Any]], bytes],
) -> tuple[EmailBodyPart, ...]:
    """Read mixed parts in order and choose one multipart alternative."""
    mime_type = (part.get("mimeType") or "").split(";", 1)[0].strip().lower()
    headers = part_headers(part)
    if part.get("filename") or disposition(headers) == "attachment":
        return ()

    if mime_type in BODY_TYPES:
        content = read_part(part.get("body", {}))
        content_header = Message()
        content_header["Content-Type"] = headers.get("content-type", mime_type)
        charset = content_header.get_content_charset() or "utf-8"
        try:
            text = content.decode(charset)
        except LookupError, UnicodeError:
            try:
                text = content.decode("utf-8")
            except UnicodeError:
                raise GmailReaderError("invalid_message_body") from None
        if not text.strip():
            return ()
        if mime_type == "text/plain":
            return (EmailBodyPart("text/plain", text),)
        return (EmailBodyPart("text/html", text),)

    children = part.get("parts", [])
    if mime_type == "multipart/alternative":
        # Try declared plain alternatives first, regardless of their position.
        alternatives = sorted(
            children, key=lambda child: child.get("mimeType") != "text/plain"
        )
        fallback = ()
        invalid_body = False
        for child in alternatives:
            try:
                result = _body_parts(child, read_part)
            except GmailReaderError as error:
                if error.code != "invalid_message_body":
                    raise
                invalid_body = True
                continue
            if any(body.mime_type == "text/plain" for body in result):
                return result
            if result and not fallback:
                fallback = result
        if invalid_body and not fallback:
            raise GmailReaderError("invalid_message_body")
        return fallback

    return tuple(
        body for child in children for body in _body_parts(child, read_part)
    )
