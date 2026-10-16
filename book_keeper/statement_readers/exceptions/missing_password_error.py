"""Exception raised when an encrypted PDF has no candidate password."""

from book_keeper.statement_readers.exceptions.statement_reader_error import (
    StatementReaderError,
)


class MissingPasswordError(StatementReaderError):
    """Raised when no password candidate is available for a PDF."""
