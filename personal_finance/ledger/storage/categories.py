"""Read the categories and the approved rules. A person changes them."""

import logging
from decimal import Decimal

from ledger.categories.book import CategoryBook
from ledger.logs import log_event
from ledger.models import Category, Rule
from ledger.storage.database import Database

logger = logging.getLogger(__name__)


class CategoryStore:
    def __init__(self, database: Database) -> None:
        self._db = database

    def book(self) -> CategoryBook:
        return CategoryBook(
            Category(**row)
            for row in self._db.rows(
                """SELECT category_id, type, category, sub_category,
                          needs_match
                   FROM ledger.categories"""
            )
        )

    def approved_rules(self) -> list[Rule]:
        rules = [
            Rule(
                **{
                    **row,
                    "min_amount": _amount(row["min_amount"]),
                    "max_amount": _amount(row["max_amount"]),
                }
            )
            for row in self._db.rows(
                """SELECT rule_id, pattern, priority, category_id,
                          statement_type, direction,
                          min_amount::text AS min_amount,
                          max_amount::text AS max_amount
                   FROM ledger.category_rules WHERE state = 'approved'"""
            )
        ]
        if not rules:
            log_event(logger, "no_approved_rules", level=logging.WARNING)
        return rules


def _amount(value: str | None) -> Decimal | None:
    return None if value is None else Decimal(value)
