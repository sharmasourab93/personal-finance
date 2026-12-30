"""Read alerts and statement rows from the source schema, and never write."""

from collections.abc import Iterable
from datetime import date
from decimal import Decimal
from typing import Any

from ledger.models import FIRST_DAY, Evidence
from ledger.storage.database import Database

# A person decided the ledger row, or a link uses it.
_IS_USED = """coalesce(t.decided_by = 'person', false) OR EXISTS (
                  SELECT 1 FROM ledger.links AS l
                  WHERE t.transaction_id
                        IN (l.transaction_id, l.other_transaction_id)
                    AND l.status <> 'rejected'
              ) AS is_used"""


class EvidenceStore:
    def __init__(self, database: Database) -> None:
        self._db = database

    def alerts_to_join(self, cutoff: str) -> list[Evidence]:
        """Alerts without a statement row, in the ledger or new."""
        return _evidence(
            self._db.pages(
                f"""SELECT n.notification_id::text AS key, n.institution_code,
                           n.transaction_date, n.direction,
                           n.amount::text AS amount, n.currency,
                           n.description,
                           coalesce(n.reference_number, '') AS reference,
                           t.transaction_id, {_IS_USED}
                    FROM source.transaction_notifications AS n
                    LEFT JOIN ledger.transactions AS t
                           ON t.notification_id = n.notification_id
                          AND t.replaced_by IS NULL
                    WHERE n.transaction_date >= CAST(:first_day AS date)
                      AND n.ingested_at < CAST(:cutoff AS timestamptz)
                      AND t.source_record_id IS NULL""",
                "key",
                first_day=FIRST_DAY,
                cutoff=cutoff,
            )
        )

    def rows_to_join(self, cutoff: str) -> list[Evidence]:
        """Statement rows without an alert, in the ledger or new."""
        return _evidence(
            self._db.pages(
                f"""SELECT s.source_record_id::text AS key, s.institution_code,
                           s.transaction_date, s.direction,
                           s.amount::text AS amount, s.currency,
                           s.description,
                           coalesce(s.reference_number, '') AS reference,
                           t.transaction_id, {_IS_USED}
                    FROM source.source_tracker AS s
                    JOIN source.bookkeeper_tracker AS b USING (statement_uuid)
                    LEFT JOIN ledger.transactions AS t
                           ON t.source_record_id = s.source_record_id
                          AND t.replaced_by IS NULL
                    WHERE b.status = 'COMPLETED'
                      AND b.completed_at < CAST(:cutoff AS timestamptz)
                      AND s.statement_type IN ('bank_account', 'credit_card')
                      AND s.transaction_date >= CAST(:first_day AS date)
                      AND t.notification_id IS NULL""",
                "key",
                first_day=FIRST_DAY,
                cutoff=cutoff,
            )
        )


def _evidence(rows: Iterable[dict[str, Any]]) -> list[Evidence]:
    return [
        Evidence(
            **{
                **row,
                "transaction_date": date.fromisoformat(
                    row["transaction_date"]
                ),
                "amount": Decimal(row["amount"]),
            }
        )
        for row in rows
    ]
