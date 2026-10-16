"""Sanitized exceptions raised by the statement reader package.

Exception messages must not include PDF passwords, full raw statement text, or
unmasked sensitive account data.
"""

from book_keeper.statement_readers.exceptions.ambiguous_statement_reader_error import (
    AmbiguousStatementReaderError,
)
from book_keeper.statement_readers.exceptions.document_not_found_error import (
    DocumentNotFoundError,
)
from book_keeper.statement_readers.exceptions.document_read_error import (
    DocumentReadError,
)
from book_keeper.statement_readers.exceptions.extraction_error import (
    ExtractionError,
)
from book_keeper.statement_readers.exceptions.incorrect_password_error import (
    IncorrectPasswordError,
)
from book_keeper.statement_readers.exceptions.input_location_error import (
    InputLocationError,
)
from book_keeper.statement_readers.exceptions.missing_password_error import (
    MissingPasswordError,
)
from book_keeper.statement_readers.exceptions.statement_reader_error import (
    StatementReaderError,
)
from book_keeper.statement_readers.exceptions.statement_validation_error import (
    StatementValidationError,
)
from book_keeper.statement_readers.exceptions.unsupported_location_scheme_error import (
    UnsupportedLocationSchemeError,
)
from book_keeper.statement_readers.exceptions.unsupported_statement_error import (
    UnsupportedStatementError,
)

__all__ = [
    "AmbiguousStatementReaderError",
    "DocumentNotFoundError",
    "DocumentReadError",
    "ExtractionError",
    "IncorrectPasswordError",
    "InputLocationError",
    "MissingPasswordError",
    "StatementReaderError",
    "StatementValidationError",
    "UnsupportedLocationSchemeError",
    "UnsupportedStatementError",
]
