"""Fill ledger.cash_transactions and ledger.fixed_deposits from bank rows."""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from decimal import Decimal

from ledger.models import SourceKey, Transaction
from ledger.storage.database import Database


@dataclass(frozen=True, slots=True)
class BankEntry:
    """A bank row that moves money to or from cash or a fixed deposit."""

    transaction: Transaction
    kind: str
    for_emergency: bool = False


class CashStore:
    def __init__(self, database: Database) -> None:
        self._db = database

    def save_cash(self, entries: Iterable[BankEntry]) -> tuple[int, int]:
        """Return how many were added, and how many got their statement."""
        items = [_item(entry) for entry in entries]
        completed = self._complete("cash_transactions", items)
        added = self._db.change_many(
            f"""INSERT INTO ledger.cash_transactions
                    (transaction_date, kind, amount, description,
                     source_record_id, notification_id)
                SELECT transaction_date, kind, amount, description,
                       source_record_id, notification_id
                {_new_items("cash_transactions")}""",
            items,
        )
        return added, completed

    def save_deposits(self, entries: Iterable[BankEntry]) -> tuple[int, int]:
        items = [_item(entry) for entry in entries]
        completed = self._complete("fixed_deposits", items)
        added = self._db.change_many(
            f"""INSERT INTO ledger.fixed_deposits
                    (institution_code, transaction_date, kind, amount,
                     for_emergency, source_record_id, notification_id)
                SELECT institution_code, transaction_date, kind, amount,
                       for_emergency, source_record_id, notification_id
                {_new_items("fixed_deposits")}""",
            items,
        )
        return added, completed

    def bank_rows(self, table: str) -> dict[tuple[str, str], str]:
        """The source of each row that came from a bank, with its kind."""
        return {
            (row["source_table"], row["source_key"]): row["kind"]
            for row in self._db.rows(
                f"""SELECT kind,
                           CASE WHEN source_record_id IS NOT NULL
                               THEN 'source_tracker'
                               ELSE 'transaction_notifications'
                           END AS source_table,
                           coalesce(
                               source_record_id::text, notification_id::text
                           ) AS source_key
                    FROM ledger.{_known(table)}
                    WHERE num_nonnulls(source_record_id, notification_id) > 0"""
            )
        }

    def typed_interest(self) -> dict[SourceKey, Decimal]:
        """The interest that a person typed, by the source of the deposit."""
        return {
            (row["source_table"], row["source_key"]): Decimal(row["interest"])
            for row in self._db.rows("""SELECT interest,
                       CASE WHEN source_record_id IS NOT NULL
                           THEN 'source_tracker'
                           ELSE 'transaction_notifications'
                       END AS source_table,
                       coalesce(source_record_id::text, notification_id::text)
                           AS source_key
                FROM ledger.fixed_deposits
                WHERE kind = 'returned' AND interest IS NOT NULL""")
        }

    def save_estimates(
        self, interest: Mapping[SourceKey, Decimal | None]
    ) -> int:
        """Never touch the interest that a person typed."""
        return self._db.change_many(
            """UPDATE ledger.fixed_deposits AS f
               SET estimated_interest = r.interest
               FROM jsonb_to_recordset(CAST(:items AS jsonb))
                   AS r(source_table text, source_key text, interest numeric)
               WHERE f.kind = 'returned'
                 AND r.source_key = CASE r.source_table
                         WHEN 'source_tracker' THEN f.source_record_id::text
                         ELSE f.notification_id::text END
                 AND f.estimated_interest IS DISTINCT FROM r.interest""",
            [
                {"source_table": table, "source_key": key, "interest": amount}
                for (table, key), amount in interest.items()
            ],
        )

    def _complete(self, table: str, items: Iterable[dict[str, object]]) -> int:
        """A statement arrived for a row that began with an alert."""
        return self._db.change_many(
            f"""UPDATE ledger.{_known(table)} AS c
                SET source_record_id = r.source_record_id,
                    transaction_date = r.transaction_date
                FROM jsonb_to_recordset(CAST(:items AS jsonb))
                    AS r(source_record_id bigint, notification_id uuid,
                         transaction_date date)
                WHERE c.notification_id = r.notification_id
                  AND c.source_record_id IS NULL
                  AND r.source_record_id IS NOT NULL""",
            items,
        )


def _known(table: str) -> str:
    if table not in ("cash_transactions", "fixed_deposits"):
        raise ValueError("Unknown table")
    return table


def _new_items(table: str) -> str:
    return f"""FROM jsonb_to_recordset(CAST(:items AS jsonb))
                    AS r(institution_code text, transaction_date date,
                         kind text, amount numeric, description text,
                         for_emergency boolean, source_record_id bigint,
                         notification_id uuid)
                WHERE NOT EXISTS (
                    SELECT 1 FROM ledger.{_known(table)} AS c
                    WHERE c.source_record_id = r.source_record_id
                       OR c.notification_id = r.notification_id
                )"""


def _item(entry: BankEntry) -> dict[str, object]:
    row = entry.transaction
    return {
        "institution_code": row.institution_code,
        "transaction_date": row.transaction_date,
        "kind": entry.kind,
        "amount": row.amount,
        "description": row.description,
        "for_emergency": entry.for_emergency,
        "source_record_id": row.source_record_id,
        "notification_id": row.notification_id,
    }
