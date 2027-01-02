"""Apply pending SQL files in order and report skips and failures."""

import argparse
import json
import os
import re
from contextlib import suppress
from hashlib import sha256
from pathlib import Path
from time import sleep

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from pglast import parse_sql, split
from pglast.enums import (
    AlterTableType,
    CmdType,
    DropBehavior,
    ObjectType,
    OnConflictAction,
)
from pglast.parser import ParseError
from pglast.visitors import Visitor

SQL_ROOT = Path(__file__).resolve().parent / "sql"
SCHEMAS = {"source", "ledger", "analytics", "quality"}
# These files hold checks, not data. A changed file is applied again, so it can
# contain only statements that are safe to repeat.
REPEATABLE = "quality"
FILE_ERRORS = (BotoCoreError, ClientError, OSError, ParseError, ValueError)

# One-time import for the verified dev schema before tracking began. The numbers
# are not a high-water mark: 0007 was never applied. Pin historical content
# independently of the checkout so edits cannot silently become the baseline.
SOURCE_BASELINE = {
    "source/0001_create_bookkeeper_messages.sql": "ff43a064d2b45d4205a7b42e3c03ec59ade448cbe82a82aea3149ad31b1bae44",
    "source/0002_create_bookkeeper_tracker.sql": "0bf9c6abea5338b8c78d088d2cccab76801528840607cc5317677ed072689f3a",
    "source/0003_create_source_tracker.sql": "761282ad1ad43d959ed72cbe32e7ab4f1750232de82e945e7a5b431eb13a5994",
    "source/0004_track_bookkeeper_message_processing.sql": "aebb860faf2225ccbacf910eba018690fdbd1a13f784ff67253389f4579a6dbd",
    "source/0005_grant_bookkeeper_writer.sql": "3d81c90bd344069137efb84c9e8456b9c75737033340dd7f2ae8ddd8c19e01a5",
    "source/0006_extend_statement_and_transaction_fields.sql": "20da5327d0fc171896588f60c824b83f9ed80139989f89f229103be3b463ec49",
    "source/0008_statement_identity_and_message_trace.sql": "c6cb4cb9ebbf4174bf6d6a40905a756c499378a0037d0f16f2ae2d33c989bbcc",
}
# Not a secret. This is a hash of the table structure that those files create. It
# is used only when a database has no migration history yet.
PRE_TRACKING_SCHEMA_SHA256 = (
    "dba7ccd6d26a54ac708d7c98b43a524327047f8e3480b623a18bf6b536031ccc"
)
# A file can hold only these statements. Anything else is refused, also when it
# looks harmless, so a new kind is added here on purpose.
ALLOWED_STATEMENTS = {
    "AlterTableStmt",
    "CallStmt",
    "CommentStmt",
    "CreateFunctionStmt",
    "CreateStmt",
    "CreateTrigStmt",
    "DoStmt",
    "DropStmt",
    "GrantStmt",
    "IndexStmt",
    "InsertStmt",
    "MergeStmt",
    "SelectStmt",
    "UpdateStmt",
    "ViewStmt",
}
ALLOWED_TABLE_CHANGES = {
    AlterTableType.AT_AddColumn,
    AlterTableType.AT_AddConstraint,
    AlterTableType.AT_AlterColumnType,
    AlterTableType.AT_ColumnDefault,
    AlterTableType.AT_DropConstraint,
    AlterTableType.AT_DropNotNull,
    AlterTableType.AT_SetNotNull,
    AlterTableType.AT_ValidateConstraint,
}
# They hold no stored data.
ALLOWED_DROPS = {
    ObjectType.OBJECT_FUNCTION,
    ObjectType.OBJECT_INDEX,
    ObjectType.OBJECT_TRIGGER,
    ObjectType.OBJECT_VIEW,
}
# Statements that the checks cannot prove safe. A file that has any of them must
# name them in its opening comment, such as "-- Reviewed: update, column type".
UPDATE = "update"
COLUMN_TYPE = "column type"
PROCEDURAL_CODE = "procedural code"
# These files came before that rule. Applied files cannot be edited, so their
# contents are listed here. Never add a new file.
REVIEWED_BEFORE_MARKERS = {
    "source/0005_grant_bookkeeper_writer.sql": {PROCEDURAL_CODE},
    "source/0008_statement_identity_and_message_trace.sql": {
        PROCEDURAL_CODE,
        UPDATE,
    },
    "source/0014_add_document_key.sql": {PROCEDURAL_CODE},
    "source/0015_add_investment_email.sql": {PROCEDURAL_CODE},
    "source/0016_create_trade_source_tracker.sql": {PROCEDURAL_CODE},
}
# Use a fixed search path so PostgreSQL renders object names consistently.
SIGNATURE_SQL = """
WITH objects AS (
    SELECT c.oid, c.relname FROM pg_class c
    JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = 'source' AND c.relkind = 'r'
      AND c.relname IN ('bookkeeper_messages','bookkeeper_tracker','source_tracker')
), definitions AS (
    SELECT concat_ws('|','column',o.relname,a.attnum,a.attname,
                     format_type(a.atttypid,a.atttypmod),a.attnotnull,
                     a.attidentity,a.attgenerated,pg_get_expr(d.adbin,d.adrelid)) AS def
    FROM objects o JOIN pg_attribute a ON a.attrelid=o.oid
    LEFT JOIN pg_attrdef d ON d.adrelid=o.oid AND d.adnum=a.attnum
    WHERE a.attnum > 0 AND NOT a.attisdropped
    UNION ALL
    SELECT concat_ws('|','constraint',o.relname,c.conname,pg_get_constraintdef(c.oid))
    FROM objects o JOIN pg_constraint c ON c.conrelid=o.oid
    UNION ALL
    SELECT concat_ws('|','index',i.indisvalid,pg_get_indexdef(i.indexrelid))
    FROM objects o JOIN pg_index i ON i.indrelid=o.oid
    UNION ALL
    SELECT concat_ws('|','trigger',t.tgenabled,pg_get_triggerdef(t.oid))
    FROM objects o JOIN pg_trigger t ON t.tgrelid=o.oid WHERE NOT t.tgisinternal
    UNION ALL
    SELECT pg_get_functiondef(p.oid) FROM pg_proc p
    JOIN pg_namespace n ON n.oid=p.pronamespace
    WHERE n.nspname='source' AND p.proname IN ('prepare_statement','guard_source_statement')
    UNION ALL
    SELECT concat_ws('|','grant',table_name,privilege_type)
    FROM information_schema.role_table_grants
    WHERE table_schema='source' AND grantee='bookkeeper_writer'
    UNION ALL
    SELECT concat_ws('|','usage',has_schema_privilege(r.oid,n.oid,'USAGE'),
                     has_sequence_privilege(r.oid,c.oid,'USAGE'))
    FROM pg_roles r CROSS JOIN pg_namespace n JOIN pg_class c ON c.relnamespace=n.oid
    WHERE r.rolname='bookkeeper_writer' AND n.nspname='source'
      AND c.relname='source_tracker_source_record_id_seq' AND c.relkind='S'
)
SELECT encode(sha256(convert_to(string_agg(def,chr(10) ORDER BY def COLLATE "C"),'UTF8')), 'hex')
FROM definitions
"""


