"""Execute statements with the Aurora Data API using the Lambda configuration."""

import json
import logging
import os
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager, suppress
from random import uniform
from time import monotonic, sleep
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

logger = logging.getLogger(__name__)

# Only the read-only clients use short timeouts. Never replay a timed-out write.
_SSM_CONFIG = Config(
    connect_timeout=1, read_timeout=1, retries={"total_max_attempts": 1}
)
_PROBE_CONFIG = Config(
    connect_timeout=1, read_timeout=3, retries={"total_max_attempts": 1}
)
_PROBE_WINDOW = _PROBE_CONFIG.connect_timeout + _PROBE_CONFIG.read_timeout
_TRANSPORT_ERRORS = (
    ConnectionClosedError,
    ConnectTimeoutError,
    EndpointConnectionError,
    ReadTimeoutError,
)
_TRANSIENT_CODES = {
    "DatabaseResumingException",
    "DatabaseUnavailableException",
    "InternalServerError",
    "InternalServerErrorException",
    "RequestTimeout",
    "RequestTimeoutException",
    "ServiceUnavailableError",
    "ServiceUnavailableException",
    "StatementTimeoutException",
    "Throttling",
    "ThrottlingException",
    "TooManyRequestsException",
}


class AuroraStartupError(RuntimeError):
    """A fixed diagnostic code safe to surface during Aurora initialization."""


def _transient_reason(error: Exception) -> str | None:
    """Allow only known categories into logs. Never include the AWS message."""
    for kind in _TRANSPORT_ERRORS:
        if isinstance(error, kind):
            return kind.__name__
    if isinstance(error, ClientError):
        code = error.response["Error"]["Code"]
        if code in _TRANSIENT_CODES:
            return code
        status = error.response.get("ResponseMetadata", {}).get(
            "HTTPStatusCode"
        )
        if status in (429, 500, 502, 503, 504):
            return f"http_{status}"
    return None


def _read_parameter(name: str) -> dict[str, Any]:
    """Resolve configuration at import with one short retry."""
    with closing(boto3.client("ssm", config=_SSM_CONFIG)) as ssm:
        for attempt in range(2):
            try:
                return ssm.get_parameter(Name=name, WithDecryption=True)[
                    "Parameter"
                ]
            except (ClientError, BotoCoreError) as error:
                if isinstance(error, ClientError) and (
                    error.response["Error"]["Code"] == "ParameterNotFound"
                ):
                    raise AuroraStartupError(
                        "aurora_parameter_not_found"
                    ) from None
                reason = _transient_reason(error)
                if reason is None:
                    raise
                if attempt == 0:
                    sleep(0.2)
    logger.warning("Aurora parameter unavailable [reason=%s]", reason)
    raise AuroraStartupError("aurora_parameter_unavailable")


def is_database_resuming(error: ClientError) -> bool:
    return error.response["Error"]["Code"] == "DatabaseResumingException"


class AuroraClient:
    """Use the configured Secrets Manager ARN to authenticate statements."""

    def __init__(self, *, session: boto3.Session | None = None) -> None:
        keys = ("region", "cluster_arn", "database_name", "secret_arn")
        value = os.environ.get("AURORA_CONNECTION", "")
        if value.startswith("/"):
            parameter = _read_parameter(value)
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
        # Local recovery may use a different role for Aurora and S3.
        aws = session or boto3
        self._client = aws.client(
            "rds-data",
            region_name=self._region,
            config=Config(
                connect_timeout=3, retries={"total_max_attempts": 1}
            ),
        )

        self._probe_client = aws.client(
            "rds-data", region_name=self._region, config=_PROBE_CONFIG
        )

    @property
    def database_identity(self) -> tuple[str, str]:
        """Bind a recovery review to the configured cluster and database."""
        return self._request["resourceArn"], self._request["database"]

    def _probe_once(self) -> str | None:
        """Return a retryable reason, or None only for a verified SELECT 1."""
        try:
            response = self._probe_client.execute_statement(
                **self._request, sql="SELECT 1"
            )
        except (ClientError, BotoCoreError) as error:
            reason = _transient_reason(error)
            if reason is None:
                raise
            return reason
        if response.get("records") != [[{"longValue": 1}]]:
            raise AuroraStartupError("aurora_probe_invalid_result")
        return None

    def verify_connection(self) -> None:
        """Start a possible resume at import. The handler waits for readiness."""
        reason = self._probe_once()
        if reason:
            logger.warning("Aurora startup probe deferred [reason=%s]", reason)

    def wait_until_ready(self, *, timeout_seconds: float) -> None:
        """Retry only SELECT 1, allowing time for each request and backoff."""
        deadline = monotonic() + timeout_seconds
        reason = "insufficient_time"
        delay = 1.0
        attempts = 0
        while deadline - monotonic() >= _PROBE_WINDOW:
            attempts += 1
            reason = self._probe_once()
            if reason is None:
                if monotonic() <= deadline:
                    return
                reason = "time_budget_exhausted"
                break
            if attempts == 1:
                logger.warning("Waiting for Aurora [reason=%s]", reason)
            # Spread concurrent SQS workers out during a cluster resume.
            pause = uniform(0.8 * delay, delay)
            if deadline - monotonic() < pause + _PROBE_WINDOW:
                break
            sleep(pause)
            delay = min(5.0, delay * 2)

        logger.warning(
            "Aurora readiness timed out [reason=%s attempts=%d]",
            reason,
            attempts,
        )
        raise AuroraStartupError("aurora_probe_unavailable")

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
    def transaction(self, *, read_only: bool = False) -> Iterator[str]:
        """Roll back inspections even on success. Commit normal writes only."""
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
            if read_only:
                self.execute_statement(
                    "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY",
                    transaction_id=transaction_id,
                )
            yield transaction_id
            if read_only:
                self._client.rollback_transaction(**request)
            else:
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
