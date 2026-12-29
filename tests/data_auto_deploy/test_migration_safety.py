"""Offline checks for the schema deployment runner. No AWS client is created."""

import io
import json
import sys
from contextlib import redirect_stdout
from hashlib import sha256
from importlib.util import find_spec, module_from_spec, spec_from_file_location
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import SkipTest, TestCase
from unittest.mock import Mock, patch

if find_spec("pglast") is None:
    raise SkipTest(
        "Install the schema-test dependency group to run SQL checks"
    )

# The hyphenated deployment directory is a standalone CLI, not a package.
_RUNNER = (
    Path(__file__).resolve().parents[2]
    / "personal_finance/data-auto-deploy/deploy.py"
)
_SPEC = spec_from_file_location("deploy", _RUNNER)
deploy = module_from_spec(_SPEC)
_SPEC.loader.exec_module(deploy)


class MigrationSafetyTests(TestCase):
    def test_reject_whole_file_before_begin(self):
        db = object.__new__(deploy.Aurora)
        db.auth = {}
        db.begin = Mock(side_effect=AssertionError("Unexpected transaction"))
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            path = root / "source" / "sample.sql"
            path.parent.mkdir()
            with patch.object(deploy, "SQL_ROOT", root):
                for sql in (
                    "DROP TABLE IF EXISTS t",
                    "DROP SCHEMA source CASCADE",
                    "ALTER TABLE t ADD x text, DROP COLUMN y",
                    "ALTER TABLE t DROP CONSTRAINT name CASCADE",
                    "TRUNCATE TABLE t",
                    "DELETE FROM t WHERE id = 1",
                    "WITH x AS (DELETE FROM t RETURNING *) SELECT * FROM x",
                    "MERGE INTO t USING q ON t.id=q.id WHEN MATCHED THEN DELETE",
                    "COMMIT",
                ):
                    with self.subTest(sql=sql):
                        path.write_text("SELECT 1;\n" + sql, encoding="utf-8")
                        with self.assertRaisesRegex(
                            ValueError, "runner|migrations"
                        ):
                            db.execute_file(path)
        db.begin.assert_not_called()

    def test_data_preserving_schema_changes_and_literals(self):
        deploy.MigrationChecks()(deploy.parse_sql("""
            -- DROP TABLE t
            ALTER TABLE t ADD COLUMN note text;
            ALTER TABLE t ALTER COLUMN queue_arn DROP NOT NULL;
            SELECT 'DELETE FROM t';
        """))

    def test_pending_migrations_and_review_queries(self):
        root = deploy.SQL_ROOT
        for name in (
            "0008_statement_identity_and_message_trace.sql",
            "0009_add_tracker_document_type.sql",
            "0010_create_transaction_notifications.sql",
            "0011_index_transaction_notifications.sql",
            "0012_grant_transaction_notifications.sql",
            "0013_limit_statement_summary_to_statements.sql",
            "0014_add_document_key.sql",
            "0015_add_investment_email.sql",
            "0016_create_trade_source_tracker.sql",
            "0017_create_charge_source_tracker.sql",
            "0018_create_asset_source_tracker.sql",
            "0019_create_pension_source_tracker.sql",
            "0020_create_salary_source_tracker.sql",
            "0021_create_metal_tables.sql",
            "0022_create_bond_tables.sql",
            "0023_create_retirement_transactions.sql",
            "0024_create_share_plan_transactions.sql",
            "0025_create_us_transactions.sql",
            "0026_create_loan_payments.sql",
            "0027_create_holding_changes.sql",
        ):
            migration = root / "source" / name
            deploy.MigrationChecks()(
                deploy.parse_sql(migration.read_text(encoding="utf-8"))
            )
        for path in (root.parent / "review").glob("*.sql"):
            queries = deploy.parse_sql(path.read_text(encoding="utf-8"))
            deploy.MigrationChecks()(queries)
            for query in queries:
                self.assertEqual(type(query.stmt).__name__, "SelectStmt")


class FailureDescriptionTests(TestCase):
    def describe(self, message):
        return deploy.describe_failure(
            deploy.ClientError(
                {
                    "Error": {
                        "Code": "DatabaseErrorException",
                        "Message": message,
                    }
                },
                "ExecuteStatement",
            )
        )

    def test_row_values_are_withheld(self):
        for message in (
            'ERROR: invalid input syntax: "PRIVATE"; SQLState: 22P02',
            "ERROR: duplicate key\n  Detail: Key (a)=(PRIVATE) already "
            "exists.; SQLState: 23505",
            "ERROR: PRIVATE",
            # Only the state at the end counts, not one inside the data.
            "ERROR: PRIVATE SQLState: 42601 PRIVATE; SQLState: 22P02",
        ):
            with self.subTest(message=message):
                description = self.describe(message)
                self.assertNotIn("PRIVATE", description)
                self.assertIn("message withheld", description)
        self.assertIn("SQLState 22P02", description)

    def test_errors_about_the_sql_keep_their_message(self):
        description = self.describe(
            'ERROR: column "note" does not exist\n  Position: 8; '
            "SQLState: 42703"
        )
        self.assertIn("SQLState 42703", description)
        self.assertIn('column "note" does not exist', description)


