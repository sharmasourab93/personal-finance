"""Run the ledger job on a real PostgreSQL. Run directly, outside pytest.

Like postgres_identity.py, it uses only a new private cluster. The job logs in
as ledger_writer, so its permissions are tested too.
"""

import json
import logging
import re
import sys
import unittest
from contextlib import contextmanager
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from hashlib import sha256
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "personal_finance")]

from botocore.exceptions import ClientError

from ledger.errors import LedgerError
from ledger.gains.calculate import calculate
from ledger.metrics import Metrics
from ledger.prices.amfi import Period, Price
from ledger.runner import Runner, StageFailed
from ledger.stages import build_stages
from ledger.storage.assets import SOURCES, AssetStore
from ledger.storage.database import Database
from ledger.storage.gains import GainStore
from ledger.storage.prices import PriceStore
from ledger.storage.run_log import AuroraRunLog
from tests.data_auto_deploy import postgres_identity

SQL = ROOT / "personal_finance" / "data-auto-deploy" / "sql"
DAY = date(2025, 6, 10)


class LocalAurora:
    """Answer like the Data API, also when a statement fails."""

    def __init__(self, connection):
        self.db = connection
        self.fail_on = None

    @contextmanager
    def transaction(self):
        with self.db.transaction():
            yield "local"

    def execute_statement(self, sql, *, parameters=(), transaction_id=None):
        import psycopg

        if self.fail_on and self.fail_on in sql:
            self.fail_on = None
            raise ValueError("planned crash")
        query = re.sub(r"(?<!:):([a-z_]+)", r"%(\1)s", sql.replace("%", "%%"))
        values = {
            item["name"]: item["value"].get("stringValue")
            for item in parameters
        }
        try:
            cursor = self.db.execute(query, values)
        except psycopg.Error as error:
            message = f"{error}; SQLState: {error.sqlstate}"
            raise ClientError(
                {
                    "Error": {
                        "Code": "DatabaseErrorException",
                        "Message": message,
                    }
                },
                "ExecuteStatement",
            ) from error
        if cursor.description:
            return {"records": [[{"stringValue": row[0]}] for row in cursor]}
        return {"numberOfRecordsUpdated": cursor.rowcount}


def apply_schemas(admin):
    """Apply every migration in the order of the deployment."""
    for schema in ("source", "ledger", "analytics"):
        admin.execute(f"CREATE SCHEMA {schema}")
    admin.execute("SET search_path TO source, public")
    paths = [
        path for path in SQL.rglob("*.sql") if path.parent.name != "quality"
    ]
    for path in sorted(paths, key=lambda item: item.name):
        with admin.transaction():
            admin.execute(path.read_text(encoding="utf-8"))