def _parameters(**values):
    return [
        {"name": key, "value": {"stringValue": value}}
        for key, value in values.items()
    ]


def _bootstrap(execute):
    """Serialize the initial history import and each check/apply transaction."""
    execute("SELECT 1 FROM pg_catalog.pg_advisory_xact_lock(127892, 1)")
    exists = execute(
        "SELECT 1 WHERE pg_catalog.to_regclass('deployment.schema_migrations') IS NOT NULL"
    )
    if exists.get("records"):
        return
    execute("SET LOCAL search_path TO pg_catalog")
    signature = execute(SIGNATURE_SQL)["records"][0][0].get("stringValue")
    if signature != PRE_TRACKING_SCHEMA_SHA256 and execute("""
        SELECT 1 WHERE to_regclass('source.bookkeeper_active_fingerprint') IS NOT NULL
    """).get("records"):
        raise ValueError(
            "Found untracked statement identity objects with a different "
            "schema. Verify the existing migrations before deployment."
        )
    execute("CREATE SCHEMA IF NOT EXISTS deployment")
    execute("""
        CREATE TABLE deployment.schema_migrations (
            path text PRIMARY KEY,
            checksum text NOT NULL,
            recorded_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            revision text,
            imported boolean NOT NULL DEFAULT false
        )
    """)
    if signature == PRE_TRACKING_SCHEMA_SHA256:
        execute(
            """
            INSERT INTO deployment.schema_migrations (path, checksum, imported)
            SELECT key, value, true FROM jsonb_each_text(CAST(:baseline AS jsonb))
        """,
            baseline=json.dumps(SOURCE_BASELINE),
        )


