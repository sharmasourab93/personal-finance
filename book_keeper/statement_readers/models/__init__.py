"""Canonical data models used by the statement reader package.

The package separates the stable output schema from bank-specific parsing
logic. Reader implementations should convert their raw extracted values into
these models before returning results to the service layer.
"""

from book_keeper.statement_readers.models.financial_transaction import (
    FinancialTransaction,
)
from book_keeper.statement_readers.models.statement_context import (
    StatementContext,
)
from book_keeper.statement_readers.models.statement_input import StatementInput
from book_keeper.statement_readers.models.statement_result import (
    StatementResult,
)

__all__ = [
    "FinancialTransaction",
    "StatementContext",
    "StatementInput",
    "StatementResult",
]
