"""Single entry point: email_reader.lambda_handler.lambda_handler.

Discovery reads configured labels. Transaction inserts trigger PDF extraction.
DynamoDB's SDK client and adapters are initialized once per execution environment.
Invocation-specific orchestration and secret resolution are assembled per request.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Mapping
from typing import Any

import boto3
from botocore.config import Config

from email_reader.core.errors import EmailReaderError
from email_reader.dynamodb import DynamoDBApi, EmailReaderDynamoDBApi
from email_reader.dynamodb.stream import transaction_insert
from email_reader.email_extraction import EmailExtraction
from email_reader.execution_context import (
    ExecutionContext,
    build_email_discovery,
    build_email_extraction,
)

logger = logging.getLogger(__name__)


def _initialize_dynamodb() -> tuple[Any, Any]:
    """Create execution-role SDK resources without issuing database operations."""
    try:
        session = boto3.Session()
        client = session.client(
            "dynamodb",
            config=Config(
                connect_timeout=5,
                read_timeout=15,
                retries={"mode": "standard", "total_max_attempts": 3},
                tcp_keepalive=True,
            ),
        )
        return session, client
    except Exception:
        raise EmailReaderError("dynamodb_initialization_failed") from None


_AWS_SESSION, _DYNAMODB_CLIENT = _initialize_dynamodb()
_DYNAMODB_API = DynamoDBApi(_DYNAMODB_CLIENT)
_EMAIL_DYNAMODB = EmailReaderDynamoDBApi(_DYNAMODB_API)


def _run_stream(
    records: list[Any], context: object, extraction: EmailExtraction, stream_arn: str
) -> dict[str, list[dict[str, str]]]:
    for record in records:
        if not isinstance(record, Mapping):
            raise EmailReaderError("invalid_stream_record")
        try:
            identity = transaction_insert(record, stream_arn)
            if identity is not None:
                extraction.run(
                    identity["connection_id"], identity["message_id"], context
                )
        except EmailReaderError as error:
            logger.warning("Email extraction record failed [reason=%s]", error.code)
            data = record.get("dynamodb")
            sequence = data.get("SequenceNumber") if isinstance(data, Mapping) else None
            if not isinstance(sequence, str) or not sequence:
                raise EmailReaderError("invalid_stream_sequence_number") from None
            # Lambda retries from this record onward in the batch.
            return {"batchItemFailures": [{"itemIdentifier": sequence}]}
    return {"batchItemFailures": []}


def lambda_handler(
    event: dict[str, Any],
    context: object,
    *,
    execution: ExecutionContext | None = None,
) -> dict[str, Any]:
    """Dispatch discovery requests and DynamoDB Streams batches."""
    if not isinstance(event, dict):
        raise ValueError("Unsupported event type")
    if event.get("event_type") == "EMAIL_DISCOVERY":
        discovery = (
            execution.discovery
            if execution is not None
            else build_email_discovery(
                dynamodb=_EMAIL_DYNAMODB, aws_session=_AWS_SESSION
            )
        )
        if discovery is None:
            raise EmailReaderError("discovery_not_configured")
        return discovery.run(event, context)

    records = event.get("Records")
    if not isinstance(records, list):
        raise ValueError("Unsupported event type")
    if not records:
        return {"batchItemFailures": []}
    first = records[0]
    if not isinstance(first, Mapping) or not isinstance(first.get("dynamodb"), Mapping):
        raise ValueError("Unsupported event type")
    stream_arn = (
        execution.stream_arn
        if execution is not None
        else os.environ.get("EMAIL_TRANSACTIONS_STREAM_ARN")
    )
    if not stream_arn:
        raise EmailReaderError("transaction_stream_not_configured")
    extraction = (
        execution.extraction
        if execution is not None
        else build_email_extraction(dynamodb=_EMAIL_DYNAMODB, aws_session=_AWS_SESSION)
    )
    if extraction is None:
        raise EmailReaderError("extraction_not_configured")
    return _run_stream(records, context, extraction, stream_arn)
