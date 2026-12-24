"""Sanitized exceptions raised by the statement reader package.

Exception messages must not include raw statement text or sensitive account data.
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
    SbiCardRowError,
    SbiCardTaxError,
)
from book_keeper.statement_readers.exceptions.input_location_error import (
    InputLocationError,
)
from book_keeper.statement_readers.exceptions.statement_reader_error import (
    StatementReaderError,
)
from book_keeper.statement_readers.exceptions.statement_validation_error import (
    ClosingBalanceError,
    EncryptedDocumentError,
    RunningBalanceError,
    StatementValidationError,
)
from book_keeper.statement_readers.exceptions.unsupported_location_scheme_error import (
    UnsupportedLocationSchemeError,
)
from book_keeper.statement_readers.exceptions.unsupported_statement_error import (
    AccountOpeningFormError,
    EmiScheduleError,
    EmploymentDocumentError,
    InterestCertificateError,
    UnsupportedStatementError,
)

__all__ = [
    "AccountOpeningFormError",
    "AmbiguousStatementReaderError",
    "ClosingBalanceError",
    "DocumentNotFoundError",
    "DocumentReadError",
    "EmploymentDocumentError",
    "EmiScheduleError",
    "InterestCertificateError",
    "EncryptedDocumentError",
    "ExtractionError",
    "InputLocationError",
    "RunningBalanceError",
    "SbiCardRowError",
    "SbiCardTaxError",
    "StatementReaderError",
    "StatementValidationError",
    "UnsupportedLocationSchemeError",
    "UnsupportedStatementError",
]
