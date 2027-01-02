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
                    "DROP OWNED BY CURRENT_USER CASCADE",
                    "DROP ROLE someone",
                    "DROP DATABASE d",
                    "DROP TYPE t",
                    "DROP SEQUENCE s",
                    "REASSIGN OWNED BY a TO b",
                    "ALTER ROLE a SUPERUSER",
                    "GRANT a TO b",
                    "SET ROLE a",
                    "ALTER SCHEMA source RENAME TO s",
                    "ALTER TABLE t SET SCHEMA s",
                    "ALTER TABLE t RENAME TO u",
                    "ALTER TABLE t DISABLE TRIGGER ALL",
                    "ALTER TABLE t DETACH PARTITION p",
                    "ALTER TYPE t DROP ATTRIBUTE a",
                    "CREATE TABLE u AS SELECT 1",
                    "CREATE EXTENSION e",
                    "CREATE RULE r AS ON INSERT TO t DO ALSO DELETE FROM u",
                    "PREPARE p AS DELETE FROM t",
                    "EXPLAIN ANALYZE DELETE FROM t",
                    "COPY t FROM PROGRAM 'x'",
                    "VACUUM FULL t",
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

    def test_drops_that_hold_no_data(self):
        for sql in (
            "DROP VIEW v",
            "DROP INDEX i",
            "DROP FUNCTION f(integer)",
            "DROP TRIGGER g ON t",
            "ALTER TABLE t DROP CONSTRAINT c",
        ):
            with self.subTest(sql=sql):
                deploy.check_migration("source/0099_new.sql", sql)

    def test_every_migration_and_review_query(self):
        root = deploy.SQL_ROOT
        migrations = sorted(root.rglob("*.sql"))
        self.assertGreaterEqual(len(migrations), 27)
        for path in migrations:
            name = path.relative_to(root).as_posix()
            with self.subTest(migration=name):
                deploy.check_migration(name, path.read_text(encoding="utf-8"))
        for path in (root.parent / "review").glob("*.sql"):
            queries = deploy.parse_sql(path.read_text(encoding="utf-8"))
            deploy.MigrationChecks()(queries)
            for query in queries:
                self.assertEqual(type(query.stmt).__name__, "SelectStmt")