class MigrationHistoryTests(TestCase):
    def setUp(self):
        self.db = object.__new__(deploy.Aurora)
        self.db.auth = {}
        self.db.database = "test"
        self.db.begin = Mock(return_value="transaction")
        self.db.client = Mock()
        self.db.client.execute_statement.side_effect = self.execute
        self.history = {}
        self.exists = False
        self.signature = deploy.SOURCE_SIGNATURE
        self.unknown_identity = False
        self.statements = []
        self.migration = next((deploy.SQL_ROOT / "source").glob("0008*.sql"))

    def execute(self, *, transactionId, database, sql, parameters):
        self.assertEqual(transactionId, "transaction")
        values = {v["name"]: v["value"]["stringValue"] for v in parameters}
        parsed = sql
        for key in values:
            parsed = parsed.replace(":" + key, "'parameter'")
        deploy.parse_sql(parsed)
        statement = " ".join(sql.split())
        if "pg_advisory_xact_lock" in statement:
            return {}
        if "to_regclass('deployment.schema_migrations')" in statement:
            return {"records": [[{}]] if self.exists else []}
        if sql == deploy.SIGNATURE_SQL:
            return {"records": [[{"stringValue": self.signature}]]}
        if "to_regclass('source.bookkeeper_active_fingerprint')" in statement:
            return {"records": [[{}]] if self.unknown_identity else []}
        if statement.startswith("CREATE TABLE deployment.schema_migrations"):
            self.exists = True
        elif statement.startswith("SELECT checksum"):
            value = self.history.get(values["path"])
            return {"records": [[{"stringValue": value}]] if value else []}
        elif statement.startswith("INSERT INTO deployment.schema_migrations"):
            if "baseline" in values:
                self.history.update(json.loads(values["baseline"]))
            else:
                self.history[values["path"]] = values["checksum"]
        elif statement == "SELECT 999":
            raise ValueError("simulated SQL failure")
        elif not statement.startswith(("CREATE SCHEMA", "SET LOCAL")):
            self.statements.append(statement)
        return {}

    def test_first_push_skips_verified_manual_migrations_only(self):
        self.assertFalse(self.db.execute_file(self.migration))
        self.assertEqual(self.statements, [])
        self.assertEqual(len(self.history), 7)
        for name, checksum in self.history.items():
            sql = (deploy.SQL_ROOT / name).read_text(encoding="utf-8")
            self.assertEqual(checksum, sha256(sql.encode()).hexdigest())
        self.assertTrue(
            self.db.execute_file(
                deploy.SQL_ROOT / "source/0007_create_statement_summary.sql"
            )
        )
        self.assertFalse(self.db.execute_file(self.migration))
        self.assertEqual(len(self.statements), 2)
        self.assertIn(
            "CREATE VIEW source.v_statement_summary", self.statements[0]
        )
        self.assertIn("COMMENT ON COLUMN", self.statements[1])
        self.db.client.rollback_transaction.assert_not_called()

    def test_clean_database_executes_once(self):
        self.signature = None
        self.assertTrue(
            self.db.execute_file(self.migration, revision="commit")
        )
        count = len(self.statements)
        self.assertGreater(count, 0)
        self.assertFalse(self.db.execute_file(self.migration))
        self.assertEqual(len(self.statements), count)
        self.assertEqual(len(self.history), 1)

    def test_drifted_legacy_schema_requires_review(self):
        self.signature = "different"
        self.unknown_identity = True
        with self.assertRaisesRegex(ValueError, "untracked"):
            self.db.execute_file(self.migration)
        self.db.client.rollback_transaction.assert_called_once()
        self.assertEqual(self.statements, [])

    def test_changed_contents_fail_and_crlf_is_portable(self):
        self.exists = True
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            with patch.object(deploy, "SQL_ROOT", root):
                for schema in ("source", "ledger"):
                    path = root / schema / "0010_example.sql"
                    path.parent.mkdir()
                    path.write_bytes(b"SELECT 1;\r\n")
                    self.assertTrue(self.db.execute_file(path))
                    path.write_bytes(b"SELECT 1;\n")
                    self.assertFalse(self.db.execute_file(path))
                    path.write_bytes(b"SELECT 2;\n")
                    with self.assertRaisesRegex(
                        ValueError, "Applied migration changed"
                    ):
                        self.db.execute_file(path)
        self.assertEqual(len(self.history), 2)
        self.assertEqual(self.statements, ["SELECT 1", "SELECT 1"])

    def test_failed_migration_is_retryable_and_batch_continues(self):
        self.exists = True
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            bad = root / "source/bad.sql"
            bad.parent.mkdir()
            good = bad.with_name("good.sql")
            bad.write_text("SELECT 999;", encoding="utf-8")
            good.write_text("SELECT 1;", encoding="utf-8")
            output = io.StringIO()
            with (
                patch.object(deploy, "SQL_ROOT", root),
                patch.object(deploy, "Aurora", return_value=self.db),
                patch.object(
                    sys,
                    "argv",
                    [
                        "deploy.py",
                        "--revision",
                        "abc",
                        "--",
                        str(bad),
                        str(good),
                        str(good),
                    ],
                ),
                redirect_stdout(output),
            ):
                self.assertEqual(deploy.main(), 1)
            result = json.loads(output.getvalue())
            self.assertEqual(result["failure_count"], 1)
            self.assertEqual(result["executed_count"], 1)
            self.assertEqual(result["skipped"], [str(good)])
            self.assertNotIn("source/bad.sql", self.history)
            self.db.client.rollback_transaction.assert_called_once()
            self.assertEqual(self.db.client.commit_transaction.call_count, 2)
