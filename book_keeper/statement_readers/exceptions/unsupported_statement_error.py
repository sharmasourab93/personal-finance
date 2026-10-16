"""Exception raised when no known reader can parse a statement."""

from book_keeper.statement_readers.exceptions.statement_reader_error import (
    StatementReaderError,
)


class UnsupportedStatementError(StatementReaderError):
    """Raised when the package cannot identify a supported statement format."""
