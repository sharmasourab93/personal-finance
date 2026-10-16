"""Registry that selects the exact statement reader.

The registry implements fail-closed routing. It must find exactly one matching
reader; zero matches and multiple matches are both unsafe.
"""

from __future__ import annotations

from book_keeper.statement_readers.exceptions import (
    AmbiguousStatementReaderError,
    UnsupportedStatementError,
)
from book_keeper.statement_readers.models.statement_context import (
    StatementContext,
)
from book_keeper.statement_readers.readers.statement_reader import (
    StatementReader,
)


class ReaderRegistry:
    """Selects one reader for an opened statement PDF."""

    def __init__(self, readers: list[StatementReader]) -> None:
        """Create a registry with known reader implementations."""

        self._readers = readers

    def resolve(self, context: StatementContext) -> StatementReader:
        """Return the only reader that claims the statement."""

        matches = [
            reader for reader in self._readers if reader.can_read(context)
        ]

        if not matches:
            raise UnsupportedStatementError(
                f"No supported statement reader found for: "
                f"{context.statement_input.source_uri}"
            )

        if len(matches) > 1:
            keys = ", ".join(reader.reader_key for reader in matches)
            raise AmbiguousStatementReaderError(
                f"Multiple readers matched statement: {keys}"
            )

        return matches[0]
