"""Convert a normalized email into a transaction JSON document."""

from __future__ import annotations

import re
from email.utils import getaddresses
from html.parser import HTMLParser
from typing import TYPE_CHECKING, Any

from email_reader.core.errors import EmailReaderError

if TYPE_CHECKING:
    from email_reader.core.models import EmailContent, EmailMessage

_HTML_TAG = re.compile(
    r"<(?:!doctype|html|body|table|tr|td|div|p|br|span)\b[^>]*>", re.I
)
# Invisible characters that email layouts insert between words.
_INVISIBLE = dict.fromkeys(map(ord, "\u00ad\u034f\u200b\u200c\u200d\ufeff"))


def _clean_lines(text: str) -> str:
    """Collapse spaces while keeping line breaks and tab-separated cells."""
    lines = []
    for line in text.translate(_INVISIBLE).splitlines():
        cells = (" ".join(cell.split()) for cell in line.split("\t"))
        lines.append("\t".join(cell for cell in cells if cell))
    return "\n".join(line for line in lines if line)


class _HtmlText(HTMLParser):
    """Read visible text and preserve breaks in transaction tables."""

    _HIDDEN = {"head", "script", "style", "template"}
    _BLOCKS = {"br", "div", "hr", "li", "p", "table", "tr", "ul", "ol"}

    def __init__(self, *, keep_cells: bool = False) -> None:
        super().__init__(convert_charrefs=True)
        self._keep_cells = keep_cells
        self._hidden: list[str] = []
        self._text: list[str] = []

    def handle_starttag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        if tag in self._HIDDEN:
            self._hidden.append(tag)
        elif not self._hidden and tag in self._BLOCKS:
            self._text.append("\n")
        elif not self._hidden and self._keep_cells and tag in {"td", "th"}:
            self._text.append("\t")

    def handle_endtag(self, tag: str) -> None:
        if self._hidden:
            if tag == self._hidden[-1]:
                self._hidden.pop()
        elif tag in self._BLOCKS:
            self._text.append("\n")
        elif tag in {"td", "th"}:
            self._text.append("\t" if self._keep_cells else " ")

    def handle_data(self, data: str) -> None:
        if not self._hidden:
            self._text.append(re.sub(r"[\n\r\t]", " ", data))

    def text(self) -> str:
        """Keep meaningful lines and collapse whitespace within each line."""
        if self._keep_cells:
            return _clean_lines("".join(self._text))
        lines = (
            " ".join(line.split()) for line in "".join(self._text).splitlines()
        )
        return "\n".join(line for line in lines if line)


def _html_text(content: str, *, keep_cells: bool = False) -> str:
    """Parse HTML with or without a surrounding document."""
    try:
        parser = _HtmlText(keep_cells=keep_cells)
        parser.feed(content)
        parser.close()
        return parser.text()
    except ValueError, AssertionError:
        raise EmailReaderError("invalid_message_body") from None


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
                text = _html_text(part.content)
            else:
                text = part.content.strip()
            if text:
                body.append(text)
        if not body:
            raise EmailReaderError("message_body_unavailable")

        return {
            "schema_version": 1,
            "message_id": message.message_id,
            **self.headers(content),
            "received_at": content.received_at,
            "processed_at": processed_at,
            "body": "\n\n".join(body),
        }

    @staticmethod
    def headers(content: EmailContent) -> dict[str, Any]:
        """Return bare addresses and the subject."""
        senders = [
            address for _, address in getaddresses([content.sender]) if address
        ]
        return {
            "from": next(iter(senders), ""),
            "to": [
                address
                for _, address in getaddresses([content.recipient])
                if address
            ],
            "subject": content.subject,
        }

    @staticmethod
    def notification_text(content: EmailContent) -> str:
        """Normalize an alert, using tabs to keep table cells apart."""
        texts: dict[str, str] = {}
        for part in content.parts:
            if part.mime_type == "text/html" or _HTML_TAG.search(part.content):
                text = _html_text(part.content, keep_cells=True)
            else:
                text = _clean_lines(part.content)
            # Plain and HTML copies of one alert must not count twice.
            key = "".join(text.split())
            if key:
                texts.setdefault(key, text)

        if not texts:
            raise EmailReaderError("message_body_unavailable")

        return "\n".join(texts.values())
