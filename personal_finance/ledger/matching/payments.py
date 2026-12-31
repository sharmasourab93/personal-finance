"""Find the payment of each purchase, and the money of each sale."""

from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from itertools import combinations

from ledger.assets.entries import Bill, Entry
from ledger.matching.pairs import unique_pairs
from ledger.models import SourceKey, Transaction

# A bill and its payments can be this far apart.
DAYS_OF_A_BILL = 21
# Larger searches could fit by chance.
_ORDERS, _ORDERS_NEARBY = 5, 12
# Rupees that a bill and its payments may differ by.
_ROUNDING = Decimal(1)

EntryKey = tuple[str, str, int]
Pair = tuple[int, EntryKey]
# How well the text of a payment fits an entry. Lower is better, and None is a
# payment for something else.
Fit = Callable[[Transaction, Entry], int | None]


@dataclass(frozen=True, slots=True)
class PaymentLink:
    transaction: Transaction
    entry: Entry
    amount: Decimal
    reason: str


def match_payments(
    entries: Iterable[Entry],
    rows: Iterable[Transaction],
    fit: Fit,
    rejected: frozenset[Pair] = frozenset(),
) -> list[PaymentLink]:
    """One payment for one entry, or one payment for several orders."""
    entries = [entry for entry in entries if entry.payment is not None]
    rows = {row.transaction_id: row for row in rows}
    by_source = {
        row.source_record_id: row
        for row in rows.values()
        if row.source_record_id is not None
    }
    links: list[PaymentLink] = []
    left: dict[EntryKey, Entry] = {}
    for entry in entries:
        row = by_source.get(entry.payment.source_record_id)
        if (
            row is None
            or (row.transaction_id, entry.key) in rejected
            or row.transaction_id not in rows
        ):
            left[entry.key] = entry
            continue
        del rows[row.transaction_id]
        links.append(_link(row, entry, "The source names the bank row"))

    def fits(row: Transaction, entry: Entry) -> int | None:
        """The rank of a pair, without looking at the amount."""
        payment = entry.payment
        if (
            row.direction != ("debit" if entry.units > 0 else "credit")
            or not payment.first_day
            <= row.transaction_date
            <= payment.last_day
            or (row.transaction_id, entry.key) in rejected
        ):
            return None
        rank = fit(row, entry)
        more = row.amount - payment.amount
        if rank is None or (
            # Only the text can say that a repayment has interest in it.
            rank
            and more > payment.amount * payment.tolerance
        ):
            return None
        return 100 * rank + abs((row.transaction_date - entry.entry_date).days)

    pairs = unique_pairs(
        {
            key: [
                (row.transaction_id, rank)
                for row in rows.values()
                if _same_amount(row, entry)
                and (rank := fits(row, entry)) is not None
            ]
            for key, entry in left.items()
        }
    )
    for key, (transaction_id, rank) in pairs.items():
        links.append(
            _link(
                rows.pop(transaction_id),
                left.pop(key),
                f"Same amount, {rank % 100} days apart",
            )
        )
    links += _several_orders(left, rows, fits)
    return links


def _several_orders(
    left: dict[EntryKey, Entry],
    rows: Mapping[int, Transaction],
    fits: Fit,
) -> list[PaymentLink]:
    """One debit can pay for the orders of some days."""
    found: dict[int, tuple[Entry, ...]] = {}
    for row in rows.values():
        near = [
            entry
            for entry in left.values()
            if entry.units > 0 and fits(row, entry) is not None
        ]
        if len(near) > _ORDERS_NEARBY:
            continue
        sums = [
            group
            for size in range(2, _ORDERS + 1)
            for group in combinations(near, size)
            if sum(entry.payment.amount for entry in group) == row.amount
        ]
        if len(sums) == 1:
            found[row.transaction_id] = sums[0]
    times: dict[EntryKey, int] = defaultdict(int)
    for group in found.values():
        for entry in group:
            times[entry.key] += 1
    return [
        PaymentLink(
            rows[transaction_id],
            entry,
            entry.payment.amount,
            f"One of {len(group)} orders that add up to the payment",
        )
        for transaction_id, group in found.items()
        # Two payments that want one order are a doubt.
        if all(times[entry.key] == 1 for entry in group)
        for entry in group
    ]


@dataclass(frozen=True, slots=True)
class BillGroup:
    """Bills and payments of one metal that are close in time."""

    bills: tuple[Bill, ...]
    rows: tuple[Transaction, ...]

    @property
    def difference(self) -> Decimal:
        return sum((row.amount for row in self.rows), Decimal(0)) - sum(
            (bill.amount for bill in self.bills), Decimal(0)
        )

    @property
    def agrees(self) -> bool:
        return abs(self.difference) <= _ROUNDING * len(self.bills)


def group_bills(
    bills: Iterable[Bill], rows: Iterable[Transaction]
) -> list[BillGroup]:
    """Start a new group after a long pause, or when everything is paid."""
    events: list[tuple[date, Bill | Transaction]] = sorted(
        [
            *((bill.bill_date, bill) for bill in bills),
            *((row.transaction_date, row) for row in rows),
        ],
        key=lambda event: event[0],
    )
    clusters: list[list[tuple[date, Bill | Transaction]]] = []
    for event in events:
        if (
            not clusters
            or (event[0] - clusters[-1][-1][0]).days > DAYS_OF_A_BILL
        ):
            clusters.append([])
        clusters[-1].append(event)
    return [
        group for cluster in clusters for group in _split_when_paid(cluster)
    ]


def _split_when_paid(
    events: list[tuple[date, Bill | Transaction]],
) -> list[BillGroup]:
    """A mistake in one purchase must not hide the ones around it."""
    groups: list[BillGroup] = []
    start = 0
    while start < len(events):
        for end in range(start + 1, len(events) + 1):
            is_last_of_day = (
                end == len(events) or events[end][0] != events[end - 1][0]
            )
            group = _group(events[start:end])
            if is_last_of_day and group.bills and group.agrees:
                break
        else:
            group, end = _group(events[start:]), len(events)
        groups.append(group)
        start = end
    return groups


def _group(events: Iterable[tuple[date, Bill | Transaction]]) -> BillGroup:
    items = [item for _, item in events]
    return BillGroup(
        tuple(item for item in items if isinstance(item, Bill)),
        tuple(item for item in items if isinstance(item, Transaction)),
    )


def share_payments(group: BillGroup) -> list[PaymentLink]:
    """Use the oldest payment first. One payment can cover two bills."""
    links = []
    payments = [[row, row.amount] for row in group.rows]
    for bill in group.bills:
        for entry, due in bill.parts:
            while due > 0 and payments:
                row, rest = payments[0]
                used = min(due, rest)
                if entry is not None and used:
                    links.append(
                        PaymentLink(
                            row,
                            entry,
                            used,
                            "The bills add up to the payments",
                        )
                    )
                due -= used
                payments[0][1] -= used
                if not payments[0][1]:
                    payments.pop(0)
    return links


def _same_amount(row: Transaction, entry: Entry) -> bool:
    payment = entry.payment
    less = payment.amount * payment.tolerance
    more = payment.amount * max(payment.tolerance, payment.interest)
    return -less <= row.amount - payment.amount <= more


def _link(row: Transaction, entry: Entry, reason: str) -> PaymentLink:
    return PaymentLink(
        row, entry, min(row.amount, entry.payment.amount), reason
    )


def sources_of(link: PaymentLink) -> tuple[SourceKey, ...]:
    return link.entry.source, *link.transaction.sources
