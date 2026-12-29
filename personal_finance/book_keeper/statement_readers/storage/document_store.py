"""Protocol for document storage adapters."""

from __future__ import annotations

from typing import Protocol

from book_keeper.statement_readers.models.statement_input import StatementInput


class DocumentStore(Protocol):
    """Defines how statement documents are loaded from a location."""

    def can_handle(self, location: str) -> bool:
        """Return whether this store can read the location."""

    def read(
        self, location: str, *, version_id: str | None = None
    ) -> StatementInput:
        """Read the document and return a statement input model."""
