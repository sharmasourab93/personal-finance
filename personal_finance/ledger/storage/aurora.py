"""Send statements to Aurora through the Data API.

This began as a copy of the client in BookKeeper. The ledger has its own, so
that a change for one job cannot break the other.
"""

import json
import logging
import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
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

from ledger.logs import log_event

logger = logging.getLogger(__name__)

# No client repeats a request by itself, because a write that timed out may
# have been saved. Only SELECT 1 uses the short time limits.
_CONFIG = Config(connect_timeout=3, retries={"total_max_attempts": 1})
_PROBE_CONFIG = Config(
    connect_timeout=1, read_timeout=3, retries={"total_max_attempts": 1}
)
_PROBE_SECONDS = _PROBE_CONFIG.connect_timeout + _PROBE_CONFIG.read_timeout
_LONGEST_PAUSE = 5.0
_RESUMING = "DatabaseResumingException"
_TRANSPORT_ERRORS = (
    ConnectionClosedError,
    ConnectTimeoutError,
    EndpointConnectionError,
    ReadTimeoutError,
)
_TRANSIENT_CODES = {
    _RESUMING,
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
    """Aurora cannot be used. The text is a fixed code that is safe to log."""


def transient_reason(error: Exception) -> str | None:
    """Name a problem that can pass, without the message of AWS."""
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


class AuroraClient:
    def __init__(self) -> None:
        connection = _read_connection()
        self._access = {
            "resourceArn": connection["cluster_arn"],
            "secretArn": connection["secret_arn"],
        }
        self._request = self._access | {
            "database": connection["database_name"]
        }
        self._client, self._probe_client = (
            boto3.client(
                "rds-data", region_name=connection["region"], config=config
            )
            for config in (_CONFIG, _PROBE_CONFIG)
        )

    def wait_until_ready(self, *, timeout_seconds: float) -> None:
        """Repeat SELECT 1 until a paused database answers."""
        began = monotonic()
        deadline = began + timeout_seconds
        attempt = 0
        pause = 1.0
        while True:
            attempt += 1
            reason = self._probe_once()
            log_event(
                logger,
                "aurora_attempt",
                level=logging.DEBUG,
                attempt=attempt,
                reason=reason or "awake",
                seconds=round(monotonic() - began, 1),
            )
            if reason is None:
                return
            if monotonic() + pause + _PROBE_SECONDS > deadline:
                break
            sleep(pause)
            pause = min(_LONGEST_PAUSE, pause * 2)
        log_event(
            logger,
            "aurora_not_ready",
            level=logging.WARNING,
            attempts=attempt,
            reason=reason,
            seconds=round(monotonic() - began, 1),
        )
        raise AuroraStartupError("aurora_probe_unavailable")

    def _probe_once(self) -> str | None:
        """Return why the database did not answer, or None when it did."""
        try:
            response = self._probe_client.execute_statement(
                **self._request, sql="SELECT 1"
            )
        except (ClientError, BotoCoreError) as error:
            reason = transient_reason(error)
            if reason is None:
                raise
            return reason
        if response.get("records") != [[{"longValue": 1}]]:
            raise AuroraStartupError("aurora_probe_invalid_result")
        return None

    def execute_statement(
        self,
        sql: str,
        *,
        parameters: list[dict[str, Any]] | None = None,
        transaction_id: str | None = None,
    ) -> dict[str, Any]:
        request = self._request | {"sql": sql, "parameters": parameters or []}
        if transaction_id is not None:
            return self._client.execute_statement(
                **request, transactionId=transaction_id
            )
        return _wait_for_resume(self._client.execute_statement, **request)

    @contextmanager
    def transaction(self) -> Iterator[str]:
        """Save everything inside together, or nothing after an error."""
        started = _wait_for_resume(
            self._client.begin_transaction, **self._request
        )
        request = self._access | {"transactionId": started["transactionId"]}
        try:
            yield started["transactionId"]
            self._client.commit_transaction(**request)
        except BaseException:
            with suppress(BotoCoreError, ClientError):
                self._client.rollback_transaction(**request)
            raise


def _read_connection() -> dict[str, str]:
    try:
        connection = json.loads(os.environ.get("AURORA_CONNECTION", ""))
    except ValueError:
        raise AuroraStartupError("aurora_connection_invalid_json") from None
    keys = ("region", "cluster_arn", "database_name", "secret_arn")
    if not isinstance(connection, dict) or any(
        not isinstance(connection.get(key), str) or not connection[key].strip()
        for key in keys
    ):
        raise AuroraStartupError("aurora_connection_missing_fields")
    return connection


def _wait_for_resume(
    operation: Callable[..., dict[str, Any]], **request: Any
) -> dict[str, Any]:
    """A database that is waking up refused the request, so repeating is safe."""
    for _ in range(5):
        try:
            return operation(**request)
        except ClientError as error:
            if error.response["Error"]["Code"] != _RESUMING:
                raise
            log_event(logger, "aurora_resuming", level=logging.WARNING)
            sleep(5)
    return operation(**request)
