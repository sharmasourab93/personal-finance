"""Pair card bills and own transfers with their other side."""

import logging
from collections.abc import Iterable

from ledger.categories.book import CategoryBook
from ledger.categories.rules import Rulebook
from ledger.logs import log_event
from ledger.matching.transfers import match_transfers
from ledger.models import (
    Decision,
    Link,
    RunContext,
    StageResult,
    Transaction,
)
from ledger.storage.categories import CategoryStore
from ledger.storage.links import LinkStore
from ledger.storage.transactions import TransactionStore

logger = logging.getLogger(__name__)

_TYPE = "self transfer"


class MatchTransfers:
    name = "match_transfers"
    output_table = "links"

    def __init__(
        self,
        transactions: TransactionStore,
        links: LinkStore,
        categories: CategoryStore,
    ) -> None:
        self._transactions = transactions
        self._links = links
        self._categories = categories

    def run(self, context: RunContext) -> StageResult:
        book = self._categories.book()
        rows = self._transactions.all()
        links = self._links.all()
        used = {
            key
            for link in links
            if link.status != "rejected"
            for key in (link.transaction_id, link.other_transaction_id)
        }
        free = [
            row
            for row in rows
            if row.transaction_id not in used and _may_move(row, book)
        ]
        rules = Rulebook(self._categories.approved_rules(), book)
        found = [
            pair
            for pair in match_transfers(
                free,
                frozenset(
                    (link.transaction_id, link.other_transaction_id)
                    for link in links
                    if link.status == "rejected"
                    and link.other_transaction_id is not None
                ),
                _text_says(free, rules, book),
            )
            if context.includes(*pair.paid.sources, *pair.received.sources)
        ]
        added = self._links.suggest_transfers(found)
        # Read again, so that the category always follows the stored links.
        decisions = _decisions(rows, self._links.all(), book)
        log_event(
            logger,
            "transfers_matched",
            rows=len(rows),
            already_linked=len(used - {None}),
            compared=len(free),
            links_added=added,
            decided=sum(item is not None for item in decisions.values()),
            cleared=sum(item is None for item in decisions.values()),
        )
        return StageResult(
            records_read=len(rows),
            added=added,
            changed=self._transactions.decide(decisions),
        )


def _text_says(
    rows: Iterable[Transaction], rules: Rulebook, book: CategoryBook
) -> dict[int, bool]:
    """Whether the description is a transfer, for the rows a rule knows."""
    says = {}
    for row in rows:
        decision = rules.decide(row)
        if isinstance(decision, Decision):
            category = book.get(decision.category_id)
            says[row.transaction_id] = category.type == _TYPE
    return says


def _may_move(row: Transaction, book: CategoryBook) -> bool:
    """An alert under review may be declined, and a person's choice stays."""
    if row.match_state == "review":
        return False
    return (
        row.decided_by != "person" or book.get(row.category_id).type == _TYPE
    )


def _decisions(
    rows: list[Transaction], links: Iterable[Link], book: CategoryBook
) -> dict[int, Decision | None]:
    by_id = {row.transaction_id: row for row in rows}
    chosen: dict[int, Decision] = {}
    for link in links:
        paid = by_id.get(link.transaction_id)
        received = by_id.get(link.other_transaction_id)
        # A refund is linked from the credit to the purchase. Only a transfer
        # begins with money that goes out.
        if (
            link.status == "rejected"
            or paid is None
            or received is None
            or (paid.direction, received.direction) != ("debit", "credit")
        ):
            continue
        name = (
            "Card payment"
            if received.statement_type == "credit_card"
            else "Own account"
        )
        for row in (paid, received):
            chosen[row.transaction_id] = Decision(
                book.named(_TYPE, name, name).category_id,
                link.status,
                "match",
                link.reason,
            )
    decisions: dict[int, Decision | None] = {
        key: decision
        for key, decision in chosen.items()
        if by_id[key].decided_by != "person"
        and decision.differs_from(by_id[key])
    }
    for row in rows:
        if (
            row.decided_by == "match"
            and row.transaction_id not in chosen
            and book.get(row.category_id).type == _TYPE
        ):
            # A person rejected the link, so the rules may decide again.
            decisions[row.transaction_id] = None
    return decisions
