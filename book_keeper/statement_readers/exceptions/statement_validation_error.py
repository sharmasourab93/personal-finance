"""Exception raised when extracted data fails validation gates."""

from book_keeper.statement_readers.exceptions.statement_reader_error import (
    StatementReaderError,
)


class StatementValidationError(StatementReaderError):
    """Raised when extracted transactions do not pass consistency checks."""


class EncryptedDocumentError(StatementValidationError):
    """BookKeeper only accepts unencrypted PDF statements."""
