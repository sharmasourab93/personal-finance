"""Give a transaction that nothing explains a likely type."""

from decimal import Decimal

from ledger.categories.book import CategoryBook
from ledger.models import Decision, Transaction

SMALL = Decimal(500)
LARGE = Decimal(5000)


def likely_decision(
    row: Transaction, book: CategoryBook, *, ask: bool = False
) -> Decision:
    """Money in is never guessed as income. Ask means a rule wants a person."""
    status = "not_sure"
    if row.direction == "credit":
        if row.statement_type == "credit_card":
            name = "refund", "Not sure", "Not sure"
        else:
            name = "other", "Not classified", "Money in"
    # The limits are in rupees, so other currencies are never small.
    elif row.currency == "INR" and row.amount < SMALL and not ask:
        name = "expense", "Miscellaneous", "Automatic other expense"
        status = "suggested"
    elif row.statement_type == "bank_account" and (
        row.amount >= LARGE or row.currency != "INR"
    ):
        name = "other", "Not classified", "Money out"
    else:
        name = "expense", "Not sure", "Not sure"
    return Decision(
        book.named(*name).category_id, status, "automatic", "Likely type"
    )
