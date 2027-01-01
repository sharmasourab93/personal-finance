"""Standalone PostgreSQL 16 checks. Run directly, outside the pytest suite.

A new private Unix socket is the only connection target. No deployment
runner, database URL, AWS credentials or existing PostgreSQL data is used.
"""

import os
import re
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from threading import Barrier

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "personal_finance"))

from book_keeper.database_writer.aurora_writer import (
    AuroraWriter,
    StatementPersistenceError,
    StatementRevisionConflict,
)
from book_keeper.database_writer.serialization import source_batches
from book_keeper.ingestion_models import StatementRevision
from book_keeper.statement_readers.models.financial_transaction import (
    FinancialTransaction,
)
from book_keeper.statement_readers.models.statement_result import (
    StatementResult,
)
from book_keeper.statement_readers.readers.zerodha_contract import (
    ZerodhaContractReader,
)
from book_keeper.statement_readers.utils.document_identity import document_key

SQL = ROOT / "personal_finance" / "data-auto-deploy" / "sql" / "source"


@contextmanager
def cluster():
    """Create a disposable cluster with TCP disabled and no inherited target."""
    if sys.platform != "linux" or os.geteuid() == 0:
        raise RuntimeError("Run as a non-root Linux user")
    import psycopg

    # This is a standalone process. Ignore service files and libpq defaults.
    for name in list(os.environ):
        if name.startswith("PG"):
            del os.environ[name]
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="identity-") as tmp:
        directory = Path(tmp)
        data = directory / "db"
        subprocess.run(
            [
                "initdb",
                "-D",
                data,
                "-A",
                "trust",
                "-U",
                "postgres",
                "--no-locale",
                "--encoding=UTF8",
            ],
            check=True,
            stdout=subprocess.DEVNULL,
        )
        if (data / "PG_VERSION").read_text().strip() != "16":
            raise RuntimeError("PostgreSQL 16 required")
        with (data / "postgresql.conf").open("a") as config:
            config.write(
                "\nlisten_addresses = ''\n"
                f"unix_socket_directories = '{tmp}'\n"
                "unix_socket_permissions = 0700\n"
                "statement_timeout = '15s'\n"
                "lock_timeout = '10s'\n"
            )
        ctl = ["pg_ctl", "-D", data, "-w", "-t", "30"]
        try:
            subprocess.run(
                [*ctl, "-l", directory / "server.log", "start"], check=True
            )

            def connect(user="bookkeeper_writer"):
                return psycopg.connect(
                    host=tmp,
                    port=5432,
                    dbname="postgres",
                    user=user,
                    autocommit=True,
                    connect_timeout=5,
                )

            yield connect
        finally:
            if (data / "postmaster.pid").exists():
                subprocess.run([*ctl, "-m", "fast", "stop"], check=True)


class LocalClient:
    """Translate only the Data API calls made by claim and save."""

    def __init__(self, connection):
        self.db = connection

    @contextmanager
    def transaction(self):
        with self.db.transaction():
            yield "local"

    def execute_statement(self, sql, *, parameters, transaction_id=None):
        if transaction_id not in (None, "local"):
            raise ValueError("Unexpected transaction")
        values = {}
        for item in parameters:
            field = item["value"]
            values[item["name"]] = (
                None if field.get("isNull") else field["stringValue"]
            )
        query = re.sub(r"(?<!:):([a-z_]+)", r"%(\1)s", sql)
        cursor = self.db.execute(query, values)
        if cursor.description:
            return {
                "records": [
                    [{"stringValue": str(v)} for v in r] for r in cursor
                ]
            }
        return {"numberOfRecordsUpdated": cursor.rowcount}


def sample(period, *, kind="broker_ledger", count=2):
    """Synthetic equal rows intentionally share their transaction hash."""
    row = FinancialTransaction(
        source_uri="fixture.pdf",
        source_type=kind,
        institution="Synthetic",
        institution_key=kind,
        transaction_date=date(2026, 1, 1),
        description=period,
        amount=Decimal("1.20"),
        signed_amount=Decimal("1.20"),
        currency="INR",
        direction="credit",
        account_identifier="fixture",
        metadata={"voucher": "initial"},
    )
    return StatementResult(
        reader_key=kind,
        institution="Synthetic",
        source_type=kind,
        source_uri=row.source_uri,
        account_identifier="fixture",
        transactions=[row] * count,
        metadata={
            "validated_empty": count == 0,
            "reported_debit_total": "0",
            "reported_credit_total": str(row.amount * count),
        },
        pdf_sha256=sha256(period.encode()).hexdigest(),
        document_key=(
            document_key(kind, "fixture", period)
            if kind == "broker_ledger"
            else None
        ),
    )


INVESTMENT_TABLES = (
    "investment_source_tracker",
    "trade_source_tracker",
    "charge_source_tracker",
    "asset_source_tracker",
    "pension_source_tracker",
    "salary_source_tracker",
)


def investments(name):
    """Read both synthetic PDFs, then give them an identity for one test."""
    from book_keeper.statement_readers.readers.cdsl_cas import CdslCasReader
    from tests.book_keeper.investment_samples import (
        cas_pages,
        investment_context,
        note_pages,
    )

    return [
        replace(
            reader.read(investment_context(pages)),
            document_key=document_key(reader.reader_key, "fixture", name),
        )
        for reader, pages in (
            (ZerodhaContractReader(), note_pages()),
            (CdslCasReader(), cas_pages()),
        )
    ]


class TypedClient(LocalClient):
    """Return booleans as the Data API does."""

    def execute_statement(self, sql, *, parameters=(), transaction_id=None):
        result = super().execute_statement(
            sql, parameters=parameters, transaction_id=transaction_id
        )
        for record in result.get("records", ()):
            for field in record:
                if field["stringValue"] in ("True", "False"):
                    field["booleanValue"] = field.pop("stringValue") == "True"
        return result


def revision(name):
    return StatementRevision("fixture", name + ".pdf", "synthetic")


class IdentityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        connect = cls.enterClassContext(cluster())
        cls.connect = staticmethod(connect)
        admin = cls.enterClassContext(connect("postgres"))
        cls.admin = admin
        admin.execute("CREATE SCHEMA source")
        admin.execute("SET search_path TO source, public")
        paths = sorted(SQL.glob("*.sql"))
        if [p.name[:4] for p in paths[:20]] != [
            f"{i:04d}" for i in range(1, 21)
        ]:
            raise RuntimeError("Expected the 0001 through 0020 snapshot")
        for path in paths:
            if path.name.startswith("0014"):
                # Seed a completed legacy document before the upgrade.
                with connect() as db:
                    writer = AuroraWriter(LocalClient(db))
                    claim = writer.claim_statement(revision("before/legacy"))
                    if not writer.save_statement(
                        claim, sample("legacy", kind="bank_account")
                    ):
                        raise RuntimeError("Legacy insert failed")
            with admin.transaction():
                admin.execute(path.read_text(encoding="utf-8"))
        for schema in ("ledger", "analytics"):
            admin.execute(f"CREATE SCHEMA {schema}")
            for path in sorted((SQL.parent / schema).glob("*.sql")):
                with admin.transaction():
                    admin.execute(path.read_text(encoding="utf-8"))
        # Checks can be deployed again after an edit, so apply them twice.
        admin.execute("CREATE SCHEMA quality")
        for path in sorted((SQL.parent / "quality").glob("*.sql")) * 2:
            with admin.transaction():
                admin.execute(path.read_text(encoding="utf-8"))

    def setUp(self):
        self.db = self.enterContext(self.connect())
        self.writer = AuroraWriter(LocalClient(self.db))

    def save(self, name, result):
        claim = self.writer.claim_statement(revision(name))
        self.assertIsNotNone(claim)
        return self.writer.save_statement(claim, result)

    def test_legacy_filename_rules_and_keyed_reuse(self):
        self.assertFalse(
            self.save("copy", sample("legacy", kind="bank_account"))
        )
        with self.assertRaises(StatementRevisionConflict):
            self.save("after/legacy", sample("new", kind="bank_account"))
        self.assertTrue(self.save("keyed/legacy", sample("week-a")))
        self.assertTrue(self.save("another/legacy", sample("week-b")))
        self.assertTrue(self.save("card", sample("card", kind="credit_card")))
        self.assertTrue(self.save("keyed/card", sample("week-c")))

    def test_replay_correction_and_summary(self):
        original = sample("replay")
        self.assertTrue(self.save("original", original))
        self.assertIsNone(self.writer.claim_statement(revision("original")))
        moved = replace(original, pdf_sha256="a" * 64)
        self.assertFalse(self.save("renamed", moved))
        first, second = moved.transactions
        changed = replace(first, metadata={"voucher": "changed"})
        with self.assertRaises(StatementRevisionConflict):
            self.save(
                "correction", replace(moved, transactions=[changed, second])
            )
        with self.assertRaises(StatementRevisionConflict):
            self.save(
                "total",
                replace(moved, metadata={"reported_credit_total": "1"}),
            )
        row = self.admin.execute(
            """SELECT transaction_count, reconciliation_status, total_credits
               FROM source.v_statement_summary JOIN source.bookkeeper_tracker
               USING (statement_uuid)
               WHERE document_key = %s AND bookkeeper_tracker.status = 'COMPLETED'""",
            (original.document_key,),
        ).fetchall()
        self.assertEqual(row, [(2, "MATCHED", Decimal("2.40"))])
        linked = self.admin.execute(
            """SELECT copy.duplicate_of = orig.statement_uuid
               FROM source.bookkeeper_tracker copy, source.bookkeeper_tracker orig
               WHERE copy.s3_key = 'renamed.pdf' AND orig.s3_key = 'original.pdf'"""
        ).fetchone()
        self.assertEqual(linked, (True,))

    def test_coin_html_to_postgres(self):
        import json
        from datetime import datetime
        from types import SimpleNamespace
        from unittest.mock import Mock

        from book_keeper.book_keeper import BookKeeper
        from book_keeper.investments.coin import CoinReader
        from email_reader.core.models import EmailBodyPart, EmailContent
        from email_reader.core.routing import email_json_destination
        from email_reader.file_processor.coin import export_table

        head = [
            "Fund",
            "Settl. type*",
            "Units",
            "Nav",
            "Amount",
            "Exit Load",
            "STT",
        ]
        values = [
            "synthetic",
            "synthetic",
            "1.015",
            "2.005",
            "Rs. 2.00",
            "Rs. 0",
            "Rs. 0.01",
        ]
        html = (
            "<p>Your mutual fund redemption has been processed "
            "successfully.</p><table><tr>"
            + "".join(f"<th>{c}</th>" for c in head)
            + "</tr><tr>"
        )
        html += "".join(f"<td>{c}</td>" for c in values) + "</tr></table>"
        content = EmailContent(
            "test" + chr(64) + "mailer.zerodha.com",
            "",
            "Coin by Zerodha - Redemption report - 01-01-2026",
            "",
            (EmailBodyPart("text/html", html),),
        )
        received = "2026-01-03T02:00:00+05:30"
        dest = email_json_destination(
            "fixture",
            "test/statements",
            {"connection_id": "test", "message_id": "example"},
            datetime.fromisoformat(received),
            investment=True,
        )
        data = dict(
            export_table(content),
            message_key=dest["key"].split("/")[-1][:-5],
            received_at=received,
            processed_at=received,
        )
        store = Mock()
        store.read.return_value = SimpleNamespace(
            content=json.dumps(data).encode()
        )
        keeper = BookKeeper(
            self.writer,
            Mock(),
            coin_reader=CoinReader(
                "fixture", "test/statements/investments/", store
            ),
        )
        rev = StatementRevision(**dest, version_id="fixture")
        self.assertTrue(keeper.process_coin(rev))
        self.assertFalse(keeper.process_coin(rev))
        self.assertFalse(keeper.process_coin(replace(rev, version_id="copy")))
        rows = self.admin.execute("""
            SELECT units,nav,exit_load,stt,transaction_date,raw_cells
            FROM source.investment_source_tracker
            WHERE report_type='redemption' AND stt IS NOT NULL""").fetchall()
        self.assertEqual(
            rows,
            [
                (
                    Decimal("1.015"),
                    Decimal("2.005"),
                    Decimal(0),
                    Decimal(".01"),
                    None,
                    values,
                )
            ],
        )
        self.assertEqual(
            self.admin.execute(
                """SELECT count(*) FROM source.v_statement_summary
            WHERE statement_type='coin_redemption'"""
            ).fetchone(),
            (0,),
        )

    def test_current_redemption_needs_all_or_no_settlement_fields(self):
        from datetime import datetime, timezone

        from psycopg.errors import CheckViolation

        from book_keeper.investments.order import FundOrder

        order = FundOrder(
            "redemption",
            datetime(2026, 1, 3, tzinfo=timezone.utc),
            "synthetic",
            Decimal("9.5"),
            Decimal("10.5"),
            Decimal("99.75"),
            ("synthetic", "synthetic"),
        )
        for name, changed in (
            ("partial", replace(order, stt=Decimal(0))),
            ("current", order),
        ):
            claim = self.writer.claim_statement(
                revision(f"redemption-{name}"), "INVESTMENT_EMAIL"
            )
            result = StatementResult(
                "coin_report_v1",
                "Coin",
                "coin_redemption",
                "fixture",
                None,
                [],
                orders=(changed,),
                document_key=document_key("coin_report_v1", "message", name),
            )
            if name == "partial":
                with self.assertRaises(CheckViolation):
                    self.writer.save_statement(claim, result)
                self.assert_rolled_back(claim)
            else:
                self.assertTrue(self.writer.save_statement(claim, result))

    def test_coin_atomic_save(self):
        from datetime import datetime, timezone

        from psycopg.errors import CheckViolation

        from book_keeper.investments.order import FundOrder

        order = FundOrder(
            "allotment",
            datetime(2026, 1, 3, tzinfo=timezone.utc),
            "synthetic",
            Decimal("1.000000001"),
            Decimal("2.123400"),
            Decimal("2.10"),
            ("synthetic", "synthetic"),
            stamp_duty=Decimal("0"),
        )
        claim = self.writer.claim_statement(
            revision("order"), "INVESTMENT_EMAIL"
        )
        result = StatementResult(
            "coin_report_v1",
            "Coin",
            "coin_allotment",
            "fixture",
            None,
            [],
            document_key=document_key("coin_report_v1", "message", "test"),
            orders=(order,) * 101,
        )
        invalid = replace(
            result,
            orders=(order,) * 100 + (replace(order, units=Decimal("-1")),),
        )
        with self.assertRaises(CheckViolation):
            self.writer.save_statement(claim, invalid)
        self.assert_rolled_back(claim)
        query = """SELECT count(*),count(transaction_date),min(units),min(nav)
                 FROM source.investment_source_tracker WHERE statement_uuid=%s"""
        self.assertEqual(
            self.admin.execute(query, (claim.statement_uuid,)).fetchone()[0], 0
        )
        self.assertTrue(self.writer.save_statement(claim, result))
        self.assertEqual(
            self.admin.execute(query, (claim.statement_uuid,)).fetchone(),
            (101, 0, order.units, order.nav),
        )
        duplicate = self.writer.claim_statement(
            revision("order-copy"), "INVESTMENT_EMAIL"
        )
        self.assertFalse(self.writer.save_statement(duplicate, result))
        correction = self.writer.claim_statement(
            revision("order-correction"), "INVESTMENT_EMAIL"
        )
        with self.assertRaises(StatementRevisionConflict):
            self.writer.save_statement(
                correction,
                replace(
                    result,
                    orders=(replace(order, nav=Decimal("3")),)
                    + (order,) * 100,
                ),
            )

    def test_coverage_and_continuity(self):
        from datetime import timedelta
        from types import SimpleNamespace

        from book_keeper.investments.funds import FundsLedgerBuilder

        context = SimpleNamespace(
            statement_input=SimpleNamespace(source_uri="example")
        )
        for i, opening in [(0, "1"), (1, "1"), (2, "2"), (4, "2")]:
            start = date(2026, 2, 2) + timedelta(weeks=i)
            builder = FundsLedgerBuilder(
                context,
                "example",
                "example",
                "test",
                (start, start + timedelta(days=5)),
            )
            builder.opening(Decimal(opening))
            result = builder.finish(Decimal(opening))
            self.assertTrue(self.save(f"continuity-{i}", result))
        # The older layout rounds the balance after an exact amount.
        start = date(2026, 2, 2) + timedelta(weeks=5)
        builder = FundsLedgerBuilder(
            context,
            "example",
            "example",
            "test",
            (start, start + timedelta(days=5)),
        )
        builder.opening(Decimal("1.996"))
        amount = Decimal("0.004")
        builder.add(start, "Test", Decimal(0), amount, Decimal(2), 1, "V1")
        result = builder.finish(Decimal(2))
        del result.metadata["opening_balance"]
        self.assertTrue(self.save("continuity-rounded", result))
        note, cas = investments("coverage")
        odd = replace(
            note,
            metadata=note.metadata | {"reported_check": "ROUNDING_DIFFERENCE"},
        )
        # A March statement starts in April of the previous year.
        later = replace(
            cas,
            document_key=document_key("cdsl_cas", "fixture", "november"),
            metadata=cas.metadata
            | {"statement_period": ["2025-12-01", "2026-11-30"]},
        )
        for name, result in (("note", odd), ("cas", cas), ("later", later)):
            self.assertTrue(self.save(f"coverage-{name}", result))
            self.assertFalse(self.save(f"coverage-copy-{name}", result))
        review = SQL.parent.parent / "review"
        with self.admin.transaction():
            self.admin.execute("SET TRANSACTION READ ONLY")
            checks = self.admin.execute(
                (review / "funds_continuity.sql").read_text()
            ).fetchall()
            self.assertEqual(
                [r[2] for r in checks if r[0] is not None],
                [
                    "FIRST",
                    "MATCHED",
                    "BALANCE_BREAK",
                    "GAP",
                    "ROUNDING_DIFFERENCE",
                ],
            )
            cursor = self.admin.execute(
                (review / "investment_coverage.sql").read_text()
            )
            result_sets = [cursor.fetchall()]
            while cursor.nextset():
                result_sets.append(cursor.fetchall())
            self.assertEqual(len(result_sets), 6)
            self.assertEqual(result_sets[2], [(date(2026, 2, 23), 1)])
            exceptions = {r[:2]: r[2] for r in result_sets[4]}
            self.assertIn(("broker_ledger", "NOT_CHECKED"), exceptions)
            self.assertEqual(
                exceptions["contract_note", "ROUNDING_DIFFERENCE"], 1
            )
            self.assertNotIn(("cas", "MATCHED"), exceptions)
            outcomes = {r[:2]: r[2] for r in result_sets[0]}
            for family in ("contract_note", "cas"):
                # Other tests save these too, and one row here is a copy.
                self.assertGreaterEqual(outcomes[family, "COMPLETED"], 1)
                self.assertGreaterEqual(outcomes[family, "DUPLICATE"], 1)
            months = {r[:3] for r in result_sets[1]}
            for family, basis in (
                ("contract_note", "trade"),
                ("contract_note_charges", "trade"),
                ("cas_holding", "as_of"),
                ("cas_movement", "movement"),
                ("cas_fund_holding", "as_of"),
            ):
                self.assertIn((family, basis, date(2026, 9, 1)), months)
            # October was never saved, between September and November.
            self.assertEqual(result_sets[5], [(date(2026, 10, 1),)])

    def test_zerodha_weeks_without_printed_openings(self):
        from book_keeper.statement_readers.readers.zerodha_funds import (
            ZerodhaFundsReader,
        )
        from tests.book_keeper.samples import funds_context, funds_row

        reader = ZerodhaFundsReader()
        first = reader.read(funds_context())
        self.assertTrue(self.save("first-week", first))
        pending = funds_row(day="2026-09-17", balance="NA")
        cash = [funds_row(day="2026-09-17")]

        def active(rows):
            context = funds_context(
                cash, rows, start="2026-09-14", end="2026-09-19"
            )
            return reader.read(context)

        second = active([pending])
        self.assertTrue(self.save("next-week", second))
        self.assertFalse(self.save("renamed-week", second))
        with self.assertRaises(StatementRevisionConflict):
            self.save("corrected-week", active([pending, pending]))
        self.assertEqual(
            self.admin.execute(
                """SELECT count(*), min(running_balance)
                   FROM source.source_tracker JOIN source.bookkeeper_tracker
                   USING(statement_uuid) WHERE document_key=%s""",
                (second.document_key,),
            ).fetchone(),
            (1, Decimal("90.00")),
        )
        quiet = funds_context(start="2026-09-21", end="2026-09-26")
        self.assertTrue(self.save("quiet-week", reader.read(quiet)))
        credit = funds_row(
            day="2026-10-01", debit="0.00", credit="5.00", balance="105.00"
        )
        last = funds_context([credit], start="2026-09-28", end="2026-10-03")
        self.assertTrue(self.save("last-week", reader.read(last)))
        sql = SQL.parent.parent / "review" / "funds_continuity.sql"
        checks = self.admin.execute(sql.read_text()).fetchall()
        self.assertEqual(
            [r[2] for r in checks if r[0] and r[0] >= date(2026, 9, 7)],
            ["FIRST", "MATCHED", "BALANCE_BREAK", "MATCHED"],
        )

    def rows(self, table, result):
        """Count the rows of a document's one completed statement."""
        return self.admin.execute(
            f"""SELECT count(*) FROM source.{table}
                JOIN source.bookkeeper_tracker USING (statement_uuid)
                WHERE document_key = %s AND status = 'COMPLETED'""",
            (result.document_key,),
        ).fetchone()[0]

    def test_contract_note_round_trip_and_correction(self):
        from tests.book_keeper.investment_samples import (
            change,
            investment_context,
            note_pages,
        )

        reader = ZerodhaContractReader()
        note = reader.read(investment_context(note_pages()))
        self.assertTrue(self.save("note", note))
        # A redelivery after the commit finds nothing left to claim.
        self.assertIsNone(self.writer.claim_statement(revision("note")))
        self.assertFalse(
            self.save("note-renamed", replace(note, pdf_sha256="c" * 64))
        )
        fewer = tuple(
            (
                replace(t, quantity=Decimal(1), net_value=Decimal(-100))
                if i == 0
                else t
            )
            for i, t in enumerate(note.trades)
        )
        charge = replace(note.charges[0], amount=Decimal("-9"))
        for name, changed in {
            "quantity": replace(note, trades=fewer),
            "charge": replace(note, charges=(charge, *note.charges[1:])),
        }.items():
            with self.assertRaises(StatementRevisionConflict):
                self.save(f"note-{name}", changed)
        stored = self.admin.execute(
            """SELECT source_row_locator, side, quantity, rate, net_value,
                      order_time::text, raw_cells->>7
               FROM source.trade_source_tracker
               JOIN source.bookkeeper_tracker USING (statement_uuid)
               WHERE document_key = %s ORDER BY source_row_locator""",
            (note.document_key,),
        ).fetchall()
        self.assertEqual(
            stored,
            [
                (str(i), t.side, t.quantity, t.rate, t.net_value)
                + (t.order_time, t.raw_cells[7])
                for i, t in enumerate(note.trades, 1)
            ],
        )
        self.assertEqual(self.rows("charge_source_tracker", note), 8)
        # Another note with the same contents is another document.
        pages = change(note_pages(), "TEST/1", "TEST/2")
        pages = change(pages, "TEST/1", "TEST/2")
        other = reader.read(investment_context(pages))
        self.assertTrue(self.save("note-other", other))

    def test_contract_notes_of_2024(self):
        """A derivative has a contract and neither an ISIN nor a settlement."""
        from psycopg.errors import CheckViolation

        from tests.book_keeper.investment_samples import (
            early_2024_note_pages,
            investment_context,
            late_2024_note_pages,
        )

        reader = ZerodhaContractReader()
        for name, pages in (
            ("early", early_2024_note_pages()),
            ("late", late_2024_note_pages()),
        ):
            note = replace(
                reader.read(investment_context(pages)),
                document_key=document_key("note", "fixture", name),
            )
            self.assertTrue(self.save(f"2024-{name}", note))
            stored = self.admin.execute(
                """SELECT isin, contract, settlement_date, brokerage, net_value
                   FROM source.trade_source_tracker
                   JOIN source.bookkeeper_tracker USING (statement_uuid)
                   WHERE document_key = %s
                   ORDER BY source_row_locator::int""",
                (note.document_key,),
            ).fetchall()
            self.assertEqual(
                stored,
                [
                    (t.isin, t.contract, t.settlement_date, None, t.net_value)
                    for t in note.trades
                ],
            )
            self.assertEqual(self.rows("charge_source_tracker", note), 10)
        security, option = note.trades[0], note.trades[-1]
        day = security.settlement_date
        for i, broken in enumerate(
            (
                replace(security, isin=None),
                replace(security, contract=option.contract),
                replace(security, settlement_date=None),
                replace(option, contract=None),
                replace(option, settlement_date=day),
                replace(option, contract="unknown"),
                replace(option, brokerage=Decimal(1)),
            )
        ):
            claim = self.writer.claim_statement(revision(f"2024-bad-{i}"))
            changed = replace(note, trades=(broken,), document_key=f"{i}" * 64)
            with self.assertRaises(CheckViolation):
                self.writer.save_statement(claim, changed)
            self.assert_rolled_back(claim)

    def test_older_cas_round_trip(self):
        """Pledges and fund transactions pass, and altered ones do not."""
        from psycopg.errors import CheckViolation

        from book_keeper.statement_readers.readers.cdsl_cas import (
            CdslCasReader,
        )
        from tests.book_keeper.investment_samples import (
            investment_context,
            older_cas_pages,
        )

        read = CdslCasReader().read(investment_context(older_cas_pages()))
        cas = replace(
            read, document_key=document_key("cdsl_cas", "fixture", "older")
        )
        rows = {row.kind: row for row in cas.assets}
        self.assertEqual(len(rows), 5)
        cases = (
            ("pledge", {"closing": rows["pledge"].opening + 1}),
            ("pledge", {"price": Decimal(1)}),
            ("fund_movement", {"closing": Decimal(9)}),
            ("fund_movement", {"valuation": None}),
            ("fund_movement", {"units": Decimal(1)}),
        )
        for number, (kind, change) in enumerate(cases):
            claim = self.writer.claim_statement(
                revision(f"older-refused-{number}")
            )
            broken = replace(cas, assets=(replace(rows[kind], **change),))
            with self.assertRaises(CheckViolation):
                self.writer.save_statement(claim, broken)
            self.assert_rolled_back(claim)
        self.assertTrue(self.save("older", cas))
        self.assertFalse(self.save("older-copy", cas))
        self.assertEqual(
            self.rows("asset_source_tracker", cas), len(cas.assets)
        )

    def test_cas_round_trip_and_correction(self):
        from book_keeper.statement_readers.readers.cdsl_cas import (
            CdslCasReader,
        )
        from tests.book_keeper.investment_samples import (
            cas_pages,
            investment_context,
        )

        cas = CdslCasReader().read(
            investment_context(cas_pages(commission=True))
        )
        self.assertTrue(self.save("cas", cas))
        self.assertFalse(
            self.save("cas-renamed", replace(cas, pdf_sha256="d" * 64))
        )
        changed = replace(cas.assets[-1], units=Decimal("4.001"))
        with self.assertRaises(StatementRevisionConflict):
            self.save(
                "cas-changed", replace(cas, assets=(*cas.assets[:-1], changed))
            )
        fields = [
            "kind",
            "account",
            "isin",
            "security",
            "as_of",
            "units",
            "price",
            "valuation",
            "opening",
            "credit",
            "debit",
            "closing",
            "reason",
        ]
        stored = self.admin.execute(
            f"""SELECT {", ".join(fields)}
                FROM source.asset_source_tracker
                JOIN source.bookkeeper_tracker USING (statement_uuid)
                WHERE document_key = %s
                ORDER BY source_row_locator::integer""",
            (cas.document_key,),
        ).fetchall()
        self.assertEqual(
            stored,
            [tuple(getattr(row, f) for f in fields) for row in cas.assets],
        )

    def pension(self, account, annual=False, **options):
        """Read an invented statement under an account of its own."""
        from book_keeper.statement_readers.readers.nps_statement import (
            NpsStatementReader,
        )
        from tests.book_keeper.investment_samples import investment_context
        from tests.book_keeper.pension_samples import (
            ACCOUNT,
            alter,
        )
        from tests.book_keeper.pension_samples import annual as yearly
        from tests.book_keeper.pension_samples import pension_pages

        pages = pension_pages(**options)
        pages = alter(pages, ACCOUNT, account, every=True)
        return NpsStatementReader().read(
            investment_context(yearly(pages) if annual else pages)
        )

    def test_pension_round_trip_and_correction(self):
        result = self.pension("111111111111")
        self.assertTrue(self.save("pension", result))
        self.assertFalse(
            self.save("pension-copy", replace(result, pdf_sha256="e" * 64))
        )
        first = replace(result.pensions[0], description="Corrected")
        with self.assertRaises(StatementRevisionConflict):
            self.save(
                "pension-changed",
                replace(result, pensions=(first, *result.pensions[1:])),
            )
        fields = [
            "kind",
            "frequency",
            "tier",
            "scheme",
            "scheme_name",
            "as_of",
            "description",
            "employee_amount",
            "employer_amount",
            "amount",
            "nav",
            "units",
            "raw_cells",
        ]
        stored = self.admin.execute(
            f"""SELECT {", ".join(fields)}
                FROM source.pension_source_tracker
                JOIN source.bookkeeper_tracker USING (statement_uuid)
                WHERE document_key = %s
                ORDER BY source_row_locator::integer""",
            (result.document_key,),
        ).fetchall()
        self.assertEqual(
            [(*row[:-1], tuple(row[-1])) for row in stored],
            [tuple(getattr(r, f) for f in fields) for r in result.pensions],
        )
        self.assertEqual(str(stored[1][-2]), "50.0000")

    def test_pension_constraints(self):
        from psycopg.errors import CheckViolation, NotNullViolation

        result = self.pension("222222222222")
        rows = {row.kind: row for row in reversed(result.pensions)}
        cases = (
            ("receipt", {"amount": Decimal(1)}),
            ("receipt", {"employer_amount": None}),
            ("receipt", {"scheme": "E"}),
            ("receipt", {"units": Decimal(1)}),
            ("allotment", {"units": Decimal(-1)}),
            ("allotment", {"nav": None}),
            ("allotment", {"nav": Decimal(0)}),
            ("allotment", {"description": None}),
            ("allotment", {"scheme": "X"}),
            ("allotment", {"employee_amount": Decimal(1)}),
            ("charge", {"units": Decimal(1)}),
            ("charge", {"amount": Decimal(1)}),
            ("holding", {"description": "text"}),
            ("holding", {"tier": 3}),
            ("holding", {"frequency": "weekly"}),
            ("holding", {"frequency": None}),
            ("holding", {"kind": "withdrawal"}),
            ("holding", {"amount": Decimal("NaN")}),
        )
        for number, (kind, change) in enumerate(cases):
            claim = self.writer.claim_statement(revision(f"pension-{number}"))
            broken = replace(result, pensions=(replace(rows[kind], **change),))
            with self.subTest(kind=kind, change=change):
                with self.assertRaises((CheckViolation, NotNullViolation)):
                    self.writer.save_statement(claim, broken)
                self.assert_rolled_back(claim)

    def test_pension_movements_are_counted_once(self):
        """Use the annual rows only where a tier has no monthly statement."""

        def movements(result):
            return self.admin.execute(
                """SELECT frequency, tier, count(*), sum(units)
                   FROM source.v_pension_movements WHERE account_group = %s
                   GROUP BY 1, 2 ORDER BY 2""",
                (result.metadata["account_group"],),
            ).fetchall()

        # The month has no second tier, so the annual statement fills it. The
        # invented rows are all in January, which is the month in both.
        month = self.pension("333333333333", second=False)
        year = self.pension("333333333333", annual=True)
        first, second = (1, 5, Decimal("59.7600")), (2, 2, Decimal("25.0000"))
        self.assertTrue(self.save("year/1_Mar2026", year))
        self.assertEqual(
            movements(year), [("annual", *first), ("annual", *second)]
        )
        self.assertTrue(self.save("month/1_Jan2026", month))
        self.assertEqual(
            movements(year), [("monthly", *first), ("annual", *second)]
        )
        # Both statements stay stored in full.
        self.assertEqual(self.rows("pension_source_tracker", year), 10)
        self.assertEqual(self.rows("pension_source_tracker", month), 7)

        # Another account keeps its own annual rows.
        other = self.pension("444444444444", annual=True)
        self.assertTrue(self.save("other/1_Mar2026", other))
        self.assertEqual(
            movements(other), [("annual", *first), ("annual", *second)]
        )

        # The writer can add rows, but cannot read them.
        from psycopg.errors import InsufficientPrivilege

        for table in ("pension_source_tracker", "v_pension_movements"):
            with self.assertRaises(InsufficientPrivilege):
                self.db.execute(f"SELECT amount FROM source.{table}")

    def test_pension_review_queries(self):
        """The annual statement must confirm the rows of its months."""
        path = SQL.parents[1] / "review" / "pension_coverage.sql"
        queries = path.read_text(encoding="utf-8").split(";")[:-1]

        def review():
            return [self.admin.execute(q).fetchall() for q in queries]

        # Other tests can leave a month that its annual statement extends.
        before = review()[4]
        month = self.pension("555555555555")
        year = self.pension("555555555555", annual=True)
        self.assertTrue(self.save("review-month", month))
        self.assertTrue(self.save("review-year", year))
        families, kinds, _, breaks, differences = review()
        self.assertIn("pension_statement", {row[0] for row in families})
        self.assertEqual({row[0] for row in kinds}, {"monthly", "annual"})
        self.assertEqual((breaks, differences), ([], before))

        # The annual statement leaves out one charge.
        month = self.pension("777777777777")
        year = self.pension("777777777777", annual=True)
        charge = next(r for r in year.pensions if r.kind == "charge")
        rest = tuple(r for r in year.pensions if r is not charge)
        self.assertTrue(self.save("short-month", month))
        self.assertTrue(self.save("short-year", replace(year, pensions=rest)))
        self.assertCountEqual(
            review()[4],
            [*before, (date(2026, 1, 1), 1, "charge", "monthly", 1)],
        )

    def test_bank_and_card_coverage(self):
        """List each gap once, and never print an account number."""
        path = SQL.parents[1] / "review" / "bank_card_coverage.sql"
        queries = path.read_text(encoding="utf-8").split(";")[:-1]

        def save(name, kind, account, first, last, period=True):
            base = sample(name, kind=kind)
            rows = [
                replace(
                    base.transactions[0],
                    institution_key="coverage_" + kind,
                    account_identifier=account,
                    transaction_date=day,
                )
                for day in (first, last)
            ]
            metadata = dict(base.metadata)
            if period:
                metadata["statement_period"] = [
                    first.isoformat(),
                    last.isoformat(),
                ]
            if account is None:
                rows, metadata["validated_empty"] = [], True
            result = replace(
                base,
                reader_key="coverage_" + kind,
                transactions=rows,
                metadata=metadata,
            )
            self.assertTrue(self.save("coverage-" + name, result))

        day = date
        # The same account is masked in two ways. February is missing.
        save(
            "b1", "bank_account", "XX991234", day(2025, 1, 1), day(2025, 1, 31)
        )
        save("b2", "bank_account", "**1234", day(2025, 3, 1), day(2025, 3, 31))
        save(
            "b3", "bank_account", "XX991234", day(2025, 4, 1), day(2025, 4, 30)
        )
        # A second account must not hide the gap of the first.
        save(
            "b4", "bank_account", "XX995678", day(2025, 2, 1), day(2025, 2, 28)
        )
        save("b5", "bank_account", None, day(2025, 5, 1), day(2025, 5, 31))
        # Without a printed period, only a long gap is listed.
        for name, first, last in (
            ("c1", day(2025, 1, 5), day(2025, 1, 28)),
            ("c2", day(2025, 2, 10), day(2025, 2, 25)),
            ("c3", day(2025, 4, 6), day(2025, 4, 20)),
        ):
            save(name, "credit_card", "4000XX4321", first, last, False)

        results = [
            [
                row
                for row in self.admin.execute(query).fetchall()
                if any(str(cell).startswith("coverage_") for cell in row)
            ]
            for query in queries
        ]
        bank, card = "coverage_bank_account", "coverage_credit_card"
        self.assertEqual(
            results[0],
            [
                ("other", bank, "COMPLETED", None, 5),
                ("other", card, "COMPLETED", None, 3),
            ],
        )
        self.assertEqual(
            [row[:6] for row in results[1]],
            [
                (bank, 1, 3, 0, day(2025, 1, 1), day(2025, 4, 30)),
                (bank, 2, 1, 0, day(2025, 2, 1), day(2025, 2, 28)),
                (card, 1, 3, 3, day(2025, 1, 5), day(2025, 4, 20)),
            ],
        )
        self.assertEqual(
            results[2],
            [
                (bank, 1, day(2025, 2, 1), day(2025, 2, 28), 28, "missing"),
                (
                    card,
                    1,
                    day(2025, 2, 26),
                    day(2025, 4, 5),
                    39,
                    "missing or not used",
                ),
            ],
        )
        self.assertEqual(
            results[3], [(bank, day(2025, 5, 1), day(2025, 5, 31), 1)]
        )

    def balance(
        self, name, kind, account, days, amounts, printed=True, reader=None
    ):
        """Save one statement. Each amount is (day, signed change, text).

        A fourth value names another card for that row only.
        ``printed`` is the opening and closing balance, or None if the reader
        does not store them.
        """
        first, last, opening, closing = days
        base = sample("quality-" + name, kind=kind)
        reader = reader or "quality_" + kind
        # A bank credit adds to the balance. A card credit lowers the debt.
        rises = "credit" if kind == "bank_account" else "debit"
        falls = "debit" if kind == "bank_account" else "credit"
        rows = [
            replace(
                base.transactions[0],
                institution_key=reader,
                account_identifier=other[0] if other else account,
                transaction_date=day,
                amount=abs(Decimal(change)),
                signed_amount=Decimal(change),
                direction=rises if Decimal(change) > 0 else falls,
                description=text,
            )
            for day, change, text, *other in amounts
        ]
        balances = {"opening_balance": opening, "closing_balance": closing}
        metadata = {}
        if printed:
            # Bank readers store balances at the top, card readers in a summary.
            metadata = (
                balances if kind == "bank_account" else {"summary": balances}
            )
        if kind == "bank_account":
            metadata["statement_period"] = [
                first.isoformat(),
                last.isoformat(),
            ]
        result = replace(
            base,
            reader_key=reader,
            transactions=rows,
            metadata=metadata,
        )
        self.assertTrue(self.save("quality-" + name, result))

    def findings(self, check, source):
        return self.admin.execute(
            """SELECT finding_date, result FROM quality.v_findings
               WHERE check_name = %s AND source = %s
               ORDER BY finding_date, item""",
            (check, source),
        ).fetchall()

    def test_source_checks(self):
        """Each planted mistake is found, and nothing else is."""
        day = date
        bank, card = "quality_bank_account", "quality_credit_card"
        pay = "BPPY CC PAYMENT"
        # Account 1234: July is missing, and October starts wrongly.
        for name, first, last, opening, closing, rows in (
            (
                "b1",
                day(2025, 4, 1),
                day(2025, 6, 30),
                "1000",
                "900",
                [(day(2025, 4, 5), "-100.00", "groceries")],
            ),
            (
                "b2",
                day(2025, 8, 1),
                day(2025, 9, 30),
                "900",
                "59777.25",
                [
                    (day(2025, 8, 12), "-1123.00", "card bill"),
                    (day(2025, 8, 30), "60000.25", "salary"),
                ],
            ),
            (
                "b3",
                day(2025, 10, 1),
                day(2026, 3, 31),
                "59000",
                "58990",
                [(day(2025, 10, 2), "-10", "tea")],
            ),
        ):
            self.balance(
                name,
                "bank_account",
                "XX991234",
                (first, last, opening, closing),
                rows,
            )
        # A second account is fine, except that a stored row was lost.
        self.balance(
            "b4",
            "bank_account",
            "XX995678",
            (day(2025, 4, 1), day(2026, 3, 31), "5", "15"),
            [(day(2025, 5, 1), "9", "interest")],
        )
        # The card has no period. Its closing balance is in whole rupees, and
        # nobody used it from September to December.
        for name, opening, closing, rounding, rows in (
            (
                "c1",
                "0",
                "1123",
                "0.40",
                [(day(2025, 7, 20), "1122.60", "shop")],
            ),
            (
                "c2",
                "1123",
                "50",
                "0",
                [
                    (day(2025, 8, 13), "-1123.00", pay),
                    (day(2025, 8, 14), "50.00", "shop"),
                ],
            ),
            (
                "c3",
                "50",
                "5043",
                "0",
                [
                    # Paid twice, but no bank row shows either payment.
                    (day(2026, 1, 3), "-7.00", pay),
                    (day(2026, 1, 9), "5000.00", "shop"),
                ],
            ),
            (
                "c4",
                "5043",
                "5020",
                "0",
                [
                    (day(2026, 4, 2), "-11.00", pay),
                    (day(2026, 4, 3), "-12.00", "SHOP REFUND UPI"),
                ],
            ),
        ):
            self.balance(
                name,
                "credit_card",
                "4000XX4321",
                (None, None, opening, closing),
                rows,
            )
            self.admin.execute(
                """UPDATE source.bookkeeper_tracker SET statement_metadata =
                       jsonb_set(statement_metadata,
                           '{summary,due_rounding_adjustment}', to_jsonb(%s::text))
                   WHERE s3_key = %s""",
                (rounding, f"quality-{name}.pdf"),
            )
        self.assertTrue(
            self.save(
                "p/salary/quality", self.salary("8888888", month="August 2025")
            )
        )

        ok, look = "OK", "LOOK"
        self.assertEqual(
            self.findings("balance continues", bank),
            [
                (day(2025, 4, 1), "INFO"),
                (day(2025, 4, 1), "INFO"),
                (day(2025, 8, 1), ok),
                (day(2025, 10, 1), look),
            ],
        )
        self.assertEqual(
            [r for _, r in self.findings("balance continues", card)],
            ["INFO", ok, ok, ok],
        )
        self.assertEqual(
            sorted(r for _, r in self.findings("rows add up", bank)),
            [look, ok, ok, ok],
        )
        self.assertEqual(
            {r for _, r in self.findings("rows add up", card)}, {ok}
        )
        self.assertEqual(
            [f for f in self.findings("no month missing", bank) if f[1] != ok],
            [(day(2025, 8, 1), look)],
        )
        # The card starts late. Its quiet months are explained by the balance.
        self.assertEqual(
            [r for _, r in self.findings("no month missing", card)],
            [look, ok, ok, ok],
        )
        self.assertEqual(
            self.findings("card payment left the bank", card),
            [
                (day(2025, 8, 13), ok),
                (day(2026, 1, 3), look),
                (day(2026, 4, 2), "WAITING"),
            ],
        )
        self.assertEqual(
            self.findings("other card credits", card),
            [(day(2026, 4, 3), "INFO")],
        )
        self.assertIn(
            (day(2025, 8, 1), ok),
            self.findings("salary reached the bank", "salary slip"),
        )

        # The limit rises in 2026, so only the earlier statements use the old one.
        limit = "card within its limit"
        self.assertEqual(
            {r for _, r in self.findings(limit, card)}, {"NOT CHECKED"}
        )
        self.admin.execute("""INSERT INTO quality.card_limits VALUES
                   ('quality_credit_card', '4321', '2025-01-01', 1000),
                   ('quality_credit_card', '4321', '2026-01-01', 5030)""")
        self.assertEqual(
            [r for _, r in self.findings(limit, card)], [look, ok, look, ok]
        )
        # A limit that the statement prints comes before the typed one.
        self.admin.execute(
            """UPDATE source.bookkeeper_tracker SET statement_metadata =
                   statement_metadata || '{"credit_limit": "1000000.00"}'
               WHERE institution_code = %s""",
            (card,),
        )
        self.assertEqual(
            [r for _, r in self.findings(limit, card)], [ok, ok, ok, ok]
        )
        self.admin.execute(
            """UPDATE source.bookkeeper_tracker SET statement_metadata =
                   statement_metadata - 'credit_limit'
               WHERE institution_code = %s""",
            (card,),
        )

        # An explained finding stops the alert.
        summary = """SELECT account, status, look, accepted, look_at
            FROM quality.v_source_checks
            WHERE check_name = 'balance continues' AND source = %s
            ORDER BY account"""
        rows = self.admin.execute(summary, (bank,)).fetchall()
        self.assertEqual(
            sorted(rows, key=lambda row: row[1]),
            [
                (
                    rows[0][0] if rows[0][1] == "INFO" else rows[1][0],
                    "INFO",
                    0,
                    0,
                    None,
                ),
                (
                    rows[0][0] if rows[0][1] == look else rows[1][0],
                    look,
                    1,
                    0,
                    "2025-10-01",
                ),
            ],
        )
        self.admin.execute("""INSERT INTO quality.accepted_findings
                   (check_name, item, reason)
               SELECT check_name, item, 'example' FROM quality.v_findings
               WHERE check_name = 'balance continues'
                 AND source = 'quality_bank_account' AND result = 'LOOK'""")
        rows = self.admin.execute(summary, (bank,)).fetchall()
        self.assertEqual(
            {row[1:4] for row in rows}, {("INFO", 0, 0), (ok, 0, 1)}
        )

    def test_source_checks_know_own_transfers_and_shared_payments(self):
        """Accept only what the bank rows explain. Keep every other warning."""
        first, last = date(2025, 4, 1), date(2026, 3, 31)
        june, november = date(2025, 6, 30), date(2025, 11, 12)
        december, january = date(2025, 12, 31), date(2026, 1, 20)
        later = date(2025, 11, 26)
        net, pay = "60000.25", "BPPY CC PAYMENT"
        banks = {
            # June moves on twice on one day. December arrives twice.
            "first_bank": [
                (june, net, "salary"),
                (june, "-" + net, "own transfer"),
                (november, "-78.00", "two card bills"),
                (december, net, "salary"),
                (january, "-79.01", "almost two card bills"),
                (later, "-80.00", "two card bills, but only once"),
            ],
            "second_bank": [
                (june, net, "own transfer"),
                (june, "-" + net, "investment"),
                (december, net, "salary again"),
            ],
        }
        for reader, rows in banks.items():
            self.balance(
                reader,
                "bank_account",
                "XX990077",
                (first, last, None, None),
                rows,
                printed=False,
                reader=reader,
            )
        for code, month in (("9999991", "June"), ("9999992", "December")):
            slip = self.salary(code, month=f"{month} 2025")
            self.assertTrue(self.save(f"p/salary/{code}", slip))
        salaries = self.findings("salary reached the bank", "salary slip")
        self.assertIn((date(2025, 6, 1), "OK"), salaries)
        self.assertIn((date(2025, 12, 1), "LOOK"), salaries)

        twice = (later, later + timedelta(days=2))
        for reader, bill, late, again in (
            ("first_card", "-31.00", "-31.50", "-32.00"),
            ("second_card", "-47.00", "-47.50", "-48.00"),
        ):
            self.balance(
                reader,
                "credit_card",
                "4000XX0088",
                (None, None, None, None),
                [(november, bill, pay), (january, late, pay)]
                + [(day, again, pay) for day in twice],
                printed=False,
                reader=reader,
            )
        for reader in ("first_card", "second_card"):
            self.assertEqual(
                self.findings("card payment left the bank", reader),
                # One bank row cannot pay for two days.
                [(november, "OK"), *((day, "LOOK") for day in twice)]
                + [(january, "LOOK")],
            )

        # Two accounts of one bank also pass a salary on.
        for name, account, rows in (
            ("own1", "XX990101", [(net, "salary"), ("-" + net, "transfer")]),
            ("own2", "XX990102", [(net, "transfer")]),
        ):
            self.balance(
                name,
                "bank_account",
                account,
                (first, last, None, None),
                [(date(2025, 10, 31), *row) for row in rows],
                printed=False,
                reader="third_bank",
            )
        slip = self.salary("9999993", month="October 2025")
        self.assertTrue(self.save("p/salary/9999993", slip))
        self.assertIn(
            (date(2025, 10, 1), "OK"),
            self.findings("salary reached the bank", "salary slip"),
        )

        # A line of zero names a card that is not in use.
        for month, extra in ((5, []), (6, ["4000XX0011"])):
            day = date(2025, month, 3)
            self.balance(
                f"zero{month}",
                "credit_card",
                "4000XX0099",
                (None, None, None, None),
                [(day, "0" if extra else "5", "fee", *extra)]
                + [(day, "20.00", "shop")],
                printed=False,
                reader="zero_card",
            )
        rows = self.admin.execute("""SELECT account, account_last4
               FROM quality.v_statements WHERE reader = 'zero_card'""")
        self.assertEqual(rows.fetchall(), [(1, "0099")] * 2)

        # Without another line, zero still names the card.
        for name, day, amount, account in (
            ("quiet1", date(2025, 5, 3), "5", "4000XX0021"),
            ("quiet2", date(2025, 5, 3), "5", "4000XX0022"),
            ("quiet3", date(2025, 6, 3), "0", "4000XX0022"),
        ):
            self.balance(
                name,
                "credit_card",
                account,
                (None, None, None, None),
                [(day, amount, "fee")],
                printed=False,
                reader="quiet_card",
            )
        rows = self.admin.execute("""SELECT account_last4
               FROM quality.v_statements WHERE reader = 'quiet_card'
               ORDER BY first_day DESC, account_last4""")
        self.assertEqual(rows.fetchall(), [("0022",), ("0021",), ("0022",)])

    def test_source_checks_without_stored_balances(self):
        """Say NOT CHECKED, never OK, when a reader stores no balance."""
        for month in (5, 6):
            self.balance(
                f"plain{month}",
                "credit_card",
                "5000XX0001",
                (None, None, None, None),
                [(date(2025, month, 3), "20.00", "shop")],
                printed=False,
            )
        rows = self.admin.execute("""SELECT check_name, status
               FROM quality.v_source_checks JOIN (
                   SELECT DISTINCT reader, account FROM quality.v_statements
                   WHERE account_last4 = '0001') AS mine
                 ON source = reader AND mine.account = v_source_checks.account
               WHERE check_name IN ('balance continues', 'rows add up',
                                    'card within its limit')""").fetchall()
        self.assertEqual(len(rows), 3)
        self.assertEqual({status for _, status in rows}, {"NOT CHECKED"})

    def category(self, name, type="expense"):
        """Return the ID of the only sub-category with this name."""
        ((found,),) = self.admin.execute(
            """SELECT category_id FROM ledger.categories
               WHERE sub_category = %s AND type = %s""",
            (name, type),
        ).fetchall()
        return found

    def alert(self, name, reader, day, amount):
        """Save one alert as a finished document, and return its ID."""
        claim = self.writer.claim_statement(revision("alert-" + name))
        return self.admin.execute(
            """INSERT INTO source.transaction_notifications
                   (document_id, message_key, schema_version, provider,
                    message_id, thread_id, selected_label, received_at,
                    processed_at, transaction_date, description, direction,
                    amount, currency, institution_code, statement_type)
               VALUES (%s, %s, 3, 'example', %s, 'thread', 'label', now(),
                       now(), %s, 'EXAMPLE SHOP', 'debit', %s, 'INR', %s,
                       'credit_card')
               RETURNING notification_id""",
            (
                claim.statement_uuid,
                sha256(name.encode()).hexdigest(),
                name,
                day,
                amount,
                reader,
            ),
        ).fetchone()[0]

    def test_ledger_categories_and_rules(self):
        """Refuse unusable patterns, and keep the history of a rule."""
        from psycopg.errors import (
            CheckViolation,
            InvalidRegularExpression,
            UniqueViolation,
        )

        types = self.admin.execute(
            "SELECT DISTINCT type FROM ledger.categories ORDER BY 1"
        ).fetchall()
        self.assertEqual(len(types), 11)
        ration = self.category("Ration")
        add = """INSERT INTO ledger.category_rules
                     (pattern, direction, min_amount, max_amount, category_id)
                 VALUES (%s, 'debit', %s, %s, %s) RETURNING rule_id"""
        for error, values in (
            (CheckViolation, ("", None, None, ration)),
            (CheckViolation, ("SHOP|", None, None, ration)),
            (CheckViolation, ("EXAMPLE SHOP", None, None, ration)),
            (CheckViolation, ("shop", None, None, ration)),
            (CheckViolation, ("SHOP", 10, 5, ration)),
            (InvalidRegularExpression, ("SHOP(", None, None, ration)),
        ):
            with self.subTest(values), self.assertRaises(error):
                self.admin.execute(add, values)
        values = ("EXAMPLERULE", None, None, ration)
        rule = self.admin.execute(add, values).fetchone()[0]
        with self.assertRaises(UniqueViolation):
            self.admin.execute(add, values)
        self.admin.execute(
            "UPDATE ledger.category_rules SET state = 'approved'"
            " WHERE rule_id = %s",
            (rule,),
        )
        history = self.admin.execute(
            """SELECT old_status, new_status, new_category_id
               FROM ledger.decisions WHERE rule_id = %s""",
            (rule,),
        ).fetchall()
        self.assertEqual(history, [("suggested", "approved", ration)])

    def test_ledger_transactions(self):
        """An alert waits, then shares its row with the statement."""
        from psycopg.errors import (
            CheckViolation,
            ForeignKeyViolation,
            UniqueViolation,
        )

        reader = "quality_ledger_card"
        self.balance(
            "ledger-card",
            "credit_card",
            "ledger-card",
            (date(2026, 7, 1), date(2026, 7, 31), 0, 250),
            [
                (date(2026, 7, 5), 100, "EXAMPLE SHOP"),
                (date(2026, 7, 20), 150, "EXAMPLE SHOP"),
            ],
            reader=reader,
        )
        first, second = (
            row[0]
            for row in self.admin.execute(
                """SELECT source_record_id FROM source.source_tracker
                   WHERE institution_code = %s ORDER BY transaction_date""",
                (reader,),
            ).fetchall()
        )
        shown = self.alert("shown", reader, date(2026, 7, 5), 100)
        missing = self.alert("missing", reader, date(2026, 7, 10), 70)
        waiting = self.alert("waiting", reader, date(2026, 8, 2), 80)
        add = """INSERT INTO ledger.transactions
                     (source_record_id, notification_id, transaction_date,
                      direction, amount, currency, description, part_no)
                 VALUES (%s, %s, %s, 'debit', %s, 'INR', 'EXAMPLE SHOP', %s)
                 RETURNING transaction_id"""
        day = date(2026, 7, 5)
        ids = [
            self.admin.execute(add, values).fetchone()[0]
            for values in (
                (None, shown, day, 100, 1),
                (None, missing, date(2026, 7, 10), 70, 1),
                (None, waiting, date(2026, 8, 2), 80, 1),
                (second, None, date(2026, 7, 20), 60, 1),
                (second, None, date(2026, 7, 20), 90, 2),
            )
        ]
        for error, values in (
            (CheckViolation, (None, None, day, 100, 1)),
            (CheckViolation, (first, None, day, -1, 1)),
            (UniqueViolation, (None, shown, day, 100, 1)),
            (UniqueViolation, (second, None, day, 90, 2)),
            (ForeignKeyViolation, (-1, None, day, 100, 1)),
        ):
            with self.subTest(values), self.assertRaises(error):
                self.admin.execute(add, values)

        def states():
            return [
                row[0]
                for row in self.admin.execute(
                    """SELECT match_state FROM ledger.v_transactions
                       WHERE transaction_id = ANY(%s)
                       ORDER BY transaction_id""",
                    (ids,),
                )
            ]

        statement = "statement only"
        # The July statement is there, but does not show the second alert.
        self.assertEqual(
            states(), ["review", "review", "unmatched", statement, statement]
        )
        # A person chooses a category before the alert is linked.
        choose = """UPDATE ledger.transactions
                    SET category_id = %s, status = 'confirmed',
                        decided_by = %s, reason = %s
                    WHERE transaction_id = %s"""
        fruits, sweets = self.category("Fruits"), self.category("Sweets")
        self.admin.execute(choose, (fruits, "person", "I know it", ids[0]))
        self.admin.execute(
            """UPDATE ledger.transactions SET source_record_id = %s
               WHERE transaction_id = %s""",
            (first, ids[0]),
        )
        self.assertEqual(states()[0], "matched")
        self.admin.execute(choose, (sweets, "person", "Corrected", ids[0]))
        row = self.admin.execute(
            """SELECT institution_code, sub_category, decided_by, is_final
               FROM ledger.v_transactions WHERE transaction_id = %s""",
            (ids[0],),
        ).fetchone()
        self.assertEqual(row, (reader, "Sweets", "person", True))
        # Linking the statement is not a decision, so it adds no history.
        history = self.admin.execute(
            """SELECT old_category_id, new_category_id, new_reason
               FROM ledger.decisions WHERE transaction_id = %s
               ORDER BY decision_id""",
            (ids[0],),
        ).fetchall()
        self.assertEqual(
            history,
            [(None, fruits, "I know it"), (fruits, sweets, "Corrected")],
        )
        for values in (
            (sweets, "person", None, ids[1]),
            (sweets, None, "No one chose it", ids[1]),
            (None, "person", "No category", ids[1]),
            (sweets, "rule", "No rule", ids[1]),
        ):
            with self.subTest(values), self.assertRaises(CheckViolation):
                self.admin.execute(choose, values)
        # A likely type can be saved while the row stays on the list to decide.
        self.admin.execute(
            """UPDATE ledger.transactions
               SET category_id = (
                       SELECT category_id FROM ledger.categories
                       WHERE type = 'expense' AND sub_category = 'Not sure'
                   ),
                   decided_by = 'automatic', reason = 'Card purchase'
               WHERE transaction_id = %s""",
            (ids[2],),
        )
        row = self.admin.execute(
            """SELECT type, sub_category, status FROM ledger.v_transactions
               WHERE transaction_id = %s""",
            (ids[2],),
        ).fetchone()
        self.assertEqual(row, ("expense", "Not sure", "not_sure"))
        with self.assertRaises(ForeignKeyViolation):
            self.admin.execute(
                "DELETE FROM source.source_tracker WHERE source_record_id = %s",
                (first,),
            )
        seen = self.admin.execute("""SELECT seen FROM ledger.v_descriptions
               WHERE letters = 'EXAMPLESHOP' AND statement_type = 'credit_card'
                 AND direction = 'debit'""").fetchone()
        self.assertEqual(seen, (2,))

    def test_cash_transactions(self):
        """Bank rows and typed rows together give the cash in hand."""
        from psycopg.errors import CheckViolation, UniqueViolation

        add = """INSERT INTO ledger.cash_transactions
                     (transaction_date, kind, amount, description,
                      notification_id)
                 VALUES (%s, %s, %s, %s, %s) RETURNING cash_id"""
        day = date(2026, 7, 6)
        alert = self.alert("cash", "quality_cash_bank", day, 500)
        self.admin.execute(add, (day, "withdrawal", 500, "Cash", alert))
        fruit = (day, "spent", 40, "Example cash fruit", None)
        cash = self.admin.execute(add, fruit).fetchone()[0]
        balances = "SELECT kind, cash_in_hand FROM ledger.v_cash"
        # An unknown count is missing, not zero.
        self.assertEqual(
            self.admin.execute(balances).fetchall(),
            [("withdrawal", None), ("spent", None)],
        )
        old = (date(2026, 7, 5), "spent", 999, "Before the count", None)
        self.admin.execute(add, old)
        self.admin.execute(add, (day, "counted", 20, "Count", None))
        self.assertEqual(
            self.admin.execute(balances).fetchall(),
            [
                ("spent", None),
                ("counted", 20),
                ("withdrawal", 520),
                ("spent", 480),
            ],
        )
        for error, values in (
            (UniqueViolation, (day, "withdrawal", 500, "Again", alert)),
            (UniqueViolation, (day, "counted", 1, "Again", None)),
            (CheckViolation, (day, "withdrawal", 500, "Typed", None)),
            (CheckViolation, (day, "spent", 0, "Nothing", None)),
        ):
            with self.subTest(values), self.assertRaises(error):
                self.admin.execute(add, values)
        link = """INSERT INTO ledger.transactions
                      (cash_id, notification_id, transaction_date, direction,
                       amount, currency, description)
                  VALUES (%s, %s, %s, 'debit', 40, 'INR', 'Example cash fruit')
                  RETURNING transaction_id"""
        found = self.admin.execute(link, (cash, None, day)).fetchone()[0]
        with self.assertRaises(CheckViolation):
            self.admin.execute(link, (cash, alert, day))
        row = self.admin.execute(
            """SELECT institution_code, statement_type, match_state, is_final
               FROM ledger.v_transactions WHERE transaction_id = %s""",
            (found,),
        ).fetchone()
        self.assertEqual(row, ("cash", "cash", "cash", True))
        # Cash that was lent is linked in the same way as a bank payment.
        due = self.admin.execute(
            """INSERT INTO ledger.dues (name, kind)
               VALUES ('Example cash friend', 'lent') RETURNING due_id"""
        ).fetchone()[0]
        self.link(found, "due_id", due, 40)
        row = self.admin.execute(
            """SELECT payment, amount, institution_code, cash_id
               FROM ledger.v_due_payments WHERE due_id = %s""",
            (due,),
        ).fetchall()
        self.assertEqual(row, [("paid", 40, "cash", cash)])
        seen = self.admin.execute(
            """SELECT letters, seen FROM ledger.v_descriptions
               WHERE statement_type = 'cash' ORDER BY 1"""
        ).fetchall()
        self.assertEqual(
            seen, [("BEFORETHECOUNT", 1), ("EXAMPLECASHFRUIT", 1)]
        )

    def pay(self, reader, day, direction, amount):
        """Copy one saved statement row into the ledger, and return its ID."""
        ((found,),) = self.admin.execute(
            """INSERT INTO ledger.transactions
                   (source_record_id, transaction_date, direction, amount,
                    currency, description)
               SELECT source_record_id, transaction_date, direction, amount,
                      currency, description
               FROM source.source_tracker
               WHERE institution_code = %s AND transaction_date = %s
                 AND direction = %s AND amount = %s
               RETURNING transaction_id""",
            (reader, day, direction, amount),
        ).fetchall()
        return found

    def link(self, payment, column, other, amount, status="confirmed"):
        return self.admin.execute(
            f"""INSERT INTO ledger.links
                    (transaction_id, {column}, amount, status, found_by, reason)
                VALUES (%s, %s, %s, %s, 'person', 'Example')
                RETURNING link_id""",
            (payment, other, amount, status),
        ).fetchone()[0]

    def test_balance_views(self):
        """The latest statement wins, and alerts fill only the open days."""
        bank, card = "quality_view_bank", "quality_view_card"
        for name, first, last, opening, closing, change in (
            ("view-new", date(2024, 8, 1), date(2024, 8, 31), 60, 75, 15),
            ("view-old", date(2024, 7, 1), date(2024, 7, 31), 50, 60, 10),
        ):
            self.balance(
                name,
                "bank_account",
                "view-bank",
                (first, last, opening, closing),
                [(first, change, "Example")],
                reader=bank,
            )
        row = self.admin.execute(
            """SELECT balance, as_of FROM ledger.v_bank_balances
               WHERE institution_code = %s""",
            (bank,),
        ).fetchall()
        self.assertEqual(row, [(75, date(2024, 8, 31))])
        self.balance(
            "view-card",
            "credit_card",
            "view-card",
            (date(2024, 7, 1), date(2024, 7, 31), 0, 70),
            [
                (date(2024, 7, 5), 100, "Example"),
                (date(2024, 7, 20), -30, "Example refund"),
            ],
            reader=card,
        )
        self.alert("view-inside", card, date(2024, 7, 5), 100)
        self.alert("view-after", card, date(2024, 7, 28), 40)
        self.alert("view-next", card, date(2024, 8, 2), 7)
        rows = self.admin.execute(
            """SELECT month, spent, spent_in_alerts, paid_or_refunded,
                      purchases
               FROM analytics.v_card_spends WHERE institution_code = %s""",
            (card,),
        ).fetchall()
        self.assertEqual(
            rows,
            [
                (date(2024, 8, 1), 0, 7, 0, 1),
                (date(2024, 7, 1), 100, 40, 30, 2),
            ],
        )

    def test_fixed_deposits(self):
        from psycopg.errors import CheckViolation, UniqueViolation

        reader = "quality_fd_bank"
        days = [date(2024, 7, day) for day in (2, 10, 20)]
        self.balance(
            "fd",
            "bank_account",
            "fd",
            (date(2024, 7, 1), date(2024, 7, 31), 5000, 4055),
            [
                (days[0], -2000, "SWEEP OUT"),
                (days[1], 1050, "SWEEP IN"),
                (days[2], 5, "Example"),
            ],
            reader=reader,
        )
        placed, returned, other = (
            row[0]
            for row in self.admin.execute(
                """SELECT source_record_id FROM source.source_tracker
                   WHERE institution_code = %s ORDER BY transaction_date""",
                (reader,),
            ).fetchall()
        )
        add = """INSERT INTO ledger.fixed_deposits
                     (institution_code, transaction_date, kind, amount,
                      interest, source_record_id, for_emergency)
                 VALUES (%s, %s, %s, %s, %s, %s, true)"""
        self.admin.execute(
            add, (reader, days[0], "placed", 2000, None, placed)
        )
        self.admin.execute(
            add, (reader, days[1], "returned", 1050, None, returned)
        )
        view = """SELECT kind, in_deposits, is_exact
                  FROM ledger.v_fixed_deposits
                  WHERE institution_code = %s AND for_emergency"""
        self.assertEqual(
            self.admin.execute(view, (reader,)).fetchall(),
            [("placed", None, None), ("returned", None, None)],
        )
        self.admin.execute(
            add, (reader, date(2024, 7, 1), "opening", 500, None, None)
        )
        self.assertEqual(
            self.admin.execute(view, (reader,)).fetchall(),
            [
                ("opening", 500, True),
                ("placed", 2500, True),
                ("returned", 1450, False),
            ],
        )
        self.admin.execute(
            """UPDATE ledger.fixed_deposits SET interest = 50
               WHERE source_record_id = %s""",
            (returned,),
        )
        self.assertEqual(
            self.admin.execute(view, (reader,)).fetchall()[-1],
            ("returned", 1500, True),
        )
        # Other deposits of the same bank have their own total.
        self.admin.execute(
            """INSERT INTO ledger.fixed_deposits
                   (institution_code, transaction_date, kind, amount,
                    for_emergency, interest_rate)
               VALUES (%s, %s, 'opening', 70, false, 6.25)""",
            (reader, days[0]),
        )
        totals = self.admin.execute(
            """SELECT DISTINCT ON (for_emergency) for_emergency, in_deposits
               FROM ledger.v_fixed_deposits WHERE institution_code = %s
               ORDER BY for_emergency, transaction_date DESC""",
            (reader,),
        ).fetchall()
        self.assertEqual(totals, [(False, 70), (True, 1500)])
        for error, values in (
            (UniqueViolation, ("opening", 1, None, None)),
            (UniqueViolation, ("placed", 2000, None, placed)),
            (CheckViolation, ("placed", 2000, None, None)),
            (CheckViolation, ("placed", 5, 1, other)),
            (CheckViolation, ("returned", 5, 6, other)),
        ):
            with self.subTest(values), self.assertRaises(error):
                self.admin.execute(add, (reader, days[2], *values))

    def test_accounts_assets_and_dues(self):
        """Links join payments to cards, accounts, assets and people."""
        from psycopg.errors import CheckViolation, UniqueViolation

        bank, card = "quality_link_bank", "quality_link_card"
        days = [date(2024, 7, day) for day in range(1, 32)]
        self.balance(
            "link-bank",
            "bank_account",
            "link-bank",
            (days[0], days[-1], 1000, 440),
            [
                (days[1], -100, "Card bill"),
                (days[2], -200, "Own account"),
                (days[3], -150, "Gold"),
                (days[4], -150, "Friend"),
                (days[5], 40, "Friend"),
            ],
            reader=bank,
        )
        self.balance(
            "link-card",
            "credit_card",
            "link-card",
            (days[0], days[-1], 0, 60),
            [(days[1], -100, "Payment"), (days[2], 90, "Gold")],
            reader=card,
        )
        bill = self.pay(bank, days[1], "debit", 100)
        own = self.pay(bank, days[2], "debit", 200)
        gold = self.pay(bank, days[3], "debit", 150)
        lent = self.pay(bank, days[4], "debit", 150)
        back = self.pay(bank, days[5], "credit", 40)
        paid = self.pay(card, days[1], "credit", 100)
        gold_card = self.pay(card, days[2], "debit", 90)
        add = """INSERT INTO ledger.accounts
                     (name, kind, institution_code, opening_balance,
                      opening_date)
                 VALUES (%s, %s, %s, %s, %s) RETURNING account_id"""
        for values in (
            ("Example bank", "bank", bank, 1000, days[0]),
            ("Example card", "card", card, 70, days[0]),
            ("Example unknown", "bank", None, None, None),
        ):
            self.admin.execute(add, values)
        hidden = self.admin.execute(
            add, ("Example hidden", "bank", None, 5, days[0])
        ).fetchone()[0]
        with self.assertRaises(CheckViolation):
            self.admin.execute(add, ("Example half", "bank", None, 5, None))

        self.link(bill, "other_transaction_id", paid, 100)
        self.link(own, "account_id", hidden, 200)
        balances = self.admin.execute(
            """SELECT name, balance, printed_balance, difference
               FROM ledger.v_account_balances WHERE name LIKE 'Example %'
               ORDER BY name"""
        ).fetchall()
        self.assertEqual(
            balances,
            [
                ("Example bank", 440, 440, 0),
                ("Example card", 60, 60, 0),
                ("Example hidden", 205, None, None),
                ("Example unknown", None, None, None),
            ],
        )
        # The same two sides are linked once, in either order.
        with self.assertRaises(UniqueViolation):
            self.link(paid, "other_transaction_id", bill, 1, "suggested")
        with self.assertRaises(CheckViolation):
            self.link(bill, "other_transaction_id", bill, 1, "suggested")

        asset = """INSERT INTO ledger.assets
                       (name, category_id, identifiers, unit)
                   VALUES (%s, %s, %s, 'grams') RETURNING asset_id"""
        metal = self.category("Physical gold", "investment")
        held = self.admin.execute(
            asset, ("Example gold", metal, ["EXAMPLE22"])
        ).fetchone()[0]
        with self.assertRaises(UniqueViolation):
            self.admin.execute(asset, ("Copy", metal, ["NEW", "EXAMPLE22"]))
        with self.assertRaises(CheckViolation):
            self.admin.execute(asset, ("Food", self.category("Milk"), []))
        entry = """INSERT INTO ledger.asset_entries
                       (asset_id, entry_date, kind, units, amount, paid_from,
                        source_table, source_key)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                   RETURNING entry_id"""
        bought = self.admin.execute(
            entry,
            (held, days[3], "buy", 5, 240, "payment", "metal_purchases", "1"),
        ).fetchone()[0]
        for values in (
            ("opening", 3, None, "nothing", None, None),
            ("sell", -2, 110, "payment", None, None),
        ):
            self.admin.execute(entry, (held, days[4], *values))
        for error, values in (
            (
                UniqueViolation,
                ("buy", 5, 240, "payment", "metal_purchases", "1"),
            ),
            (CheckViolation, ("buy", -5, 240, "payment", None, None)),
            (CheckViolation, ("sell", 5, 240, "payment", None, None)),
            (
                CheckViolation,
                ("buy", 5, 240, "payment", "metal_purchases", None),
            ),
        ):
            with self.subTest(values), self.assertRaises(error):
                self.admin.execute(entry, (held, days[4], *values))
        # One purchase, paid from a bank and a card.
        self.link(gold, "entry_id", bought, 150)
        self.link(gold_card, "entry_id", bought, 90)
        holding = self.admin.execute(
            """SELECT held, money_put_in, money_taken_out, unknown_amounts,
                      is_live
               FROM analytics.v_holdings WHERE asset_id = %s""",
            (held,),
        ).fetchone()
        self.assertEqual(holding, (6, 240, 110, 1, True))
        listed = self.admin.execute("""SELECT kind, units, price, payment_found
               FROM analytics.v_investment_transactions
               WHERE name = 'Example gold'""").fetchall()
        self.assertEqual(
            listed,
            [
                ("sell", -2, 55, False),
                ("opening", 3, None, False),
                ("buy", 5, 48, True),
            ],
        )
        # A demerger moves cost, and only a change may do that.
        self.admin.execute(
            entry, (held, days[4], "change", 0, -40, "nothing", None, None)
        )
        for kind, units, amount in (
            ("change", 0, None),
            ("change", 0, 0),
            ("buy", 5, -40),
            ("sell", 0, 40),
        ):
            with (
                self.subTest(kind=kind, units=units, amount=amount),
                self.assertRaises(CheckViolation),
            ):
                self.admin.execute(
                    entry,
                    (
                        held,
                        days[4],
                        kind,
                        units,
                        amount,
                        "nothing",
                        None,
                        None,
                    ),
                )
        self.assertEqual(
            self.admin.execute(
                """SELECT held, money_put_in FROM analytics.v_holdings
                   WHERE asset_id = %s""",
                (held,),
            ).fetchone(),
            (6, 200),
        )
        self.admin.execute(
            entry, (held, days[5], "sell", -6, None, "payment", None, None)
        )
        live = self.admin.execute(
            "SELECT is_live FROM analytics.v_holdings WHERE asset_id = %s",
            (held,),
        ).fetchone()
        self.assertEqual(live, (False,))

        due = """INSERT INTO ledger.dues
                     (name, kind, opening_balance, opening_date)
                 VALUES (%s, %s, %s, %s) RETURNING due_id"""
        friend, lender = (
            self.admin.execute(due, values).fetchone()[0]
            for values in (
                ("Example friend", "lent", 0, None),
                ("Example lender", "borrowed", 500, days[0]),
            )
        )
        with self.assertRaises(CheckViolation):
            self.admin.execute(due, ("Example undated", "lent", 5, None))
        # A shared bill: a part is lent, and a part repays someone else.
        self.link(lent, "due_id", friend, 100)
        repaid = self.link(lent, "due_id", lender, 60, "suggested")
        confirm = """UPDATE ledger.links SET status = 'confirmed', amount = %s
                     WHERE link_id = %s"""
        with self.assertRaises(CheckViolation):
            self.admin.execute(confirm, (60, repaid))
        self.admin.execute(confirm, (50, repaid))
        self.link(back, "due_id", friend, 40, "suggested")
        view = """SELECT name, owed_to_me, owed_by_me, links_to_confirm, status
                  FROM ledger.v_dues ORDER BY name"""
        self.assertEqual(
            self.admin.execute(view).fetchall(),
            [
                ("Example friend", 100, None, 1, "pending"),
                ("Example lender", None, 450, 0, "pending"),
            ],
        )
        payments = self.admin.execute(
            """SELECT payment, amount, institution_code, link_status,
                      transaction_id, source_record_id IS NOT NULL
               FROM ledger.v_due_payments WHERE name = 'Example friend'"""
        ).fetchall()
        self.assertEqual(
            payments,
            [
                ("paid", 100, bank, "confirmed", lent, True),
                ("received", 40, bank, "suggested", back, True),
            ],
        )
        self.admin.execute("UPDATE ledger.links SET status = 'confirmed'")
        self.assertEqual(self.admin.execute(view).fetchall()[0][1], 60)
        self.admin.execute(
            "UPDATE ledger.dues SET status = 'written off' WHERE due_id = %s",
            (friend,),
        )
        self.assertEqual(self.admin.execute(view).fetchall()[0][1], 0)

    def test_breakdown(self):
        """Each level adds up, and lent money is never spending."""
        reader = "quality_breakdown_bank"
        march, april = date(2023, 3, 31), date(2023, 4, 1)
        self.balance(
            "breakdown",
            "bank_account",
            "breakdown",
            (date(2023, 3, 1), date(2023, 4, 30), 1000, 1035),
            [
                (march, -10, "Example"),
                (april, -20, "Example"),
                (april, -30, "Example"),
                (april, -100, "Example shared bill"),
                (april, 5, "Example refund"),
                (april, 190, "Example"),
            ],
            reader=reader,
        )
        choose = """UPDATE ledger.transactions
                    SET category_id = %s, status = 'confirmed',
                        decided_by = 'person', reason = 'Example'
                    WHERE transaction_id = %s"""
        ids = {}
        for day, way, amount, name, kind in (
            (march, "debit", 10, "Milk", "expense"),
            (april, "debit", 20, "Milk", "expense"),
            (april, "debit", 30, "Rent", "expense"),
            (april, "debit", 100, "Eating out", "expense"),
            (april, "credit", 5, "Purchase refund", "refund"),
        ):
            ids[amount] = self.pay(reader, day, way, amount)
            self.admin.execute(
                choose, (self.category(name, kind), ids[amount])
            )
        self.pay(reader, april, "credit", 190)
        due = self.admin.execute(
            """INSERT INTO ledger.dues (name, kind)
               VALUES ('Example dinner', 'lent') RETURNING due_id"""
        ).fetchone()[0]
        self.link(ids[100], "due_id", due, 60)
        view = """SELECT month, type, category, sub_category, amount
                  FROM analytics.v_breakdown
                  WHERE financial_year = %s AND type IN
                        ('expense', 'refund', 'not decided')"""
        self.assertEqual(
            self.admin.execute(
                view + " AND month IS NULL", ("FY2022-23",)
            ).fetchall(),
            [
                (None, "expense", None, None, 10),
                (None, "expense", "Food: essential", None, 10),
                (None, "expense", "Food: essential", "Milk", 10),
            ],
        )
        rows = self.admin.execute(
            view + " AND month IS NOT NULL", ("FY2023-24",)
        ).fetchall()
        self.assertEqual(
            [row[1:] for row in rows if row[2] is None],
            [
                ("expense", None, None, 90),
                ("not decided", None, None, -190),
                ("refund", None, None, 5),
            ],
        )
        # The own share of the shared bill stays, and the lent part does not.
        self.assertIn(
            (april, "expense", "Food: outing", "Eating out", 40), rows
        )
        self.assertEqual({row[0] for row in rows}, {april})
        for name, extra in (("monthly", "month"), ("yearly", "months")):
            self.assertEqual(
                self.admin.execute(f"""SELECT {extra}, income, expenses, saved,
                               not_classified_in, not_classified_out
                        FROM analytics.v_{name}_summary
                        WHERE financial_year = 'FY2023-24'""").fetchall(),
                [(april if extra == "month" else 1, 0, 85, -85, 190, 0)],
            )
        # The refund lowers the total, and only April has money.
        sheet = self.admin.execute(
            """SELECT section, line, item, apr, may, total
               FROM analytics.v_yearly_sheet
               WHERE financial_year = 'FY2023-24'"""
        ).fetchall()
        self.assertEqual(sheet[0], ("Expenses", None, None, 85, None, 85))
        self.assertIn(
            ("Expenses", "Food: outing", "Eating out", 40, None, 40), sheet
        )
        self.assertIn(("Not classified", None, None, -190, None, -190), sheet)
        # The friend pays 5 back. The rest is spending once it is written off.
        self.link(ids[5], "due_id", due, 5)
        self.admin.execute(
            "UPDATE ledger.dues SET status = 'written off' WHERE due_id = %s",
            (due,),
        )
        rows = self.admin.execute(
            view + " AND month IS NOT NULL AND level = 'sub-category'",
            ("FY2023-24",),
        ).fetchall()
        self.assertIn(
            (april, "expense", "Food: outing", "Eating out", 40), rows
        )
        self.assertIn((april, "expense", "Miscellaneous", "Other", 55), rows)

    def test_transactions_can_be_joined_later(self):
        """One row replaces the other, and only one is counted."""
        from psycopg.errors import CheckViolation, UniqueViolation

        reader, day = "quality_join_bank", date(2022, 7, 5)
        self.balance(
            "join",
            "bank_account",
            "join",
            (date(2022, 7, 1), date(2022, 7, 31), 500, 400),
            [(day, -100, "Example")],
            reader=reader,
        )
        alert = self.alert("join", reader, day, 100)
        final = self.pay(reader, day, "debit", 100)
        early = self.admin.execute(
            """INSERT INTO ledger.transactions
                   (notification_id, transaction_date, direction, amount,
                    currency, description)
               VALUES (%s, %s, 'debit', 100, 'INR', 'Example')
               RETURNING transaction_id""",
            (alert, day),
        ).fetchone()[0]
        choose = """UPDATE ledger.transactions
                    SET category_id = %s, status = 'confirmed',
                        decided_by = 'person', reason = 'Example'
                    WHERE transaction_id = %s"""
        for found in (early, final):
            self.admin.execute(choose, (self.category("Milk"), found))
        due = self.admin.execute("""INSERT INTO ledger.dues (name, kind)
               VALUES ('Example join', 'lent') RETURNING due_id""").fetchone()[
            0
        ]
        link = self.link(final, "due_id", due, 60)
        replace_row = """UPDATE ledger.transactions SET replaced_by = %s
                         WHERE transaction_id = %s"""
        lower = """UPDATE ledger.transactions SET amount = %s
                   WHERE transaction_id = %s"""
        # Its links must move first, and they hold the amount in place.
        for query, values in (
            (replace_row, (early, final)),
            (replace_row, (early, early)),
            (lower, (59, final)),
        ):
            with self.subTest(values), self.assertRaises(CheckViolation):
                self.admin.execute(query, values)
        self.admin.execute(lower, (60, final))
        self.admin.execute(
            "UPDATE ledger.links SET status = 'rejected' WHERE link_id = %s",
            (link,),
        )
        use_row = """UPDATE ledger.transactions
                     SET source_record_id = (
                         SELECT source_record_id FROM source.source_tracker
                         WHERE institution_code = %s
                     ) WHERE transaction_id = %s"""
        with self.assertRaises(UniqueViolation):
            self.admin.execute(use_row, (reader, early))
        self.admin.execute(replace_row, (early, final))
        self.admin.execute(use_row, (reader, early))
        self.assertEqual(
            self.admin.execute(
                """SELECT transaction_id, match_state
                   FROM ledger.v_transactions WHERE institution_code = %s""",
                (reader,),
            ).fetchall(),
            [(early, "matched")],
        )
        # Two rows cannot replace each other, and a replaced row has no links.
        with self.assertRaises(CheckViolation):
            self.admin.execute(replace_row, (final, early))
        with self.assertRaises(CheckViolation):
            self.admin.execute(
                "UPDATE ledger.links SET status = 'confirmed' WHERE link_id = %s",
                (link,),
            )

    def test_ledger_refuses_wrong_changes(self):
        from psycopg.errors import CheckViolation

        reader, day = "quality_wrong_bank", date(2022, 8, 5)
        self.balance(
            "wrong",
            "bank_account",
            "wrong",
            (date(2022, 8, 1), date(2022, 8, 31), 500, 400),
            [(day, -100, "Example")],
            reader=reader,
        )
        ((source,),) = self.admin.execute(
            """SELECT source_record_id FROM source.source_tracker
               WHERE institution_code = %s""",
            (reader,),
        ).fetchall()
        deposit = """INSERT INTO ledger.fixed_deposits
                         (institution_code, transaction_date, kind, amount,
                          source_record_id, for_emergency)
                     VALUES (%s, %s, %s, %s, %s, true)"""
        for values in (
            ("another_bank", day, "placed", 100, source),
            (reader, day, "returned", 100, source),
            (reader, day, "placed", 99, source),
        ):
            with self.subTest(values), self.assertRaises(CheckViolation):
                self.admin.execute(deposit, values)
        self.admin.execute(deposit, (reader, day, "placed", 100, source))
        with self.assertRaises(CheckViolation):
            self.admin.execute(
                """INSERT INTO ledger.cash_transactions
                       (transaction_date, kind, amount, description,
                        source_record_id)
                   VALUES (%s, 'deposit', 100, 'Example', %s)""",
                (day, source),
            )
        rule = self.admin.execute(
            """INSERT INTO ledger.category_rules (pattern, category_id)
               VALUES ('EXAMPLELIMIT', %s) RETURNING rule_id""",
            (self.category("Flowers"),),
        ).fetchone()[0]
        for change in ("max_amount = 5", "priority = 1", "priority = 1"):
            self.admin.execute(
                f"UPDATE ledger.category_rules SET {change} WHERE rule_id = %s",
                (rule,),
            )
        history = self.admin.execute(
            """SELECT new_reason::jsonb -> 'max_amount',
                      old_reason::jsonb -> 'priority',
                      new_reason::jsonb -> 'priority'
               FROM ledger.decisions WHERE rule_id = %s
               ORDER BY decision_id""",
            (rule,),
        ).fetchall()
        # The last update changed nothing, so it is not recorded.
        self.assertEqual(history, [(5, 100, 100), (5, 100, 1)])
        change = "UPDATE ledger.categories SET type = 'other' WHERE category_id = %s"
        with self.assertRaises(CheckViolation):
            self.admin.execute(change, (self.category("Flowers"),))

    def test_book_keeper_cannot_reach_the_ledger(self):
        from psycopg.errors import InsufficientPrivilege

        with self.assertRaises(InsufficientPrivilege):
            self.db.execute("SELECT 1 FROM ledger.transactions")

    def vested(self, name, content, received="2026-08-12T21:40:30+05:30"):
        """Save one invented email through the real export and reader."""
        import json
        from datetime import datetime
        from types import SimpleNamespace
        from unittest.mock import Mock

        from book_keeper.investments.coin import CoinReader
        from email_reader.file_processor.vested import export_event

        when = datetime.fromisoformat(received)
        key = sha256(name.encode()).hexdigest()
        data = export_event(content, when) | {
            "message_key": key,
            "received_at": received,
            "processed_at": "2026-08-13T00:00:00Z",
        }
        store = Mock()
        store.read.return_value = SimpleNamespace(
            content=json.dumps(data).encode()
        )
        source = replace(
            revision("vested-" + name),
            key=f"p/investments/{when:%Y/%b}/{key}.json",
        )
        reader = CoinReader(source.bucket, "p/investments/", store)
        return source, reader.read(source)

    def test_loan_payments(self):
        """Split a bank payment, and refuse parts that do not add up."""
        from psycopg.errors import CheckViolation, UniqueViolation

        self.assertTrue(self.save("loan", sample("loan", kind="bank_account")))
        record, paid = self.admin.execute(
            """SELECT source_record_id, amount FROM source.source_tracker
               ORDER BY source_record_id DESC LIMIT 1"""
        ).fetchone()
        add = """INSERT INTO source.loan_payments
            (loan, instalment, payment_month, payment, principal, interest,
             extra_repayment, balance, bank_record_id)
            VALUES ('example', %s, %s, %s, %s, %s, %s, %s, %s)"""
        good = (1, date(2026, 1, 1), 100, 90, 10, 0, 500, None)
        self.admin.execute(add, good)
        self.admin.execute(
            add, (2, date(2026, 2, 1), 100, 95, 5, 5, 400, record)
        )
        rows = self.admin.execute(
            """SELECT instalment, balance_difference, bank_amount,
                      bank_difference
               FROM source.v_loan_payments ORDER BY 1"""
        ).fetchall()
        self.assertEqual(
            rows, [(1, None, None, None), (2, 0, paid, paid - 100)]
        )
        month = date(2026, 3, 1)
        for error, values in (
            (CheckViolation, (3, month, 100, 90, 11, 0, 300, None)),
            (CheckViolation, (3, month, 100, 90, 10, 0, -5, None)),
            (CheckViolation, (3, date(2026, 3, 2), 100, 90, 10, 0, 1, None)),
            (UniqueViolation, (2, month, 100, 90, 10, 0, 300, None)),
            (UniqueViolation, (3, month, 100, 90, 10, 0, 300, record)),
        ):
            with self.subTest(values), self.assertRaises(error):
                self.admin.execute(add, values)

    def test_holding_changes(self):
        """A demerger moves cost, and an unbalanced one is listed."""
        from psycopg.errors import CheckViolation

        add = """INSERT INTO source.holding_changes
            (event, kind, change_date, symbol, units, cost)
            VALUES (%s, %s, '2026-05-01', %s, %s, %s)"""
        for values in (
            ("start", "opening", "PARENT", 10, 1000),
            ("good", "demerger", "PARENT", 0, -300),
            ("good", "demerger", "CHILD", 10, 300),
            ("bad", "demerger", "PARENT", 0, -300),
            ("bad", "demerger", "OTHER", 10, 200),
        ):
            self.admin.execute(add, values)
        self.assertEqual(
            self.admin.execute("""SELECT event, cost_difference
                   FROM source.v_holding_changes_check""").fetchall(),
            [("bad", -100)],
        )
        for values in (
            ("x", "opening", "PARENT", -1, 5),
            ("x", "demerger", "PARENT", 0, 5),
            ("x", "demerger", "CHILD", 10, -5),
        ):
            with self.subTest(values), self.assertRaises(CheckViolation):
                self.admin.execute(add, values)

    def test_investment_transactions(self):
        """Refuse amounts that do not fit, and return only what is sold."""
        from psycopg.errors import CheckViolation, UniqueViolation

        add = """INSERT INTO source.investment_transactions
            (source_reference, kind, transaction_date, isin, name, units,
             price, amount, stamp_duty, securities_tax, proof)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'made up')"""
        sold, held, parent, child = (f"INF00000000{n}" for n in range(1, 5))
        for values in (
            ("1", "opening", "2025-03-31", sold, "Old", 50, None, 400, None),
            ("2", "buy", "2025-04-01", sold, "Old", 50, 11.999, 600, 0.05),
            ("3", "sell", "2025-09-01", sold, "New", 100, 12, 1199.99, None),
            ("4", "buy", "2025-04-01", held, "Held", 10, 10, 100, None),
            ("5", "sell", "2025-05-01", held, "Held", 4, 12, 48, None),
            ("6", "buy", "2025-04-01", parent, "Parent", 10, 100, 1000, None),
            ("7", "sell", "2025-06-01", parent, "Parent", 10, 77, 770, None),
            ("8", "sell", "2025-06-01", child, "Child", 10, 24, 240, None),
        ):
            tax = 0.01 if values[0] == "3" else None
            self.admin.execute(add, (*values, tax))
        for symbol, isin, kind, units, cost in (
            # An opening repeats purchases of the new table, so it is left out.
            ("RETURNP", parent, "opening", 10, 1000),
            ("RETURNP", parent, "demerger", 0, -300),
            ("RETURNC", child, "demerger", 10, 300),
        ):
            self.admin.execute(
                """INSERT INTO source.holding_changes
                   (event, kind, change_date, symbol, isin, units, cost)
                   VALUES (%s, %s, '2025-05-01', %s, %s, %s, %s)""",
                (f"returns {kind}", kind, symbol, isin, units, cost),
            )
        self.assertEqual(
            self.admin.execute(
                """SELECT isin, name, units_held, status, gain,
                          return_percent
                   FROM source.v_investment_returns ORDER BY isin"""
            ).fetchall(),
            [
                (
                    sold,
                    "New",
                    0,
                    "sold",
                    Decimal("199.99"),
                    Decimal("19.9990"),
                ),
                (held, "Held", 6, "held", None, None),
                (parent, "Parent", 0, "sold", 70, 10),
                (child, "Child", 0, "sold", -60, -20),
            ],
        )
        day = "2025-04-01"
        for error, values in (
            # The amount, the units or the price is wrong.
            (CheckViolation, ("9", "buy", day, sold, "x", 10, 10, 95, None)),
            # A fee makes a purchase dearer, not cheaper.
            (CheckViolation, ("9", "buy", day, sold, "x", 10, 10, 99, 1)),
            (
                CheckViolation,
                ("9", "sell", day, sold, "x", 10, None, 100, None),
            ),
            (
                CheckViolation,
                ("9", "opening", day, sold, "x", 10, 10, 100, None),
            ),
            (UniqueViolation, ("1", "buy", day, sold, "x", 10, 10, 100, None)),
        ):
            with self.subTest(values), self.assertRaises(error):
                self.admin.execute(add, (*values, None))

    def test_us_transactions(self):
        """Save emails, add typed rows, and check the views and review."""
        from psycopg.errors import (
            CheckViolation,
            InsufficientPrivilege,
            RaiseException,
            UniqueViolation,
        )

        from tests.book_keeper import vested_samples as samples

        path = SQL.parents[1] / "review" / "us_transactions.sql"
        queries = path.read_text(encoding="utf-8").split(";")[:-1]
        emails = {
            "buy": samples.order(),
            "sell": samples.order("sell", "0.5", "$10.1", "$20.2"),
            "dividend": samples.dividend(),
            "deposit": samples.deposit(),
            # One name matches SMPL, apart from its dots and case.
            "recurring": samples.recurring(),
        }
        for name, content in emails.items():
            source, result = self.vested(name, content)
            claim = self.writer.claim_statement(source, "INVESTMENT_EMAIL")
            self.assertTrue(self.writer.save_statement(claim, result))
        stored = self.admin.execute(
            """SELECT transaction_date, executed_at, units, price, amount,
                      raw_cells, bank_record_id
               FROM source.us_transactions WHERE kind = 'buy' AND units = 7"""
        ).fetchone()
        self.assertEqual(stored[0], date(2026, 8, 12))
        self.assertEqual(
            stored[1].timestamp(),
            result.us_transactions[0].executed_at.timestamp() + 35 * 60,
        )
        self.assertEqual(
            [str(v) for v in stored[2:5]], ["7", "20.02", "140.49"]
        )
        self.assertEqual(stored[5][0], samples.FUND)

        typed = """INSERT INTO source.us_transactions
            (source_row_locator, kind, transaction_date, symbol, name, units,
             price, amount, currency) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,'USD')"""
        day = date(2026, 8, 11)
        tax = ("tax-1", "tax", day, "SMPL", None, None, None, "0.38")
        self.admin.execute(typed, tax)
        self.admin.execute(
            typed, ("int-1", "interest", day, None, None, None, None, "0.05")
        )
        with self.assertRaises(UniqueViolation):
            self.admin.execute(typed, tax)
        for row in (
            ("x", "buy", day, "SMPL", None, None, "2", "2"),
            ("x", "buy", day, None, None, "1", "2", "2"),
            ("x", "dividend", day, None, "Fund", None, None, "2"),
            ("x", "deposit", day, "SMPL", None, None, None, "2"),
            ("x", "tax", day, "SMPL", None, "1", None, "2"),
            ("x", "withdrawal", day, None, None, None, None, "-2"),
            ("x", "fee", day, None, None, None, None, "2"),
        ):
            with self.subTest(row=row), self.assertRaises(CheckViolation):
                self.admin.execute(typed, row)

        self.assertEqual(
            self.admin.execute(
                """SELECT symbol, unmatched_name, units, bought, sold,
                          dividends, tax, last_date
                   FROM source.v_us_holdings ORDER BY 1"""
            ).fetchall(),
            [
                (
                    "SMPL",
                    None,
                    *map(Decimal, ("7.75", "165.49", "10.1", "1.5", "0.38")),
                    date(2026, 8, 12),
                ),
                (
                    None,
                    "Other Fund",
                    *map(Decimal, ("0.5", "10", "0", "0", "0")),
                    date(2026, 8, 12),
                ),
            ],
        )
        cash = Decimal("1234.56") + Decimal("10.1") + Decimal("1.5")
        cash += Decimal("0.05") - Decimal("0.38") - Decimal("175.49")
        self.assertEqual(
            self.admin.execute("SELECT * FROM source.v_us_cash").fetchall(),
            [("USD", cash, day, Decimal(0))],
        )

        # An email that arrives again under another identity is reported.
        source, result = self.vested("resent", emails["dividend"])
        claim = self.writer.claim_statement(source, "INVESTMENT_EMAIL")
        self.assertTrue(self.writer.save_statement(claim, result))
        # A bank debit two days earlier explains the deposit.
        bank = sample("us-bank", kind="bank_account")
        debit = replace(
            bank.transactions[0],
            direction="debit",
            amount=Decimal("111110.40"),
            transaction_date=date(2026, 8, 10),
        )
        self.assertTrue(
            self.save("us-bank", replace(bank, transactions=[debit]))
        )
        review = [self.admin.execute(q).fetchall() for q in queries]
        self.assertIn(("dividend", "email", 2, day, day), review[0])
        self.assertIn(("tax", "by hand", 1, day, day), review[0])
        self.assertEqual(
            [row[:5] for row in review[1]],
            [("dividend", "SMPL", day, day, Decimal("1.5"))],
        )
        self.assertEqual(review[2], [(None, "Other Fund", Decimal("0.5"))])
        self.assertIn((2026, "tax", 1, Decimal("0.38")), review[3])
        self.assertEqual(review[4], [])
        self.assertEqual([row[8] for row in review[5]], [Decimal("90.00")])
        self.assertEqual(review[6][-1][0], "cash")

        # The database refuses emailed rows without an active claim.
        with self.assertRaises(RaiseException):
            self.admin.execute("""INSERT INTO source.us_transactions
                   SELECT (jsonb_populate_record(
                       r, '{"source_row_locator": "999"}')).*
                   FROM source.us_transactions r
                   WHERE statement_uuid IS NOT NULL LIMIT 1""")
        for sql in (
            "SELECT amount FROM source.us_transactions",
            "DELETE FROM source.us_transactions",
            "UPDATE source.us_transactions SET amount = 1",
            "SELECT * FROM source.v_us_cash",
        ):
            with self.assertRaises(InsufficientPrivilege):
                self.db.execute(sql)

        from book_keeper.recover import RecoveryBlocked, _require_cash_only

        with self.assertRaises(RecoveryBlocked):
            _require_cash_only(
                TypedClient(self.admin), None, claim.statement_uuid
            )

    def salary(self, code, layout="cells", month="May 2025"):
        """Read an invented slip under an employee number of its own."""
        from book_keeper.statement_readers.readers.salary_slip import (
            SalarySlipReader,
        )
        from tests.book_keeper.investment_samples import investment_context
        from tests.book_keeper.salary_samples import salary_pages

        return SalarySlipReader().read(
            investment_context(salary_pages(layout, month, code))
        )

    def test_salary_round_trip_and_correction(self):
        result = self.salary("1111111", "lines")
        self.assertTrue(self.save("salary", result))
        self.assertFalse(
            self.save("salary-copy", replace(result, pdf_sha256="e" * 64))
        )
        first = replace(result.salaries[0], description="Corrected")
        with self.assertRaises(StatementRevisionConflict):
            self.save(
                "salary-changed",
                replace(result, salaries=(first, *result.salaries[1:])),
            )
        fields = [
            "month",
            "kind",
            "category",
            "description",
            "amount",
            "year_to_date",
            "raw_cells",
        ]
        stored = self.admin.execute(
            f"""SELECT {", ".join(fields)}
                FROM source.salary_source_tracker
                JOIN source.bookkeeper_tracker USING (statement_uuid)
                WHERE document_key = %s
                ORDER BY source_row_locator::integer""",
            (result.document_key,),
        ).fetchall()
        self.assertEqual(
            [(*row[:-1], tuple(row[-1])) for row in stored],
            [tuple(getattr(r, f) for f in fields) for r in result.salaries],
        )
        self.assertEqual(str(stored[0][4]), "50000.00")

    def test_salary_constraints(self):
        from psycopg.errors import CheckViolation, NotNullViolation

        result = self.salary("2222222", "columns")
        rows = {row.kind: row for row in reversed(result.salaries)}
        cases = (
            ("earning", {"amount": None}),
            ("earning", {"year_to_date": None}),
            ("earning", {"category": "guess"}),
            ("earning", {"description": " "}),
            ("earning", {"month": date(2025, 5, 2)}),
            ("deduction", {"kind": "total"}),
            ("deduction", {"amount": Decimal("NaN")}),
            ("employer", {"year_to_date": None}),
        )
        for number, (kind, change) in enumerate(cases):
            claim = self.writer.claim_statement(revision(f"salary-{number}"))
            broken = replace(result, salaries=(replace(rows[kind], **change),))
            with self.subTest(kind=kind, change=change):
                with self.assertRaises((CheckViolation, NotNullViolation)):
                    self.writer.save_statement(claim, broken)
                self.assert_rolled_back(claim)

    def test_salary_views_and_review_queries(self):
        """Run in a database without the slips of the other tests."""
        from psycopg.errors import InsufficientPrivilege

        path = SQL.parents[1] / "review" / "salary_coverage.sql"
        queries = path.read_text(encoding="utf-8").split(";")[:-1]
        # March and April are in different financial years. May is missing,
        # and June is from another employer.
        slips = [
            self.salary("3333333", month="March 2031"),
            self.salary("3333333", "lines", month="April 2031"),
            self.salary("4444444", "wide", month="June 2031"),
        ]
        slips[0].metadata["year_to_date_check"] = "MISMATCH"
        with self.admin.transaction(force_rollback=True):
            self.admin.execute("DELETE FROM source.salary_source_tracker")
            self.admin.execute("""DELETE FROM source.bookkeeper_tracker
                   WHERE duplicate_of IN (
                       SELECT statement_uuid FROM source.bookkeeper_tracker
                       WHERE statement_type = 'salary_slip')""")
            self.admin.execute("""DELETE FROM source.bookkeeper_tracker
                   WHERE statement_type = 'salary_slip'""")
            writer = AuroraWriter(LocalClient(self.admin))
            for number, slip in enumerate(slips):
                claim = writer.claim_statement(revision(f"p/salary/{number}"))
                self.assertTrue(writer.save_statement(claim, slip))
            months = self.admin.execute(
                """SELECT month, financial_year, employer, gross,
                          provident_fund, pension, income_tax,
                          professional_tax, other_deductions,
                          total_deductions, net_pay
                   FROM source.v_salary_by_month ORDER BY month"""
            ).fetchall()
            amounts = tuple(
                map(
                    Decimal,
                    "71000.50 6000 0 5000.25 0 0 11000.25 60000.25".split(),
                )
            )
            self.assertEqual(
                months,
                [
                    (date(2031, 3, 1), 2030, "Employer 1", *amounts),
                    (date(2031, 4, 1), 2031, "Employer 1", *amounts),
                    (date(2031, 6, 1), 2031, "Employer 2", *amounts),
                ],
            )
            years = self.admin.execute(
                """SELECT financial_year, employer, months, net_pay
                   FROM source.v_salary_by_year ORDER BY 1, 2"""
            ).fetchall()
            net = Decimal("60000.25")
            self.assertEqual(
                years,
                [
                    (2030, "Employer 1", 1, net),
                    (2031, "Employer 1", 1, net),
                    (2031, "Employer 2", 1, net),
                ],
            )
            # The sheet starts in April, so March is in the year before.
            sheet = self.admin.execute(
                """SELECT line, apr, may, jun, total
                   FROM analytics.v_yearly_sheet
                   WHERE financial_year = 'FY2031-32' AND section = 'Payslip'
                     AND item IS NULL
                     AND line IN ('Gross pay', 'Deductions', 'Net pay')"""
            ).fetchall()
            self.assertEqual(
                sheet,
                [
                    (line, amount, None, amount, 2 * amount)
                    for line, amount in (
                        ("Gross pay", amounts[0]),
                        ("Deductions", amounts[6]),
                        ("Net pay", net),
                    )
                ],
            )
            review = [self.admin.execute(q).fetchall() for q in queries]
            # The year to date does not grow from June to July.
            slip = self.salary("4444444", "wide", month="July 2031")
            claim = writer.claim_statement(revision("p/salary/next"))
            self.assertTrue(writer.save_statement(claim, slip))
            lines = self.admin.execute(queries[4]).fetchall()
        self.assertEqual(
            review,
            [
                [("salary_slip", "COMPLETED", 3)],
                [(date(2031, 5, 1),)],
                [(date(2031, 3, 1),)],
                [("earning", "Sample Award", 3)],
                [],
            ],
        )
        july = date(2031, 7, 1)
        self.assertEqual(
            lines,
            [
                (july, "deduction", "income_tax"),
                (july, "deduction", "provident_fund"),
                (july, "earning", "basic"),
                (july, "earning", "house_rent"),
                (july, "earning", None),
            ],
        )
        for table in ("salary_source_tracker", "v_salary_by_month"):
            with self.assertRaises(InsufficientPrivilege):
                self.db.execute(f"SELECT * FROM source.{table}")

    def passbook(self, rows, member, **printed):
        """Read an invented passbook. Each print has its own hash."""
        from book_keeper.statement_readers.readers.epf_passbook import (
            EpfPassbookReader,
        )
        from tests.book_keeper.investment_samples import investment_context
        from tests.book_keeper.passbook_samples import passbook

        page = passbook(rows, member=f"ABCDE{member:017d}", **printed)
        result = EpfPassbookReader().read(investment_context([page]))
        return replace(
            result, pdf_sha256=sha256(result.document_key.encode()).hexdigest()
        )

    def provident(self, result):
        return self.admin.execute(
            """SELECT transaction_id, kind, share, amount, transaction_date,
                      salary_month, credited_on, source_row_locator
               FROM source.retirement_transactions
               WHERE member_group = %s ORDER BY transaction_id""",
            (result.metadata["account_group"],),
        ).fetchall()

    def test_a_newer_passbook_adds_only_the_missing_rows(self):
        from tests.book_keeper.passbook_samples import FULL, RUNNING, deposit

        later, latest = "05-04-2031 10:00:00", "05-09-2031 10:00:00"
        running = self.passbook(RUNNING, 1)
        self.assertTrue(self.save("epf-running", running))
        first = self.provident(running)
        self.assertEqual(len(first), 16)
        self.assertEqual(
            first[0][1:],
            (
                "deposit",
                "employee",
                1800,
                date(2030, 3, 31),
                date(2030, 3, 1),
                date(2030, 4, 1),
                "1",
            ),
        )
        self.assertFalse(self.save("epf-copy", running))
        full = self.passbook(FULL, 1, printed=later)
        self.assertTrue(self.save("epf-full", full))
        second = self.provident(full)
        # The saved rows keep their ids, and four months are added.
        self.assertEqual((second[:16], len(second)), (first, 24))
        closed = self.passbook(FULL, 1, interest=(900, 400, 0), printed=latest)
        self.assertTrue(self.save("epf-interest", closed))
        self.assertEqual(
            [row[1:5] for row in self.provident(closed)[24:]],
            [
                ("interest", "employee", 900, date(2031, 3, 31)),
                ("interest", "employer", 400, date(2031, 3, 31)),
            ],
        )
        # An older copy that arrives late has nothing to add.
        late = self.passbook(RUNNING[:3], 1, printed="05-07-2030 10:00:00")
        self.assertTrue(self.save("epf-late", late))
        saved = self.provident(closed)
        self.assertEqual(len(saved), 26)
        other = deposit(2030, 3, (1, 1, 1))
        for name, rows, printed in (
            ("changed", [other, *FULL[1:]], "05-10-2031 10:00:00"),
            ("gone", FULL[1:], "05-10-2031 10:00:00"),
            ("old", [other], "05-05-2030 10:00:00"),
        ):
            claim = self.writer.claim_statement(revision(f"epf-{name}"))
            with self.subTest(name):
                with self.assertRaises(StatementRevisionConflict):
                    self.writer.save_statement(
                        claim, self.passbook(rows, 1, printed=printed)
                    )
                self.assert_rolled_back(claim)
                self.assertEqual(self.provident(closed), saved)

    def test_passbook_rows_that_look_alike(self):
        from tests.book_keeper.passbook_samples import (
            RUNNING,
            claim,
            deposit,
            transfer,
        )

        row = RUNNING[0]
        self.assertTrue(self.save("epf-one", self.passbook([row], 2)))
        # The same salary month again, for example a bonus.
        twice = self.passbook([row, row], 2, printed="06-12-2030 10:00:00")
        self.assertTrue(self.save("epf-two", twice))
        self.assertEqual(
            [r[7] for r in self.provident(twice)], ["1", "1", "2", "2"]
        )
        # Another employer, a pension-only month, and money that moves.
        other = self.passbook(
            [
                deposit(2030, 3, (0, 0, 1250)),
                transfer("Apr-2030", "01-06-2030", (5000, 3000, 0)),
                claim("Jun-2030", "21-07-2030", (2000, 0, 0)),
            ],
            3,
        )
        self.assertTrue(self.save("epf-other", other))
        self.assertEqual(
            [r[1:6] for r in self.provident(other)],
            [
                ("transfer", "employee", 5000, date(2030, 6, 1), None),
                ("transfer", "employer", 3000, date(2030, 6, 1), None),
                ("withdrawal", "employee", 2000, date(2030, 7, 21), None),
            ],
        )

    def test_typed_epf_rows_are_linked_before_a_passbook(self):
        from psycopg.errors import (
            CheckViolation,
            InsufficientPrivilege,
            RaiseException,
            UniqueViolation,
        )

        from book_keeper.database_writer.aurora_writer import (
            PassbookNotLinkedError,
        )
        from tests.book_keeper.passbook_samples import RUNNING

        result = self.passbook(RUNNING[:1], 4)
        member = result.metadata["account_group"]
        typed = """INSERT INTO source.retirement_transactions
            (account, transaction_date, salary_month, kind, share, amount)
            VALUES ('epf', '2030-03-31', '2030-03-01', 'deposit', %s, %s)
            RETURNING transaction_id"""
        ids = [
            self.admin.execute(typed, values).fetchone()[0]
            for values in (("employee", 1800), ("employer", 550))
        ]
        link = """UPDATE source.retirement_transactions
            SET member_group = %s, passbook_year = %s, credited_on = %s
            WHERE transaction_id = ANY(%s)"""
        try:
            with self.assertRaises(UniqueViolation):
                self.admin.execute(typed, ("employee", 1))
            claim = self.writer.claim_statement(revision("epf-typed"))
            # Without an account, and then without the printed date.
            for _ in range(2):
                with self.assertRaises(PassbookNotLinkedError):
                    self.writer.save_statement(claim, result)
                self.assert_rolled_back(claim)
                self.admin.execute(link, (member, 2030, None, ids))
            for values in (
                (None, 2030, None),
                (member, None, None),
                (member, 2030, "2030-03-31"),
                ("x", 2030, None),
            ):
                with self.subTest(values), self.assertRaises(CheckViolation):
                    self.admin.execute(link, (*values, ids))
            self.admin.execute(link, (member, 2030, "2030-04-01", ids))
            # Nothing is missing any more, so nothing is added.
            self.assertTrue(self.writer.save_statement(claim, result))
            self.assertEqual([r[0] for r in self.provident(result)], ids)
        finally:
            self.admin.execute(
                """DELETE FROM source.retirement_transactions
                   WHERE transaction_id = ANY(%s)""",
                (ids,),
            )
        self.assertTrue(self.save("epf-guard", self.passbook(RUNNING[:1], 5)))
        for sql in (
            "SELECT notes FROM source.retirement_transactions",
            "DELETE FROM source.retirement_transactions",
            "UPDATE source.retirement_transactions SET amount = 1",
        ):
            with self.assertRaises(InsufficientPrivilege):
                self.db.execute(sql)
        # A saved passbook cannot gain rows outside a claim.
        with self.assertRaisesRegex(RaiseException, "active PDF claim"):
            self.admin.execute("""INSERT INTO source.retirement_transactions
                    (account, transaction_date, kind, share, amount,
                     statement_uuid, source_row_locator, member_group,
                     passbook_year, credited_on)
                SELECT account, transaction_date, kind, share, amount,
                       statement_uuid, '99', member_group, passbook_year,
                       credited_on
                FROM source.retirement_transactions
                WHERE statement_uuid IS NOT NULL LIMIT 1""")

    def test_passbook_months_find_their_slip(self):
        """A slip can arrive later, and a month can have two rows."""
        from ledger.storage.assets import SOURCES
        from tests.book_keeper.passbook_samples import deposit

        rows = [
            deposit(2032, 5, (4000, 550, 0)),
            deposit(2032, 5, (2000, 9, 0)),
        ]
        result = self.passbook(
            rows, 6, year=2032, printed="05-12-2032 10:00:00"
        )
        self.assertTrue(self.save("epf-slip", result))
        check = """SELECT amount, slip_amount, salary_statement_uuid::text
            FROM source.v_epf_salary_check
            WHERE share = 'employee' AND salary_month = '2032-05-01'"""
        ids = [row[0] for row in self.provident(result)]

        def slips():
            cursor = self.admin.execute(SOURCES["retirement"])
            names = [column.name for column in cursor.description]
            found = [dict(zip(names, row)) for row in cursor]
            return {
                str(row["salary_statement_uuid"])
                for row in found
                if row["transaction_id"] in ids
            }

        self.assertEqual(
            self.admin.execute(check).fetchall(), [(6000, None, None)]
        )
        self.assertEqual(slips(), {"None"})
        slip = self.writer.claim_statement(revision("epf-may-slip"))
        self.assertTrue(
            self.writer.save_statement(
                slip, self.salary("9090909", month="May 2032")
            )
        )
        uuid = str(slip.statement_uuid)
        self.assertEqual(
            self.admin.execute(check).fetchall(), [(6000, 6000, uuid)]
        )
        self.assertEqual(slips(), {uuid})

    def test_concurrent_passbooks(self):
        """Two prints of one year at once must not add a row twice."""
        from tests.book_keeper.passbook_samples import FULL, RUNNING

        prints = [
            self.passbook(RUNNING, 7),
            self.passbook(FULL, 7, printed="05-04-2031 10:00:00"),
        ]
        barrier = Barrier(2, timeout=10)

        def compete(index):
            with self.connect() as db:
                writer = AuroraWriter(LocalClient(db))
                claim = writer.claim_statement(revision(f"epf-race-{index}"))
                barrier.wait()
                return writer.save_statement(claim, prints[index])

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(list(pool.map(compete, [0, 1])), [True, True])
        self.assertEqual(len(self.provident(prints[1])), 24)

    def test_investment_failures_leave_no_rows(self):
        """Fail after the trades, and in the last of three asset batches."""
        from psycopg.errors import CheckViolation

        note, cas = investments("failure")
        bad_charge = replace(note.charges[-1], amount=Decimal(1))
        bad_asset = replace(cas.assets[0], units=Decimal(-1))
        many = cas.assets * 201
        for name, broken, good in (
            ("note", replace(note, charges=(bad_charge,)), note),
            (
                "cas",
                replace(cas, assets=(*many[:200], bad_asset)),
                replace(cas, assets=many[:201]),
            ),
        ):
            claim = self.writer.claim_statement(revision(f"failed-{name}"))
            with self.assertRaises(CheckViolation):
                self.writer.save_statement(claim, broken)
            self.assert_rolled_back(claim)
            self.assertTrue(self.writer.save_statement(claim, good))
        self.assertEqual(self.rows("asset_source_tracker", cas), 201)

    def test_investment_rows_need_an_active_claim(self):
        from psycopg.errors import RaiseException

        note, cas = investments("claims")
        pension = self.pension("666666666666")
        for name, result in (
            ("note", note),
            ("cas", cas),
            ("pension", pension),
            ("salary", self.salary("6666666")),
        ):
            lost = self.writer.claim_statement(revision(f"lost-{name}"))
            self.admin.execute(
                """UPDATE source.bookkeeper_tracker SET lease_expires_at=now()
                   WHERE statement_uuid = %s""",
                (lost.statement_uuid,),
            )
            with self.assertRaises(StatementPersistenceError):
                self.writer.save_statement(lost, result)
            self.assert_rolled_back(lost)
            self.assertTrue(self.save(f"held-{name}", result))
        # A completed statement cannot gain rows, even in its own table.
        for table in INVESTMENT_TABLES[1:]:
            with self.assertRaisesRegex(RaiseException, "active PDF claim"):
                self.admin.execute(f"""INSERT INTO source.{table}
                        SELECT (jsonb_populate_record(
                            r, '{{"source_row_locator": "999"}}'
                        )).* FROM source.{table} r LIMIT 1""")

    def test_writer_cannot_read_or_change_investment_rows(self):
        from psycopg.errors import InsufficientPrivilege

        for table in INVESTMENT_TABLES:
            for sql in (
                "SELECT raw_cells FROM source.{}",
                "DELETE FROM source.{}",
                "UPDATE source.{} SET source_row_locator = '1'",
            ):
                with self.assertRaises(InsufficientPrivilege):
                    self.db.execute(sql.format(table))

    def test_recovery_refuses_a_statement_with_investment_rows(self):
        from book_keeper.recover import RecoveryBlocked, _require_cash_only

        note, cas = investments("recovery")
        client = TypedClient(self.admin)
        for name, result in (("note", note), ("cas", cas)):
            claim = self.writer.claim_statement(revision(f"recover-{name}"))
            _require_cash_only(client, None, claim.statement_uuid)
            self.assertTrue(self.writer.save_statement(claim, result))
            with self.assertRaisesRegex(
                RecoveryBlocked, "investment_rows_present"
            ):
                _require_cash_only(client, None, claim.statement_uuid)
        # Each table is enough on its own.
        for table in INVESTMENT_TABLES[1:]:
            with self.admin.transaction(force_rollback=True):
                owner = self.admin.execute(
                    f"SELECT statement_uuid FROM source.{table} LIMIT 1"
                ).fetchone()[0]
                for other in set(INVESTMENT_TABLES[1:]) - {table}:
                    self.admin.execute(
                        f"DELETE FROM source.{other} WHERE statement_uuid=%s",
                        (owner,),
                    )
                with self.assertRaises(RecoveryBlocked):
                    _require_cash_only(client, None, str(owner))

    def test_concurrent_contract_notes(self):
        note, _ = investments("race")
        barrier = Barrier(2, timeout=10)

        def compete(index):
            with self.connect() as db:
                writer = AuroraWriter(LocalClient(db))
                claim = writer.claim_statement(revision(f"note-race-{index}"))
                barrier.wait()
                return writer.save_statement(claim, note)

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(pool.map(compete, [1, 2]), [True, False])
        self.assertEqual(self.rows("trade_source_tracker", note), 4)

    def test_empty_weeks(self):
        one, two = sample("empty1", count=0), sample("empty2", count=0)
        self.assertTrue(self.save("empty1", one))
        self.assertTrue(self.save("empty2", two))
        self.assertFalse(
            self.save("empty3", replace(two, pdf_sha256="b" * 64))
        )

    def test_expired_claim(self):
        claim = self.writer.claim_statement(revision("expired"))
        self.admin.execute(
            """UPDATE source.bookkeeper_tracker SET lease_expires_at = now()
               WHERE statement_uuid = %s""",
            (claim.statement_uuid,),
        )
        with self.assertRaises(StatementPersistenceError):
            self.writer.save_statement(claim, sample("expired"))
        self.assert_rolled_back(claim)

    def test_second_batch_failure(self):
        from psycopg.errors import CheckViolation

        result = sample("rollback", count=101)
        result.transactions[-1] = replace(
            result.transactions[-1], currency="!"
        )
        batches = source_batches(result.transactions)
        self.assertEqual([len(b) for b in batches], [100, 1])
        claim = self.writer.claim_statement(revision("rollback"))
        with self.assertRaises(CheckViolation):
            self.writer.save_statement(claim, result)
        self.assert_rolled_back(claim)
        self.assertTrue(
            self.writer.save_statement(claim, sample("rollback", count=101))
        )

    def assert_rolled_back(self, claim):
        row = self.admin.execute(
            """SELECT status, document_key, statement_fingerprint, pdf_sha256,
                      (SELECT count(*) FROM source.source_tracker s
                       WHERE s.statement_uuid = b.statement_uuid)
                    + (SELECT count(*) FROM source.trade_source_tracker s
                       WHERE s.statement_uuid = b.statement_uuid)
                    + (SELECT count(*) FROM source.charge_source_tracker s
                       WHERE s.statement_uuid = b.statement_uuid)
                    + (SELECT count(*) FROM source.asset_source_tracker s
                       WHERE s.statement_uuid = b.statement_uuid)
                    + (SELECT count(*) FROM source.pension_source_tracker s
                       WHERE s.statement_uuid = b.statement_uuid)
                    + (SELECT count(*) FROM source.salary_source_tracker s
                       WHERE s.statement_uuid = b.statement_uuid)
                    + (SELECT count(*) FROM source.retirement_transactions s
                       WHERE s.statement_uuid = b.statement_uuid)
               FROM source.bookkeeper_tracker b WHERE b.statement_uuid = %s""",
            (claim.statement_uuid,),
        ).fetchone()
        self.assertEqual(row, ("IN_PROGRESS", None, None, None, 0))

    def test_concurrent_corrections(self):
        self.race("change", [True, "conflict"])

    def test_concurrent_copies(self):
        self.race("copy", [True, False])

    def race(self, case, expected):
        barrier = Barrier(2, timeout=10)

        def compete(index):
            with self.connect() as db:
                writer = AuroraWriter(LocalClient(db))
                claim = writer.claim_statement(revision(f"{case}-{index}"))
                candidate = sample(
                    f"{case}-{index}" if case == "change" else case
                )
                candidate = replace(
                    candidate, document_key=sample(case).document_key
                )
                barrier.wait()
                try:
                    return writer.save_statement(claim, candidate)
                except StatementRevisionConflict:
                    return "conflict"

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(compete, [1, 2]))
        self.assertCountEqual(outcomes, expected)
        row = self.admin.execute(
            """SELECT count(*) FROM source.source_tracker
               JOIN source.bookkeeper_tracker USING (statement_uuid)
               WHERE document_key = %s""",
            (sample(case).document_key,),
        ).fetchone()
        self.assertEqual(row, (2,))


if __name__ == "__main__":
    if sys.platform != "linux":
        sys.exit(
            "Requires Linux with PostgreSQL 16 server tools and Psycopg 3"
        )
    unittest.main(verbosity=2)
