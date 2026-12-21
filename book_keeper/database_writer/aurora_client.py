"""Execute statements with the Aurora Data API using the Lambda configuration."""

import json
import os
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager, suppress
from time import sleep
from typing import Any

import boto3
from botocore.config import Config
from botocore.exceptions import (
    BotoCoreError,
    ClientError,
    ConnectionClosedError,
    ConnectTimeoutError,
    EndpointConnectionError,
    ReadTimeoutError,
)

# Bound the two cold-start reads separately from normal SQL execution.
_STARTUP_CONFIG = Config(
    connect_timeout=1, read_timeout=1, retries={"total_max_attempts": 1}
)
_TRANSIENT_CODES = {
    "DatabaseUnavailableException",
    "InternalServerError",
    "InternalServerErrorException",
    "RequestTimeout",
    "RequestTimeoutException",
    "ServiceUnavailableError",
    "ServiceUnavailableException",
    "Throttling",
    "ThrottlingException",
    "TooManyRequestsException",
}


class AuroraStartupError(RuntimeError):
    """A fixed diagnostic code safe to surface during Lambda initialization."""


def _startup_read(
    operation: Callable[..., dict[str, Any]],
    unavailable_code: str,
    **request: Any,
) -> dict[str, Any]:
    """Retry a transient failure once, only for idempotent startup reads."""
    for attempt in range(2):
        try:
            return operation(**request)
        except ClientError as error:
            code = error.response["Error"]["Code"]
            status = error.response.get("ResponseMetadata", {}).get(
                "HTTPStatusCode"
            )
            if code == "ParameterNotFound":
                raise AuroraStartupError(
                    "aurora_parameter_not_found"
                ) from None
            if is_database_resuming(error) or (
                code not in _TRANSIENT_CODES
                and status not in (429, 500, 502, 503, 504)
            ):
                raise
        except (
            ConnectionClosedError,
            ConnectTimeoutError,
            EndpointConnectionError,
            ReadTimeoutError,
        ):
            pass
        if attempt == 0:
            sleep(0.2)
    raise AuroraStartupError(unavailable_code)


def is_database_resuming(error: ClientError) -> bool:
    return error.response["Error"]["Code"] == "DatabaseResumingException"


class AuroraClient:
    """Use the configured Secrets Manager ARN to authenticate statements."""

    def __init__(self) -> None:
        keys = ("region", "cluster_arn", "database_name", "secret_arn")
        value = os.environ.get("AURORA_CONNECTION", "")
        if value.startswith("/"):
            with closing(boto3.client("ssm", config=_STARTUP_CONFIG)) as ssm:
                parameter = _startup_read(
                    ssm.get_parameter,
                    "aurora_parameter_unavailable",
                    Name=value,
                    WithDecryption=True,
                )["Parameter"]
            if parameter.get("Type") != "SecureString":
                raise AuroraStartupError("aurora_parameter_not_secure")
            value = parameter["Value"]

        try:
            connection = json.loads(value)
        except (TypeError, ValueError):
            raise AuroraStartupError(
                "aurora_connection_invalid_json"
            ) from None

        if not isinstance(connection, dict) or any(
            not isinstance(connection.get(key), str)
            or not connection[key].strip()
            for key in keys
        ):
            raise AuroraStartupError("aurora_connection_missing_fields")

        self._region = connection["region"]
        self._request = {
            "resourceArn": connection["cluster_arn"],
            "database": connection["database_name"],
            "secretArn": connection["secret_arn"],
        }
        self._client = boto3.client(
            "rds-data",
            region_name=self._region,
            config=Config(
                connect_timeout=3, retries={"total_max_attempts": 1}
            ),
        )

    def verify_connection(self) -> None:
        """Check PostgreSQL access once, before accepting work."""
        # The short probe timeout must never be applied to a write or commit.
        with closing(
            boto3.client(
                "rds-data", region_name=self._region, config=_STARTUP_CONFIG
            )
        ) as probe:
            try:
                response = _startup_read(
                    probe.execute_statement,
                    "aurora_probe_unavailable",
                    **self._request,
                    sql="SELECT 1",
                )
            except ClientError as error:
                if is_database_resuming(error):
                    # The first operation can wait for a paused DB to resume.
                    return
                raise
        if response.get("records") != [[{"longValue": 1}]]:
            raise AuroraStartupError("aurora_probe_invalid_result")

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
