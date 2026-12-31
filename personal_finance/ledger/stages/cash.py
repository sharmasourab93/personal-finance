"""Follow the money that leaves a bank as cash or into a fixed deposit."""

import logging
from collections import Counter

from ledger.logs import log_event
from ledger.models import (
    Category,
    OpenRecord,
    RunContext,
    SourceKey,
    StageResult,
    Transaction,
)
from ledger.storage.cash import BankEntry, CashStore
from ledger.storage.categories import CategoryStore
from ledger.storage.transactions import TransactionStore

logger = logging.getLogger(__name__)

_CASH = {"withdrawal": "withdrawal", "deposit": "deposit"}
_DEPOSITS = {"investment": "placed", "redemption": "returned"}


class FillCashAndDeposits:
    name = "fill_cash_and_deposits"
    output_table = "cash_transactions, fixed_deposits"

    def __init__(
        self,
        transactions: TransactionStore,
        cash: CashStore,
        categories: CategoryStore,
    ) -> None:
        self._transactions = transactions
        self._cash = cash
        self._categories = categories

    def run(self, context: RunContext) -> StageResult:
        book = self._categories.book()
        cash: list[BankEntry] = []
        deposits: list[BankEntry] = []
        # The parts of a split share one source, so it is reported once.
        problems: dict[SourceKey, str] = {}
        # Rows without a category count too, because they had one before.
        rows = [
            row
            for row in self._transactions.all()
            if row.cash_id is None and context.includes(*row.sources)
        ]
        stored_cash = self._cash.bank_rows("cash_transactions")
        stored_deposits = self._cash.bank_rows("fixed_deposits")
        for row in rows:
            category = (
                None if row.category_id is None else book.get(row.category_id)
            )
            cash_kind, deposit_kind = _kinds(row, category)
            keys = {
                ("source_tracker", str(row.source_record_id)),
                ("transaction_notifications", str(row.notification_id)),
            }
            if any(
                stored.get(key, kind) != kind
                for stored, kind in (
                    (stored_cash, cash_kind),
                    (stored_deposits, deposit_kind),
                )
                for key in keys
            ):
                # Nothing is deleted, so a person corrects the other table.
                problems.setdefault(row.source, "category_changed")
            elif not (cash_kind or deposit_kind):
                continue
            elif row.currency != "INR" or not row.amount:
                problems.setdefault(row.source, "amount_not_usable")
            elif row.is_part:
                # Both tables hold the whole amount of a bank row.
                problems.setdefault(row.source, "split_not_supported")
            elif cash_kind:
                cash.append(BankEntry(row, cash_kind))
            else:
                deposits.append(
                    BankEntry(
                        row,
                        deposit_kind,
                        for_emergency=category.sub_category == "Emergency",
                    )
                )
        results = (
            self._cash.save_cash(cash),
            self._cash.save_deposits(deposits),
        )
        log_event(
            logger,
            "cash_and_deposits_filled",
            rows=len(rows),
            cash=Counter(entry.kind for entry in cash),
            deposits=Counter(entry.kind for entry in deposits),
            cash_added=results[0][0],
            deposits_added=results[1][0],
            statements_arrived=results[0][1] + results[1][1],
            problems=len(problems),
        )
        return StageResult(
            records_read=len(rows),
            added=sum(added for added, _ in results),
            changed=sum(completed for _, completed in results),
            open_records=tuple(
                OpenRecord(source, reason)
                for source, reason in problems.items()
            ),
        )


def _kinds(
    row: Transaction, category: Category | None
) -> tuple[str | None, str | None]:
    """An alert under review may be declined, so it moves no money yet."""
    if (
        category is None
        or row.match_state == "review"
        or row.statement_type != "bank_account"
    ):
        return None, None
    if category.category == "Fixed deposits":
        return None, _DEPOSITS.get(category.type)
    return _CASH.get(category.type), None
