"""Use the approved rules, and give the rest a likely type."""

from ledger.categories.likely import likely_decision
from ledger.categories.rules import Ask, Rulebook
from ledger.models import Decision, RunContext, StageResult, Transaction
from ledger.storage.categories import CategoryStore
from ledger.storage.transactions import TransactionStore


class _Categorize:
    """What both stages share: the open rows and the rules."""

    output_table = "transactions"

    def __init__(
        self, transactions: TransactionStore, categories: CategoryStore
    ) -> None:
        self._transactions = transactions
        self._categories = categories

    def _open_rows(self, context: RunContext) -> list[Transaction]:
        return [
            row
            for row in self._transactions.all()
            if row.is_open and context.includes(*row.sources)
        ]

    def _save(
        self, read: int, decisions: dict[int, Decision | None]
    ) -> StageResult:
        return StageResult(
            records_read=read, changed=self._transactions.decide(decisions)
        )


class ApplyRules(_Categorize):
    name = "apply_rules"

    def run(self, context: RunContext) -> StageResult:
        rules = Rulebook(
            self._categories.approved_rules(), self._categories.book()
        )
        rows = self._open_rows(context)
        decisions: dict[int, Decision | None] = {}
        for row in rows:
            decision = rules.decide(row)
            if isinstance(decision, Decision):
                if decision.differs_from(row):
                    decisions[row.transaction_id] = decision
            elif row.decided_by == "rule":
                # The rule was retired, or the statement has another text.
                decisions[row.transaction_id] = None
        return self._save(len(rows), decisions)


class GiveLikelyType(_Categorize):
    name = "give_likely_type"

    def run(self, context: RunContext) -> StageResult:
        book = self._categories.book()
        rules = Rulebook(self._categories.approved_rules(), book)
        rows = [
            row for row in self._open_rows(context) if row.decided_by != "rule"
        ]
        decisions: dict[int, Decision | None] = {}
        for row in rows:
            decision = likely_decision(
                row, book, ask=rules.decide(row) is Ask.PERSON
            )
            if decision.differs_from(row):
                decisions[row.transaction_id] = decision
        return self._save(len(rows), decisions)
