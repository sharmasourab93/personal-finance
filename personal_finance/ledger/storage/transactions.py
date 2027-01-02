"""Read and write ledger.transactions."""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from ledger.models import FIRST_DAY, Decision, Evidence, Transaction
from ledger.storage.database import Database
from ledger.storage.evidence import (
    repeats_standing_instruction,
    same_payment,
)


@dataclass(frozen=True, slots=True)
class Split:
    """A whole transaction, and the category and amount of each part."""

    row: Transaction
    parts: tuple[tuple[Decision, Decimal], ...]


class TransactionStore:
    def __init__(self, database: Database) -> None:
        self._db = database

    def all(self) -> list[Transaction]:
        """Every row that counts, without the ones that were replaced."""
        return [
            Transaction(
                **{
                    **row,
                    "transaction_date": date.fromisoformat(
                        row["transaction_date"]
                    ),
                    "amount": Decimal(row["amount"]),
                }
            )
            for row in self._db.pages(
                """SELECT v.transaction_id, v.institution_code,
                          v.statement_type, v.transaction_date, v.direction,
                          v.amount::text AS amount, v.currency, v.description,
                          v.match_state, v.status, t.category_id,
                          v.decided_by, v.rule_id, v.reason,
                          v.source_record_id, v.notification_id, v.cash_id,
                          v.account_id,
                          v.part_no > 1 OR v.amount <> coalesce(
                              s.amount, n.amount, v.amount
                          ) AS is_part
                   FROM ledger.v_transactions AS v
                   JOIN ledger.transactions AS t USING (transaction_id)
                   LEFT JOIN source.source_tracker AS s
                          ON s.source_record_id = v.source_record_id
                   LEFT JOIN source.transaction_notifications AS n
                          ON n.notification_id = v.notification_id""",
                "transaction_id",
            )
        ]

    def add_cash(self, cutoff: str) -> int:
        """Add the cash that a person typed as spent or received."""
        return self._db.change(
            """INSERT INTO ledger.transactions
                   (cash_id, transaction_date, direction, amount, currency,
                    description)
               SELECT c.cash_id, c.transaction_date, c.direction, c.amount,
                      c.currency, c.description
               FROM ledger.cash_transactions AS c
               WHERE c.kind IN ('spent', 'received')
                 AND c.transaction_date >= CAST(:first_day AS date)
                 AND c.created_at < CAST(:cutoff AS timestamptz)
                 AND NOT EXISTS (
                     SELECT 1 FROM ledger.transactions AS t
                     WHERE t.cash_id = c.cash_id AND t.replaced_by IS NULL
                 )""",
            first_day=FIRST_DAY,
            cutoff=cutoff,
        )

    def add(
        self,
        rows: Iterable[Evidence] = (),
        alerts: Iterable[Evidence] = (),
        joined: Iterable[tuple[Evidence, Evidence]] = (),
    ) -> int:
        """Add statement rows, alerts, and alerts that have their row."""
        new = [
            *(_new(row, source_record_id=row.key) for row in rows),
            *(_new(alert, notification_id=alert.key) for alert in alerts),
            *(
                _new(row, source_record_id=row.key, notification_id=alert.key)
                for alert, row in joined
            ),
        ]
        return self._db.change_many(
            """INSERT INTO ledger.transactions
                   (source_record_id, notification_id, transaction_date,
                    direction, amount, currency, description)
               SELECT source_record_id, notification_id, transaction_date,
                      direction, amount, currency, description
               FROM jsonb_to_recordset(CAST(:items AS jsonb))
                   AS r(source_record_id bigint, notification_id uuid,
                        transaction_date date, direction text, amount numeric,
                        currency text, description text)""",
            new,
        )

    def confirm_alerts(
        self, pairs: Iterable[tuple[Evidence, Evidence]]
    ) -> int:
        """Give an alert, with all its parts, its statement row."""
        return self._db.change_many(
            """UPDATE ledger.transactions AS t
               SET source_record_id = r.source_record_id,
                   transaction_date = r.transaction_date,
                   description = r.description
               FROM jsonb_to_recordset(CAST(:items AS jsonb))
                   AS r(notification_id uuid, source_record_id bigint,
                        transaction_date date, description text)
               WHERE t.notification_id = r.notification_id
                 AND t.replaced_by IS NULL""",
            [
                {
                    "notification_id": alert.key,
                    "source_record_id": row.key,
                    "transaction_date": row.transaction_date,
                    "description": row.description,
                }
                for alert, row in pairs
            ],
        )

    def add_alerts(self, pairs: Iterable[tuple[Evidence, Evidence]]) -> int:
        """Give a statement row, with all its parts, its alert."""
        return self._db.change_many(
            """UPDATE ledger.transactions AS t
               SET notification_id = r.notification_id
               FROM jsonb_to_recordset(CAST(:items AS jsonb))
                   AS r(source_record_id bigint, notification_id uuid)
               WHERE t.source_record_id = r.source_record_id
                 AND t.replaced_by IS NULL""",
            [
                {
                    "source_record_id": row.key,
                    "notification_id": alert.key,
                }
                for alert, row in pairs
            ],
        )

    def replace(self, pairs: Iterable[tuple[Evidence, Evidence]]) -> int:
        """The first row of each pair goes, and the second one stays."""
        return self._db.change_many(
            """UPDATE ledger.transactions AS t
               SET replaced_by = r.kept
               FROM jsonb_to_recordset(CAST(:items AS jsonb))
                   AS r(gone bigint, kept bigint)
               WHERE t.transaction_id = r.gone""",
            [
                {"gone": gone.transaction_id, "kept": kept.transaction_id}
                for gone, kept in pairs
            ],
        )

    def suspected_duplicates(self, days: int) -> list[str]:
        """Alerts that seem to describe a payment that is already counted.

        Either the statement of that day shows an equal payment of the same
        account but not this one, or the bank sent a second alert with the
        same reference or for the same standing instruction.
        """
        return [
            row["notification_id"]
            for row in self._db.pages(
                f"""WITH numbers AS MATERIALIZED (
                       SELECT institution_code, account_reference, account_id
                       FROM ledger.v_account_references
                   )
                   SELECT DISTINCT v.notification_id::text AS notification_id
                   FROM ledger.v_transactions AS v
                   JOIN source.transaction_notifications AS n
                        USING (notification_id)
                   WHERE v.source_record_id IS NULL
                     AND (
                         v.match_state = 'review' AND EXISTS (
                             SELECT 1 FROM ledger.transactions AS o
                             JOIN source.source_tracker AS s
                                  USING (source_record_id)
                             LEFT JOIN numbers AS a
                                    ON a.institution_code = s.institution_code
                                   AND a.account_reference
                                       = coalesce(s.account_reference, '')
                             WHERE o.replaced_by IS NULL
                               AND (a.account_id = v.account_id) IS NOT FALSE
                               AND s.institution_code = n.institution_code
                               AND s.direction = n.direction
                               AND s.amount = n.amount
                               AND s.currency = n.currency
                               AND abs(
                                   s.transaction_date - n.transaction_date
                               ) <= CAST(:days AS integer)
                         )
                         OR EXISTS (
                             SELECT 1 FROM ledger.transactions AS o
                             JOIN source.transaction_notifications AS m
                                  USING (notification_id)
                             WHERE o.replaced_by IS NULL
                               AND {same_payment("n", "m")}
                               AND (o.source_record_id IS NOT NULL
                                    OR m.notification_id < n.notification_id)
                         )
                         OR {repeats_standing_instruction("n")}
                     )""",
                "notification_id",
                days=days,
            )
        ]

    def decide(self, decisions: Mapping[int, Decision | None]) -> int:
        """Set or clear categories. The choice of a person always stays."""
        empty = dict.fromkeys(
            ("category_id", "decided_by", "reason", "rule_id")
        )
        return self._db.change_many(
            """UPDATE ledger.transactions AS t
               SET category_id = r.category_id, status = r.status,
                   decided_by = r.decided_by, reason = r.reason,
                   rule_id = r.rule_id
               FROM jsonb_to_recordset(CAST(:items AS jsonb))
                   AS r(transaction_id bigint, category_id integer,
                        status text, decided_by text, reason text,
                        rule_id integer)
               WHERE t.transaction_id = r.transaction_id
                 AND t.decided_by IS DISTINCT FROM 'person'""",
            [
                {
                    "transaction_id": transaction_id,
                    **(
                        {**empty, "status": "not_sure"}
                        if decision is None
                        else {
                            "category_id": decision.category_id,
                            "status": decision.status,
                            "decided_by": decision.decided_by,
                            "reason": decision.reason,
                            "rule_id": decision.rule_id,
                        }
                    ),
                }
                for transaction_id, decision in decisions.items()
            ],
        )

    def split(self, splits: Iterable[Split]) -> int:
        """Give a row its parts. They add up to the amount of the source."""
        parts = [
            {
                "transaction_id": item.row.transaction_id,
                "part_no": number,
                "amount": amount,
                "category_id": decision.category_id,
                "status": decision.status,
                "decided_by": decision.decided_by,
                "reason": decision.reason,
            }
            for item in splits
            for number, (decision, amount) in enumerate(item.parts, 1)
        ]
        columns = """FROM jsonb_to_recordset(CAST(:items AS jsonb))
                   AS r(transaction_id bigint, part_no integer, amount numeric,
                        category_id integer, status text, decided_by text,
                        reason text)"""
        added = self._db.change_many(
            f"""INSERT INTO ledger.transactions
                   (source_record_id, notification_id, part_no,
                    transaction_date, direction, amount, currency,
                    description, category_id, status, decided_by, reason)
               SELECT t.source_record_id, t.notification_id, r.part_no,
                      t.transaction_date, t.direction, r.amount, t.currency,
                      t.description, r.category_id, r.status, r.decided_by,
                      r.reason
               {columns}
               JOIN ledger.transactions AS t USING (transaction_id)""",
            [part for part in parts if part["part_no"] > 1],
        )
        self._db.change_many(
            f"""UPDATE ledger.transactions AS t
               SET amount = r.amount, category_id = r.category_id,
                   status = r.status, decided_by = r.decided_by,
                   reason = r.reason, rule_id = NULL
               {columns}
               WHERE t.transaction_id = r.transaction_id""",
            [part for part in parts if part["part_no"] == 1],
        )
        return added


def _new(
    record: Evidence,
    source_record_id: str | None = None,
    notification_id: str | None = None,
) -> dict[str, object]:
    return {
        "source_record_id": source_record_id,
        "notification_id": notification_id,
        "transaction_date": record.transaction_date,
        "direction": record.direction,
        "amount": record.amount,
        "currency": record.currency,
        "description": record.description,
    }
