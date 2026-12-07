"""Map extraction registrations and outcomes to the email transactions table."""

from email_reader.core.errors import EmailReaderError
from email_reader.core.models import (
    EmailIdentity,
    ExtractionRegistration,
    ExtractionResult,
)
from email_reader.dynamodb.email_reader_dynamodb_api import EmailReaderDynamoDBApi


class DynamoDBExtractionRepository:
    """Persist extraction metadata through the shared email DynamoDB adapter."""

    def __init__(
        self, dynamodb: EmailReaderDynamoDBApi, table_name: str, default_provider: str
    ) -> None:
        if not table_name:
            raise EmailReaderError("invalid_extraction_configuration")
        self._dynamodb = dynamodb
        self._table = table_name
        self._default_provider = default_provider

    def load(self, identity: EmailIdentity) -> ExtractionRegistration | None:
        """Use the connection's default provider for rows saved without one."""
        row = self._dynamodb.get_email(self._table, **identity)
        if row is None:
            return None
        provider = row.get("provider", self._default_provider)
        label = row.get("selected_label")
        status = row.get("extraction_status")
        if status is not None and not isinstance(status, str):
            raise EmailReaderError("invalid_extraction_status")
        return ExtractionRegistration(
            provider=provider if isinstance(provider, str) else None,
            password_alias=label if isinstance(label, str) and label else None,
            status=status,
        )

    def save(
        self,
        identity: EmailIdentity,
        result: ExtractionResult,
        *,
        expected_status: str | None,
    ) -> None:
        """Condition the write on the status observed before extraction."""
        self._dynamodb.update_fields(
            self._table,
            identity,
            {
                "extraction_status": result.status,
                "extraction_objects": list(result.documents),
                "extraction_error": result.error_code,
            },
            conditions={"extraction_status": expected_status},
        )
