"""Find and decode the attachments in the MIME parts of a Gmail message."""

from __future__ import annotations

import base64
import binascii
from collections.abc import Iterator, Mapping
from typing import Any

from email_reader.core.errors import GmailReaderError
from email_reader.core.models import EmailAttachment, is_pdf_attachment
from email_reader.gmail.message_content import (
    BODY_TYPES,
    disposition,
    part_headers,
)

_IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".gif")


def structure_fields(depth: int) -> str:
    """Select the names and types of all parts to a depth, and no content."""
    fields = "mimeType,filename,headers(name,value)"
    for _ in range(depth):
        fields = f"mimeType,filename,headers(name,value),parts({fields})"
    return fields


def has_attachment(
    part: Any, depth: int, *, pdf_only: bool = False
) -> bool | None:
    """Search a structure that was read to a depth with structure_fields.

    Return None when only a deeper read can tell.
    """
    if not isinstance(part, dict):
        raise GmailReaderError("invalid_gmail_response")
    mime_type, filename = part.get("mimeType"), part.get("filename", "")
    if (
        not isinstance(mime_type, str)
        or not mime_type.strip()
        or not isinstance(filename, str)
    ):
        raise GmailReaderError("invalid_gmail_response")
    printed_disposition = _structure_disposition(part.get("headers", []))
    # Filename and disposition distinguish text attachments from bodies.
    # File MIME types also cover unnamed binary attachments such as PDFs.
    media_type = _media_type(mime_type)
    multipart = media_type.startswith("multipart/")
    if pdf_only:
        found = is_pdf_attachment(filename, mime_type)
    else:
        found = (
            bool(filename)
            or printed_disposition == "attachment"
            or not (multipart or media_type.startswith("text/"))
        )
    if found:
        return True

    children = part.get("parts", [])
    if not isinstance(children, list):
        raise GmailReaderError("invalid_gmail_response")
    if depth <= 0 and (multipart or children):
        return None
    incomplete = False
    for child in children:
        presence = has_attachment(child, depth - 1, pdf_only=pdf_only)
        if presence:
            return True
        incomplete |= presence is None
    return None if incomplete else False


def mime_attachments(
    part: Mapping[str, Any], path: str = "0"
) -> Iterator[EmailAttachment]:
    """Yield attachment descriptors in MIME pre-order."""
    attachment = _attachment(part, path)
    if attachment is not None:
        yield attachment
    for index, child in enumerate(part.get("parts", [])):
        yield from mime_attachments(child, f"{path}.{index}")


def decode_attachment(data: Any) -> bytes:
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


def _media_type(mime_type: str) -> str:
    return mime_type.split(";", 1)[0].strip().lower()


def _structure_disposition(headers: Any) -> str:
    """Check the headers of one part and read its disposition."""
    if not isinstance(headers, list):
        raise GmailReaderError("invalid_gmail_response")
    value = ""
    for header in headers:
        if (
            not isinstance(header, dict)
            or not isinstance(header.get("name"), str)
            or not isinstance(header.get("value"), str)
        ):
            raise GmailReaderError("invalid_gmail_response")
        if header["name"].lower() == "content-disposition":
            value = header["value"].split(";", 1)[0].strip().lower()
    return value


def _attachment(part: Mapping[str, Any], path: str) -> EmailAttachment | None:
    """Describe one part, or return None if it is a body or a container."""
    filename = part.get("filename") or ""
    mime_type = part.get("mimeType") or "application/octet-stream"
    if not isinstance(filename, str) or not isinstance(mime_type, str):
        raise GmailReaderError("invalid_gmail_response")
    body = part.get("body", {})
    attachment_id = body.get("attachmentId")
    media_type = _media_type(mime_type)
    headers = part_headers(part)
    placement = disposition(headers)
    is_pdf = media_type == "application/pdf"
    if not (
        filename
        or is_pdf
        or placement == "attachment"
        or (attachment_id and media_type not in BODY_TYPES)
    ):
        return None

    is_inline = (
        placement != "attachment"
        and media_type.startswith("image/")
        and not is_pdf_attachment(filename, mime_type)
        and (placement == "inline" or bool(headers.get("content-id")))
    )
    # Some issuers mark embedded logos as generic binary files.
    inline_cid = None
    if (
        media_type == "application/octet-stream"
        and placement == "inline"
        and filename.lower().endswith(_IMAGE_SUFFIXES)
    ):
        inline_cid = headers.get("content-id", "").strip().strip("<>")
    return EmailAttachment(
        # Use the tree path when Gmail omits the part identifier.
        attachment_id=str(part.get("partId") or path),
        filename=filename or ("document.pdf" if is_pdf else "attachment"),
        mime_type=mime_type,
        reference={
            "attachment_id": attachment_id,
            "data": body.get("data"),
            "inline_cid": inline_cid,
        },
        is_inline=is_inline,
    )
