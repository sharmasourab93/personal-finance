"""Financial statement readers package.

The package exposes a small public API while keeping storage, password
resolution, PDF opening, reader selection, and statement parsing separated.
"""

from book_keeper.statement_readers.api import (
    build_default_service,
    extract_transactions,
)

__all__ = ["build_default_service", "extract_transactions"]
