"""Execute the supplied SQL files in order and report every failure."""

import argparse
import json
import os
from contextlib import suppress
from pathlib import Path
from time import sleep

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from pglast import parse_sql, split
from pglast.ast import TransactionStmt
from pglast.parser import ParseError

SQL_ROOT = Path(__file__).resolve().parent / "sql"
SCHEMAS = {"source", "ledger", "analytics"}
FILE_ERRORS = (BotoCoreError, ClientError, OSError, ParseError, ValueError)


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

    def execute_file(self, path: Path) -> None:
        path = path.resolve()
        schema = next(
            (name for name in SCHEMAS if path.is_relative_to(SQL_ROOT / name)),
            None,
        )
        if schema is None:
            raise ValueError(
                "File is outside sql/source, sql/ledger, and sql/analytics"
            )

        sql = path.read_text(encoding="utf-8")
        statements = split(sql)
        if not statements:
            raise ValueError("File contains no SQL statements")
        if any(
            isinstance(node.stmt, TransactionStmt) for node in parse_sql(sql)
        ):
            raise ValueError(
                "The runner manages transaction control for each file"
            )

        transaction = {**self.auth, "transactionId": self.begin()}
        try:
            exists = self.client.execute_statement(
                **transaction,
                database=self.database,
                sql=f"SELECT 1 FROM pg_catalog.pg_namespace WHERE nspname = '{schema}'",
            )
            if not exists.get("records"):
                self.client.execute_statement(
                    **transaction,
                    database=self.database,
                    sql=f'CREATE SCHEMA "{schema}"',
                )
            self.client.execute_statement(
                **transaction,
                database=self.database,
                sql=f'SET LOCAL search_path TO "{schema}", pg_catalog',
            )
            for statement in statements:
                self.client.execute_statement(
                    **transaction, database=self.database, sql=statement
                )
            self.client.commit_transaction(**transaction)
        except BaseException:
            with suppress(BotoCoreError, ClientError):
                self.client.rollback_transaction(**transaction)
            raise


def describe_failure(exc: Exception) -> str:
    if isinstance(exc, ClientError):
        code = exc.response["Error"]["Code"]
        description = f"{exc.operation_name}: {code}"
        if code == "DatabaseErrorException":
            message = (
                exc.response["Error"].get("Message", "").partition("\n")[0]
            )
            if message:
                description += f": {message[:400]}"
        return description
    if isinstance(exc, OSError):
        return exc.strerror or type(exc).__name__
    if isinstance(exc, BotoCoreError):
        return type(exc).__name__
    return str(exc)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "files", type=Path, nargs="+", help="SQL files in execution order."
    )
    files = parser.parse_args().files
    failures = []
    executed = 0

    try:
        aurora = Aurora()
    except FILE_ERRORS as exc:
        description = describe_failure(exc)
        failures = [
            {"file": str(path), "description": description} for path in files
        ]
    else:
        for path in files:
            try:
                aurora.execute_file(path)
                executed += 1
            except FILE_ERRORS as exc:
                failures.append(
                    {"file": str(path), "description": describe_failure(exc)}
                )

    print(
        json.dumps(
            {
                "status": "failed" if failures else "executed",
                "executed_count": executed,
                "failure_count": len(failures),
                "failures": failures,
            },
            indent=2,
        )
    )
    return int(bool(failures))


if __name__ == "__main__":
    raise SystemExit(main())