class LedgerJobTests(unittest.TestCase):
    def setUp(self):
        connect = self.enterContext(postgres_identity.cluster())
        self.admin = self.enterContext(connect("postgres"))
        apply_schemas(self.admin)
        self.aurora = LocalAurora(self.enterContext(connect("ledger_writer")))
        self.database = Database(self.aurora)
        self.statements = {}
        self.number = 0
        self.keep_logs()

    def keep_logs(self):
        self.logs = []
        handler = logging.Handler()
        handler.emit = lambda record: self.logs.append(record.getMessage())
        logging.getLogger("ledger").addHandler(handler)
        self.addCleanup(logging.getLogger("ledger").removeHandler, handler)
        self.addCleanup(self.check_that_logs_are_private)

    def check_that_logs_are_private(self):
        """No description and no key of an alert may be in any log line."""
        self.assertTrue(self.logs)
        logs = "\n".join(self.logs)
        for (value,) in self.admin.execute(
            """SELECT description FROM source.source_tracker
               UNION SELECT description FROM source.transaction_notifications
               UNION SELECT notification_id::text
                     FROM source.transaction_notifications
               UNION SELECT description FROM ledger.cash_transactions"""
        ):
            if value:
                self.assertNotIn(value, logs)

    def one(self, sql, *values):
        return self.admin.execute(sql, values).fetchone()

    def document(self, institution, kind):
        """A finished document that rows and alerts can belong to."""
        self.number += 1
        return self.one(
            """INSERT INTO source.bookkeeper_tracker
                   (s3_bucket, s3_key, s3_version_id, status, attempt_count,
                    institution_code, statement_type, completed_at)
               VALUES ('fixture', %s, '1', 'COMPLETED', 1, %s, %s, now())
               RETURNING statement_uuid""",
            f"{self.number}.pdf",
            institution,
            kind,
        )[0]

    def row(
        self,
        institution,
        amount,
        text,
        *,
        direction="debit",
        kind="bank_account",
        day=DAY,
        number=None,
    ):
        """Add one statement row and return its ID."""
        place = institution, number
        if place not in self.statements:
            self.statements[place] = self.document(institution, kind)
        self.number += 1
        return self.one(
            """INSERT INTO source.source_tracker
                   (statement_uuid, source_row_locator, transaction_hash,
                    institution_code, statement_type, transaction_date,
                    direction, amount, currency, description,
                    account_reference, raw_fields)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'INR', %s, %s, '{}')
               RETURNING source_record_id""",
            self.statements[place],
            str(self.number),
            sha256(str(self.number).encode()).hexdigest(),
            institution,
            kind,
            day,
            direction,
            amount,
            text,
            number,
        )[0]

    def alert(
        self,
        institution,
        amount,
        text,
        *,
        kind="bank_account",
        day=DAY,
        reference=None,
        comments=None,
        minute=0,
        number=None,
    ):
        self.number += 1
        return self.one(
            """INSERT INTO source.transaction_notifications
                   (document_id, message_key, schema_version, provider,
                    message_id, thread_id, selected_label, received_at,
                    processed_at, transaction_date, description, direction,
                    amount, currency, institution_code, statement_type,
                    reference_number, source_comments, account_reference)
               VALUES (%s, %s, 3, 'example', %s, 'thread', 'label',
                       now() + %s * interval '1 minute', now(), %s, %s,
                       'debit', %s, 'INR', %s, %s, %s, %s, %s)
               RETURNING notification_id::text""",
            self.document(None, None),
            sha256(str(self.number).encode()).hexdigest(),
            str(self.number),
            minute,
            day,
            text,
            amount,
            institution,
            kind,
            reference,
            comments,
            number,
        )[0]

    def category(self, type, sub_category, category=None):
        return self.one(
            """SELECT category_id FROM ledger.categories
               WHERE type = %s AND sub_category = %s
                 AND category = coalesce(%s, category)""",
            type,
            sub_category,
            category,
        )[0]

    def rule(self, pattern, category_id, state="approved"):
        return self.one(
            """INSERT INTO ledger.category_rules (pattern, category_id, state)
               VALUES (%s, %s, %s) RETURNING rule_id""",
            pattern,
            category_id,
            state,
        )[0]

    def run_job(self, kind="full"):
        return Runner(
            build_stages(self.database),
            AuroraRunLog(self.database),
            Metrics("test", lambda line: None),
            version="test",
            pause=lambda seconds: None,
        ).run(kind)

    def view(self, **source):
        """The ledger row of a statement row, an alert or typed cash."""
        ((column, value),) = source.items()
        return self.one(
            f"""SELECT type, sub_category, status, decided_by, match_state
                FROM ledger.v_transactions
                WHERE {column}::text = %s""",
            str(value),
        )

    def total(self, table, condition="true"):
        return self.one(
            f"SELECT count(*) FROM ledger.{table} WHERE {condition}"
        )[0]

    def contents(self):
        """Everything that a second run must leave as it is."""
        return [
            self.admin.execute(
                f"SELECT * FROM ledger.{table} ORDER BY 1"
            ).fetchall()
            for table in (
                "transactions",
                "links",
                "cash_transactions",
                "fixed_deposits",
                "decisions",
            )
        ]

    def example(self):
        """One month with each kind of row."""
        self.rule("EXAMPLESHOP", self.category("expense", "Ration"))
        self.rule("ATM", self.category("withdrawal", "ATM"))
        self.rule(
            "SWEEP",
            self.category("investment", "Emergency", "Fixed deposits"),
        )
        self.rule("DRAFT", self.category("expense", "Milk"), "suggested")
        card = {"kind": "credit_card"}
        return {
            "shop": self.row("card_a", 850, "Example Shop 1", **card),
            "bill": self.row("bank_a", 20000, "CARD BILL"),
            "paid": self.row(
                "card_a", 20000, "THANK YOU", direction="credit", **card
            ),
            "sent": self.row("bank_a", 7000, "TO SELF"),
            "received": self.row(
                "bank_b", 7000, "FROM SELF", direction="credit"
            ),
            "atm": self.row("bank_a", 5000, "ATM 1"),
            "deposit": self.row("bank_a", 9000, "SWEEP 1"),
            "small": self.row("bank_a", 40, "TEA"),
            "draft": self.row("bank_a", 600, "DRAFT"),
            "large": self.row("bank_a", 60000, "UNKNOWN"),
        }

    def test_a_month_and_a_second_run(self):
        ids = self.example()
        alert = self.alert("card_a", 850, "EXAMPLE", kind="credit_card")
        early = self.alert("card_b", 90, "NOT YET", kind="credit_card")
        self.admin.execute(
            """INSERT INTO ledger.cash_transactions
                   (transaction_date, kind, amount, description)
               VALUES (%s, 'spent', 70, 'Example shop')""",
            (DAY,),
        )
        report = self.run_job()
        self.assertEqual(report.stages["add_rows"].added, 12)
        rule, match, auto = "rule", "match", "automatic"
        final = "statement only"
        for name, expected in {
            "shop": ("expense", "Ration", "confirmed", rule, "matched"),
            "bill": (
                "self transfer",
                "Card payment",
                "suggested",
                match,
                final,
            ),
            "paid": (
                "self transfer",
                "Card payment",
                "suggested",
                match,
                final,
            ),
            "sent": (
                "self transfer",
                "Own account",
                "suggested",
                match,
                final,
            ),
            "received": (
                "self transfer",
                "Own account",
                "suggested",
                match,
                final,
            ),
            "atm": ("withdrawal", "ATM", "confirmed", rule, final),
            "deposit": ("investment", "Emergency", "confirmed", rule, final),
            "small": (
                "expense",
                "Automatic other expense",
                "suggested",
                auto,
                final,
            ),
            "draft": ("expense", "Not sure", "not_sure", auto, final),
            "large": ("other", "Money out", "not_sure", auto, final),
        }.items():
            with self.subTest(name):
                self.assertEqual(
                    self.view(source_record_id=ids[name]), expected
                )
        self.assertEqual(self.view(notification_id=alert)[4], "matched")
        self.assertEqual(self.view(notification_id=early)[4], "unmatched")
        # Cash that was typed gets its category from the same rules.
        self.assertEqual(self.total("v_transactions", "cash_id > 0"), 1)
        self.assertEqual(
            self.total("cash_transactions", "kind = 'withdrawal'"), 1
        )
        self.assertEqual(
            self.one(
                "SELECT kind, amount, for_emergency FROM ledger.fixed_deposits"
            ),
            ("placed", Decimal(9000), True),
        )
        self.assertEqual(report.summary["links_to_confirm"], 2)
        self.assertEqual(report.summary["not_sure"], 2)

        before = self.contents()
        again = self.run_job()
        self.assertEqual(again.run_id, report.run_id + 1)
        self.assertEqual(self.contents(), before)
        self.assertEqual(
            {(item.added, item.changed) for item in again.stages.values()},
            {(0, 0)},
        )
        self.assertEqual(self.total("run_stages", "state = 'done'"), 20)

    def test_a_person_always_wins(self):
        ids = self.example()
        self.run_job()
        gift = self.category("expense", "Tips")
        self.admin.execute(
            """UPDATE ledger.transactions
               SET category_id = %s, status = 'confirmed', reason = 'I know',
                   decided_by = 'person', rule_id = NULL
               WHERE source_record_id = ANY(%s)""",
            (gift, [ids["shop"], ids["large"]]),
        )
        # A rejected pair is not suggested again, and the rules decide.
        self.admin.execute(
            """UPDATE ledger.links SET status = 'rejected'
               WHERE transaction_id = (
                   SELECT transaction_id FROM ledger.transactions
                   WHERE source_record_id = %s
               )""",
            (ids["sent"],),
        )
        self.run_job()
        for name in ("shop", "large"):
            self.assertEqual(
                self.view(source_record_id=ids[name])[1:4],
                ("Tips", "confirmed", "person"),
            )
        self.assertEqual(
            self.view(source_record_id=ids["sent"])[1:4],
            ("Money out", "not_sure", "automatic"),
        )
        self.assertEqual(self.total("links"), 2)

    def test_interest_of_a_returned_deposit(self):
        bank, credit = "sbi_bank_account", {"direction": "credit"}
        for kind in ("investment", "redemption"):
            self.admin.execute(
                """INSERT INTO ledger.category_rules
                       (pattern, category_id, direction, state)
                   VALUES ('SWEEP', %s, %s, 'approved')""",
                (
                    self.category(kind, "Emergency", "Fixed deposits"),
                    "debit" if kind == "investment" else "credit",
                ),
            )
        self.row(bank, 200000, "SWEEP OUT", day=date(2025, 4, 10))
        whole = self.row(
            bank, 212000, "SWEEP IN 1", day=date(2026, 4, 10), **credit
        )
        part = self.row(
            bank, 20150, "SWEEP IN 2", day=date(2026, 5, 10), **credit
        )
        odd = self.row(
            bank, 700, "SWEEP IN 3", day=date(2026, 5, 11), **credit
        )
        other = self.row("bank_a", 20150, "SWEEP IN 4", **credit)
        report = self.run_job()

        def estimates():
            return dict(
                self.admin.execute(
                    """SELECT source_record_id, estimated_interest
                       FROM ledger.fixed_deposits WHERE kind = 'returned'"""
                )
            )

        def totals():
            return dict(self.admin.execute("""SELECT type, sum(amount)
                       FROM analytics.v_breakdown
                       WHERE level = 'type' AND month >= '2026-01-01'
                       GROUP BY type"""))

        self.assertEqual(
            estimates(), {whole: 12000, part: 150, odd: None, other: None}
        )
        # Only the interest is income, and nothing is lost.
        self.assertEqual(totals(), {"income": 12150, "redemption": 220700})
        self.assertEqual(
            self.one(
                """SELECT reason_code, state FROM ledger.open_records
                   WHERE source_key = %s""",
                str(odd),
            ),
            ("interest_unclear", "waiting"),
        )
        self.assertEqual(report.stages["fill_cash_and_deposits"].changed, 2)

        before = self.contents()
        self.run_job()
        self.assertEqual(self.contents(), before)

        # What a person types wins, and the job leaves it alone.
        self.admin.execute(
            """UPDATE ledger.fixed_deposits SET interest = 180
               WHERE source_record_id = %s""",
            (part,),
        )
        self.admin.execute(
            """UPDATE ledger.fixed_deposits SET interest = 0
               WHERE source_record_id = %s""",
            (odd,),
        )
        self.run_job()
        self.assertEqual(totals(), {"income": 12180, "redemption": 220670})
        self.assertEqual(
            self.one(
                """SELECT interest FROM ledger.fixed_deposits
                   WHERE source_record_id = %s""",
                part,
            )[0],
            180,
        )
        self.assertEqual(self.total("open_records", "state = 'waiting'"), 0)

    def test_a_retired_rule_and_a_new_one(self):
        ids = self.example()
        self.run_job()
        self.admin.execute("""UPDATE ledger.category_rules
               SET state = CASE WHEN pattern = 'DRAFT' THEN 'approved'
                                ELSE 'retired' END
               WHERE pattern IN ('DRAFT', 'EXAMPLESHOP')""")
        self.run_job()
        self.assertEqual(
            self.view(source_record_id=ids["draft"])[1:4],
            ("Milk", "confirmed", "rule"),
        )
        self.assertEqual(
            self.view(source_record_id=ids["shop"])[1:4],
            ("Not sure", "not_sure", "automatic"),
        )

    def test_a_statement_completes_its_alert(self):
        """The category that a person chose stays, and nothing is doubled."""
        self.rule("ATM", self.category("withdrawal", "ATM"))
        shop = self.alert("bank_a", 300, "SHOP ALERT")
        cash = self.alert("bank_a", 5000, "ATM ALERT")
        self.run_job()
        self.assertEqual(self.total("cash_transactions"), 1)
        self.admin.execute(
            """UPDATE ledger.transactions
               SET category_id = %s, status = 'confirmed', reason = 'I know',
                   decided_by = 'person'
               WHERE notification_id = %s""",
            (self.category("expense", "Tips"), shop),
        )
        later = date(2025, 6, 11)
        row = self.row("bank_a", 300, "SHOP ROW", day=later)
        self.row("bank_a", 5000, "ATM ROW", day=later)
        report = self.run_job()
        self.assertEqual(report.stages["add_rows"].added, 0)
        self.assertEqual(
            self.view(source_record_id=row),
            ("expense", "Tips", "confirmed", "person", "matched"),
        )
        self.assertEqual(self.view(notification_id=cash)[4], "matched")
        self.assertEqual(self.total("transactions"), 2)
        self.assertEqual(
            self.one("""SELECT count(*), max(transaction_date),
                          count(source_record_id)
                   FROM ledger.cash_transactions"""),
            (1, later, 1),
        )

    def test_a_late_alert_and_rows_that_were_saved_apart(self):
        first = self.row("bank_a", 300, "ROW")
        self.run_job()
        late = self.alert("bank_a", 300, "LATE")
        # A row far away in time, until the date of the alert is corrected.
        apart = self.alert("bank_a", 80, "APART", day=date(2025, 6, 20))
        self.row("bank_a", 80, "ROW")
        self.run_job()
        self.assertEqual(self.view(notification_id=late)[4], "matched")
        self.assertEqual(self.view(source_record_id=first)[4], "matched")
        self.assertEqual(self.total("v_transactions"), 3)
        self.admin.execute(
            """UPDATE source.transaction_notifications
               SET transaction_date = %s WHERE notification_id = %s""",
            (DAY, apart),
        )
        self.run_job()
        self.assertEqual(self.view(notification_id=apart)[4], "matched")
        self.assertEqual(self.total("v_transactions"), 2)
        self.assertEqual(
            self.total("transactions", "replaced_by IS NOT NULL"), 1
        )

    def test_equal_payments_and_suspected_duplicates(self):
        """Every payment stays, and only an alert too many gets a mark."""
        for number in (1, 2):
            self.row("bank_a", 700, f"FARE {number}")
            self.alert("bank_a", 700, "TRAIN", reference=str(number))
        self.row("bank_a", 80, "TWIN ROW")
        twins = [self.alert("bank_a", 80, f"TWIN {i}") for i in (1, 2)]
        # The bank sent two alerts, and no statement covers the day yet.
        later = date(2025, 7, 20)
        repeated = [
            self.alert("bank_a", 60, text, day=later, reference="9")
            for text in ("SENT", "ARRIVED")
        ]
        # An equal payment that no statement covers yet is not suspicious.
        self.alert("bank_a", 700, "TRAIN", day=date(2025, 6, 11))

        self.run_job()
        self.assertEqual(self.total("transactions"), 7)
        self.assertEqual(self.total("v_transactions", "is_final"), 3)
        marked = """SELECT source_key FROM ledger.open_records
                    WHERE reason_code = 'suspected_duplicate' AND state = %s
                    ORDER BY 1"""
        keys = [key for (key,) in self.admin.execute(marked, ("waiting",))]
        self.assertEqual(keys, sorted([max(twins), max(repeated)]))

        # A second run keeps the marks, and also what a person decided.
        self.admin.execute(
            """UPDATE ledger.open_records SET state = 'ignored'
               WHERE source_key = %s""",
            (max(twins),),
        )
        before = self.contents()
        self.run_job()
        self.assertEqual(self.contents(), before)
        for state, key in (
            ("waiting", max(repeated)),
            ("ignored", max(twins)),
        ):
            found = self.admin.execute(marked, (state,)).fetchall()
            self.assertEqual(found, [(key,)])

    def test_a_repeated_alert_counts_once(self):
        """Until the statement arrives, only one of two alerts counts."""
        standing = {"comments": "Standing instruction"}

        def alerts(amount, *others):
            return [
                self.alert("bank_a", amount, "PAYEE", **other)
                for other in others
            ]

        # One payment that the bank announces twice, 1 minute apart.
        _, rent = alerts(500, {"reference": "11", **standing}, {"minute": 1})
        # The same, with one reference in both alerts.
        same = alerts(60, {"reference": "12", **standing}, {"reference": "12"})
        # Two payments on one day, to two accounts.
        alerts(
            70,
            {"reference": "13", **standing},
            {"reference": "14", **standing},
        )
        # A second payment, and one that came an hour later.
        extra = alerts(
            80, {"reference": "15", **standing}, {"minute": 1}, {"minute": 2}
        )[1:]
        alerts(90, {"reference": "16", **standing}, {"minute": 60})
        # A payment of another kind, and one next to a known pair.
        alerts(
            100,
            {"reference": "17", **standing},
            {"comments": "NACH", "minute": 1},
        )
        known = alerts(
            110,
            {"reference": "18", **standing},
            {"reference": "18"},
            {"minute": 1},
        )[:2]

        def counted():
            return dict(
                self.admin.execute(
                    """SELECT amount::integer, count(*)::integer
                       FROM ledger.v_transactions
                       WHERE match_state <> 'review' GROUP BY amount"""
                ).fetchall()
            )

        self.run_job()
        self.assertEqual(self.total("v_transactions"), 16)
        self.assertEqual(
            counted(), {500: 1, 60: 1, 70: 2, 80: 2, 90: 2, 100: 2, 110: 2}
        )
        hidden = {
            key
            for (key,) in self.admin.execute(
                """SELECT notification_id::text FROM ledger.v_transactions
                   WHERE match_state = 'review'"""
            )
        }
        self.assertEqual(hidden, {rent, max(same), min(extra), max(known)})

        # A person says that it was a payment of its own.
        self.admin.execute(
            """UPDATE ledger.open_records SET state = 'ignored'
               WHERE source_key = %s""",
            (rent,),
        )
        self.run_job()
        self.assertEqual(counted()[500], 2)

    def test_a_repeated_alert_never_takes_another_payment(self):
        """The first run joins one alert, and later runs see only the other."""
        bank = self.row("bank_a", 5000, "TRANSFER")
        broker = self.row("bank_a", 5000, "BROKER")
        for text, reference in (("SENT", "AB-07"), ("ARRIVED", "AB07")):
            self.alert("bank_a", 5000, text, reference=reference)
        self.run_job()
        before = self.contents()
        for _ in range(2):
            report = self.run_job().stages["add_rows"]
            self.assertEqual((report.added, report.changed), (0, 0))
            self.assertEqual(report.count("waiting"), 1)
            self.assertEqual(self.contents(), before)
        self.assertEqual(
            sorted(
                self.view(source_record_id=row)[4] for row in (bank, broker)
            ),
            ["matched", "statement only"],
        )

    def test_money_that_was_lent(self):
        lent = self.row("bank_a", 60, "FRIEND")
        shared = self.row("bank_a", 90, "DINNER")
        self.run_job()
        due = self.one(
            """INSERT INTO ledger.dues (name, kind) VALUES ('Example', 'lent')
               RETURNING due_id"""
        )[0]
        link = """INSERT INTO ledger.links
                      (transaction_id, due_id, amount, status, found_by,
                       reason)
                  SELECT transaction_id, %s, %s, 'confirmed', 'person', 'Lent'
                  FROM ledger.transactions WHERE source_record_id = %s"""
        self.admin.execute(link, (due, 60, lent))
        self.admin.execute(link, (due, 30, shared))
        self.run_job()
        self.assertEqual(
            self.view(source_record_id=lent)[:4],
            ("transfer", "Lent", "confirmed", "match"),
        )
        # Only a part was lent, so the rest is still an expense.
        self.assertEqual(self.view(source_record_id=shared)[0], "expense")
        self.admin.execute("UPDATE ledger.links SET status = 'rejected'")
        self.run_job()
        self.assertEqual(self.view(source_record_id=lent)[0], "expense")

    def test_a_crash_a_resume_and_the_cutoff(self):
        ids = self.example()
        self.aurora.fail_on = "INSERT INTO ledger.links"
        with (
            self.assertLogs("ledger.runner", "ERROR") as logs,
            self.assertRaisesRegex(
                StageFailed, "match_transfers: unexpected_error"
            ),
        ):
            self.run_job()
        self.assertNotIn("planned crash", "".join(logs.output))
        self.assertIn("storage/database.py", logs.output[0])
        states = self.admin.execute(
            "SELECT state FROM ledger.run_stages ORDER BY position"
        ).fetchall()
        self.assertEqual(
            [state for (state,) in states],
            ["done", "done", "failed", *["pending"] * 7],
        )
        self.assertEqual(
            self.one("SELECT state FROM ledger.runs"), ("failed",)
        )
        # Another statement arrives before the run is resumed.
        self.row("bank_c", 11, "LATER")
        report = self.run_job()
        # The first run is finished with its old cutoff, and a second one adds
        # the statement that came after it.
        self.assertTrue(report.resumed)
        self.assertEqual(report.run_id, 2)
        self.assertEqual(report.stages["add_rows"].added, 1)
        self.assertEqual(self.total("transactions"), len(ids) + 1)
        self.assertEqual(self.total("runs", "state = 'completed'"), 2)
        self.assertEqual(self.run_job().stages["add_rows"].added, 0)

    def test_one_run_at_a_time_and_an_expired_one(self):
        self.example()
        log = AuroraRunLog(self.database)
        stages = build_stages(self.database)
        old = log.claim("full", "person", "test", stages)
        with self.assertLogs("ledger.runner", "WARNING"):
            self.assertEqual(self.run_job().state, "busy")
        self.assertFalse(log.abandon())
        self.admin.execute(
            "UPDATE ledger.runs SET running_until = now() - interval '1 s'"
        )
        self.assertTrue(self.run_job().resumed)
        # The first start wakes up too late, and may not change anything.
        with self.assertRaisesRegex(RuntimeError, "run_taken_over"):
            log.begin_stage(old, "add_rows")

    def test_an_abandoned_run_is_not_resumed(self):
        self.example()
        self.aurora.fail_on = "INSERT INTO ledger.links"
        with (
            self.assertLogs("ledger.runner", "ERROR"),
            self.assertRaises(StageFailed),
        ):
            self.run_job()
        self.assertTrue(AuroraRunLog(self.database).abandon())
        report = self.run_job()
        self.assertEqual((report.run_id, report.resumed), (2, False))

    def test_a_rehearsal_saves_nothing(self):
        self.example()
        before = self.contents()
        with self.database.rehearsal():
            report = self.run_job()
        self.assertEqual(report.stages["add_rows"].added, 10)
        self.assertEqual(self.contents(), before)
        self.assertEqual(self.total("runs"), 0)

    def test_a_bad_record_waits_and_is_solved(self):
        ids = self.example()
        self.run_job()
        wrong = """UPDATE ledger.transactions
                   SET category_id = %s, status = 'confirmed',
                       reason = 'I know', decided_by = 'person',
                       rule_id = NULL
                   WHERE source_record_id = %s"""
        # The withdrawal is in the cash table already.
        self.admin.execute(
            wrong, (self.category("expense", "Tips"), ids["atm"])
        )
        report = self.run_job()
        self.assertEqual(report.summary["failed_records"], 1)
        found = "SELECT state, reason_code, attempts FROM ledger.open_records"
        self.assertEqual(self.one(found), ("failed", "category_changed", 1))
        self.row("bank_a", 12, "NEW")
        report = self.run_job("open records")
        self.assertEqual(self.one(found), ("failed", "category_changed", 2))
        # Such a run does not add new rows.
        self.assertEqual(report.stages["add_rows"].added, 0)
        self.admin.execute(
            wrong, (self.category("withdrawal", "ATM"), ids["atm"])
        )
        self.run_job("open records")
        self.assertEqual(self.one(found)[0], "solved")

    def payslip(self, month, net_pay):
        """A finished salary slip with only its net pay."""
        self.number += 1
        return self.one(
            """INSERT INTO source.bookkeeper_tracker
                   (s3_bucket, s3_key, s3_version_id, status, attempt_count,
                    statement_type, completed_at, statement_period_start,
                    statement_metadata)
               VALUES ('fixture', %s, '1', 'COMPLETED', 1, 'salary_slip',
                       now(), %s, jsonb_build_object(
                           'employer_group', 'a', 'net_pay', %s::text))
               RETURNING statement_uuid::text""",
            f"{self.number}.pdf",
            month,
            net_pay,
        )[0]

    def instalment(self, number, month, balance, bank_row=None):
        return self.one(
            """INSERT INTO source.loan_payments
                   (loan, instalment, payment_month, payment, principal,
                    interest, balance, bank_record_id)
               VALUES ('Example loan', %s, %s, 1000, 900, 100, %s, %s)
               RETURNING payment_id::text""",
            number,
            month,
            balance,
            bank_row,
        )[0]

    def reasons(self):
        return set(self.admin.execute("""SELECT source_key, reason_code
                       FROM ledger.open_records WHERE state = 'waiting'"""))

    def test_salaries_and_their_payslips(self):
        self.rule("PAYROLL", self.category("income", "Net pay, to be split"))
        credit = {"direction": "credit"}
        june = self.row(
            "bank_a", 50000, "NO TEXT", day=date(2025, 6, 28), **credit
        )
        bonus = self.row(
            "bank_a", 700, "PAYROLL", day=date(2025, 7, 9), **credit
        )
        self.row("bank_a", 5, "LAST DAY", day=date(2025, 9, 1))
        self.payslip(date(2025, 6, 1), 50000)
        lost = self.payslip(date(2025, 7, 1), 61000)
        # Its month is not covered by the bank yet.
        self.payslip(date(2025, 8, 1), 62000)
        self.run_job()
        self.assertEqual(
            self.view(source_record_id=june)[:4],
            ("income", "Net pay, to be split", "suggested", "match"),
        )
        self.assertEqual(
            self.reasons(),
            {(lost, "salary_missing"), (str(bonus), "payslip_missing")},
        )
        before = self.contents()
        self.run_job()
        self.assertEqual(self.contents(), before)

    def test_loan_instalments_are_split_once(self):
        self.rule(
            "HOMELOAN",
            self.category("loan repayment", "Instalment, to be split"),
        )
        rows = {
            month: self.row(
                "bank_a", amount, "HOME LOAN", day=date(2025, month, 7)
            )
            for month, amount in ((4, 1002), (5, 1000), (6, 1500))
        }
        self.row("bank_a", 5, "LAST DAY", day=date(2025, 8, 1))
        self.instalment(1, date(2025, 4, 1), 5000, rows[4])
        self.instalment(2, date(2025, 5, 1), 4100)
        self.instalment(3, date(2025, 6, 1), 3200, rows[6])
        lost = self.instalment(4, date(2025, 7, 1), 9999)
        report = self.run_job()

        def parts(month):
            return self.admin.execute(
                """SELECT sub_category, amount, status, decided_by
                   FROM ledger.v_transactions WHERE source_record_id = %s
                   ORDER BY part_no""",
                (rows[month],),
            ).fetchall()

        self.assertEqual(
            parts(4),
            [
                ("Principal", 900, "confirmed", "match"),
                ("Interest", 100, "confirmed", "match"),
                ("Fee", 2, "confirmed", "match"),
            ],
        )
        self.assertEqual(
            parts(5),
            [
                ("Principal", 900, "suggested", "match"),
                ("Interest", 100, "suggested", "match"),
            ],
        )
        # The schedule does not explain 500 more, so a person must look.
        self.assertEqual(
            parts(6),
            [("Instalment, to be split", 1500, "suggested", "rule")],
        )
        self.assertEqual(
            self.reasons(),
            {
                (str(rows[6]), "instalment_differs"),
                (lost, "instalment_missing"),
            },
        )
        self.assertEqual(report.summary["splits_that_differ"], 0)
        self.assertEqual(
            self.admin.execute(
                """SELECT item, result FROM ledger.v_checks
                   WHERE check_name = 'loan schedule' ORDER BY item"""
            ).fetchall(),
            [
                ("Example loan, instalment 1", "NOT CHECKED"),
                ("Example loan, instalment 2", "OK"),
                ("Example loan, instalment 3", "OK"),
                ("Example loan, instalment 4", "LOOK"),
            ],
        )
        before = self.contents()
        self.run_job()
        self.assertEqual(self.contents(), before)

    def test_a_refund_lowers_the_category_of_its_purchase(self):
        self.rule("EXAMPLESHOP", self.category("expense", "Ration"))
        card = {"kind": "credit_card"}
        self.row("card_a", 850, "Example Shop", **card)
        self.row("card_a", 300, "Example Shop", **card)
        refund = self.row(
            "card_a",
            300,
            "EXAMPLE SHOP CITY",
            direction="credit",
            day=date(2025, 6, 20),
            **card,
        )
        cashback = self.row(
            "card_a", 850, "REWARD", direction="credit", **card
        )
        self.run_job()

        def totals():
            return dict(self.admin.execute("""SELECT category, amount
                       FROM analytics.v_breakdown
                       WHERE level = 'category' AND month IS NOT NULL"""))

        self.assertEqual(
            self.view(source_record_id=refund)[:4],
            ("refund", "Purchase refund", "suggested", "match"),
        )
        self.assertEqual(self.view(source_record_id=cashback)[1], "Not sure")
        self.assertEqual(totals(), {"Food: essential": 850, "Not sure": 850})
        before = self.contents()
        self.run_job()
        self.assertEqual(self.contents(), before)

        self.admin.execute("UPDATE ledger.links SET status = 'rejected'")
        self.run_job()
        self.assertEqual(self.view(source_record_id=refund)[1], "Not sure")
        self.assertEqual(totals(), {"Food: essential": 1150, "Not sure": 1150})
        self.assertEqual(self.total("links"), 1)

    def test_checks_never_look_good_without_data(self):
        self.row("bank_a", 100, "SHOP")
        report = self.run_job()

        def results():
            return {
                (name, item): result
                for name, item, result in self.admin.execute(
                    "SELECT check_name, item, result FROM ledger.v_checks"
                )
            }

        self.assertEqual(
            results(),
            {
                ("account balance", "bank_a"): "NOT CHECKED",
                ("account number", "bank_a"): "NOT CHECKED",
                ("cash in hand", "cash"): "NOT CHECKED",
            },
        )
        self.assertEqual(report.summary["balances_that_differ"], 0)
        self.assertEqual(report.summary["balances_not_checked"], 1)
        self.admin.execute(
            """UPDATE source.bookkeeper_tracker
               SET statement_metadata = '{"closing_balance": "900"}',
                   statement_period_end = %s
               WHERE statement_uuid = %s""",
            (DAY, self.statements["bank_a", None]),
        )
        self.admin.execute("""INSERT INTO ledger.accounts
                   (name, kind, institution_code, opening_balance,
                    opening_date)
               VALUES ('Example', 'bank', 'bank_a', 1000, '2025-04-01');
               INSERT INTO ledger.cash_transactions
                   (transaction_date, kind, amount, description)
               VALUES ('2025-04-01', 'counted', 50, 'Count'),
                      ('2025-04-02', 'spent', 80, 'Shop');
               INSERT INTO ledger.dues (name, kind, opening_balance,
                                        opening_date, status)
               VALUES ('Closed', 'lent', 10, '2025-04-01', 'closed'),
                      ('Open', 'lent', 10, '2025-04-01', 'pending')""")
        self.assertEqual(
            results(),
            {
                ("account balance", "bank_a"): "OK",
                ("account number", "bank_a"): "NOT CHECKED",
                ("cash in hand", "cash"): "LOOK",
                ("money owed", "Closed"): "LOOK",
                ("money owed", "Open"): "OK",
            },
        )
        self.admin.execute("UPDATE ledger.accounts SET opening_balance = 999")
        report = self.run_job()
        self.assertEqual(report.summary["balances_that_differ"], 1)
        self.assertEqual(report.summary["checks_to_look_at"], 3)

    def account(self, name, kind, institution, *numbers, opening=0):
        """An own account, with the numbers that a person lists for it."""
        (account_id,) = self.one(
            """INSERT INTO ledger.accounts
                   (name, kind, institution_code, opening_balance,
                    opening_date)
               VALUES (%s, %s, %s, %s, '2025-04-01') RETURNING account_id""",
            name,
            kind,
            institution,
            opening,
        )
        for number in numbers:
            self.admin.execute(
                """INSERT INTO ledger.account_numbers
                       (institution_code, last_digits, account_id)
                   VALUES (%s, %s, %s)""",
                (institution, number, account_id),
            )
        return account_id

    def checks(self, name):
        return dict(
            self.admin.execute(
                """SELECT item, result FROM ledger.v_checks
                   WHERE check_name = %s""",
                (name,),
            ).fetchall()
        )

    def test_two_cards_of_one_bank(self):
        """A statement of one card must not cover the alerts of the other."""
        card = {"kind": "credit_card"}
        # The same number can be masked in two ways, or cut off.
        self.row("card_a", 70, "SHOP", number="4000XXXXXXXX1111", **card)
        joined = self.alert("card_a", 70, "SHOP", number="XX111", **card)
        other = self.alert("card_a", 90, "CAFE", number="2222", **card)
        equal = self.alert("card_a", 70, "SHOP", number="2222", **card)
        first = self.account("First", "card", "card_a", opening=5)
        self.run_job()
        # One account is known, so every row still belongs to it. The second
        # number is reported and nothing is guessed.
        self.assertEqual(self.view(notification_id=other)[-1], "review")
        self.assertEqual(self.checks("account number"), {"card_a": "LOOK"})

        self.admin.execute("TRUNCATE ledger.transactions CASCADE")
        self.admin.execute("TRUNCATE ledger.open_records")
        self.account("Second", "card", "card_a", "2222")
        self.admin.execute(
            """INSERT INTO ledger.account_numbers
                   (institution_code, last_digits, account_id)
               VALUES ('card_a', '1111', %s)""",
            (first,),
        )
        self.run_job()
        self.assertEqual(self.view(notification_id=joined)[-1], "matched")
        for alert in (other, equal):
            self.assertEqual(self.view(notification_id=alert)[-1], "unmatched")
        self.assertEqual(self.open_records(), [])
        self.assertEqual(self.checks("account number"), {"card_a": "OK"})
        self.assertEqual(
            self.checks("account balance"),
            {"card_a, First": "NOT CHECKED", "card_a, Second": "NOT CHECKED"},
        )
        self.assertEqual(
            self.admin.execute(
                """SELECT spent, spent_in_alerts, purchases
                FROM analytics.v_card_spends ORDER BY spent DESC"""
            ).fetchall(),
            [(70, 0, 1), (0, 160, 2)],
        )

    def test_equal_alerts_of_two_accounts_both_count(self):
        """A repeated alert is one of the same account."""
        self.account("First", "bank", "bank_a", "1111")
        self.account("Second", "bank", "bank_a", "2222")
        standing = {"comments": "Standing instruction"}

        def alerts(amount, *others):
            return [
                self.alert("bank_a", amount, "PAYEE", **other)
                for other in others
            ]

        # The same reference, or next to a standing instruction.
        alerts(
            50,
            {"reference": "11", "number": "1111"},
            {"reference": "11", "number": "2222"},
        )
        alerts(
            60,
            {"reference": "12", "number": "1111", **standing},
            {"number": "2222", "minute": 1},
        )
        # These are of one account, or can be.
        hidden = [
            max(
                alerts(
                    70,
                    {"reference": "13", "number": "XX1111"},
                    {"reference": "13", "number": "1111"},
                )
            ),
            max(
                alerts(
                    80,
                    {"reference": "14", "number": "1111"},
                    {"reference": "14"},
                )
            ),
            alerts(
                90,
                {"reference": "15", "number": "1111", **standing},
                {"number": "1111", "minute": 1},
            )[1],
        ]
        self.run_job()

        def in_review():
            return sorted(
                key
                for (key,) in self.admin.execute(
                    """SELECT notification_id::text FROM ledger.v_transactions
                       WHERE match_state = 'review'"""
                )
            )

        self.assertEqual(in_review(), sorted(hidden))

        # The statement of one account explains only its own alert.
        for number in ("1111", "2222"):
            self.row("bank_a", 50, "PAYEE", number=number)
            self.run_job()
        self.assertEqual(
            self.one("""SELECT count(*) FROM ledger.v_transactions
                   WHERE amount = 50 AND match_state = 'matched'"""),
            (2,),
        )
        self.assertEqual(
            self.one("""SELECT count(*) FROM ledger.v_transactions
                   WHERE amount = 50"""),
            (2,),
        )

    def test_a_number_that_nobody_listed_is_never_guessed(self):
        card = {"kind": "credit_card"}
        self.account("First", "card", "card_a", "1111")
        self.account("Second", "card", "card_a", "2111")
        self.row("card_a", 70, "SHOP", number="1111", **card)
        # Three digits fit both cards, and 3333 fits none.
        unclear = self.alert("card_a", 90, "CAFE", number="XX111", **card)
        unknown = self.alert("card_a", 80, "BOOKS", number="3333", **card)
        self.run_job()
        for alert in (unclear, unknown):
            self.assertEqual(self.view(notification_id=alert)[-1], "review")
        self.assertEqual(self.checks("account number"), {"card_a": "LOOK"})
        self.assertIn(
            "card_a, unknown account", self.checks("account balance")
        )

    def test_a_short_number_that_fits_two_cards_is_shown(self):
        """Every number is listed, and still the alert names no card."""
        card = {"kind": "credit_card"}
        self.account("First", "card", "card_a", "1111")
        self.account("Second", "card", "card_a", "2111")
        self.row("card_a", 70, "SHOP", number="1111", **card)
        self.row("card_a", 60, "BOOKS", number="2111", **card)
        self.run_job()
        self.assertEqual(self.checks("account number"), {"card_a": "OK"})
        self.alert("card_a", 90, "CAFE", number="XX111", **card)
        self.run_job()
        self.assertEqual(
            self.one("""SELECT result, finding FROM ledger.v_checks
                WHERE check_name = 'account number'"""),
            ("LOOK", "a short number fits several accounts"),
        )

    def test_an_empty_statement_hides_no_alert_of_another_card(self):
        card = {"kind": "credit_card"}
        self.account("First", "card", "card_a", "1111")
        alert = self.alert("card_a", 90, "CAFE", number="1111", **card)
        empty = self.document("card_a", "credit_card")
        self.admin.execute(
            """UPDATE source.bookkeeper_tracker
               SET statement_period_start = %s, statement_period_end = %s
               WHERE statement_uuid = %s""",
            (DAY, DAY, empty),
        )
        self.run_job()
        # It can only be the statement of this card.
        self.assertEqual(self.view(notification_id=alert)[-1], "review")
        spent = "SELECT sum(spent_in_alerts) FROM analytics.v_card_spends"
        self.assertEqual(self.one(spent), (None,))

        self.account("Second", "card", "card_a", "2222")
        self.assertEqual(self.view(notification_id=alert)[-1], "unmatched")
        self.assertEqual(self.one(spent), (90,))

    def test_a_transfer_between_two_accounts_of_one_bank(self):
        self.account("First", "bank", "bank_a", "1111", opening=5000)
        self.account("Second", "bank", "bank_a", "2222")
        sent = self.row("bank_a", 3000, "TO SELF", number="XX1111")
        received = self.row(
            "bank_a", 3000, "FROM SELF", direction="credit", number="XX2222"
        )
        for number, balance in (("XX1111", 2000), ("XX2222", 3000)):
            self.admin.execute(
                """UPDATE source.bookkeeper_tracker
                   SET statement_period_end = %s, statement_metadata =
                       jsonb_build_object('closing_balance', %s::text)
                   WHERE statement_uuid = %s""",
                (DAY, balance, self.statements["bank_a", number]),
            )
        self.run_job()
        for row in (sent, received):
            self.assertEqual(
                self.view(source_record_id=row)[:2],
                ("self transfer", "Own account"),
            )
        self.assertEqual(
            self.checks("account balance"),
            {"bank_a, First": "OK", "bank_a, Second": "OK"},
        )

    def test_alerts_of_days_without_a_statement_count_in_the_balance(self):
        self.account("First", "bank", "bank_a", opening=100)
        self.row("bank_a", 10, "SHOP")
        self.admin.execute(
            """UPDATE source.bookkeeper_tracker
               SET statement_period_start = %s, statement_period_end = %s,
                   statement_metadata = '{"closing_balance": "85"}'""",
            (DAY, DAY),
        )
        difference = "SELECT difference FROM ledger.v_account_balances"
        # A day that the statement covers, and one after it.
        self.alert("bank_a", 3, "CAFE")
        self.alert("bank_a", 7, "CAFE", day="2025-06-20")
        self.run_job()
        self.assertEqual(self.one(difference), (5,))
        self.alert("bank_a", 5, "BOOKS", day="2025-05-20")
        self.run_job()
        self.assertEqual(self.one(difference), (0,))

    def test_a_person_can_confirm_a_transfer_without_its_other_side(self):
        self.rule("TOSELF", self.category("self transfer", "Own account"))
        sent = self.row("bank_a", 3000, "TO SELF")
        self.run_job()
        check = "both sides of a transfer"
        found = self.view(source_record_id=sent)
        self.assertEqual(found[:2], ("self transfer", "Own account"))
        self.assertEqual(list(self.checks(check).values()), ["LOOK"])
        self.admin.execute("""UPDATE ledger.transactions
               SET status = 'confirmed', decided_by = 'person'""")
        self.assertEqual(self.checks(check), {})

    def test_interest_dated_after_its_statement(self):
        """It is in the printed balance of the month before."""
        self.row("bank_a", 5, "INTEREST", direction="credit", day=DAY)
        self.admin.execute("""UPDATE source.bookkeeper_tracker
               SET statement_period_end = '2025-06-09',
                   statement_metadata = '{"closing_balance": "105"}';
               INSERT INTO ledger.accounts
                   (name, kind, institution_code, opening_balance,
                    opening_date)
               VALUES ('Example', 'bank', 'bank_a', 100, '2025-04-01')""")
        self.run_job()
        self.assertEqual(
            self.one("SELECT difference FROM ledger.v_account_balances"), (0,)
        )

    def test_a_card_compares_what_is_owed(self):
        self.row("card_a", 70, "SHOP", kind="credit_card")
        self.admin.execute("""UPDATE source.bookkeeper_tracker
               SET statement_period_end = '2025-06-30', statement_metadata =
                   '{"summary": {"closing_balance": "100",
                                 "due_rounding_adjustment": "0.25"}}'
               WHERE statement_type = 'credit_card'""")
        self.admin.execute("""INSERT INTO ledger.accounts
                   (name, kind, institution_code, opening_balance,
                    opening_date)
               VALUES ('Card', 'card', 'card_a', 29.75, '2025-04-01')""")
        self.run_job()
        self.assertEqual(
            self.one("""SELECT result, difference FROM ledger.v_checks
                   WHERE check_name = 'account balance'"""),
            ("OK", 0),
        )

    def open_records(self):
        return self.admin.execute("""SELECT source_table, state, reason_code
               FROM ledger.open_records ORDER BY 1, 2""").fetchall()

    def choose(self, category_id, condition):
        """A person chooses the category."""
        self.admin.execute(
            f"""UPDATE ledger.transactions
                SET category_id = %s, status = 'confirmed', reason = 'I know',
                    decided_by = 'person', rule_id = NULL
                WHERE {condition}""",
            (category_id,),
        )

    def split(self, condition, second, category_id):
        """A person makes a second part of a row."""
        self.admin.execute(
            f"""INSERT INTO ledger.transactions
                    (source_record_id, notification_id, part_no,
                     transaction_date, direction, amount, currency,
                     description, category_id, status, decided_by, reason)
                SELECT source_record_id, notification_id, 2, transaction_date,
                       direction, %s, currency, description, %s, 'confirmed',
                       'person', 'Split'
                FROM ledger.transactions WHERE {condition}""",
            (second, category_id),
        )
        self.admin.execute(
            f"""UPDATE ledger.transactions SET amount = amount - %s
                WHERE part_no = 1 AND {condition}""",
            (second,),
        )

    def test_a_withdrawal_that_was_counted_twice(self):
        """Two equal withdrawals are clear only when the next month arrives."""
        self.rule("ATM", self.category("withdrawal", "ATM"))
        first = self.alert("bank_a", 5000, "ATM 1", day=date(2025, 6, 29))
        self.alert("bank_a", 5000, "ATM 2", day=date(2025, 7, 1))
        self.row("bank_a", 5000, "ATM", day=date(2025, 6, 30))
        self.run_job()
        self.statements.clear()
        self.row("bank_a", 5000, "ATM", day=date(2025, 7, 1))
        self.run_job()
        self.assertIn(
            ("transaction_notifications", "failed", "counted_twice"),
            self.open_records(),
        )
        # A person removes one of the two, and the next run joins the rows.
        self.admin.execute(
            """DELETE FROM ledger.cash_transactions
               WHERE notification_id = %s AND source_record_id IS NULL""",
            (first,),
        )
        self.run_job()
        self.assertEqual(self.total("cash_transactions"), 2)
        self.assertEqual(self.total("v_transactions"), 2)
        self.assertEqual(
            {state for _, state, _ in self.open_records()}, {"solved"}
        )

    def test_a_split_withdrawal_does_not_stop_the_run(self):
        atm = self.category("withdrawal", "ATM")
        self.rule("ATM", atm)
        self.row("bank_a", 5000, "ATM")
        self.row("bank_a", 900, "SHOP WITH CASH")
        self.run_job()
        tips = self.category("expense", "Tips")
        self.split("amount = 5000", 2000, tips)
        self.choose(tips, "amount = 3000")
        self.split("amount = 900", 200, atm)
        report = self.run_job()
        self.assertEqual(report.state, "completed")
        self.assertEqual(
            self.open_records(),
            [
                ("source_tracker", "failed", "category_changed"),
                ("source_tracker", "failed", "split_not_supported"),
            ],
        )
        self.assertEqual(report.summary["splits_that_differ"], 0)

    def test_a_statement_completes_every_part_of_its_alert(self):
        alert = self.alert("bank_a", 900, "BILL")
        self.run_job()
        tips = self.category("expense", "Tips")
        self.split("amount = 900", 400, tips)
        self.row("bank_a", 900, "BILL ROW")
        self.run_job()
        self.assertEqual(
            self.total(
                "v_transactions",
                f"match_state = 'matched' AND notification_id = '{alert}'",
            ),
            2,
        )
        # The other way around: the statement was split before its alert.
        self.row("bank_a", 700, "SECOND")
        self.run_job()
        self.split("amount = 700", 300, tips)
        self.alert("bank_a", 700, "LATE")
        self.run_job()
        self.assertEqual(
            self.total("v_transactions", "match_state = 'matched'"), 4
        )

    def test_parts_that_do_not_add_up_are_reported(self):
        self.row("bank_a", 900, "BILL")
        self.run_job()
        self.admin.execute("UPDATE ledger.transactions SET amount = 1")
        report = self.run_job()
        self.assertEqual(report.summary["splits_that_differ"], 1)
        self.assertEqual(
            self.open_records(),
            [("source_tracker", "failed", "parts_do_not_add_up")],
        )
        self.admin.execute("UPDATE ledger.transactions SET amount = 900")
        self.run_job()
        self.assertEqual(self.open_records()[0][1], "solved")

    def test_a_statement_that_was_saved_during_the_run(self):
        self.example()
        self.run_job()
        stages = build_stages(self.database)
        run_second = stages[1].run

        def save_late(context):
            self.row("bank_a", 77, "LATE")
            return run_second(context)

        stages[1].run = save_late
        runner = Runner(
            stages,
            AuroraRunLog(self.database),
            Metrics("test", lambda line: None),
            version="test",
        )
        with (
            self.assertLogs("ledger.runner", "ERROR"),
            self.assertRaisesRegex(StageFailed, "check: source_rows_missing"),
        ):
            runner.run()
        rows = self.total("transactions")
        self.assertTrue(self.run_job().resumed)
        self.assertEqual(self.total("transactions"), rows + 1)

    def test_a_full_run_replaces_a_small_one(self):
        self.example()
        self.run_job()
        self.aurora.fail_on = "ledger.v_checks"
        with (
            self.assertLogs("ledger.runner", "ERROR"),
            self.assertRaises(StageFailed),
        ):
            self.run_job("open records")
        self.row("bank_a", 33, "NEW")
        report = self.run_job()
        self.assertEqual((report.run_id, report.resumed), (3, False))
        self.assertEqual(report.stages["add_rows"].added, 1)
        self.assertEqual(
            self.one("SELECT state FROM ledger.runs WHERE run_id = 2"),
            ("abandoned",),
        )

    def test_the_summary_survives_a_failed_finish(self):
        self.example()
        self.aurora.fail_on = "SET state = 'completed'"
        with (
            self.assertLogs("ledger.runner", "ERROR"),
            self.assertRaisesRegex(StageFailed, "finish"),
        ):
            self.run_job()
        report = self.run_job()
        self.assertEqual(report.summary["transactions"], 10)
        self.assertEqual(
            self.one("SELECT summary FROM ledger.runs")[0], report.summary
        )

    def test_an_open_alert_that_gets_its_statement(self):
        """Its problem stays open under the statement row."""
        self.rule("ATM", self.category("withdrawal", "ATM"))
        self.alert("bank_a", 5000, "ATM")
        self.run_job()
        self.choose(self.category("expense", "Tips"), "true")
        self.run_job()
        self.row("bank_a", 5000, "ATM ROW")
        self.run_job("open records")
        self.assertEqual(
            self.open_records(),
            [
                ("source_tracker", "failed", "category_changed"),
                ("transaction_notifications", "solved", "category_changed"),
            ],
        )

    def test_a_row_that_the_ledger_cannot_hold(self):
        self.row("bank_a", 10, "GOOD")
        self.row("bank_a", 10, "ODD", direction="unknown")
        report = self.run_job()
        self.assertEqual(report.stages["add_rows"].added, 1)
        self.assertEqual(
            self.one("SELECT state, reason_code FROM ledger.open_records"),
            ("failed", "direction_unknown"),
        )

    def test_the_login_can_do_only_its_work(self):
        self.example()
        self.run_job()
        for sql in (
            "UPDATE source.source_tracker SET amount = 1",
            "DELETE FROM ledger.transactions",
            "UPDATE ledger.categories SET is_active = false",
            "UPDATE ledger.category_rules SET state = 'approved'",
            "INSERT INTO ledger.dues (name, kind) VALUES ('x', 'lent')",
            "SELECT 1 FROM analytics.v_breakdown",
        ):
            with (
                self.subTest(sql),
                self.assertRaisesRegex(ClientError, "42501"),
            ):
                self.aurora.execute_statement(sql)

    def asset(self, name, sub_category, identifier, unit="units"):
        """A person adds each asset."""
        return self.one(
            """INSERT INTO ledger.assets
                   (name, category_id, identifiers, unit)
               VALUES (%s, %s, %s, %s) RETURNING asset_id""",
            name,
            self.category("investment", sub_category),
            [identifier],
            unit,
        )[0]

    def gold(self):
        """One bill, paid by card and in cash, and a rule that knows both."""
        self.asset("Example gold", "Physical gold", "metal:gold:22", "grams")
        self.rule("JEWELLER", self.category("investment", "Physical gold"))
        self.admin.execute(
            """INSERT INTO source.metal_purchases
                   (purchase_id, metal, purchased_on, recorded_date, seller,
                    metal_cost, making_charges, tax, total)
               VALUES (1, 'gold', %s, 'x', 'Jeweller', 900, 70, 30, 970)""",
            (DAY,),
        )
        self.admin.execute("""INSERT INTO source.metal_items
                   (item_code, metal, item_type, purity, weight, origin,
                    purchase_id, match_quality)
               VALUES ('G-RNG-01', 'gold', 'ring', 22, 3, 'purchased', 1,
                       'exact'),
                      ('G-RNG-02', 'gold', 'ring', 22, 1, 'purchased', 1,
                       'exact'),
                      ('G-OLD-01', 'gold', 'ring', 22, 5, 'inherited', NULL,
                       NULL)""")
        self.admin.execute(
            """INSERT INTO ledger.cash_transactions
                   (transaction_date, kind, amount, description)
               VALUES (%s, 'spent', 400, 'Jeweller, by cash')""",
            (DAY,),
        )
        return self.row("card_a", 600, "JEWELLER 1", kind="credit_card")

    def assets_and_links(self):
        return [
            self.admin.execute(
                f"SELECT * FROM ledger.{table} ORDER BY 1"
            ).fetchall()
            for table in ("asset_entries", "links", "transactions")
        ]

    def open_reasons(self):
        return [
            reason
            for (reason,) in self.admin.execute(
                """SELECT reason_code FROM ledger.open_records
                   WHERE stage = 'fill_assets' AND state = 'waiting'
                   ORDER BY 1"""
            )
        ]

    def test_gold_is_linked_with_its_payments(self):
        paid = self.gold()
        self.run_job()
        self.assertEqual(
            self.one("""SELECT held, money_put_in, unknown_amounts
                   FROM analytics.v_holdings WHERE name = 'Example gold'"""),
            (9, 900, 1),
        )
        self.assertEqual(
            self.one("SELECT sum(amount) FROM ledger.links")[0], 1000
        )
        self.assertEqual(
            self.view(source_record_id=paid)[:4],
            ("investment", "Physical gold", "suggested", "match"),
        )
        self.assertEqual(self.open_reasons(), [])
        before = self.assets_and_links()
        self.run_job()
        self.assertEqual(self.assets_and_links(), before)

        # A corrected bill changes its entries until a person confirms them.
        self.admin.execute("UPDATE source.metal_purchases SET tax = 34")
        self.run_job()
        self.assertEqual(
            self.one("SELECT sum(charges) FROM ledger.asset_entries")[0], 104
        )
        self.assertEqual(set(self.open_reasons()), {"payments_differ"})
        self.admin.execute("UPDATE ledger.links SET status = 'confirmed'")
        self.admin.execute("UPDATE source.metal_purchases SET tax = 30")
        self.run_job()
        self.assertEqual(
            self.one("SELECT sum(charges) FROM ledger.asset_entries")[0], 104
        )
        self.assertIn("source_changed", self.open_reasons())

    def test_a_rejected_asset_link_goes_back_to_the_rules(self):
        paid = self.gold()
        self.run_job()
        links = self.total("links")
        self.admin.execute("UPDATE ledger.links SET status = 'rejected'")
        self.run_job()
        self.assertEqual(self.total("links"), links)
        self.assertEqual(
            self.view(source_record_id=paid)[:4],
            ("investment", "Physical gold", "confirmed", "rule"),
        )
        self.assertIn("payments_differ", self.open_reasons())

    def test_a_crash_while_assets_are_saved(self):
        self.gold()
        self.aurora.fail_on = "INSERT INTO ledger.links"
        with self.assertRaises(StageFailed):
            self.run_job()
        self.assertEqual(self.total("asset_entries"), 0)
        self.assertTrue(self.run_job().resumed)
        self.assertEqual(self.total("asset_entries"), 3)

    def test_a_repayment_and_a_deposit_abroad(self):
        self.asset("Example bond", "Corporate bonds", "bond:X-1")
        self.asset("Example cash", "US cash", "us:cash:USD", "money")
        self.asset("Example fund", "Share ETFs", "us:AAA")
        self.asset("Example PPF", "PPF", "ppf:self", "money")
        self.rule("ISSUER", self.category("income", "Corporate bond"))
        repaid = self.row("bank_a", 1020, "ISSUER", direction="credit")
        sent = self.row("bank_a", 8500, "UNKNOWN TRANSFER")
        self.admin.execute("""INSERT INTO source.bonds
                   (bond_code, name, bond_type, status)
               VALUES ('X-1', 'Example', 'corporate', 'closed')""")
        self.admin.execute(
            """INSERT INTO source.bond_transactions
                   (bond_code, transaction_date, kind, units, price, amount)
               VALUES ('X-1', '2024-05-01', 'buy', 1, 990, 990),
                      ('X-1', %s, 'repayment', 1, NULL, 1000)""",
            (DAY,),
        )
        self.admin.execute(
            """INSERT INTO source.us_transactions
                   (source_row_locator, kind, transaction_date, symbol, units,
                    price, amount, currency, bank_record_id)
               VALUES ('1', 'deposit', %s, NULL, NULL, NULL, 100, 'USD', %s),
                      ('2', 'buy', %s, 'AAA', 2, 40, 80, 'USD', NULL)""",
            (DAY, sent, DAY),
        )
        self.admin.execute("""INSERT INTO source.retirement_transactions
                   (account, transaction_date, kind, share, amount)
               VALUES ('ppf', '2024-05-01', 'opening', 'self', 500),
                      ('ppf', '2026-03-31', 'interest', 'self', 40)""")
        self.run_job()
        held = self.admin.execute(
            "SELECT name, held FROM analytics.v_holdings ORDER BY 1"
        ).fetchall()
        self.assertEqual(
            held,
            [
                ("Example PPF", 540),
                ("Example bond", 0),
                ("Example cash", 20),
                ("Example fund", 2),
            ],
        )
        for row, expected in (
            (repaid, ("redemption", "Corporate bonds")),
            (sent, ("investment", "US cash")),
        ):
            self.assertEqual(
                self.view(source_record_id=row)[:4],
                (*expected, "suggested", "match"),
            )
        self.assertEqual(self.open_reasons(), ["interest_included"])
        before = self.assets_and_links()
        self.run_job()
        self.assertEqual(self.assets_and_links(), before)
        self.assertEqual(self.open_reasons(), ["interest_included"])

    def test_the_job_may_read_every_asset_source(self):
        with self.database.transaction():
            for name in SOURCES:
                with self.subTest(name):
                    self.assertEqual(
                        AssetStore(self.database).source(name), []
                    )

    def test_gain_tables(self):
        """The job adds a calculation, and cannot change one or a person's row."""
        self.run_job()
        asset = self.asset("Example fund", "Mid cap", "INF000000001")
        bought, sold = (
            self.one(
                """INSERT INTO ledger.asset_entries
                       (asset_id, entry_date, kind, units, paid_from)
                   VALUES (%s, %s, %s, %s, 'payment') RETURNING entry_id""",
                *values,
            )[0]
            for values in (
                (asset, "2025-06-02", "buy", 100),
                (asset, "2026-04-02", "sell", -120),
            )
        )
        account = """INSERT INTO ledger.holding_accounts
                         (name, kind, identifiers) VALUES (%s, 'demat', %s)"""
        self.admin.execute(account, ("A", ["1", "2"]))
        with self.assertRaisesRegex(Exception, "Another holding account"):
            self.admin.execute(account, ("B", ["2"]))

        def job(sql, **values):
            return self.database.change(sql, **values)

        job("""INSERT INTO ledger.gain_calculations
                   (run_id, result_hash, code_version)
               SELECT run_id, repeat('a', 64), 'test' FROM ledger.runs""")
        job(
            """INSERT INTO ledger.entry_details
                   (calculation_id, entry_id, holding_account_id, trade_date,
                    money, money_proof)
               SELECT calculation_id, entry_id, holding_account_id, entry_date,
                      1000, 'bank'
               FROM ledger.gain_calculations, ledger.holding_accounts,
                    ledger.asset_entries
               WHERE asset_id = CAST(:asset AS integer)""",
            asset=asset,
        )
        lot = """INSERT INTO ledger.gain_lots
                     (calculation_id, lot_no, asset_id, bought_entry_id,
                      bought_table, bought_key, bought_on, units, cost,
                      sold_entry_id, sold_on, received)
                 SELECT calculation_id, r.*
                 FROM ledger.gain_calculations,
                      jsonb_to_record(CAST(:item AS jsonb)) AS r(
                          lot_no integer, asset_id integer,
                          bought_entry_id bigint, bought_table text,
                          bought_key text, bought_on date, units numeric,
                          cost numeric, sold_entry_id bigint, sold_on date,
                          received numeric)"""
        first = {
            "lot_no": 1,
            "asset_id": asset,
            "bought_entry_id": bought,
            "bought_on": "2025-06-02",
            "units": "100",
            "cost": "1000.001",
            "sold_entry_id": sold,
            "sold_on": "2026-03-31",
            "received": "1300",
        }
        typed = {
            "bought_entry_id": None,
            "bought_table": "investment_transactions",
            "bought_key": "7",
        }
        held = {"sold_entry_id": None, "sold_on": None, "received": None}
        for item in (
            first,
            # Bought before the ledger starts, on an unknown day.
            first | typed | {"lot_no": 2, "units": "20", "bought_on": None},
            # Without a cost there is no gain.
            first | {"lot_no": 3, "cost": None},
            first | held | {"lot_no": 4},
        ):
            job(lot, item=json.dumps(item))
        # The entries have only units, and the calculation knows the money.
        self.assertEqual(
            self.one("""SELECT money_put_in, money_taken_out, unknown_amounts
                   FROM analytics.v_holdings"""),
            (1000, 1000, 0),
        )
        self.assertEqual(
            self.admin.execute(
                "SELECT gain FROM ledger.gain_lots ORDER BY lot_no"
            ).fetchall(),
            [(Decimal("299.999"),), (Decimal("299.999"),), (None,), (None,)],
        )
        for wrong in (
            {"bought_entry_id": None},
            {"bought_key": "7"},
            {"sold_on": None},
            {"sold_on": "2025-06-01"},
            {"sold_entry_id": None, "sold_on": None},
            {"units": "0"},
            # No details of this entry are in the calculation.
            {"sold_entry_id": 999},
        ):
            with (
                self.subTest(wrong),
                self.assertRaisesRegex(ClientError, "SQLState: 23"),
            ):
                job(lot, item=json.dumps(first | {"lot_no": 9} | wrong))
        for sql in (
            "UPDATE ledger.gain_lots SET cost = 1",
            "UPDATE ledger.gain_calculations SET code_version = 'x'",
            "DELETE FROM ledger.entry_details",
            "INSERT INTO ledger.holding_accounts (name, kind)"
            " VALUES ('x', 'demat')",
            "INSERT INTO ledger.year_closes (financial_year, calculation_id)"
            " VALUES ('FY2025-26', 1)",
            "INSERT INTO source.fund_prices VALUES ('x')",
            "UPDATE source.investment_transactions SET amount = 1",
        ):
            with (
                self.subTest(sql),
                self.assertRaisesRegex(ClientError, "42501"),
            ):
                job(sql)
        for table in (
            "source.fund_prices",
            "source.investment_transactions",
            "ledger.holding_accounts",
            "ledger.outside_gains",
            "ledger.year_closes",
        ):
            self.database.rows(f"SELECT 1 AS n FROM {table}")
        report = """INSERT INTO ledger.outside_gains
                        (financial_year, report, gain, difference_reason, note)
                    VALUES (%s, 'broker', 1, %s, %s)"""
        self.admin.execute(report, ("FY2025-26", "rounding", None))
        for values in (
            # The same total again, and a wrong report without a proof.
            ("FY2025-26", None, None),
            ("FY2026-27", "report_wrong", None),
            ("2026-27", None, None),
        ):
            with (
                self.subTest(values),
                self.assertRaisesRegex(Exception, "violates"),
            ):
                self.admin.execute(report, values)

    def test_calculate_gains(self):
        """Save a complete calculation once, and again only after a change."""
        store = GainStore(self.database)
        with self.assertRaisesRegex(LedgerError, "ledger_run_not_completed"):
            store.last_run()
        self.run_job()
        self.admin.execute(
            """INSERT INTO ledger.holding_accounts (name, kind, identifiers)
               VALUES ('A', 'demat', '{1}')"""
        )
        isin = "INF000000001"
        asset = self.asset("Example fund", "Mid cap", isin)
        self.admin.execute(
            """INSERT INTO ledger.asset_entries
                   (asset_id, entry_date, kind, units, amount, paid_from,
                    source_table, source_key)
               VALUES (%s, '2025-04-01', 'opening', 100, NULL, 'nothing',
                       'ledger.assets', 'x'),
                      (%s, '2026-01-07', 'sell', -30, 450, 'payment',
                       'investment_source_tracker', 'x')""",
            (asset, asset),
        )
        typed = """INSERT INTO source.investment_transactions
                       (source_reference, kind, transaction_date, isin, name,
                        account, units, price, amount, proof)
                   VALUES (%s, %s, %s, %s, 'Example', 'A', %s, %s, %s,
                           'made up')"""
        for values in (
            ("row 1", "buy", "2024-09-02", isin, "100", "10", "1000"),
            ("row 2", "sell", "2026-01-06", isin, "30", "15", "450"),
        ):
            self.admin.execute(typed, values)
        self.admin.execute(
            "INSERT INTO source.fund_prices VALUES (%s, '2026-01-06', 15, 1)",
            (isin,),
        )

        def save():
            return store.save(calculate(store.sources()), store.last_run())

        holdings = """SELECT money_put_in, money_taken_out, unknown_amounts
                      FROM analytics.v_holdings"""
        self.assertEqual(self.one(holdings), (0, 450, 1))
        first = save()
        self.assertIsNotNone(first)
        # The purchase from before the ledger explains all units of the start.
        self.assertEqual(self.one(holdings), (1000, 450, 0))
        self.assertIsNone(save())
        self.assertEqual(
            self.admin.execute("""SELECT units, cost, received, gain, sold_on
                   FROM ledger.gain_lots ORDER BY lot_no""").fetchall(),
            [
                (30, 300, 450, 150, date(2026, 1, 6)),
                (70, 700, None, None, None),
            ],
        )
        self.assertEqual(
            self.one("""SELECT a.name, d.price, d.money, d.money_proof,
                          d.date_proof, d.reason_code
                   FROM ledger.entry_details AS d
                   JOIN ledger.holding_accounts AS a USING (holding_account_id)
                """),
            ("A", 15, 450, "report", "official price", None),
        )
        # A cost was corrected. The old calculation stays.
        self.admin.execute("""UPDATE source.investment_transactions
               SET amount = 1000.01 WHERE source_reference = 'row 1'""")
        self.assertGreater(save(), first)
        self.assertEqual(
            self.admin.execute(
                """SELECT sum(cost) FROM ledger.gain_lots
                   GROUP BY calculation_id ORDER BY calculation_id"""
            ).fetchall(),
            [(1000,), (Decimal("1000.01"),)],
        )

    def test_fund_prices(self):
        """Find the days that are needed, add prices, and never change one."""
        sold, held, entered = (f"INF00000000{number}" for number in "123")
        for reference, isin, kind, units, day in (
            ("1", sold, "buy", 10, "2025-06-02"),
            ("2", sold, "sell", 10, "2025-07-01"),
            ("3", held, "buy", 10, "2025-06-02"),
            ("4", "INE000000001", "buy", 10, "2025-06-02"),
        ):
            self.admin.execute(
                """INSERT INTO source.investment_transactions
                       (source_reference, kind, transaction_date, isin, name,
                        units, price, amount, proof)
                   VALUES (%s, %s, %s, %s, 'made up', %s, 10, 100, 'test')""",
                (reference, kind, day, isin, units),
            )
        self.admin.execute(
            """INSERT INTO ledger.asset_entries
                   (asset_id, entry_date, kind, units, paid_from)
               VALUES (%s, '2025-04-01', 'opening', 5, 'nothing')""",
            (self.asset("Example fund", "Mid cap", entered),),
        )
        database = Database(LocalAurora(self.admin))
        store = PriceStore(database)
        today = date(2025, 8, 1)
        self.assertEqual(
            store.needed(today),
            [
                Period(sold, date(2025, 5, 23), date(2025, 7, 11)),
                Period(held, date(2025, 5, 23), today),
                Period(entered, date(2025, 3, 22), today),
            ],
        )
        prices = [
            Price(held, date(2025, 6, 2) + timedelta(n), Decimal("1.2345"), 7)
            for n in range(0, 50, 10)
        ]
        with database.rehearsal():
            self.assertEqual(store.save(prices), 5)
        self.assertEqual(store.save(prices), 5)
        self.assertEqual(store.save(prices), 0)
        self.assertEqual(store.needed(today)[1].start, date(2025, 7, 2))
        changed = [replace(prices[0], price=Decimal("1.2346"))]
        new = [replace(prices[0], price_date=date(2025, 6, 3))]
        with self.assertRaisesRegex(LedgerError, "stored_price_differs"):
            store.save(new + changed)
        self.assertEqual(
            self.one("""SELECT count(*), min(price), max(price)
                        FROM source.fund_prices"""),
            (5, Decimal("1.2345"), Decimal("1.2345")),
        )

    def test_many_rows_need_several_pages(self):
        self.row("bank_a", 1, "FIRST")
        self.admin.execute("""INSERT INTO source.source_tracker
                   (statement_uuid, source_row_locator, transaction_hash,
                    institution_code, statement_type, transaction_date,
                    direction, amount, currency, description, raw_fields)
               SELECT statement_uuid, 'many ' || n, transaction_hash,
                      institution_code, statement_type, transaction_date,
                      direction, n + 0.10, currency, 'MANY', '{}'
               FROM source.source_tracker, generate_series(1, 2300) AS n""")
        report = self.run_job()
        self.assertEqual(report.stages["add_rows"].added, 2301)
        self.assertEqual(
            self.one("SELECT sum(amount) FROM ledger.transactions")[0],
            Decimal("2646381.00"),
        )


if __name__ == "__main__":
    if sys.platform != "linux":
        sys.exit("Requires Linux with PostgreSQL 16 server tools")
    unittest.main(verbosity=2)