class ReviewMarkerTests(TestCase):
    def test_risky_statements_need_a_matching_marker(self):
        for sql, item in (
            ("UPDATE t SET a = 1", "update"),
            (
                "WITH x AS (UPDATE t SET a = 1 RETURNING *) SELECT * FROM x",
                "update",
            ),
            (
                "INSERT INTO t VALUES (1) ON CONFLICT (a) DO UPDATE SET a = 2",
                "update",
            ),
            (
                "MERGE INTO t USING q ON t.id = q.id "
                "WHEN MATCHED THEN UPDATE SET a = 1",
                "update",
            ),
            ("ALTER TABLE t ALTER COLUMN a TYPE integer", "column type"),
            ("DO $$ BEGIN NULL; END $$", "procedural code"),
            ("CALL p()", "procedural code"),
            (
                "CREATE FUNCTION f() RETURNS int LANGUAGE sql AS 'SELECT 1'",
                "procedural code",
            ),
        ):
            with self.subTest(sql=sql):
                for text in (
                    sql,
                    f"-- Reviewed: something else\n{sql}",
                    # Only the opening comment counts.
                    f"SELECT 1;\n-- Reviewed: {item}\n{sql}",
                ):
                    with self.assertRaisesRegex(
                        ValueError, f"-- Reviewed: {item}"
                    ):
                        deploy.check_migration("source/0099_new.sql", text)
                deploy.check_migration(
                    "source/0099_new.sql",
                    f"-- Purpose.\n-- Reviewed: {item}\n\n{sql}",
                )

    def test_a_marker_lists_every_item_and_nothing_else(self):
        sql = "UPDATE t SET a = 1; ALTER TABLE t ALTER a TYPE integer;"
        name = "source/0099_new.sql"
        deploy.check_migration(
            name, f"-- Reviewed: update, column type\n{sql}"
        )
        with self.assertRaisesRegex(ValueError, "column type, update"):
            deploy.check_migration(name, f"-- Reviewed: update\n{sql}")
        with self.assertRaisesRegex(ValueError, "Remove"):
            deploy.check_migration(name, "-- Reviewed: update\nSELECT 1;")

    def test_ordinary_changes_need_no_marker(self):
        deploy.check_migration(
            "source/0099_new.sql",
            """
            CREATE TABLE t (a text);
            ALTER TABLE t ADD COLUMN b text;
            INSERT INTO t VALUES ('x') ON CONFLICT DO NOTHING;
            CREATE VIEW v AS SELECT 'UPDATE t SET a = 1' AS b FROM t;
            """,
        )

    def test_a_marker_is_required_before_a_transaction(self):
        db = object.__new__(deploy.Aurora)
        db.auth = {}
        db.begin = Mock(side_effect=AssertionError("Unexpected transaction"))
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            path = root / "source/0099_new.sql"
            path.parent.mkdir()
            path.write_text("UPDATE t SET a = 1;", encoding="utf-8")
            with patch.object(deploy, "SQL_ROOT", root):
                with self.assertRaisesRegex(ValueError, "Reviewed"):
                    db.execute_file(path)
        db.begin.assert_not_called()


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
        self.signature = deploy.PRE_TRACKING_SCHEMA_SHA256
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

    def test_a_changed_check_is_applied_again(self):
        self.exists = True
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            path = root / "quality/0001_example.sql"
            path.parent.mkdir()
            with patch.object(deploy, "SQL_ROOT", root):
                for number in (1, 2):
                    path.write_text(
                        "DROP VIEW IF EXISTS quality.v;"
                        f"CREATE VIEW quality.v AS SELECT {number}",
                        encoding="utf-8",
                    )
                    self.assertTrue(self.db.execute_file(path))
                    self.assertFalse(self.db.execute_file(path))
        self.assertEqual(len(self.history), 1)
        self.assertEqual(len(self.statements), 4)

    def test_a_check_cannot_touch_data(self):
        for sql in (
            "UPDATE quality.t SET a = 1",
            "INSERT INTO quality.t VALUES (1)",
            "CREATE TABLE quality.t (a integer)",
            "CREATE TABLE IF NOT EXISTS source.t (a integer)",
            "CREATE TABLE IF NOT EXISTS t (a integer)",
            "CREATE VIEW source.v AS SELECT 1",
            "DROP VIEW IF EXISTS source.v_statement_summary",
            "DROP VIEW IF EXISTS quality.v, source.v",
            "DROP VIEW quality.v",
            "DROP INDEX IF EXISTS source.i",
            "ALTER TABLE source.t ADD a integer",
            "GRANT SELECT ON source.t TO someone",
            "SELECT 1",
        ):
            with self.subTest(sql=sql), self.assertRaises(ValueError):
                deploy.check_migration("quality/0001_example.sql", sql)

    def test_failed_migration_is_retryable_and_stops_the_batch(self):
        self.exists = True
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            bad = root / "source/bad.sql"
            bad.parent.mkdir()
            good = bad.with_name("good.sql")
            bad.write_text("SELECT 999;", encoding="utf-8")
            good.write_text("SELECT 1;", encoding="utf-8")
            later = bad.with_name("later.sql")
            later.write_text("SELECT 2;", encoding="utf-8")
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
                        str(good),
                        str(good),
                        str(bad),
                        str(later),
                    ],
                ),
                redirect_stdout(output),
            ):
                self.assertEqual(deploy.main(), 1)
            result = json.loads(output.getvalue())
            self.assertEqual(result["failure_count"], 1)
            self.assertEqual(result["executed_count"], 1)
            self.assertEqual(result["skipped"], [str(good)])
            self.assertEqual(result["not_run"], [str(later)])
            self.assertEqual(result["not_run_count"], 1)
            self.assertEqual(set(self.history), {"source/good.sql"})
            self.assertEqual(self.statements, ["SELECT 1"])
            self.db.client.rollback_transaction.assert_called_once()
            self.assertEqual(self.db.client.commit_transaction.call_count, 2)
