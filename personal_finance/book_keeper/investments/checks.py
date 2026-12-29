"""Exact checks over already identified rows, independent of page coordinates."""

from decimal import Decimal, Inexact, localcontext

from book_keeper.statement_readers.exceptions import StatementValidationError


def check_sum(parts: list[Decimal], printed: Decimal | None) -> str:
    """An absent comparison is never treated as a positive reconciliation."""
    values = parts + ([] if printed is None else [printed])
    if any(not isinstance(v, Decimal) or not v.is_finite() for v in values):
        raise StatementValidationError("Invalid reconciliation operand")
    if printed is None or not parts:
        return "NOT_CHECKED"
    try:
        with localcontext() as ctx:
            ctx.traps[Inexact] = True
            ctx.prec = max(
                38,
                max(v.adjusted() for v in values)
                - min(v.as_tuple().exponent for v in values)
                + len(str(len(values)))
                + 2,
            )
            if sum(parts, Decimal(0)) != printed:
                raise StatementValidationError("Reported total mismatch")
    except ArithmeticError:
        raise StatementValidationError("Unrepresentable total") from None
    return "MATCHED"
