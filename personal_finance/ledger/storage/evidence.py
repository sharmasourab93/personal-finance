"""Read alerts and statement rows from the source schema, and never write."""

from collections.abc import Iterable
from datetime import date
from decimal import Decimal
from typing import Any

from ledger.models import FIRST_DAY, Evidence
from ledger.storage.database import Database

_CLOSE = "interval '10 minutes'"


# The own account of each printed number, read once for each query.
NUMBERS = """numbers AS MATERIALIZED (
                       SELECT institution_code, account_reference, account_id
                       FROM ledger.v_account_references
                   )"""


def same_payment(alert: str, other: str) -> str:
    """Whether two alerts have the same reference, amount and day.

    The query needs NUMBERS.
    """
    plain = "upper(ltrim(regexp_replace({}.reference_number, '\\W', '', 'g'), '0'))"
    return f"""({_equal_alerts(alert, other)}
        AND {plain.format(alert)} <> ''
        AND {plain.format(other)} = {plain.format(alert)})"""


def repeats_standing_instruction(alert: str) -> str:
    """Whether an alert without details repeats a standing instruction.

    The query needs NUMBERS.

    One bank announces such a payment twice, and only the first alert has a
    reference. Each standing instruction explains one other alert, so a second
    payment of the same amount still counts.
    """
    bare = "coalesce({0}.reference_number, {0}.source_comments, '') = ''"
    return f"""({bare.format(alert)} AND (
        SELECT count(*) FROM source.transaction_notifications AS i
        WHERE {_equal_alerts(alert, "i")}
          AND i.source_comments = 'Standing instruction'
          AND i.received_at BETWEEN {alert}.received_at - {_CLOSE}
                                AND {alert}.received_at + {_CLOSE}
          -- Its second alert is already known by the reference.
          AND NOT EXISTS (
              SELECT 1 FROM source.transaction_notifications AS r
              WHERE {same_payment("i", "r")}
          )
    ) > (
        SELECT count(*) FROM source.transaction_notifications AS e
        WHERE {_equal_alerts(alert, "e")}
          AND {bare.format("e")}
          AND e.notification_id < {alert}.notification_id
    ))"""


def _equal_alerts(alert: str, other: str) -> str:
    equal = " AND ".join(
        f"{other}.{column} = {alert}.{column}"
        for column in (
            "institution_code",
            "direction",
            "amount",
            "currency",
            "transaction_date",
        )
    )
    return f"""{equal} AND {other}.notification_id <> {alert}.notification_id
        -- Two accounts of one bank. An unknown account proves nothing.
        AND NOT EXISTS (
            SELECT 1 FROM numbers AS one
            JOIN numbers AS two USING (institution_code)
            WHERE one.institution_code = {alert}.institution_code
              AND one.account_reference
                  = coalesce({alert}.account_reference, '')
              AND two.account_reference
                  = coalesce({other}.account_reference, '')
              AND one.account_id <> two.account_id
        )"""


def _own_account(source: str) -> str:
    """Join the own account that the printed number belongs to as a."""
    return f"""LEFT JOIN numbers AS a
                      ON a.institution_code = {source}.institution_code
                     AND a.account_reference
                         = coalesce({source}.account_reference, '')"""


def _ledger_row(column: str, source: str) -> str:
    """Join the ledger row of a source as t. All parts of a split are one."""
    counted = " OR ".join(
        f"EXISTS (SELECT 1 FROM ledger.{table} AS c"
        f" WHERE c.{column} = {source}.{column})"
        for table in ("cash_transactions", "fixed_deposits")
    )
    return f"""LEFT JOIN LATERAL (
                   SELECT min(p.transaction_id) AS transaction_id,
                          max(p.source_record_id) AS source_record_id,
                          max(p.notification_id::text) AS notification_id,
                          -- A person decided or split it, or a link uses it.
                          count(*) > 1 OR coalesce(bool_or(
                              p.decided_by = 'person' OR EXISTS (
                                  SELECT 1 FROM ledger.links AS l
                                  WHERE p.transaction_id IN (
                                            l.transaction_id,
                                            l.other_transaction_id
                                        )
                                    AND l.status <> 'rejected'
                              )
                          ), false) AS is_used,
                          {counted} AS is_counted
                   FROM ledger.transactions AS p
                   WHERE p.{column} = {source}.{column}
                     AND p.replaced_by IS NULL
               ) AS t ON true"""


class EvidenceStore:
    def __init__(self, database: Database) -> None:
        self._db = database

    def alerts_to_join(self, cutoff: str) -> list[Evidence]:
        """Alerts without a statement row, in the ledger or new."""
        return _evidence(
            self._db.pages(
                f"""WITH {NUMBERS}
                    SELECT n.notification_id::text AS key, n.institution_code,
                           n.transaction_date, n.direction,
                           n.amount::text AS amount, n.currency,
                           n.description,
                           coalesce(n.reference_number, '') AS reference,
                           a.account_id, t.transaction_id, t.is_used, t.is_counted,
                           EXISTS (
                               SELECT 1 FROM ledger.transactions AS o
                               JOIN source.transaction_notifications AS m
                                    USING (notification_id)
                               WHERE o.replaced_by IS NULL
                                 AND o.source_record_id IS NOT NULL
                                 AND {same_payment("n", "m")}
                           ) AS is_repeat
                    FROM source.transaction_notifications AS n
                    {_own_account("n")}
                    {_ledger_row("notification_id", "n")}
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
                f"""WITH {NUMBERS}
                    SELECT s.source_record_id::text AS key, s.institution_code,
                           s.transaction_date, s.direction,
                           s.amount::text AS amount, s.currency,
                           s.description,
                           coalesce(s.reference_number, '') AS reference,
                           a.account_id, t.transaction_id, t.is_used, t.is_counted
                    FROM source.source_tracker AS s
                    JOIN source.bookkeeper_tracker AS b USING (statement_uuid)
                    {_own_account("s")}
                    {_ledger_row("source_record_id", "s")}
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
