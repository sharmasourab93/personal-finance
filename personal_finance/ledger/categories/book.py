"""The list of categories, found by number or by name."""

import logging
from collections.abc import Iterable

from ledger.errors import LedgerError
from ledger.logs import log_event
from ledger.models import Category

logger = logging.getLogger(__name__)

_DEBIT = {"expense", "investment", "loan repayment", "withdrawal"}
_CREDIT = {"income", "refund", "redemption", "deposit"}


class CategoryBook:
    def __init__(self, categories: Iterable[Category]) -> None:
        self._by_id = {item.category_id: item for item in categories}
        self._by_name = {
            (item.type, item.category, item.sub_category): item
            for item in self._by_id.values()
        }

    def get(self, category_id: int) -> Category:
        return self._by_id[category_id]

    def named(self, type: str, category: str, sub_category: str) -> Category:
        found = self._by_name.get((type, category, sub_category))
        if found is None:
            # These names are fixed in the code.
            log_event(
                logger,
                "category_missing",
                level=logging.ERROR,
                type=type,
                category=category,
                sub_category=sub_category,
            )
            raise LedgerError("category_missing")
        return found


def fits_direction(category: Category, direction: str) -> bool:
    """Money that comes in is never an expense, and money out is no income."""
    if category.type in _DEBIT:
        return direction == "debit"
    if category.type in _CREDIT:
        return direction == "credit"
    return True
