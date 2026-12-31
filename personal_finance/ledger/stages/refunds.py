"""Link each refund to the purchase that it gives back."""

import logging

from ledger.categories.rules import Rulebook, category_reader
from ledger.logs import log_event
from ledger.matching.refunds import match_refunds
from ledger.models import Decision, RunContext, StageResult
from ledger.storage.categories import CategoryStore
from ledger.storage.links import LinkStore
from ledger.storage.transactions import TransactionStore

logger = logging.getLogger(__name__)

_REFUND = ("refund", "Refund", "Purchase refund")


class MatchRefunds:
    name = "match_refunds"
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
        category_of = category_reader(
            Rulebook(self._categories.approved_rules(), book), book
        )
        purchase_refund = book.named(*_REFUND)
        links = self._links.all()
        used = {
            key
            for link in links
            if link.status != "rejected"
            for key in (link.transaction_id, link.other_transaction_id)
        }
        rows = self._transactions.all()
        free = [
            row
            for row in rows
            if row.transaction_id not in used and row.match_state != "review"
        ]
        found = [
            refund
            for refund in match_refunds(
                [
                    row
                    for row in free
                    if row.direction == "credit" and row.is_open
                    # Cashback and interest belong to no purchase.
                    and category_of(row) in (None, purchase_refund)
                ],
                [row for row in free if row.direction == "debit"],
                category_of,
                frozenset(
                    (link.transaction_id, link.other_transaction_id)
                    for link in links
                    if link.status == "rejected"
                    and link.other_transaction_id is not None
                ),
            )
            if context.includes(
                *refund.credit.sources, *refund.purchase.sources
            )
        ]
        added = self._links.suggest_refunds(found)
        # Read again, so that the category always follows the stored links.
        by_id = {row.transaction_id: row for row in rows}
        linked = {
            link.transaction_id: link
            for link in self._links.all()
            if link.status != "rejected"
            and link.other_transaction_id in by_id
            and link.transaction_id in by_id
            and by_id[link.transaction_id].direction == "credit"
        }
        decisions: dict[int, Decision | None] = {}
        for row in rows:
            if row.decided_by == "person":
                continue
            link = linked.get(row.transaction_id)
            if link is not None:
                decision = Decision(
                    purchase_refund.category_id,
                    link.status,
                    "match",
                    link.reason,
                )
                if decision.differs_from(row):
                    decisions[row.transaction_id] = decision
            elif (
                row.decided_by == "match"
                and row.category_id == purchase_refund.category_id
            ):
                # A person rejected the link, so the rules decide again.
                decisions[row.transaction_id] = None
        log_event(
            logger,
            "refunds_matched",
            links_added=added,
            decided=sum(item is not None for item in decisions.values()),
            cleared=sum(item is None for item in decisions.values()),
        )
        return StageResult(
            records_read=len(rows),
            added=added,
            changed=self._transactions.decide(decisions),
        )