def _already_applied(execute, name, checksum):
    """Return whether these contents have run. Only checks can change."""
    rows = execute(
        "SELECT checksum FROM deployment.schema_migrations WHERE path = :path",
        path=name,
    )["records"]
    if not rows:
        return False
    if rows[0][0]["stringValue"] != checksum:
        if name.startswith(f"{REPEATABLE}/"):
            return False
        raise ValueError(
            "Applied migration changed. Restore it and add a new SQL file."
        )
    return True


class MigrationChecks(Visitor):
    """Check parsed SQL, including nested CTEs, before starting a transaction.

    Statements that could delete stored data are rejected. Those that could
    change it, or hide such a change, are collected in ``needs_review``. This
    does not inspect procedural bodies, dynamic SQL or data conversions.
    ``check_migration`` also refuses every kind of statement that is not in
    ``ALLOWED_STATEMENTS``.
    """

    def __init__(self):
        super().__init__()
        self.needs_review = set()

    def visit_UpdateStmt(self, ancestors, node):
        self.needs_review.add(UPDATE)

    def visit_OnConflictClause(self, ancestors, node):
        if node.action == OnConflictAction.ONCONFLICT_UPDATE:
            self.needs_review.add(UPDATE)

    def visit_DoStmt(self, ancestors, node):
        self.needs_review.add(PROCEDURAL_CODE)

    def visit_CallStmt(self, ancestors, node):
        self.needs_review.add(PROCEDURAL_CODE)

    def visit_CreateFunctionStmt(self, ancestors, node):
        self.needs_review.add(PROCEDURAL_CODE)

    def visit_TransactionStmt(self, ancestors, node):
        raise ValueError(
            "The runner manages transaction control for each file"
        )

    def visit_DeleteStmt(self, ancestors, node):
        raise ValueError("Automatic migrations cannot delete rows")

    def visit_TruncateStmt(self, ancestors, node):
        raise ValueError("Automatic migrations cannot truncate tables")

    def visit_MergeWhenClause(self, ancestors, node):
        if node.commandType == CmdType.CMD_DELETE:
            raise ValueError(
                "Automatic migrations cannot delete rows via MERGE"
            )
        if node.commandType == CmdType.CMD_UPDATE:
            self.needs_review.add(UPDATE)

    def visit_DropStmt(self, ancestors, node):
        if (
            node.behavior == DropBehavior.DROP_CASCADE
            or node.removeType not in ALLOWED_DROPS
        ):
            raise ValueError("Automatic migrations cannot drop stored data")

    def visit_AlterTableCmd(self, ancestors, node):
        if (
            node.subtype == AlterTableType.AT_DropColumn
            or node.behavior == DropBehavior.DROP_CASCADE
        ):
            raise ValueError(
                "Automatic migrations cannot drop columns or cascade"
            )
        if node.subtype not in ALLOWED_TABLE_CHANGES:
            kind = AlterTableType(node.subtype).name.removeprefix("AT_")
            raise ValueError(
                f"Automatic migrations cannot change a table with {kind}"
            )
        if node.subtype == AlterTableType.AT_AlterColumnType:
            self.needs_review.add(COLUMN_TYPE)


