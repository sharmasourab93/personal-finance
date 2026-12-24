"""Exception raised when a document exists but cannot be read."""

from book_keeper.statement_readers.exceptions.input_location_error import (
    InputLocationError,
)


class DocumentReadError(InputLocationError):
    """Raised when storage fails to read a statement document."""
