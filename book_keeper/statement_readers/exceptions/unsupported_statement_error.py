"""Exception raised when no known reader can parse a statement."""

from book_keeper.statement_readers.exceptions.statement_reader_error import (
    StatementReaderError,
)


class UnsupportedStatementError(StatementReaderError):
    """Raised when the package cannot identify a supported statement format."""


class EmploymentDocumentError(UnsupportedStatementError):
    """Employment paperwork was routed to the statement readers."""


class AccountOpeningFormError(UnsupportedStatementError):
    """An account application was routed to the statement readers."""


class InterestCertificateError(UnsupportedStatementError):
    """An interest and tax certificate was routed to statement ingestion."""


class EmiScheduleError(UnsupportedStatementError):
    """An installment schedule describes planned payments rather than postings."""
