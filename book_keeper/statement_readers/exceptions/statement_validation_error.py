"""Exception raised when extracted data fails validation gates."""

from book_keeper.statement_readers.exceptions.statement_reader_error import (
    StatementReaderError,
)


class StatementValidationError(StatementReaderError):
    """Raised when extracted transactions do not pass consistency checks."""


class EncryptedDocumentError(StatementValidationError):
    """BookKeeper only accepts unencrypted PDF statements."""


class RunningBalanceError(StatementValidationError):
    """A movement does not reconcile with the previous balance."""


class ClosingBalanceError(StatementValidationError):
    """The final balance does not match the printed closing balance."""
