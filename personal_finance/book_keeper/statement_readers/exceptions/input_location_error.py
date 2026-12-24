"""Exception raised for invalid or unreadable input locations."""

from book_keeper.statement_readers.exceptions.statement_reader_error import (
    StatementReaderError,
)


class InputLocationError(StatementReaderError):
    """Base class for input location failures."""
