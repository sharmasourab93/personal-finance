"""Single entry point: email_reader.lambda_handler.lambda_handler.

Discovery reads its configured labels from DynamoDB.
DynamoDB's SDK client and adapters are initialized once per execution environment.
Invocation-specific orchestration and secret resolution are assembled per request.
"""

from __future__ import annotations

from typing import Any

import boto3
from botocore.config import Config

from email_reader.core.errors import EmailReaderError
from email_reader.dynamodb import DynamoDBApi, EmailReaderDynamoDBApi
from email_reader.execution_context import ExecutionContext, build_email_discovery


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
_DISCOVERY_DYNAMODB = EmailReaderDynamoDBApi(_DYNAMODB_API)


def lambda_handler(
    event: dict[str, Any],
    context: object,
    *,
    execution: ExecutionContext | None = None,
) -> dict[str, Any]:
    """Handle metadata discovery using the shared DynamoDB client.

    AWS supplies the first two arguments. DynamoDB resources above are reused on
    warm invocations. Other callers may inject a discovery service;
    offline imports must supply a configured or substituted AWS session factory.
    """
    if not isinstance(event, dict) or event.get("event_type") != "EMAIL_DISCOVERY":
        raise ValueError("Unsupported event type")
    discovery = (
        execution.discovery
        if execution is not None
        else build_email_discovery(
            dynamodb=_DISCOVERY_DYNAMODB, aws_session=_AWS_SESSION
        )
    )
    return discovery.run(event, context)
