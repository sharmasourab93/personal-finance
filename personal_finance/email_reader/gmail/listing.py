"""Search one Gmail label and follow its result pages."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from itertools import count
from typing import Any

from email_reader.core.errors import GmailReaderError
from email_reader.gmail.api_request import required_string

logger = logging.getLogger(__name__)


def single_label(value: Any) -> str:
    """Require one label and preserve its exact spelling."""
    if not isinstance(value, str) or not value.strip():
        raise GmailReaderError("single_label_required")
    return value


@dataclass(frozen=True, kw_only=True)
class MessageSearch:
    """The filters of one listing, checked when it is created."""

    attachments_only: bool = False
    exclude_attachments: bool = False
    unread_only: bool = False
    query: str | None = None
    max_results: int

    def __post_init__(self) -> None:
        if not isinstance(self.attachments_only, bool) or not isinstance(
            self.exclude_attachments, bool
        ):
            raise GmailReaderError("invalid_message_query")
        if self.attachments_only and self.exclude_attachments:
            raise GmailReaderError("conflicting_attachment_filters")
        if (
            isinstance(self.max_results, bool)
            or not isinstance(self.max_results, int)
            or not 1 <= self.max_results <= 500
            or not isinstance(self.unread_only, bool)
            or (self.query is not None and not isinstance(self.query, str))
        ):
            raise GmailReaderError("invalid_message_query")

    @property
    def text(self) -> str:
        """Combine the caller's query and the filters in Gmail's syntax."""
        query = self.query.strip() if self.query else ""
        filters = [
            term
            for enabled, term in (
                (self.unread_only, "is:unread"),
                (self.attachments_only, "has:attachment"),
                (self.exclude_attachments, "-has:attachment"),
            )
            if enabled
        ]
        if query and filters:
            # Group the query, so that the filters apply to all of it.
            query = f"({query})"
        return " ".join([query, *filters] if query else filters)

    def accepts(self, metadata: Mapping[str, Any]) -> bool:
        """Check the flags again, as a message can change after the search."""
        if self.unread_only and "UNREAD" not in metadata["labelIds"]:
            return False
        if metadata["has_attachments"]:
            return not self.exclude_attachments
        return not self.attachments_only


def iter_pages(
    operation: str,
    fetch_page: Callable[[str | None], dict[str, Any]],
    *,
    page_token: str | None = None,
    check_time: Callable[[], None] | None = None,
) -> Iterator[dict[str, Any]]:
    """Yield every page, and stop if Gmail repeats a page token.

    The deadline callback runs before each request.
    """
    seen = set()
    if page_token is not None:
        seen.add(required_string(page_token))
    for page_number in count(1):
        if check_time is not None:
            check_time()
        page = fetch_page(page_token)
        yield page
        page_token = _next_page_token(page, seen, operation, page_number)
        if page_token is None:
            return


def _next_page_token(
    page: Mapping[str, Any], seen: set[str], operation: str, page_number: int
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
        token = required_string(token)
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
