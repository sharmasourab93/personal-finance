"""Check the units that one printed movement row reports."""

from dataclasses import dataclass
from decimal import Decimal

from book_keeper.investments.checks import check_sum
from book_keeper.statement_readers.exceptions import StatementValidationError


@dataclass(frozen=True)
class UnitSummary:
    opening: Decimal | None
    credits: Decimal | None
    debits: Decimal | None
    closing: Decimal | None

    def reconcile(self) -> str:
        values = (self.opening, self.credits, self.debits, self.closing)
        if any(
            v is not None and (not isinstance(v, Decimal) or not v.is_finite())
            for v in values
        ):
            raise StatementValidationError("Invalid printed units")
        if any(v is not None and v < 0 for v in (self.credits, self.debits)):
            raise StatementValidationError("Invalid movement direction")
        if any(v is None for v in values):
            return "NOT_CHECKED"
        return check_sum(
            [self.opening, self.credits, self.debits.copy_negate()],
            self.closing,
        )