def reviewed_items(sql):
    """Return what the opening comment of a file says was reviewed."""
    for line in sql.splitlines():
        if line.strip() and not line.startswith("--"):
            break
        if line.startswith("-- Reviewed:"):
            items = line.removeprefix("-- Reviewed:").split(",")
            return {item.strip() for item in items}
    return set()


def check_repeatable(statements):
    """Allow only what can run twice and cannot reach another schema."""
    for raw in statements:
        node = raw.stmt
        kind = type(node).__name__
        if kind == "ViewStmt":
            names = [node.view.schemaname]
        elif kind == "CreateStmt" and node.if_not_exists:
            names = [node.relation.schemaname]
        elif (
            kind == "DropStmt"
            and node.removeType == ObjectType.OBJECT_VIEW
            and node.missing_ok
        ):
            names = [target[0].sval for target in node.objects]
        else:
            names = []
        if not names or set(names) != {REPEATABLE}:
            raise ValueError(
                "A quality file can only create or drop quality views, and "
                "create quality tables with IF NOT EXISTS"
            )


def check_migration(name, sql):
    """Reject a file that is unsafe or has not recorded its review."""
    checks = MigrationChecks()
    statements = parse_sql(sql)
    checks(statements)
    for raw in statements:
        kind = type(raw.stmt).__name__
        if kind not in ALLOWED_STATEMENTS:
            raise ValueError(f"Automatic migrations cannot use {kind}")
    if name.startswith(f"{REPEATABLE}/"):
        check_repeatable(statements)
    reviewed = REVIEWED_BEFORE_MARKERS.get(name) or reviewed_items(sql)
    if checks.needs_review != reviewed:
        expected = ", ".join(sorted(checks.needs_review))
        raise ValueError(
            f'Review this file, then start it with "-- Reviewed: {expected}"'
            if expected
            else "Remove the Reviewed comment. Nothing here needs it"
        )


class Aurora:
    """Connect to Aurora through the Data API and execute one file at a time."""

    def __init__(self) -> None:
        keys = ("region", "cluster_arn", "database_name", "secret_arn")
        try:
            config = json.loads(os.environ["AURORA_CONNECTION"])
            region, cluster, database, secret = (config[key] for key in keys)
        except KeyError, TypeError, ValueError:
            raise ValueError(
                "AURORA_CONNECTION requires region, cluster_arn, database_name, and secret_arn"
            ) from None
        if not all(
            isinstance(config[key], str) and config[key].strip()
            for key in keys
        ):
            raise ValueError(
                "AURORA_CONNECTION values must be nonempty strings"
            )

        self.database = database
        self.auth = {"resourceArn": cluster, "secretArn": secret}
        self.client = boto3.client(
            "rds-data",
            region_name=region,
            config=Config(read_timeout=60, retries={"total_max_attempts": 1}),
        )

    def begin(self) -> str:
        """Wait briefly for an auto-paused Aurora writer to resume."""
        for attempt in range(6):
            try:
                response = self.client.begin_transaction(
                    **self.auth, database=self.database
                )
                return response["transactionId"]
            except ClientError as exc:
                if (
                    attempt == 5
                    or exc.response["Error"]["Code"]
                    != "DatabaseResumingException"
                ):
                    raise
                sleep(5)

    def execute_file(self, path: Path, *, revision: str = "") -> bool:
        """Return True for a new migration and False for an exact replay."""
        path = path.resolve()
        schema = next(
            (name for name in SCHEMAS if path.is_relative_to(SQL_ROOT / name)),
            None,
        )
        if schema is None:
            raise ValueError(
                "File is outside the sql folders for the known schemas"
            )

        if path.suffix != ".sql":
            raise ValueError("Expected a .sql file")
        name = path.relative_to(SQL_ROOT).as_posix()
        # read_text normalizes CRLF and LF identically on Windows and Linux.
        sql = path.read_text(encoding="utf-8")
        checksum = sha256(sql.encode("utf-8")).hexdigest()
        statements = split(sql)
        if not statements:
            raise ValueError("File contains no SQL statements")
        check_migration(name, sql)

        transaction = {**self.auth, "transactionId": self.begin()}

        def execute(statement, **values):
            return self.client.execute_statement(
                **transaction,
                database=self.database,
                sql=statement,
                parameters=_parameters(**values),
            )

        try:
            _bootstrap(execute)
            skipped = _already_applied(execute, name, checksum)
            if not skipped:
                execute(f'CREATE SCHEMA IF NOT EXISTS "{schema}"')
                execute(f'SET LOCAL search_path TO "{schema}", pg_catalog')
                for statement in statements:
                    execute(statement)
                execute(
                    """
                    INSERT INTO deployment.schema_migrations
                        (path, checksum, revision)
                    VALUES (:path, :checksum, NULLIF(:revision, ''))
                    ON CONFLICT (path) DO UPDATE
                    SET checksum = EXCLUDED.checksum,
                        revision = EXCLUDED.revision,
                        recorded_at = CURRENT_TIMESTAMP
                """,
                    path=name,
                    checksum=checksum,
                    revision=revision,
                )
            self.client.commit_transaction(**transaction)
            return not skipped
        except BaseException:
            with suppress(BotoCoreError, ClientError):
                self.client.rollback_transaction(**transaction)
            raise


