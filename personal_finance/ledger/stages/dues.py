"""Use the payments that a person linked to someone who owes or is owed."""

import logging
from collections import defaultdict
from decimal import Decimal

from ledger.logs import log_event
from ledger.models import Decision, RunContext, StageResult
from ledger.storage.categories import CategoryStore
from ledger.storage.links import LinkStore
from ledger.storage.transactions import TransactionStore

logger = logging.getLogger(__name__)

# The loan needs its schedule, so another stage decides it.
_CATEGORIES = {
    ("lent", "debit"): ("Money lent", "Lent"),
    ("lent", "credit"): ("Money lent", "Returned"),
    ("deposit paid", "debit"): ("Deposit with others", "Paid"),
    ("deposit paid", "credit"): ("Deposit with others", "Returned"),
    ("borrowed", "credit"): ("Money borrowed", "Borrowed"),
    ("borrowed", "debit"): ("Money borrowed", "Repaid"),
}


class UseDueLinks:
    """Lent and borrowed money is a transfer, never an expense or income."""

    name = "use_due_links"
    output_table = "transactions"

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
        linked = defaultdict(list)
        for link in self._links.all():
            if link.due_id is not None and link.status == "confirmed":
                linked[link.transaction_id].append(link)
        decisions: dict[int, Decision | None] = {}
        partly_linked = 0
        rows = [
            row
            for row in self._transactions.all()
            if row.decided_by != "person" and context.includes(*row.sources)
        ]
        for row in rows:
            found = linked.get(row.transaction_id, [])
            names = {
                _CATEGORIES.get((link.due_kind, row.direction))
                for link in found
            }
            # A payment that is only partly lent keeps its own category. The
            # reports leave out the linked part.
            whole = sum((link.amount for link in found), Decimal(0))
            if len(names) == 1 and None not in names and whole == row.amount:
                decision = Decision(
                    book.named("transfer", *names.pop()).category_id,
                    "confirmed",
                    "match",
                    "Linked by a person",
                )
                if decision.differs_from(row):
                    decisions[row.transaction_id] = decision
                continue
            partly_linked += bool(found)
            if (
                row.decided_by == "match"
                and book.get(row.category_id).type == "transfer"
            ):
                # The link was removed, so the rules may decide again.
                decisions[row.transaction_id] = None
        log_event(
            logger,
            "due_links_used",
            linked_payments=len(linked),
            decided=sum(item is not None for item in decisions.values()),
            cleared=sum(item is None for item in decisions.values()),
            left_to_the_rules=partly_linked,
        )
        return StageResult(
            records_read=len(rows),
            changed=self._transactions.decide(decisions),
        )
