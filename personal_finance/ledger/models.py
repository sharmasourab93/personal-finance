"""The records that the parts of the ledger exchange. None can be changed."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

# The ledger starts here. Earlier rows are never added.
FIRST_DAY = date(2025, 4, 1)

SourceKey = tuple[str, str]
"""A source table and the key of one of its rows."""


@dataclass(frozen=True, slots=True)
class Evidence:
    """A statement row or an alert that the two sides are compared by."""

    key: str
    institution_code: str
    transaction_date: date
    direction: str
    amount: Decimal
    currency: str
    description: str
    reference: str = ""
    # None when the printed number does not say which own account it is.
    account_id: int | None = None
    # The ledger row that already uses it, if there is one.
    transaction_id: int | None = None
    # A person decided or split that row, or a link uses it.
    is_used: bool = False
    # The cash or the deposits already count it.
    is_counted: bool = False
    # Another alert for the same payment already has its statement row.
    is_repeat: bool = False


@dataclass(frozen=True, slots=True)
class Transaction:
    """One row of ledger.transactions with its category."""

    transaction_id: int
    institution_code: str
    statement_type: str
    transaction_date: date
    direction: str
    amount: Decimal
    currency: str
    description: str
    match_state: str
    status: str = "not_sure"
    category_id: int | None = None
    decided_by: str | None = None
    rule_id: int | None = None
    reason: str | None = None
    source_record_id: int | None = None
    notification_id: str | None = None
    cash_id: int | None = None
    # None when the printed number does not say which own account it is.
    account_id: int | None = None
    # Only a part of the source amount, because a person split it.
    is_part: bool = False

    @property
    def source(self) -> SourceKey:
        """The final source. A problem of this row is stored under it."""
        if self.source_record_id is not None:
            return "source_tracker", str(self.source_record_id)
        if self.notification_id is not None:
            return "transaction_notifications", self.notification_id
        return "cash_transactions", str(self.cash_id)

    @property
    def sources(self) -> tuple[SourceKey, ...]:
        """Its alert too, because a problem can be older than the statement."""
        if self.notification_id is None:
            return (self.source,)
        return self.source, ("transaction_notifications", self.notification_id)

    @property
    def is_open(self) -> bool:
        """Rules may decide it, because no person or match has."""
        return self.decided_by not in ("person", "match")


def are_two_accounts(
    one: Evidence | Transaction, other: Evidence | Transaction
) -> bool:
    """Whether two records certainly belong to different accounts.

    One bank can hold several. An unknown account proves nothing.
    """
    return one.institution_code != other.institution_code or (
        one.account_id is not None
        and other.account_id is not None
        and one.account_id != other.account_id
    )


@dataclass(frozen=True, slots=True)
class Category:
    category_id: int
    type: str
    category: str
    sub_category: str
    needs_match: bool = False


@dataclass(frozen=True, slots=True)
class Rule:
    rule_id: int
    pattern: str
    priority: int = 100
    # None always asks a person.
    category_id: int | None = None
    statement_type: str | None = None
    direction: str | None = None
    min_amount: Decimal | None = None
    max_amount: Decimal | None = None


@dataclass(frozen=True, slots=True)
class Decision:
    """The category of a transaction, who chose it and why."""

    category_id: int
    status: str
    decided_by: str
    reason: str
    rule_id: int | None = None

    def differs_from(self, row: Transaction) -> bool:
        return (
            self.category_id,
            self.status,
            self.decided_by,
            self.reason,
            self.rule_id,
        ) != (
            row.category_id,
            row.status,
            row.decided_by,
            row.reason,
            row.rule_id,
        )


@dataclass(frozen=True, slots=True)
class Link:
    transaction_id: int
    amount: Decimal
    status: str
    other_transaction_id: int | None = None
    entry_id: int | None = None
    due_id: int | None = None
    due_kind: str | None = None
    reason: str = ""


@dataclass(frozen=True, slots=True)
class OpenRecord:
    """A record that a stage could not finish."""

    source: SourceKey
    reason_code: str
    state: str = "failed"


@dataclass(frozen=True, slots=True)
class StageResult:
    """Counts only. They are logged, so nothing private belongs here."""

    records_read: int = 0
    added: int = 0
    changed: int = 0
    open_records: tuple[OpenRecord, ...] = ()
    summary: Mapping[str, int] = field(default_factory=dict)

    def count(self, state: str) -> int:
        return sum(record.state == state for record in self.open_records)

    @property
    def counts(self) -> dict[str, int]:
        """As they are stored and logged."""
        return {
            "records_read": self.records_read,
            "added": self.added,
            "changed": self.changed,
            "waiting": self.count("waiting"),
            "failed": self.count("failed"),
        }


@dataclass(frozen=True, slots=True)
class Run:
    run_id: int
    kind: str
    cutoff: str
    attempts: int
    # Each stage and its state, in order.
    stages: tuple[tuple[str, str], ...]
    # What the last check counted, when a resumed run is past it.
    summary: Mapping[str, int] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class RunContext:
    """What a stage may know about the run."""

    cutoff: str
    # None means every record. Otherwise only these are tried.
    only: frozenset[SourceKey] | None = None

    def includes(self, *sources: SourceKey) -> bool:
        return self.only is None or not self.only.isdisjoint(sources)
