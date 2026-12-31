"""Choose a category from the description with the approved rules."""

import logging
import re
from collections.abc import Callable, Iterable
from enum import Enum

from ledger.categories.book import CategoryBook, fits_direction
from ledger.errors import LedgerError
from ledger.logs import log_event
from ledger.models import Category, Decision, Rule, Transaction

logger = logging.getLogger(__name__)


class Ask(Enum):
    """A person must decide: a mixed shop, or rules that disagree."""

    PERSON = "ask"


def letters(description: str) -> str:
    """Compare letters only, because some banks split words in odd places."""
    return re.sub("[^A-Za-z]", "", description).upper()


class Rulebook:
    def __init__(self, rules: Iterable[Rule], book: CategoryBook) -> None:
        self._book = book
        self._rules = []
        for rule in sorted(rules, key=lambda item: item.priority):
            try:
                self._rules.append((re.compile(rule.pattern), rule))
            except re.error:
                # PostgreSQL knows a few patterns that Python does not.
                log_event(
                    logger,
                    "invalid_rule_pattern",
                    level=logging.ERROR,
                    rule_id=rule.rule_id,
                )
                raise LedgerError("invalid_rule_pattern") from None

    def decide(self, row: Transaction) -> Decision | Ask | None:
        """None means that no rule fits."""
        text = letters(row.description)
        best = []
        for pattern, rule in self._rules:
            if best and rule.priority > best[0].priority:
                break
            if self._applies(rule, row) and pattern.search(text):
                best.append(rule)
        if not best:
            return None
        chosen = {rule.category_id for rule in best}
        if len(chosen) > 1 or None in chosen:
            return Ask.PERSON
        rule = min(best, key=lambda item: item.rule_id)
        category = self._book.get(rule.category_id)
        return Decision(
            category.category_id,
            # The other side is still missing.
            "suggested" if category.needs_match else "confirmed",
            "rule",
            f"Rule {rule.rule_id}",
            rule.rule_id,
        )

    def _applies(self, rule: Rule, row: Transaction) -> bool:
        return (
            rule.statement_type in (None, row.statement_type)
            and rule.direction in (None, row.direction)
            and (rule.min_amount is None or row.amount >= rule.min_amount)
            and (rule.max_amount is None or row.amount <= rule.max_amount)
            and (
                rule.category_id is None
                or fits_direction(
                    self._book.get(rule.category_id), row.direction
                )
            )
        )


def category_reader(
    rules: Rulebook, book: CategoryBook
) -> Callable[[Transaction], Category | None]:
    """The category of a row, before the rules of this run are saved."""
    known: dict[int, Category | None] = {}

    def category_of(row: Transaction) -> Category | None:
        if row.transaction_id not in known:
            if not row.is_open:
                known[row.transaction_id] = book.get(row.category_id)
            else:
                decision = rules.decide(row)
                known[row.transaction_id] = (
                    book.get(decision.category_id)
                    if isinstance(decision, Decision)
                    else None
                )
        return known[row.transaction_id]

    return category_of
