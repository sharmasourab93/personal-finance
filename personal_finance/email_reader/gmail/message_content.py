"""Normalize Gmail MIME bodies for attachment-free extraction."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from email.message import Message
from html.parser import HTMLParser
from typing import Any

from email_reader.core.errors import GmailReaderError
from email_reader.core.models import EmailBodyPart, EmailContent
from email_reader.gmail.response import _headers_by_name, _received_times

BODY_TYPES = {"text/plain", "text/html"}
# For example: dkim=pass header.i=@example.com header.s=s1 header.b=AbCd
_PASSED = re.compile(
    r"(?:dmarc=pass\s.*?\bheader\.from="
    r"|dkim=pass\s.*?\bheader\.(?:i=\S*@|d=))"
    r"([a-z0-9.-]+)(?:\s.*)?",
    re.DOTALL,
)
# What Google found before the email was forwarded. For example:
# arc=pass (i=2 dkim=pass dkdomain=example.com dmarc=pass fromdomain=example.com)
_PASSED_BEFORE_FORWARDING = re.compile(
    r"\s*arc=pass\s+\(i=\d+(?:\s+[a-z]+=[a-z0-9._-]+)*"
    r"\s+dmarc=pass\s+fromdomain=([a-z0-9.-]+)\)\s*"
)


def part_headers(part: Mapping[str, Any]) -> dict[str, str]:
    """Read case-insensitive MIME headers when Gmail includes them."""
    return _headers_by_name({"headers": part.get("headers", [])})


def disposition(headers: Mapping[str, str]) -> str:
    """Read the MIME disposition without its optional parameters."""
    return (
        headers.get("content-disposition", "").split(";", 1)[0].strip().lower()
    )


class _ImageReferences(HTMLParser):
    """Collect only image sources that point to embedded MIME parts."""

    def __init__(self) -> None:
        super().__init__()
        self.ids: set[str] = set()

    def handle_starttag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        if tag == "img":
            src = dict(attrs).get("src") or ""
            if src[:4].lower() == "cid:":
                self.ids.add(src[4:])


def image_references(content: EmailContent) -> set[str]:
    """Check the selected HTML without fetching any image bytes."""
    parser = _ImageReferences()
    for part in content.parts:
        if part.mime_type == "text/html":
            parser.feed(part.content)
            parser.close()
            parser.reset()
    return parser.ids


def message_content(
    message: Mapping[str, Any],
    read_part: Callable[[Mapping[str, Any]], bytes],
    *,
    prefer_html: bool = False,
) -> EmailContent | None:
    """Read the chosen body and the headers used in the exported document."""
    payload = message["payload"]
    parts = _body_parts(
        payload, read_part, "text/html" if prefer_html else "text/plain"
    )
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
        verified_domains=_verified_domains(payload.get("headers", [])),
    )


def _verified_domains(headers: list[dict[str, str]]) -> tuple[str, ...]:
    """Return the domains that Gmail itself checked with DMARC or DKIM.

    Gmail adds its result above every header that came with the email. So only
    the first one counts, because a sender can write the others.
    """
    found = next(
        (
            header["value"]
            for header in headers
            if header["name"].lower() == "authentication-results"
        ),
        "",
    )
    # Quoted text and comments can hold words that the sender chose.
    found = re.sub(r'"(?:[^"\\]|\\.)*"', "", found).lower()
    server, *results = (
        part.strip() for part in _without_comments(found).split(";")
    )
    if server != "mx.google.com":
        return ()
    return (
        *(
            match[1]
            for result in results
            if (match := _PASSED.fullmatch(result)) is not None
        ),
        *_domains_before_forwarding(found, headers),
    )


def _domains_before_forwarding(
    found: str, headers: list[dict[str, str]]
) -> tuple[str, ...]:
    """Return the domain that passed DMARC before the email was forwarded.

    Forwarding can break the signature of a genuine email. Google then repeats
    its earlier result in a comment. Any server can seal such a result, so it
    counts only when Google made every seal of the email.
    """
    seals = [
        [
            tag
            for tag in re.sub(r"\s", "", header["value"]).split(";")
            if tag.startswith("d=")
        ]
        for header in headers
        if header["name"].lower() == "arc-seal"
    ]
    if not seals or any(seal != ["d=google.com"] for seal in seals):
        return ()

    results = found.split(";")
    return tuple(
        match[1]
        for number, result in enumerate(results)
        if (match := _PASSED_BEFORE_FORWARDING.fullmatch(result)) is not None
        # Inside another comment, the words can come from the sender.
        and not re.search(
            r"[()]", _without_comments(";".join(results[:number]))
        )
    )


def _without_comments(text: str) -> str:
    """Remove the comments in parentheses, also one inside another."""
    comments = 1
    while comments:
        text, comments = re.subn(r"\([^()]*\)", " ", text)
    return text


def _body_parts(
    part: Mapping[str, Any],
    read_part: Callable[[Mapping[str, Any]], bytes],
    preferred: str,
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
        # Keep table boundaries for alerts. Legacy exports prefer plain text.
        alternatives = sorted(
            children, key=lambda child: child.get("mimeType") != preferred
        )
        fallback = ()
        invalid_body = False
        for child in alternatives:
            try:
                result = _body_parts(child, read_part, preferred)
            except GmailReaderError as error:
                if error.code != "invalid_message_body":
                    raise
                invalid_body = True
                continue
            if any(body.mime_type == preferred for body in result):
                return result
            if result and not fallback:
                fallback = result
        if invalid_body and not fallback:
            raise GmailReaderError("invalid_message_body")
        return fallback

    return tuple(
        body
        for child in children
        for body in _body_parts(child, read_part, preferred)
    )
