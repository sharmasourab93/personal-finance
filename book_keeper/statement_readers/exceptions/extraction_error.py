"""Exception raised for reader-specific extraction failures."""

from book_keeper.statement_readers.exceptions.statement_reader_error import (
    StatementReaderError,
)


class ExtractionError(StatementReaderError):
    """Raised when a reader cannot safely parse a recognized statement."""