def describe_failure(exc: Exception) -> str:
    """Describe a failure without repeating row values in workflow logs.

    Only class 42 errors, such as a syntax error or an unknown column, keep
    their message. They describe the committed SQL, not the stored data.
    """
    if isinstance(exc, ClientError):
        code = exc.response["Error"]["Code"]
        description = f"{exc.operation_name}: {code}"
        if code == "DatabaseErrorException":
            message = exc.response["Error"].get("Message", "")
            state = re.search(r"SQLState: ([0-9A-Z]{5})\s*$", message)
            if state is None:
                return f"{description}: message withheld"
            description += f": SQLState {state[1]}"
            if state[1].startswith("42"):
                first_line = message.partition("\n")[0]
                description += f": {first_line[:400]}"
            else:
                description += ", message withheld"
        return description
    if isinstance(exc, OSError):
        return exc.strerror or type(exc).__name__
    if isinstance(exc, BotoCoreError):
        return type(exc).__name__
    return str(exc)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--revision", default="", help="Source commit for new migrations."
    )
    parser.add_argument(
        "files", type=Path, nargs="+", help="SQL files in execution order."
    )
    args = parser.parse_args()
    files = args.files
    failures = []
    skipped = []
    not_run = []
    executed = 0

    try:
        aurora = Aurora()
    except FILE_ERRORS as exc:
        description = describe_failure(exc)
        failures = [
            {"file": str(path), "description": description} for path in files
        ]
    else:
        for index, path in enumerate(files):
            try:
                if aurora.execute_file(path, revision=args.revision):
                    executed += 1
                else:
                    skipped.append(str(path))
            except FILE_ERRORS as exc:
                failures.append(
                    {"file": str(path), "description": describe_failure(exc)}
                )
                # A later file can depend on this one.
                not_run = [str(later) for later in files[index + 1 :]]
                break

    print(
        json.dumps(
            {
                "status": (
                    "failed"
                    if failures
                    else ("executed" if executed else "skipped")
                ),
                "executed_count": executed,
                "skipped_count": len(skipped),
                "skipped": skipped,
                "failure_count": len(failures),
                "failures": failures,
                "not_run_count": len(not_run),
                "not_run": not_run,
            },
            indent=2,
        )
    )
    return int(bool(failures))


if __name__ == "__main__":
    raise SystemExit(main())
