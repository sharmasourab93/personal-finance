"""Assemble dependencies for Gmail metadata discovery."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from email_reader.email_discovery import EmailDiscovery

if TYPE_CHECKING:
    from email_reader.dynamodb import EmailReaderDynamoDBApi


@dataclass(frozen=True)
class ExecutionContext:
    """An explicitly supplied discovery service for the Lambda handler."""

    discovery: EmailDiscovery


def build_email_discovery(
    *,
    dynamodb: EmailReaderDynamoDBApi,
    environment: Mapping[str, str] | None = None,
    aws_session: Any = None,
) -> EmailDiscovery:
    """Wire the Gmail reader and DynamoDB adapter for metadata discovery."""
    from email_reader.core.errors import AuthenticationError
    from email_reader.core.secrets import SsmParameterSecretResolver
    from email_reader.gmail import GmailAuthenticator, GmailCredentials, GmailReader

    settings = os.environ if environment is None else environment
    connection_id = settings.get("GMAIL_CONNECTION_ID", "default")
    labels_table = settings.get("DYNAMODB_LABELS_TABLE_NAME", "")
    transactions_table = settings.get(
        "DYNAMODB_EMAIL_TRANSACTIONS_TABLE_NAME", settings.get("DYNAMODB_TABLE_NAME", "")
    )
    reference = settings.get("GMAIL_CREDENTIALS_REFERENCE")

    def load_credentials(requested_id: str) -> GmailCredentials:
        if requested_id != connection_id:
            raise AuthenticationError("invalid_connection")
        if not reference:
            return GmailCredentials.from_environment(settings)
        session = aws_session
        if session is None:
            import boto3

            session = boto3.Session()
        resolver = SsmParameterSecretResolver(session.client("ssm"), settings)
        return GmailCredentials.from_mapping(resolver.resolve(reference))

    return EmailDiscovery(
        dynamodb=dynamodb,
        reader=GmailReader(GmailAuthenticator(load_credentials)),
        labels_table=labels_table,
        transactions_table=transactions_table,
        connection_id=connection_id,
    )
