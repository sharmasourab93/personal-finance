"""Convert a normalized email into a transaction JSON document."""

from __future__ import annotations

from email.utils import getaddresses
from html.parser import HTMLParser
from typing import TYPE_CHECKING, Any

from email_reader.core.errors import EmailReaderError

if TYPE_CHECKING:
    from email_reader.core.models import EmailMessage


class _HtmlText(HTMLParser):
    """Read visible text and preserve breaks in transaction tables."""

    _HIDDEN = {"head", "script", "style", "template"}
    _BLOCKS = {"br", "div", "hr", "li", "p", "table", "tr", "ul", "ol"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._hidden: list[str] = []
        self._text: list[str] = []

    def handle_starttag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        if tag in self._HIDDEN:
            self._hidden.append(tag)
        elif not self._hidden and tag in self._BLOCKS:
            self._text.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if self._hidden:
            if tag == self._hidden[-1]:
                self._hidden.pop()
        elif tag in self._BLOCKS:
            self._text.append("\n")
        elif tag in {"td", "th"}:
            self._text.append(" ")

    def handle_data(self, data: str) -> None:
        if not self._hidden:
            self._text.append(data.replace("\n", " ").replace("\r", " "))

    def text(self) -> str:
        """Keep meaningful lines and collapse whitespace within each line."""
        lines = (
            " ".join(line.split()) for line in "".join(self._text).splitlines()
        )
        return "\n".join(line for line in lines if line)


class MailTextProcessor:
    """Produce a versioned document without provider or storage calls."""

    def process(
        self, message: EmailMessage, *, processed_at: str
    ) -> dict[str, Any]:
        """Format addresses, timestamps, and the readable message body."""
        content = message.content
        if content is None:
            raise EmailReaderError("message_body_unavailable")

        body = []
        for part in content.parts:
            if part.mime_type == "text/html":
                try:
                    parser = _HtmlText()
                    parser.feed(part.content)
                    parser.close()
                    text = parser.text()
                except ValueError, AssertionError:
                    raise EmailReaderError("invalid_message_body") from None
            else:
                text = part.content.strip()
            if text:
                body.append(text)
        if not body:
            raise EmailReaderError("message_body_unavailable")

        senders = [
            address for _, address in getaddresses([content.sender]) if address
        ]
        return {
            "schema_version": 1,
            "message_id": message.message_id,
            "from": next(iter(senders), ""),
            "to": [
                address
                for _, address in getaddresses([content.recipient])
                if address
            ],
            "subject": content.subject,
            "received_at": content.received_at,
            "processed_at": processed_at,
            "body": "\n\n".join(body),
        }
