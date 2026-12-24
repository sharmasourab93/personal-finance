"""Exception raised for reader-specific extraction failures."""

from book_keeper.statement_readers.exceptions.statement_reader_error import (
    StatementReaderError,
)


class ExtractionError(StatementReaderError):
    """Raised when a reader cannot safely parse a recognized statement."""


class SbiCardRowError(ExtractionError):
    """An SBI transaction table contains an unrecognized line."""


class SbiCardTaxError(ExtractionError):
    """An undated SBI tax debit cannot be tied to a verified fee."""
