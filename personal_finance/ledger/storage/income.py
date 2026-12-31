"""Read the payslips and the loan schedule."""

from datetime import date
from decimal import Decimal

from ledger.matching.loan import Instalment
from ledger.matching.salary import Payslip
from ledger.models import FIRST_DAY
from ledger.storage.database import Database


class IncomeStore:
    def __init__(self, database: Database) -> None:
        self._db = database

    def payslips(self, cutoff: str) -> list[Payslip]:
        return [
            Payslip(
                row["key"],
                date.fromisoformat(row["month"]),
                Decimal(row["net_pay"]),
            )
            for row in self._db.rows(
                """SELECT v.statement_uuid::text AS key, v.month,
                          v.net_pay::text AS net_pay
                   FROM source.v_salary_by_month AS v
                   JOIN source.bookkeeper_tracker AS b USING (statement_uuid)
                   WHERE v.month >= CAST(:first_day AS date)
                     AND v.net_pay > 0
                     AND b.completed_at < CAST(:cutoff AS timestamptz)""",
                first_day=FIRST_DAY,
                cutoff=cutoff,
            )
        ]

    def instalments(self) -> list[Instalment]:
        """The schedule is typed by hand, so it has no load time."""
        return [
            Instalment(
                key=row["key"],
                month=date.fromisoformat(row["month"]),
                payment=Decimal(row["payment"]),
                principal=Decimal(row["principal"]),
                interest=Decimal(row["interest"]),
                extra=Decimal(row["extra"]),
                source_record_id=row["source_record_id"],
            )
            for row in self._db.rows(
                """SELECT payment_id::text AS key, payment_month AS month,
                          payment::text AS payment,
                          principal::text AS principal,
                          interest::text AS interest,
                          extra_repayment::text AS extra,
                          bank_record_id AS source_record_id
                   FROM source.loan_payments
                   WHERE payment_month >= CAST(:first_day AS date)""",
                first_day=FIRST_DAY,
            )
        ]
