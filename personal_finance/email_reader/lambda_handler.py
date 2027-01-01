"""Route discovery, stream dispatch, and SQS extraction events.

The DynamoDB client lives for the duration of the execution environment.
Composition of the selected use case and its secrets is invocation scoped.
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Mapping
from functools import lru_cache
from typing import Any

import boto3
from botocore.config import Config

from email_reader.core.errors import EmailReaderError
from email_reader.core.logging import configure_logging
from email_reader.dynamodb import DynamoDBApi, EmailReaderDynamoDBApi
from email_reader.dynamodb.stream import transaction_insert
from email_reader.email_extraction import EmailExtraction
from email_reader.execution_context import (
    ExecutionContext,
    build_email_discovery,
    build_email_extraction,
)
from email_reader.extraction_queue import ExtractionQueue, read_extraction_task

logger = logging.getLogger(__name__)
configure_logging()

_AWS_CLIENT_CONFIG = Config(
    connect_timeout=5,
    read_timeout=15,
    retries={"mode": "standard", "total_max_attempts": 3},
    tcp_keepalive=True,
)

# Apply the floor to the namespace and to loggers that can trace payloads.
for _logger_name in (
    "botocore",
    "botocore.auth",
    "botocore.endpoint",
    "botocore.parsers",
):
    _sdk_logger = logging.getLogger(_logger_name)
    _sdk_logger.setLevel(max(_sdk_logger.getEffectiveLevel(), logging.INFO))


def _initialize_dynamodb() -> tuple[Any, Any]:
    """Create the SDK session and client before the first database call."""
    try:
        session = boto3.Session()
        client = session.client("dynamodb", config=_AWS_CLIENT_CONFIG)
        return session, client
    except Exception as error:
        logger.error(
            "DynamoDB client initialization failed [error_type=%s]",
            type(error).__name__,
        )
        raise EmailReaderError("dynamodb_initialization_failed") from None


# Share the execution-role session and database adapters across warm starts.
_AWS_SESSION, _DYNAMODB_CLIENT = _initialize_dynamodb()
_DYNAMODB_API = DynamoDBApi(_DYNAMODB_CLIENT)
_EMAIL_DYNAMODB = EmailReaderDynamoDBApi(_DYNAMODB_API)


@lru_cache(maxsize=1)
def _build_extraction_queue(url: str) -> ExtractionQueue:
    """Reuse the SQS client on warm stream invocations."""
    try:
        client = _AWS_SESSION.client("sqs", config=_AWS_CLIENT_CONFIG)
    except Exception:
        raise EmailReaderError(
            "extraction_queue_initialization_failed"
        ) from None
    return ExtractionQueue(client, url)


def _run_stream(
    records: list[Any],
    queue: ExtractionQueue,
    stream_arn: str,
) -> dict[str, list[dict[str, str]]]:
    """Enqueue inserts in stream order and return the first failed sequence."""
    skipped = 0
    for record_index, record in enumerate(records, start=1):
        if not isinstance(record, Mapping):
            logger.warning(
                "Invalid stream record [record_index=%d]", record_index
            )
            raise EmailReaderError("invalid_stream_record")
        stage = "decode_record"
        try:
            identity = transaction_insert(record, stream_arn)
            if identity is None:
                skipped += 1
                continue
            stage = "enqueue_extraction"
            queue.send(identity)
        except EmailReaderError as error:
            data = record.get("dynamodb")
            sequence = (
                data.get("SequenceNumber")
                if isinstance(data, Mapping)
                else None
            )
            if not isinstance(sequence, str) or not sequence:
                logger.warning(
                    "Failed stream record missing sequence number "
                    "[record_index=%d stage=%s reason=%s]",
                    record_index,
                    stage,
                    error.code,
                )
                raise EmailReaderError(
                    "invalid_stream_sequence_number"
                ) from None
            # Lambda retries from this record onward in the batch.
            logger.warning(
                "Email stream retry requested "
                "[record_index=%d records=%d stage=%s reason=%s]",
                record_index,
                len(records),
                stage,
                error.code,
            )
            return {"batchItemFailures": [{"itemIdentifier": sequence}]}
    logger.info(
        "Email stream batch completed [records=%d tasks_queued=%d skipped=%d]",
        len(records),
        len(records) - skipped,
        skipped,
    )
    return {"batchItemFailures": []}


def _run_extraction_queue(
    records: list[Any],
    context: object,
    extraction: EmailExtraction,
    queue_arn: str,
    queue: ExtractionQueue | None,
) -> dict[str, list[dict[str, str]]]:
    """Report failed tasks so SQS can retry them or move them to the DLQ."""
    failures = []
    for record_index, record in enumerate(records, start=1):
        message_id = (
            record.get("messageId") if isinstance(record, Mapping) else None
        )
        if not isinstance(message_id, str) or not message_id.strip():
            # SQS cannot accept a partial failure without a message ID.
            raise EmailReaderError("invalid_sqs_message_id")

        item = message_id
        try:
            identity = read_extraction_task(record, queue_arn)
            item = identity["message_id"]
            result = extraction.run(
                identity["connection_id"], identity["message_id"], context
            )
            if result is None or result.status != "FAILED":
                continue
            # Persisted failures must also reach the DLQ for console redrive.
            reason = result.error_code
        except Exception as error:
            reason = (
                error.code
                if isinstance(error, EmailReaderError)
                else type(error).__name__
            )
        # The alarm in infra/cfn/monitoring.yml looks for this line.
        attempt = record.get("attributes", {}).get("ApproximateReceiveCount")
        logger.error(
            json.dumps(
                {
                    "event": "failure",
                    "reason": reason,
                    "item": item,
                    "attempt": int(attempt or 1),
                }
            )
        )
        failures.append({"itemIdentifier": message_id})
        if queue is None or not queue.retry_soon(record.get("receiptHandle")):
            logger.warning(
                "Email extraction retry was not shortened [record_index=%d]",
                record_index,
            )

    return {"batchItemFailures": failures}


def lambda_handler(
    event: dict[str, Any],
    context: object,
    *,
    execution: ExecutionContext | None = None,
) -> dict[str, Any]:
    """Dispatch discovery requests, stream inserts, and extraction tasks."""
    stage = "validate_event"
    try:
        if not isinstance(event, dict):
            raise ValueError("Unsupported event type")

        # Discovery has no dependency on stream, PDF, or S3 configuration.
        if event.get("event_type") == "EMAIL_DISCOVERY":
            stage = "configure_discovery"
            discovery = (
                execution.discovery
                if execution is not None
                else build_email_discovery(
                    dynamodb=_EMAIL_DYNAMODB, aws_session=_AWS_SESSION
                )
            )
            if discovery is None:
                raise EmailReaderError("discovery_not_configured")
            stage = "run_discovery"
            return discovery.run(event, context)

        records = event.get("Records")
        if not isinstance(records, list):
            raise ValueError("Unsupported event type")
        if not records:
            logger.info("Email reader batch is empty")
            return {"batchItemFailures": []}
        first = records[0]
        if (
            isinstance(first, Mapping)
            and first.get("eventSource") == "aws:sqs"
        ):
            stage = "configure_extraction"
            queue_arn = (
                execution.extraction_queue_arn
                if execution is not None
                else os.environ.get("EMAIL_EXTRACTION_QUEUE_ARN")
            )
            if not queue_arn:
                raise EmailReaderError("extraction_queue_not_configured")
            extraction = (
                execution.extraction
                if execution is not None
                else build_email_extraction(
                    dynamodb=_EMAIL_DYNAMODB, aws_session=_AWS_SESSION
                )
            )
            if extraction is None:
                raise EmailReaderError("extraction_not_configured")
            if execution is not None:
                queue = execution.extraction_queue
            else:
                url = os.environ.get("EMAIL_EXTRACTION_QUEUE_URL")
                queue = _build_extraction_queue(url) if url else None
            stage = "run_extraction_queue_batch"
            return _run_extraction_queue(
                records, context, extraction, queue_arn, queue
            )

        stage = "validate_stream"
        if not isinstance(first, Mapping) or not isinstance(
            first.get("dynamodb"), Mapping
        ):
            raise ValueError("Unsupported event type")
        logger.info("Email stream batch started [records=%d]", len(records))
        stage = "configure_stream_dispatch"
        stream_arn = (
            execution.stream_arn
            if execution is not None
            else os.environ.get("EMAIL_TRANSACTIONS_STREAM_ARN")
        )
        if not stream_arn:
            raise EmailReaderError("transaction_stream_not_configured")
        if execution is not None:
            queue = execution.extraction_queue
            if queue is None:
                raise EmailReaderError("extraction_queue_not_configured")
        else:
            url = os.environ.get("EMAIL_EXTRACTION_QUEUE_URL")
            if not url:
                raise EmailReaderError("extraction_queue_not_configured")
            queue = _build_extraction_queue(url)
        stage = "run_stream_batch"
        return _run_stream(records, queue, stream_arn)
    except Exception as error:
        reason = (
            error.code
            if isinstance(error, EmailReaderError)
            else type(error).__name__
        )
        logger.error(
            "Email reader invocation failed [stage=%s reason=%s]",
            stage,
            reason,
        )
        raise
