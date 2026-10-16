"""Exception raised when all password candidates fail to open a PDF."""

from book_keeper.statement_readers.exceptions.statement_reader_error import (
    StatementReaderError,
)


class IncorrectPasswordError(StatementReaderError):
    """Raised when the statement password is missing or incorrect."""
