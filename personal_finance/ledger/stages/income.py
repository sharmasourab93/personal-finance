"""Match the salary with its payslip, and split the loan instalments."""

import logging
from collections import defaultdict
from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import date
from decimal import Decimal

from ledger.categories.book import CategoryBook
from ledger.categories.rules import Rulebook, category_reader
from ledger.logs import log_event
from ledger.matching.loan import match_instalments, parts_of
from ledger.matching.salary import match_salaries, month_end
from ledger.models import (
    Category,
    Decision,
    OpenRecord,
    RunContext,
    SourceKey,
    StageResult,
    Transaction,
)
from ledger.storage.categories import CategoryStore
from ledger.storage.income import IncomeStore
from ledger.storage.links import LinkStore
from ledger.storage.transactions import Split, TransactionStore

logger = logging.getLogger(__name__)

_SALARY = ("income", "Salary", "Net pay, to be split")
CategoryOf = Callable[[Transaction], Category | None]


class MatchIncomeAndLoan:
    name = "match_income_and_loan"
    output_table = "transactions"

    def __init__(
        self,
        store: IncomeStore,
        transactions: TransactionStore,
        links: LinkStore,
        categories: CategoryStore,
    ) -> None:
        self._store = store
        self._transactions = transactions
        self._links = links
        self._categories = categories

    def run(self, context: RunContext) -> StageResult:
        book = self._categories.book()
        category_of = category_reader(
            Rulebook(self._categories.approved_rules(), book), book
        )
        used = {
            key
            for link in self._links.all()
            if link.status != "rejected"
            for key in (link.transaction_id, link.other_transaction_id)
        }
        rows = [
            row
            for row in self._transactions.all()
            if row.statement_type == "bank_account"
            and row.currency == "INR"
            and row.match_state != "review"
        ]
        free = [row for row in rows if row.transaction_id not in used]
        # Later months can still be missing in the bank.
        covered = max(
            (
                row.transaction_date
                for row in rows
                if row.source_record_id is not None
            ),
            default=date.min,
        )
        problems: dict[SourceKey, str] = {}
        decisions = self._salaries(
            free, category_of, book, covered, context, problems
        )
        splits = self._instalments(
            rows, used, category_of, book, covered, context, problems
        )
        log_event(
            logger,
            "income_and_loan_matched",
            salaries_decided=sum(
                item is not None for item in decisions.values()
            ),
            salaries_cleared=sum(item is None for item in decisions.values()),
            instalments_split=len(splits),
        )
        changed = self._transactions.decide(decisions)
        added = self._transactions.split(splits)
        return StageResult(
            records_read=len(rows),
            added=added,
            changed=changed + len(splits),
            open_records=tuple(
                OpenRecord(source, reason, "waiting")
                for source, reason in sorted(problems.items())
                if context.includes(source)
            ),
        )

    def _salaries(
        self,
        rows: list[Transaction],
        category_of: CategoryOf,
        book: CategoryBook,
        covered: date,
        context: RunContext,
        problems: dict[SourceKey, str],
    ) -> dict[int, Decision | None]:
        def is_salary(row: Transaction) -> bool:
            category = category_of(row)
            return (
                category is not None
                and (category.type, category.category) == _SALARY[:2]
            )

        payslips = self._store.payslips(context.cutoff)
        found = match_salaries(
            payslips,
            [
                row
                for row in rows
                if row.direction == "credit"
                and (category_of(row) is None or is_salary(row))
            ],
        )
        for slip in payslips:
            if slip.key not in found and slip.paid_by <= covered:
                problems["bookkeeper_tracker", slip.key] = "salary_missing"
        paid = {row.transaction_id for row in found.values()}
        decision = Decision(
            book.named(*_SALARY).category_id,
            "suggested",
            "match",
            "Equals the net pay of its payslip",
        )
        decisions: dict[int, Decision | None] = {}
        for row in rows:
            if row.decided_by == "person" or not context.includes(
                *row.sources
            ):
                continue
            if row.transaction_id in paid:
                if decision.differs_from(row):
                    decisions[row.transaction_id] = decision
            elif row.direction == "credit" and is_salary(row):
                problems[row.source] = "payslip_missing"
                if row.decided_by == "match":
                    # The payslip was replaced, so the rules decide again.
                    decisions[row.transaction_id] = None
        return decisions

    def _instalments(
        self,
        rows: list[Transaction],
        used: set[int | None],
        category_of: CategoryOf,
        book: CategoryBook,
        covered: date,
        context: RunContext,
        problems: dict[SourceKey, str],
    ) -> list[Split]:
        instalments = self._store.instalments()
        named = {item.source_record_id for item in instalments}
        payments = _whole_payments(rows, category_of, named)
        found = match_instalments(instalments, payments)
        splits = []
        for item in instalments:
            row = found.get(item.key)
            if row is None:
                if month_end(item.month) <= covered:
                    problems["loan_payments", item.key] = "instalment_missing"
                continue
            if (
                row.is_part
                or row.decided_by == "person"
                or row.transaction_id in used
            ):
                # It has its parts already, or something else was decided.
                continue
            parts = parts_of(item, row.amount)
            if parts is None:
                problems[row.source] = "instalment_differs"
            elif context.includes(*row.sources):
                by_person = item.source_record_id is not None
                splits.append(
                    Split(
                        row,
                        tuple(
                            (
                                Decision(
                                    book.named(*category).category_id,
                                    "confirmed" if by_person else "suggested",
                                    "match",
                                    "From the loan schedule",
                                ),
                                amount,
                            )
                            for category, amount in parts
                        ),
                    )
                )
        return splits


def _whole_payments(
    rows: list[Transaction],
    category_of: CategoryOf,
    named: set[int | None],
) -> Mapping[int, Transaction]:
    """Payments to a loan by statement row.

    A payment with parts is its first part with the whole amount.
    """
    whole: dict[int | None, Decimal] = defaultdict(Decimal)
    for row in rows:
        whole[row.source_record_id] += row.amount
    return {
        row.source_record_id: replace(row, amount=whole[row.source_record_id])
        for row in sorted(rows, key=lambda item: -item.transaction_id)
        if row.direction == "debit"
        and row.source_record_id is not None
        and (
            row.source_record_id in named
            or (category := category_of(row)) is not None
            and category.type == "loan repayment"
        )
    }
