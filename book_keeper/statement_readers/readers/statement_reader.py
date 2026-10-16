"""Protocol implemented by every statement reader."""

from __future__ import annotations

from typing import Protocol

from book_keeper.statement_readers.models.statement_context import (
    StatementContext,
)
from book_keeper.statement_readers.models.statement_result import (
    StatementResult,
)


class StatementReader(Protocol):
    """Defines the reader contract used by the registry."""

    @property
    def reader_key(self) -> str:
        """Return the stable grouping key for this reader."""

    def can_read(self, context: StatementContext) -> bool:
        """Return whether this reader can safely parse the statement."""

    def read(self, context: StatementContext) -> StatementResult:
        """Extract normalized transactions from the statement."""
