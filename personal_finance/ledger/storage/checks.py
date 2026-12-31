"""Count what is missing, unclear or different."""

from ledger.models import FIRST_DAY, SourceKey
from ledger.storage.database import Database


class CheckStore:
    def __init__(self, database: Database) -> None:
        self._db = database

    def missing_rows(self, cutoff: str) -> int:
        """Source rows that are neither in the ledger nor an open record."""
        (row,) = self._db.rows(
            """SELECT count(*) AS missing FROM (
                   SELECT 'source_tracker' AS place,
                          s.source_record_id::text AS key
                   FROM source.source_tracker AS s
                   JOIN source.bookkeeper_tracker AS b USING (statement_uuid)
                   WHERE b.status = 'COMPLETED'
                     AND b.completed_at < CAST(:cutoff AS timestamptz)
                     AND s.statement_type IN ('bank_account', 'credit_card')
                     AND s.transaction_date >= CAST(:first_day AS date)
                     AND NOT EXISTS (
                         SELECT 1 FROM ledger.transactions AS t
                         WHERE t.source_record_id = s.source_record_id
                           AND t.replaced_by IS NULL
                     )
                   UNION ALL
                   SELECT 'transaction_notifications', n.notification_id::text
                   FROM source.transaction_notifications AS n
                   WHERE n.ingested_at < CAST(:cutoff AS timestamptz)
                     AND n.transaction_date >= CAST(:first_day AS date)
                     AND NOT EXISTS (
                         SELECT 1 FROM ledger.transactions AS t
                         WHERE t.notification_id = n.notification_id
                           AND t.replaced_by IS NULL
                     )
               ) AS m
               WHERE NOT EXISTS (
                   SELECT 1 FROM ledger.open_records AS o
                   WHERE o.source_table = m.place AND o.source_key = m.key
                     AND o.state <> 'solved'
               )""",
            cutoff=cutoff,
            first_day=FIRST_DAY,
        )
        return row["missing"]

    def wrong_parts(self) -> list[SourceKey]:
        """Sources whose parts do not add up to their amount."""
        return [
            (row["source_table"], row["source_key"])
            for row in self._db.rows("""SELECT CASE
                           WHEN t.source_record_id IS NOT NULL
                               THEN 'source_tracker'
                           WHEN t.cash_id IS NOT NULL
                               THEN 'cash_transactions'
                           ELSE 'transaction_notifications'
                       END AS source_table,
                       coalesce(
                           t.source_record_id::text, t.cash_id::text,
                           t.notification_id::text
                       ) AS source_key
                FROM ledger.transactions AS t
                LEFT JOIN source.source_tracker AS s USING (source_record_id)
                LEFT JOIN ledger.cash_transactions AS c USING (cash_id)
                LEFT JOIN source.transaction_notifications AS n
                       ON n.notification_id = t.notification_id
                WHERE t.replaced_by IS NULL
                GROUP BY 1, 2, coalesce(s.amount, c.amount, n.amount)
                HAVING sum(t.amount)
                       <> coalesce(s.amount, c.amount, n.amount)""")
        ]

    def results(self) -> list[tuple[str, str, int]]:
        """Each check, its result and how often it occurs. Never the item."""
        return [
            (row["check_name"], row["result"], row["found"])
            for row in self._db.rows(
                """SELECT check_name, result, count(*) AS found
                   FROM ledger.v_checks GROUP BY check_name, result"""
            )
        ]

    def summary(self) -> dict[str, int]:
        """What a person can look at after the run."""
        (row,) = self._db.rows("""SELECT
                   (SELECT count(*) FROM ledger.transactions
                    WHERE replaced_by IS NULL) AS transactions,
                   (SELECT count(*) FROM ledger.transactions
                    WHERE replaced_by IS NULL AND status = 'not_sure')
                       AS not_sure,
                   (SELECT count(*) FROM ledger.links
                    WHERE status = 'suggested') AS links_to_confirm,
                   (SELECT count(*) FROM ledger.open_records
                    WHERE state = 'failed') AS failed_records,
                   (SELECT count(*) FROM ledger.open_records
                    WHERE state = 'waiting') AS waiting_records""")
        return row
