"""Exception raised when no storage adapter supports a URI scheme."""

from statement_readers.exceptions.input_location_error import (
    InputLocationError,
)


class UnsupportedLocationSchemeError(InputLocationError):
    """Raised when a location scheme is not registered."""
