"""Exception raised when the requested statement document is missing."""

from book_keeper.statement_readers.exceptions.input_location_error import (
    InputLocationError,
)


class DocumentNotFoundError(InputLocationError):
    """Raised when a local or remote statement cannot be found."""
