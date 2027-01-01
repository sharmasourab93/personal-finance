"""Assemble adapters for email discovery and document extraction."""

from __future__ import annotations

import logging
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from email_reader.core.contracts import SecretResolver
from email_reader.core.models import Connection
from email_reader.core.secrets import SsmParameterSecretResolver
from email_reader.email_discovery import EmailDiscovery
from email_reader.email_extraction import (
    EmailExtraction,
    MailTextExporter,
    PdfAttachmentExporter,
)

if TYPE_CHECKING:
    from email_reader.dynamodb import EmailReaderDynamoDBApi
    from email_reader.extraction_queue import ExtractionQueue
    from email_reader.gmail import GmailReader

logger = logging.getLogger(__name__)
_STATEMENT_PASSWORDS_REFERENCE = "STATEMENT_PASSWORDS_REFERENCE"


@dataclass(frozen=True)
class ExecutionContext:
    """Explicit dependencies for invoking Lambda routes locally."""

    discovery: EmailDiscovery | None = None
    extraction: EmailExtraction | None = None
    stream_arn: str = field(default="", repr=False)
    extraction_queue: ExtractionQueue | None = None
    extraction_queue_arn: str = field(default="", repr=False)


def _gmail_reader(
    *,
    connection_id: str,
    settings: Mapping[str, str],
    aws_session: Any,
    secrets: SecretResolver | None = None,
) -> GmailReader:
    """Build a reader whose credential loader is scoped to one connection."""
    from email_reader.core.errors import AuthenticationError
    from email_reader.gmail import (
        GmailAuthenticator,
        GmailCredentials,
        GmailReader,
    )

    reference = settings.get("GMAIL_CREDENTIALS_REFERENCE")

    def load_credentials(requested_id: str) -> GmailCredentials:
        """Resolve OAuth credentials only when the bound connection is read."""
        if requested_id != connection_id:
            raise AuthenticationError("invalid_connection")
        if not reference:
            return GmailCredentials.from_environment(settings)
        resolver = (
            secrets
            if secrets is not None
            else _secret_resolver(aws_session, settings)
        )
        return GmailCredentials.from_mapping(resolver.resolve(reference))

    return GmailReader(GmailAuthenticator(load_credentials))


def _secret_resolver(
    aws_session: Any, settings: Mapping[str, str]
) -> SsmParameterSecretResolver:
    """Construct a resolver with the invocation's session and configuration."""
    try:
        if aws_session is None:
            import boto3

            aws_session = boto3.Session()
        client = aws_session.client("ssm")
    except Exception as error:
        logger.warning(
            "SSM client initialization failed [error_type=%s]",
            type(error).__name__,
        )
        raise
    return SsmParameterSecretResolver(client, settings)


def _statement_connection(
    connection_id: str, settings: Mapping[str, str]
) -> Connection:
    """Describe the connection and its optional statement settings."""
    connection: Connection = {
        "user_id": connection_id,
        "connection_id": connection_id,
        "provider": "gmail",
    }
    if settings.get(_STATEMENT_PASSWORDS_REFERENCE):
        connection["password_reference"] = {
            "parameter_env": _STATEMENT_PASSWORDS_REFERENCE
        }
    return connection


def build_email_discovery(
    *,
    dynamodb: EmailReaderDynamoDBApi,
    environment: Mapping[str, str] | None = None,
    aws_session: Any = None,
) -> EmailDiscovery:
    """Wire the Gmail reader and DynamoDB adapter for metadata discovery."""
    settings = os.environ if environment is None else environment
    connection_id = settings.get("GMAIL_CONNECTION_ID", "default")

    # The legacy transaction-table setting still covers local deployments.
    transactions_table = settings.get(
        "DYNAMODB_EMAIL_TRANSACTIONS_TABLE_NAME",
        settings.get("DYNAMODB_TABLE_NAME", ""),
    )

    def resolve_prefix(label: str) -> str | None:
        """Look up a route in SSM when labels overlap and a row has none."""
        from email_reader.core.secrets import (
            ReferencedStatementSettingsProvider,
        )

        provider = ReferencedStatementSettingsProvider(
            _secret_resolver(aws_session, settings)
        )
        connection = _statement_connection(connection_id, settings)
        return provider.get_settings(connection, label).s3_prefix

    return EmailDiscovery(
        dynamodb=dynamodb,
        reader=_gmail_reader(
            connection_id=connection_id,
            settings=settings,
            aws_session=aws_session,
        ),
        labels_table=settings.get("DYNAMODB_LABELS_TABLE_NAME", ""),
        transactions_table=transactions_table,
        connection_id=connection_id,
        resolve_prefix=resolve_prefix,
    )


def build_email_extraction(
    *,
    dynamodb: EmailReaderDynamoDBApi,
    aws_session: Any,
    environment: Mapping[str, str] | None = None,
) -> EmailExtraction:
    """Build the extraction use case with its runtime adapters."""
    from email_reader.core.reader_registry import EmailReaderRegistry
    from email_reader.core.secrets import ReferencedStatementSettingsProvider
    from email_reader.dynamodb.extraction_repository import (
        DynamoDBExtractionRepository,
    )
    from email_reader.dynamodb.label_settings import LabelSettingsProvider
    from email_reader.file_processor import MailTextProcessor, PdfProcessor
    from email_reader.s3 import S3Api

    settings = os.environ if environment is None else environment
    connection_id = settings.get("GMAIL_CONNECTION_ID", "default")
    connection = _statement_connection(connection_id, settings)

    # The connection resolves both secret references through one SSM client.
    secrets = _secret_resolver(aws_session, settings)
    reader = _gmail_reader(
        connection_id=connection_id,
        settings=settings,
        aws_session=aws_session,
        secrets=secrets,
    )
    pdf = PdfProcessor()
    try:
        storage_client = aws_session.client("s3")
    except Exception as error:
        logger.warning(
            "S3 client initialization failed [error_type=%s]",
            type(error).__name__,
        )
        raise
    storage = S3Api(storage_client, pdf)
    bucket = settings.get("EMAIL_EXTRACTION_BUCKET", "")

    return EmailExtraction(
        repository=DynamoDBExtractionRepository(
            dynamodb,
            table_name=settings.get(
                "DYNAMODB_EMAIL_TRANSACTIONS_TABLE_NAME", ""
            ),
            default_provider=connection["provider"],
        ),
        readers=EmailReaderRegistry({"gmail": reader}),
        statement_settings=LabelSettingsProvider(
            dynamodb,
            table_name=settings.get("DYNAMODB_LABELS_TABLE_NAME", ""),
            passwords=ReferencedStatementSettingsProvider(secrets),
        ),
        exporter=PdfAttachmentExporter(
            pdf=pdf, storage=storage, bucket=bucket
        ),
        mail_exporter=MailTextExporter(
            processor=MailTextProcessor(), storage=storage, bucket=bucket
        ),
        connection=connection,
    )
