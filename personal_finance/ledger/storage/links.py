"""Read and write ledger.links."""

from collections.abc import Iterable
from decimal import Decimal

from ledger.matching.transfers import Transfer
from ledger.models import Link
from ledger.storage.database import Database


class LinkStore:
    def __init__(self, database: Database) -> None:
        self._db = database

    def all(self) -> list[Link]:
        """Every link, including those that a person rejected."""
        return [
            Link(
                transaction_id=row["transaction_id"],
                amount=Decimal(row["amount"]),
                status=row["status"],
                other_transaction_id=row["other_transaction_id"],
                entry_id=row["entry_id"],
                due_id=row["due_id"],
                due_kind=row["due_kind"],
                reason=row["reason"],
            )
            for row in self._db.pages(
                """SELECT l.link_id, l.transaction_id, l.amount::text AS amount,
                          l.status, l.other_transaction_id, l.entry_id, l.due_id,
                          d.kind AS due_kind, l.reason
                   FROM ledger.links AS l
                   LEFT JOIN ledger.dues AS d USING (due_id)""",
                "link_id",
            )
        ]

    def suggest_transfers(self, transfers: Iterable[Transfer]) -> int:
        """A person confirms them until this kind of match is trusted."""
        return self._db.change_many(
            """INSERT INTO ledger.links
                   (transaction_id, other_transaction_id, amount, found_by,
                    reason)
               SELECT transaction_id, other_transaction_id, amount, 'match',
                      reason
               FROM jsonb_to_recordset(CAST(:items AS jsonb))
                   AS r(transaction_id bigint, other_transaction_id bigint,
                        amount numeric, reason text)""",
            [
                {
                    "transaction_id": item.paid.transaction_id,
                    "other_transaction_id": item.received.transaction_id,
                    "amount": item.paid.amount,
                    "reason": f"Same amount, {item.days} days apart",
                }
                for item in transfers
            ],
        )
