"""Exception raised when multiple readers claim the same statement."""

from book_keeper.statement_readers.exceptions.statement_reader_error import (
    StatementReaderError,
)


class AmbiguousStatementReaderError(StatementReaderError):
    """Raised when reader detection is ambiguous and unsafe to continue."""
