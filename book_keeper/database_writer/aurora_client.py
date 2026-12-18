"""Execute statements with the Aurora Data API using the Lambda configuration."""

import json
import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from time import sleep
from typing import Any

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError


def is_database_resuming(error: ClientError) -> bool:
    return error.response["Error"]["Code"] == "DatabaseResumingException"


class AuroraClient:
    """Use the configured Secrets Manager ARN to authenticate statements."""

    def __init__(self) -> None:
        keys = ("region", "cluster_arn", "database_name", "secret_arn")
        value = os.environ.get("AURORA_CONNECTION", "")
        if value.startswith("/"):
            parameter = boto3.client("ssm").get_parameter(
                Name=value, WithDecryption=True
            )["Parameter"]
            if parameter.get("Type") != "SecureString":
                raise ValueError("The Aurora connection parameter must be a SecureString")
            value = parameter["Value"]

        try:
            connection = json.loads(value)
        except ValueError:
            raise ValueError("AURORA_CONNECTION must resolve to a JSON object") from None

        if not isinstance(connection, dict) or any(
            not isinstance(connection.get(key), str) or not connection[key].strip()
            for key in keys
        ):
            raise ValueError("AURORA_CONNECTION is missing required connection fields")

        self._request = {
            "resourceArn": connection["cluster_arn"],
            "database": connection["database_name"],
            "secretArn": connection["secret_arn"],
        }
        self._client = boto3.client(
            "rds-data",
            region_name=connection["region"],
            config=Config(connect_timeout=3, retries={"total_max_attempts": 1}),
        )

    def verify_connection(self) -> None:
        """Check PostgreSQL access once, before accepting work."""
        response = self._client.execute_statement(**self._request, sql="SELECT 1")
        if response.get("records") != [[{"longValue": 1}]]:
            raise RuntimeError("Unexpected result from the Aurora connection check")

    def execute_statement(
        self,
        sql: str,
        *,
        parameters: list[dict[str, Any]] | None = None,
        transaction_id: str | None = None,
    ) -> dict[str, Any]:
        """Execute one statement with optional bound SQL parameters."""
        request = dict(self._request, sql=sql, parameters=parameters or [])
        if transaction_id is not None:
            return self._client.execute_statement(
                **request, transactionId=transaction_id
            )
        return self._wait_for_resume(self._client.execute_statement, **request)

    @contextmanager
    def transaction(self) -> Iterator[str]:
        """Commit the transaction on success and attempt rollback on failure."""
        started = self._wait_for_resume(
            self._client.begin_transaction, **self._request
        )
        transaction_id = started["transactionId"]
        request = {
            "resourceArn": self._request["resourceArn"],
            "secretArn": self._request["secretArn"],
            "transactionId": transaction_id,
        }
        try:
            yield transaction_id
            self._client.commit_transaction(**request)
        except BaseException:
            with suppress(BotoCoreError, ClientError):
                self._client.rollback_transaction(**request)
            raise

    @staticmethod
    def _wait_for_resume(
        operation: Callable[..., dict[str, Any]], **request: Any
    ) -> dict[str, Any]:
        for attempt in range(6):
            try:
                return operation(**request)
            except ClientError as error:
                if attempt == 5 or not is_database_resuming(error):
                    raise
                sleep(5)
        raise AssertionError("Aurora resume retry exhausted without a result")
